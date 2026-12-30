"""The local web UI: where humans review explanations, exceptions, reconciliations, and proposals.

The UI is a thin layer over the same services the CLI uses. It is meant to run
on the loopback interface for the person who owns the book:

* decisions are recorded as ``human:<user>`` from ``wealthbraid.toml``;
* requests must arrive from a loopback client address; the UI has no
  authentication, so it refuses to serve anything else, also when a proxy on
  this machine says in ``X-Forwarded-For`` or ``X-Real-IP`` that it forwards
  for another one. This does not make a proxy safe: django-bolt drops a header
  that holds bytes outside ASCII. Every address in a header is checked, but
  when the same header is sent more than once, django-bolt shows only the last
  one, so a foreign address in an earlier one can go unnoticed;
* the ``Host`` header must be exactly ``127.0.0.1:<port>`` or ``localhost:<port>``,
  which blocks DNS rebinding (this is not authentication);
* every state-changing request must carry the per-process CSRF token and an
  ``Origin`` or ``Referer`` naming this server, so another web page cannot
  submit approvals;
* these checks are made in one place, before any handler starts;
* every response of the application, including server errors, carries a strict
  CSP and ``Cache-Control: no-store``;
* evidence is always served as a download, never rendered inline;
* no asset is loaded from the network (htmx is vendored; see ``static/VENDOR.json``).

The server is django-bolt. It checks the parameters that a handler declares
before the middleware runs, so handlers declare none and read the request
themselves. Five kinds of reply lack the security headers, because the HTTP
layer sends them and the application never sees the request: the reply to
``OPTIONS *``, the refusal of an overlong URL or header, the refusal of a
request that is not valid HTTP, the 404 to a WebSocket request, and the interim
``100 Continue``. None of them holds anything from the book.
"""

from __future__ import annotations

import datetime as dt
import hmac
import io
import ipaddress
import logging
import mimetypes
import secrets
import signal
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

import django
from django.conf import settings
from django.core.management import call_command
from django_bolt import BoltAPI, Request
from django_bolt.error_handlers import BoltError
from django_bolt.exceptions import HTTPException
from django_bolt.middleware import BaseMiddleware
from django_bolt.openapi import OpenAPIConfig
from django_bolt.responses import HTML, JSON, PlainText, Redirect, Response
from jinja2 import Environment, FileSystemLoader

from wealthbraid.book.book import Book
from wealthbraid.book.state import BookState, OperationState
from wealthbraid.book.verify import verify_book
from wealthbraid.errors import StorageError, WealthbraidError
from wealthbraid.services import charts, dashboard
from wealthbraid.services.categorize import Assignment, categorize
from wealthbraid.services.explain import explain_change, trace
from wealthbraid.services.reconcile import reconciliation_status
from wealthbraid.services.reports import balances, calculating, cashflow, income_statement, net_worth
from wealthbraid.services.review import review_queue
from wealthbraid.web.charts import draw

_HERE = Path(__file__).parent
_LOG = logging.getLogger(__name__)
_SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
_FORM_TYPE = "application/x-www-form-urlencoded"
LOOPBACK_NAMES = ("127.0.0.1", "localhost")
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; object-src 'none'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
}


def host_allowed(host: str | None, port: int | None) -> bool:
    """Report whether a ``Host`` header names this loopback server exactly.

    Args:
        host: The ``Host`` header value.
        port: The port the server listens on, or ``None`` to accept any numeric port.

    Returns:
        ``True`` for ``127.0.0.1`` or ``localhost`` with the expected port.

    """
    if not host:
        return False
    name, _, host_port = host.partition(":")
    if name not in LOOPBACK_NAMES:
        return False
    if port is None:
        return host_port == "" or host_port.isdigit()
    return host_port == str(port) or (host_port == "" and port == 80)  # noqa: PLR2004


def client_is_loopback(address: str | None) -> bool:
    """Report whether a client address is a loopback IP.

    Args:
        address: The client's IP address.

    Returns:
        ``True`` only for loopback IP addresses.

    """
    try:
        return address is not None and ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def same_origin(source: str | None, host: str) -> bool:
    """Report whether an ``Origin`` or ``Referer`` names this server.

    Args:
        source: The header's value.
        host: The ``Host`` header of the same request.

    Returns:
        ``True`` if both name the same host and port.

    """
    try:
        return bool(source) and urlsplit(source).netloc == host
    except ValueError:
        return False


def _month_bounds(today: dt.date) -> tuple[dt.date, dt.date]:
    start = today.replace(day=1)
    end = (start.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
    return start, end


def _parse_date(value: str | None, default: dt.date) -> dt.date:
    if not value:
        return default
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(400, f"invalid date {value!r}") from exc


def account_prefixes(names: Any) -> list[str]:
    """Return every account and ancestor path (including roots), sorted.

    Args:
        names: Account names.

    Returns:
        The sorted, de-duplicated prefixes.

    """
    prefixes = set()
    for name in names:
        parts = name.split(":")
        prefixes.update(":".join(parts[: i + 1]) for i in range(len(parts)))
    return sorted(prefixes)


def change_view(state: BookState, change: Any) -> dict[str, Any]:
    """Prepare a proposed change for display, including a before/after view for corrections.

    Args:
        state: The book state.
        change: A :class:`~wealthbraid.book.schema.ChangeData`.

    Returns:
        A template-friendly dictionary.

    """
    view: dict[str, Any] = {"kind": change.kind, "data": change.data, "rationale": change.rationale}
    if change.kind == "correction":
        target = state.entries.get(change.data.get("target", ""))
        view["before"] = target.data.model_dump(mode="json") if target else None
        view["after"] = change.data.get("replacement")
    if change.kind == "entry":
        view["lines"] = [
            {"id": line_id, **state.lines[line_id].model_dump(mode="json")}
            for line_id in change.data.get("lines", [])
            if isinstance(line_id, str) and line_id in state.lines
        ]
    return view


def operation_view(state: BookState, operation: OperationState) -> dict[str, Any]:
    """Prepare an operation for display.

    Args:
        state: The book state.
        operation: The operation.

    Returns:
        A template-friendly dictionary.

    """
    return {
        "id": operation.id,
        "status": operation.status,
        "tool": operation.data.tool,
        "summary": operation.data.summary,
        "actor": operation.record.actor,
        "is_agent": operation.record.actor.startswith("agent:"),
        "proposed_at": operation.record.recorded_at,
        "reasoning": operation.data.reasoning,
        "confidence": operation.data.confidence,
        "confidence_pct": round(operation.data.confidence * 100),
        "inputs": operation.data.inputs,
        "evidence": [
            {"id": eid, **state.evidence[eid].model_dump(mode="json")}
            for eid in operation.data.evidence
            if eid in state.evidence
        ],
        "changes": [change_view(state, change) for change in operation.data.changes],
        "sensitive": operation.sensitive,
        "stale": bool(state.changed_since(operation)),
        "obsolete": state.obsolete_reasons(operation) if operation.status == "pending" else [],
        "decision": operation.decision.to_json() if operation.decision else None,
        "results": operation.results,
    }


def _chart(widget: dashboard.Widget, source: charts.Source) -> charts.Chart:
    """Return the numbers of a widget that is a chart."""
    time = {"period": widget.period}
    limited = {**time, "account": widget.account}
    make, limits = {
        "net-worth": (charts.net_worth_over_time, time),
        "income-spending": (charts.income_and_spending, time),
        "spending-category": (charts.spending_by_category, limited),
        "spending-trend": (charts.spending_trend, limited),
        "month-average": (charts.month_against_average, limited),
        "savings-rate": (charts.savings_rate, time),
        "assets": (charts.assets_by_account, {}),
        "account-balance": (charts.account_balance, limited),
        "holdings": (charts.holdings_by_commodity, {}),
    }[widget.type]
    with calculating():
        return make(source, **limits)


def widget_view(widget: dashboard.Widget, source: charts.Source) -> dict[str, Any]:
    """Prepare a widget of the overview for display.

    Args:
        widget: The widget.
        source: What charts are drawn from.

    Returns:
        A template-friendly dictionary. A chart that cannot be drawn says why, and the others are unaffected.

    """
    kind = widget.kind
    limit = widget.account if kind.account is not None else None
    view: dict[str, Any] = {
        "type": widget.type,
        "width": widget.width,
        "title": f"{kind.title}: {limit}" if limit else kind.title,
        "period": charts.PERIODS[widget.period] if kind.period else None,
    }
    if widget.type not in ("figures", "recent"):
        try:
            view["chart"] = draw(_chart(widget, source), widget.width)
        except WealthbraidError as exc:
            view["error"] = str(exc)
    return view


def _changed_layout(
    widgets: list[dashboard.Widget], action: str, new: str
) -> tuple[list[dashboard.Widget], tuple[int, str]]:
    """Carry out one step of customizing, without saving it.

    Args:
        widgets: The widgets, in order.
        action: ``add``, ``reset``, or ``up``, ``down`` or ``remove`` with the number of a widget, as in ``up:2``.
        new: The type of the widget to add.

    Returns:
        The widgets, and the button that gets the focus: the number of its widget, and its step.

    Raises:
        HTTPException: If there is no such step or no such widget.

    """
    name, _, number = action.partition(":")
    if action == "reset":
        return list(dashboard.DEFAULT), (0, "down")
    if action == "add" and new in dashboard.KINDS and len(widgets) < dashboard.MOST_WIDGETS:
        width = "full" if new in ("figures", "recent") else "half"
        return [*widgets, dashboard.Widget(new, width)], (len(widgets), "up" if widgets else "remove")
    if name not in ("up", "down", "remove") or number not in map(str, range(len(widgets))):
        raise HTTPException(422, f"cannot carry out {action!r}")
    at = int(number)
    widget = widgets.pop(at)
    if name == "remove":
        return widgets, (min(at, len(widgets) - 1), "remove")
    to = max(at - 1, 0) if name == "up" else min(at + 1, len(widgets))
    widgets.insert(to, widget)
    # At either end the button that was used is switched off, so the opposite one gets the focus.
    return widgets, (to, "down" if to == 0 else "up" if to == len(widgets) - 1 else name)


def _configure_django() -> None:
    """Give Django the few settings that django-bolt needs: no database, no session, no project."""
    if settings.configured:
        return
    settings.configure(
        DEBUG=False,
        ALLOWED_HOSTS=list(LOOPBACK_NAMES),
        INSTALLED_APPS=["django_bolt"],
        MIDDLEWARE=[],
        BOLT_API=[f"{__name__}:_served"],
        # A proxy on this machine connects from loopback. Trusting what it says about its client
        # lets the guard refuse the ones that are not on this machine.
        BOLT_TRUSTED_PROXIES=["127.0.0.1"],
        # No line for any request: its path can name a record. The guard logs what fails.
        LOGGING={
            "version": 1,
            "disable_existing_loggers": False,
            "loggers": {"django.server": {"level": "CRITICAL"}},
        },
    )
    django.setup()


def _content_type(request: Request) -> str:
    return request.headers.get("content-type", "").partition(";")[0].strip().lower()


def _form(request: Request) -> dict[str, list[str]]:
    """Read the fields of a posted form.

    Args:
        request: The request.

    Returns:
        The values of each field, in the order sent. Empty when the body is not a URL-encoded form.

    """
    if _content_type(request) != _FORM_TYPE:
        return {}
    return parse_qs(request.body.decode("utf-8", "replace"), keep_blank_values=True)


def _field(form: dict[str, list[str]], name: str, default: str | None = None) -> str:
    """Return one form field.

    Args:
        form: The form.
        name: The name of the field.
        default: What to return for a missing field, or ``None`` when the field is required.

    Returns:
        The last value sent.

    Raises:
        HTTPException: If a required field is missing or empty.

    """
    value = form.get(name, [""])[-1]
    if value or default is not None:
        return value or default
    raise HTTPException(422, f"missing form field {name!r}")


def _formatted_error(error: BoltError, request: Request) -> JSON:
    """Write the errors that django-bolt makes before the middleware runs, such as a body over its size limit.

    Args:
        error: The error.
        request: The request.

    Returns:
        The response, with the security headers.

    """
    return JSON({"detail": error.detail}, status_code=error.status, headers={**error.headers, **SECURITY_HEADERS})


def create_app(book: Book, *, port: int | None = None) -> BoltAPI:  # noqa: PLR0915 - route definitions share the closure
    """Build the web application for a book.

    Args:
        book: The book to serve.
        port: The port the server listens on; the ``Host`` header must name it.

    Returns:
        The django-bolt application.

    """
    _configure_django()
    templates = Environment(loader=FileSystemLoader(_HERE / "templates"), autoescape=True)
    assets = {file.name: file for file in (_HERE / "static").iterdir() if file.is_file()}
    csrf_token = secrets.token_urlsafe(32)
    actor = book.config.human_actor

    def card(state: BookState, operation: OperationState) -> dict[str, Any]:
        leftover = book.leftover_documents([operation], state)
        return {**operation_view(state, operation), "leftover_files": [str(path) for path in leftover]}

    def render(request: Request, name: str, context: dict[str, Any], status_code: int = 200) -> HTML:
        state = context.get("state")
        counts = review_queue(state)["counts"] if isinstance(state, BookState) else None
        base = {"book": book.config, "csrf": csrf_token, "actor": actor, "nav_counts": counts, "path": request.path}
        return HTML(templates.get_template(name).render({**base, **context}), status_code=status_code)

    def refusal(request: Request) -> Any:
        """Return the reply to a request that no handler may see, or ``None``."""
        host = request.headers.get("host", "")
        # What a proxy says about its client may not be an address at all, and django-bolt then skips it.
        named = ",".join(request.headers.get(name, "") for name in ("x-forwarded-for", "x-real-ip"))
        forwarded = [part.strip() for part in named.split(",") if part.strip()]
        if not all(client_is_loopback(address) for address in (request.META.get("REMOTE_ADDR"), *forwarded)):
            return PlainText("wealthbraid only serves loopback clients", status_code=403)
        if not host_allowed(host, port):
            return PlainText("Invalid host header", status_code=400)
        if request.method in _SAFE_METHODS:
            return None
        token = _field(_form(request), "csrf", "")
        reason = None
        if _content_type(request) not in ("", _FORM_TYPE):
            reason = f"only forms sent as {_FORM_TYPE} are read"
        elif not hmac.compare_digest(token.encode("utf-8"), csrf_token.encode("utf-8")):
            reason = "invalid form token; reload the page"
        elif not same_origin(request.headers.get("origin") or request.headers.get("referer"), host):
            reason = "cross-origin or origin-less request refused"
        return None if reason is None else JSON({"detail": reason}, status_code=403)

    def failure(request: Request, exc: Exception) -> Any:
        """Return the reply to a request whose handler raised."""
        if isinstance(exc, HTTPException):
            return JSON({"detail": exc.detail}, status_code=exc.status_code, headers=dict(exc.headers))
        if isinstance(exc, WealthbraidError):
            status = {"not_found": 404, "policy": 403, "conflict": 409}.get(exc.code, 422)
            return render(request, "error.html", {"error": exc, "state": None}, status_code=status)
        _LOG.error("%s %s failed", request.method, request.path, exc_info=exc)
        return PlainText("Internal Server Error", status_code=500)

    class Guard(BaseMiddleware):
        """Refuse what no handler may see, and put the security headers on every reply."""

        async def process_request(self, request: Request) -> Any:
            try:
                response = refusal(request) or await self.get_response(request)
            except Exception as exc:  # noqa: BLE001 - every failure needs the headers
                response = failure(request, exc)
            for name, value in SECURITY_HEADERS.items():
                response.headers[name] = value
            return response

    app = BoltAPI(
        middleware=[Guard],
        error_formatter=_formatted_error,
        openapi_config=OpenAPIConfig(title="wealthbraid", version="", enabled=False),
        compression=False,  # no use on loopback, and pages that hold a secret token should not be compressed
        enable_logging=False,
    )

    # The catch-all routes answer what django-bolt would otherwise answer itself, without the
    # headers: OPTIONS, and the redirect of a path that ends with a slash.
    @app.get("/{path:path}")
    def unknown_page(request: Request) -> Any:
        return without_slash(request) or JSON({"detail": "Not Found"}, status_code=404)

    @app.post("/{path:path}")
    def unknown_form(request: Request) -> Any:
        return without_slash(request) or JSON({"detail": "Method Not Allowed"}, status_code=405)

    @app.options("/")
    @app.options("/{path:path}")
    def options(request: Request) -> Any:
        return JSON({"detail": "Method Not Allowed"}, status_code=405)

    def without_slash(request: Request) -> Redirect | None:
        # One leading slash, and the rest quoted: the target is always a path on this server.
        path = unquote(request.path)
        target = path.strip("/")
        if not target or not path.endswith("/"):
            return None
        query = request.META.get("QUERY_STRING", "")
        return Redirect(f"/{quote(target)}" + (f"?{query}" if query else ""), status_code=307)

    @app.get("/static/{name}")
    def static(request: Request) -> Any:
        asset = assets.get(request.params["name"])
        if asset is None:
            raise HTTPException(404, "Not Found")
        media_type = mimetypes.types_map.get(asset.suffix, "application/octet-stream")
        return Response(asset.read_bytes(), media_type=f"{media_type}; charset=utf-8")

    @app.get("/favicon.ico")
    def favicon(request: Request) -> Any:
        return Response(b"", status_code=204)

    @app.get("/")
    def overview(request: Request) -> HTML:
        state = book.state()
        today = dt.datetime.now().astimezone().date()
        month_start, month_end = _month_bounds(today)
        widgets, problems = dashboard.read(book.root)
        source = charts.Source(state, book.config.currency, today)
        recent = sorted(state.operations.values(), key=lambda op: op.record.seq, reverse=True)[:8]
        figures: dict[str, Any]
        try:
            figures = {
                "worth": net_worth(state, as_of=today, currency=book.config.currency),
                "month": cashflow(state, start=month_start, end=month_end, currency=book.config.currency)["total"],
            }
        except WealthbraidError as exc:
            figures = {"figures_error": str(exc)}
        return render(
            request,
            "overview.html",
            {
                "state": state,
                "today": today,
                **figures,
                "queue": review_queue(state),
                "recent": [operation_view(state, op) for op in recent],
                "widgets": [widget_view(widget, source) for widget in widgets],
                "problems": problems,
            },
        )

    def customize_page(request: Request, widgets: Sequence[dashboard.Widget], **context: Any) -> HTML:
        state = book.state()
        names = account_prefixes(state.accounts)
        return render(
            request,
            "dashboard.html",
            {
                "state": state,
                "widgets": widgets,
                "kinds": dashboard.KINDS,
                "widths": dashboard.WIDTHS,
                "periods": charts.PERIODS,
                "accounts": {
                    "": names,
                    charts.EXPENSES: [name for name in names if name.startswith(f"{charts.EXPENSES}:")],
                },
                "is_full": len(widgets) >= dashboard.MOST_WIDGETS,
                "problems": (),
                "focus": None,
                **context,
            },
        )

    @app.get("/dashboard")
    def customize(request: Request) -> HTML:
        widgets, problems = dashboard.read(book.root)
        return customize_page(request, widgets, problems=problems)

    @app.post("/dashboard")
    def change_dashboard(request: Request) -> Any:
        # The form holds the whole layout. Every step but "save" only returns the form with the change made.
        form = _form(request)
        fields = [form.get(name, []) for name in ("type", "width", "period", "account")]
        if len({len(values) for values in fields}) != 1:
            raise HTTPException(422, "every widget needs a type, a width, a period and an account")
        widgets = list(dashboard.from_fields(zip(*fields, strict=True)))
        action = _field(form, "action")
        if action == "save":
            dashboard.write(book.root, widgets)
            return Redirect("/", status_code=303)
        widgets, focus = _changed_layout(widgets, action, _field(form, "new", ""))
        return customize_page(request, widgets, focus=focus)

    def review_page(
        request: Request, *, error: str | None = None, leftover: Sequence[Path] = (), status_code: int = 200
    ) -> HTML:
        state = book.state()
        queue = review_queue(state)
        pending = [operation_view(state, state.operations[row["id"]]) for row in queue["pending_operations"]]
        approvable = [op["id"] for op in pending if not op["obsolete"]]
        return render(
            request,
            "review.html",
            {
                "state": state,
                "queue": queue,
                "pending": pending,
                "approvable": approvable,
                "bulk_error": error,
                "leftover_files": [str(path) for path in leftover],
            },
            status_code=status_code,
        )

    @app.get("/review")
    def review(request: Request) -> HTML:
        return review_page(request)

    @app.get("/operations")
    def operations(request: Request) -> HTML:
        status = request.query.get("status")
        state = book.state()
        ops = sorted(state.operations.values(), key=lambda op: op.record.seq, reverse=True)
        if status:
            ops = [op for op in ops if op.status == status]
        return render(
            request,
            "operations.html",
            {"state": state, "operations": [operation_view(state, op) for op in ops], "status": status},
        )

    @app.get("/operations/{operation_id}")
    def operation_detail(request: Request) -> HTML:
        state = book.state()
        operation = state.operations.get(request.params["operation_id"])
        if operation is None:
            raise HTTPException(404, "operation not found")
        return render(request, "operation.html", {"state": state, "op": card(state, operation)})

    @app.post("/operations/{operation_id}/decide")
    def decide(request: Request) -> Any:
        form = _form(request)
        operation_id, verdict, note = request.params["operation_id"], _field(form, "verdict"), _field(form, "note", "")
        error = None
        try:
            book.decide(operation_id, actor=actor, verdict=verdict, note=note.strip() or None)
        except WealthbraidError as exc:
            error = str(exc)
        state = book.state()
        operation = state.operations.get(operation_id)
        if operation is None:
            raise HTTPException(404, "operation not found")
        if request.headers.get("hx-request"):
            return render(
                request,
                "_operation_card.html",
                {"state": state, "op": card(state, operation), "error": error},
            )
        # Redirect to the id stored in the book, never to the raw path parameter.
        return Redirect(f"/operations/{operation.id}", status_code=303)

    @app.post("/review/reject-obsolete")
    def reject_obsolete(request: Request) -> Any:
        rejected = book.reject_obsolete(actor=actor)
        state = book.state()
        leftover = book.leftover_documents([state.operations[operation_id] for operation_id in rejected], state)
        # A redirect would lose which files these rejections left on disk.
        return review_page(request, leftover=leftover) if leftover else Redirect("/review", status_code=303)

    @app.post("/review/approve-all")
    def approve_all(request: Request) -> Any:
        # Approve the operations the page listed, never whatever is pending now:
        # a proposal that arrived after the page loaded has not been seen.
        form = _form(request)
        note = _field(form, "note", "")
        try:
            book.approve_many(form.get("operation", []), actor=actor, note=note.strip() or None)
        except WealthbraidError as exc:
            return review_page(request, error=str(exc), status_code=409)
        return Redirect("/review", status_code=303)

    @app.get("/lines")
    def lines(request: Request) -> HTML:
        state = book.state()
        queue = review_queue(state)
        return render(
            request,
            "lines.html",
            {"state": state, "lines": queue["unmatched_lines"], "accounts": sorted(state.accounts)},
        )

    @app.post("/lines/{line_id}/categorize")
    def categorize_line(request: Request) -> Any:
        form = _form(request)
        account, note = _field(form, "account"), _field(form, "note", "")
        operation, _ = categorize(
            book,
            actor=actor,
            assignments=[
                Assignment(
                    line=request.params["line_id"],
                    account=account.strip(),
                    confidence=1.0,
                    rationale=note.strip() or "categorized in the web UI",
                )
            ],
            reasoning="Categorized by hand in the review UI.",
        )
        if operation is not None:
            book.decide(operation.id, actor=actor, verdict="approve", note="entered by hand")
        return Redirect("/lines", status_code=303)

    @app.get("/reconciliations")
    def reconciliations(request: Request) -> HTML:
        state = book.state()
        return render(request, "reconciliations.html", {"state": state, "rows": reconciliation_status(state)})

    @app.get("/entries")
    def entries(request: Request) -> HTML:
        account = request.query.get("account")
        exact = request.query.get("exact") == "1"
        first = _parse_date(request.query.get("start"), dt.date.min)
        last = _parse_date(request.query.get("end"), dt.date.max)
        state = book.state()
        rows = [
            version
            for version in reversed(state.sorted_entries())
            if first <= version.data.date <= last
            and (
                not account
                or any(
                    p.account == account or (not exact and p.account.startswith(account + ":"))
                    for p in version.data.postings
                )
            )
        ]
        return render(
            request,
            "entries.html",
            {
                "state": state,
                "entries": rows[:500],
                "account": account,
                "exact": exact,
                "accounts": account_prefixes(state.accounts),
                "start": request.query.get("start"),
                "end": request.query.get("end"),
            },
        )

    @app.get("/trace/{record_id}")
    def trace_page(request: Request) -> HTML:
        state = book.state()
        return render(request, "trace.html", {"state": state, "t": trace(state, request.params["record_id"])})

    @app.get("/reports")
    def reports(request: Request) -> HTML:
        account = request.query.get("account")
        state = book.state()
        today = dt.datetime.now().astimezone().date()
        first = _parse_date(request.query.get("start"), today.replace(month=1, day=1))
        last = _parse_date(request.query.get("end"), today)
        explanation = None
        if account:
            explanation = explain_change(state, account=account, start=first, end=last)
        return render(
            request,
            "reports.html",
            {
                "state": state,
                "start": first,
                "end": last,
                "account": account,
                "accounts": account_prefixes(state.accounts),
                "balances": balances(state, as_of=last),
                "income": income_statement(state, start=first, end=last),
                "cashflow": cashflow(state, start=first, end=last, currency=book.config.currency),
                "explanation": explanation,
            },
        )

    @app.get("/verify")
    def verify(request: Request) -> HTML:
        return render(request, "verify.html", {"state": book.state(), "report": verify_book(book)})

    @app.get("/evidence/{evidence_id}")
    def evidence(request: Request) -> Response:
        state = book.state()
        data = state.evidence.get(request.params["evidence_id"])
        if data is None:
            raise HTTPException(404, "evidence not found")
        safe_name = "".join(ch for ch in data.filename if ch.isalnum() or ch in "._-") or "evidence"
        return Response(
            book.store.read_evidence(data.sha256),
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}"'},
        )

    return app


_served: BoltAPI | None = None


def serve(book: Book, *, port: int) -> None:
    """Serve a book on ``127.0.0.1`` until the process is told to stop. Call it from the main thread.

    Args:
        book: The book to serve.
        port: The port to listen on.

    Raises:
        StorageError: If the server cannot run, for example because the port is taken.

    """
    global _served  # noqa: PLW0603 - django-bolt imports the application by name, from the setting BOLT_API
    _served = create_app(book, port=port)
    # The server handles Ctrl+C itself once it runs. Python's own handler would only note a Ctrl+C that
    # comes just before that, and never act on it: the server does not return to Python until it stops.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    try:
        # Its start-up banner goes nowhere: the command prints the address itself.
        call_command("runbolt", host="127.0.0.1", port=port, no_admin=True, stdout=io.StringIO())
    except RuntimeError as exc:
        raise StorageError(f"could not serve on port {port}: {exc}") from exc
