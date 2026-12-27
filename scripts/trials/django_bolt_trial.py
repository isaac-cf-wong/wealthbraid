# /// script
# requires-python = ">=3.13"
# dependencies = ["django-bolt==0.14.0", "django>=5.2.19"]
# ///
"""Trial: can django-bolt keep the security promises of the review UI?

Run it with ``uv run --no-project scripts/trials/django_bolt_trial.py``. It starts a django-bolt
server from Python with no database, sends it raw requests, and prints one line per check. The pages
are synthetic, and nothing here is part of the package.

Two route styles are compared. A ``typed`` route declares its parameters, so django-bolt validates
them before any Python middleware runs. A ``manual`` route reads the request itself, so the
middleware sees every request and every response of the route, and refuses a bad write before the
handler starts.

The headers are set in two places: the middleware sets them on what passes through it, and the
``error_formatter`` sets them on the errors that django-bolt makes before any middleware runs, such
as a 413 or the 422 of a typed route. Two replies that are not errors escape both: the automatic
answer to OPTIONS, and the redirect from ``/page/`` to ``/page``. Catch-all routes answer first.

It needs Linux: the listening address is read from ``/proc``.

The exit status says whether the trial ran, not whether every check passed: it is 1 only when the
server could not be exercised.

There is no ``from __future__ import annotations`` here: django-bolt resolves a handler's type hints
from module globals, and these handlers are defined inside a function.
"""

import http.client
import json
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Annotated
from urllib.parse import parse_qs, urlsplit

TOKEN = "trial-token"  # noqa: S105 - a fixed token for a synthetic page
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
}
OK, REDIRECT, BAD_REQUEST, FORBIDDEN, NOT_FOUND = 200, 303, 400, 403, 404
NOT_ALLOWED, TOO_LARGE, UNPROCESSABLE, SERVER_ERROR, NOT_IMPLEMENTED = 405, 413, 422, 500, 501


# -- the server ---------------------------------------------------------------


def serve(port: int, log: Path) -> None:
    """Configure Django in code, build the API, and run django-bolt in this process.

    Args:
        port: The loopback port to listen on.
        log: A file to which each handler appends its name when it runs.

    """
    import django  # noqa: PLC0415
    from django.conf import settings  # noqa: PLC0415
    from django.core.management import call_command  # noqa: PLC0415

    settings.configure(
        DEBUG=False,
        SECRET_KEY="trial",  # noqa: S106 - no session or signature is used
        ALLOWED_HOSTS=["127.0.0.1", "localhost"],
        INSTALLED_APPS=["django_bolt"],
        MIDDLEWARE=[],
        TEMPLATES=[
            {
                "BACKEND": "django.template.backends.django.DjangoTemplates",
                "OPTIONS": {
                    "loaders": [
                        ("django.template.loaders.locmem.Loader", {"page.html": "<p>Hello {{ name }}</p>"}),
                    ]
                },
            }
        ],
        BOLT_API=["__main__:api"],
    )
    django.setup()
    globals()["api"] = build_api(port, log)
    call_command("runbolt", host="127.0.0.1", port=port, no_admin=True)


def build_api(port: int, log: Path):
    """Build the trial API.

    Args:
        port: The port that the Host header must name.
        log: A file to which each handler appends its name when it runs.

    Returns:
        The ``BoltAPI`` instance.

    """
    from django_bolt import BoltAPI, Request  # noqa: PLC0415
    from django_bolt.error_handlers import BoltError  # noqa: PLC0415
    from django_bolt.middleware import BaseMiddleware  # noqa: PLC0415
    from django_bolt.param_functions import Form  # noqa: PLC0415
    from django_bolt.responses import PlainText, Redirect  # noqa: PLC0415
    from django_bolt.shortcuts import render  # noqa: PLC0415

    def ran(name: str) -> None:
        with log.open("a", encoding="utf-8") as handle:
            handle.write(name + "\n")

    def form(request: Request) -> dict[str, str]:
        fields = parse_qs(request.body.decode("utf-8", "replace"), keep_blank_values=True)
        return {name: values[0] for name, values in fields.items()}

    def refused(headers: dict[str, str], token: str) -> bool:
        origin = headers.get("origin") or headers.get("referer") or ""
        return token != TOKEN or urlsplit(origin).netloc != headers.get("host")

    class Guard(BaseMiddleware):
        """Refuse a wrong Host or a bad manual write, and put the security headers on whatever comes back."""

        async def process_request(self, request: Request):
            if request.headers.get("host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                response = PlainText("Invalid host header", status_code=BAD_REQUEST)
            elif request.path == "/manual-form" and refused(request.headers, form(request).get("csrf", "")):
                response = PlainText("refused", status_code=FORBIDDEN)
            else:
                try:
                    response = await self.get_response(request)
                except Exception as exc:  # noqa: BLE001 - any failure must still carry the headers
                    status = getattr(exc, "status_code", SERVER_ERROR)
                    response = PlainText("error", status_code=status)
            for name, value in HEADERS.items():
                response.headers[name] = value
            return response

    def error_with_headers(error: BoltError, request: Request) -> PlainText:
        return PlainText("error", status_code=error.status, headers=dict(HEADERS))

    api = BoltAPI(
        middleware=[Guard],
        error_formatter=error_with_headers,
        openapi_config=False,
        compression=False,
        enable_logging=False,
    )

    @api.get("/page")
    async def page(request: Request):
        ran("page")
        return render(request, "page.html", {"name": "<b>you</b>"})

    @api.options("/{path:path}")
    async def any_options(request: Request):
        return PlainText("", status_code=OK, headers={"Allow": "GET, POST, OPTIONS"})

    @api.get("/{path:path}")
    async def any_get(request: Request):
        return PlainText("not found", status_code=NOT_FOUND)

    @api.post("/{path:path}")
    async def any_post(request: Request):
        return PlainText("method not allowed", status_code=NOT_ALLOWED)

    @api.get("/boom")
    async def boom(request: Request):
        ran("boom")
        raise RuntimeError("deliberate")

    @api.get("/typed")
    async def typed(request: Request, limit: int):
        ran("typed")
        return PlainText(str(limit))

    @api.get("/manual")
    async def manual(request: Request):
        ran("manual")
        limit = request.query.get("limit", "")
        if not limit.isdigit():
            return PlainText("invalid limit", status_code=UNPROCESSABLE)
        return PlainText(limit)

    @api.post("/typed-form")
    async def typed_form(request: Request, note: Annotated[str, Form()], csrf: Annotated[str, Form()]):
        ran("typed-form entered")
        if refused(request.headers, csrf):
            return PlainText("refused", status_code=FORBIDDEN)
        ran("typed-form write")
        return Redirect("/page", status_code=REDIRECT)

    @api.post("/manual-form")
    async def manual_form(request: Request):
        ran("manual-form entered")
        ran("manual-form write")
        return Redirect("/page", status_code=REDIRECT)

    return api


# -- the checks ---------------------------------------------------------------


class Trial:
    """Sends requests to one running trial server and reports what came back."""

    def __init__(self, port: int, log: Path) -> None:
        """Remember where the server listens and logs.

        Args:
            port: The server's port.
            log: The file its handlers append to.

        """
        self.port = port
        self.log = log
        self.results: list[tuple[str, bool]] = []

    def report(self, name: str, passed: bool, seen: str) -> None:
        """Print and keep one result.

        Args:
            name: What was checked.
            passed: Whether the check passed.
            seen: What was observed.

        """
        self.results.append((name, passed))
        print(f"{'pass' if passed else 'FAIL'}  {name}: {seen}", flush=True)

    def send(
        self,
        method: str,
        path: str,
        body: str | None = None,
        *,
        host: str | None = None,
        origin: str | None = None,
    ) -> tuple[int, dict[str, str], str, list[str]]:
        """Send one request.

        Args:
            method: The HTTP method.
            path: The path and query.
            body: A form-encoded body.
            host: The Host header, if not the server's own.
            origin: The Origin header, if any.

        Returns:
            The status, the headers in lower case, the body, and the handlers that ran.

        """
        self.log.write_text("", encoding="utf-8")
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Host": host or f"127.0.0.1:{self.port}"}
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        if origin is not None:
            headers["Origin"] = origin
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            text = response.read().decode("utf-8", "replace")
        finally:
            connection.close()
        found = {name.lower(): value for name, value in response.getheaders()}
        return response.status, found, text, self.log.read_text(encoding="utf-8").splitlines()

    def check_headers(self, name: str, status: int, *request: str | None, **options: str | None) -> None:
        """Check a response's status and that it has both security headers.

        Args:
            name: What is checked.
            status: The status it should have.
            *request: Arguments for :meth:`send`.
            **options: Keyword arguments for :meth:`send`.

        """
        got, headers, _, _ = self.send(*request, **options)  # type: ignore[arg-type]
        missing = [key for key, value in HEADERS.items() if headers.get(key.lower()) != value]
        seen = f"status {got}, " + (f"missing {', '.join(missing)}" if missing else "both headers present")
        self.report(f"headers on {name}", got == status and not missing, seen)

    def check_refused(self, name: str, forbidden: str, *request: str | None, **options: str | None) -> None:
        """Check that a request is refused, with any client error, before the handler starts.

        Args:
            name: What is checked.
            forbidden: The log line that the handler writes first.
            *request: Arguments for :meth:`send`.
            **options: Keyword arguments for :meth:`send`.

        """
        status, _, _, steps = self.send(*request, **options)  # type: ignore[arg-type]
        passed = status in (BAD_REQUEST, FORBIDDEN, UNPROCESSABLE) and forbidden not in steps
        self.report(f"refused: {name}", passed, f"status {status}, handler steps run: {steps or 'none'}")


def check_basics(trial: Trial) -> None:
    """Check the listening address, templates and forms.

    Args:
        trial: The running trial.

    """
    listening = []
    for table, any_address in (("tcp", "00000000"), ("tcp6", "0" * 32)):
        source = Path("/proc/net") / table
        for row in source.read_text(encoding="ascii").splitlines()[1:] if source.exists() else []:
            address, port = row.split()[1].split(":")
            if int(port, 16) == trial.port and row.split()[3] == "0A":
                listening.append("any address" if address == any_address else address)
    trial.report("listens on 127.0.0.1 only", listening == ["0100007F"], f"/proc/net/tcp lists {listening}")

    status, _, text, _ = trial.send("GET", "/page")
    trial.report("starts and serves with no database configured", status == OK, f"status {status}")
    escaped = "<p>Hello &lt;b&gt;you&lt;/b&gt;</p>"
    trial.report("renders a Django template, escaped", text == escaped, text)
    own = f"http://127.0.0.1:{trial.port}"
    for style in ("typed", "manual"):
        status, headers, _, steps = trial.send("POST", f"/{style}-form", f"note=a%20b&csrf={TOKEN}", origin=own)
        passed = status == REDIRECT and headers.get("location") == "/page" and f"{style}-form write" in steps
        trial.report(f"accepts a form post ({style})", passed, f"status {status}, handler steps run: {steps}")


def check_security(trial: Trial) -> None:
    """Check the headers on each kind of response, and the refusals.

    Args:
        trial: The running trial.

    """
    own = f"http://127.0.0.1:{trial.port}"
    good = f"note=x&csrf={TOKEN}"
    trial.check_headers("200", OK, "GET", "/page")
    trial.check_headers("303", REDIRECT, "POST", "/manual-form", good, origin=own)
    trial.check_headers("400 for a wrong Host", BAD_REQUEST, "GET", "/page", host="evil.example")
    trial.check_headers("403 for a wrong token", FORBIDDEN, "POST", "/manual-form", "note=x&csrf=no", origin=own)
    trial.check_headers("404", NOT_FOUND, "GET", "/nowhere")
    trial.check_headers("405", NOT_ALLOWED, "POST", "/page", "")
    trial.check_headers("422 for a bad parameter (typed)", UNPROCESSABLE, "GET", "/typed?limit=abc")
    trial.check_headers("422 for a bad parameter (manual)", UNPROCESSABLE, "GET", "/manual?limit=abc")
    trial.check_headers("500", SERVER_ERROR, "GET", "/boom")
    # Beyond the criteria: other responses that django-bolt writes itself.
    trial.check_headers("413 for a 3 MB body", TOO_LARGE, "POST", "/manual-form", "note=" + "x" * 3_000_000, origin=own)
    trial.check_headers("405 for a method with no routes", NOT_ALLOWED, "PUT", "/page", "")
    trial.check_headers("501 for an unknown method", NOT_IMPLEMENTED, "BREW", "/page")
    # Without the catch-all routes, these are a 204 and two 308s, all without the headers.
    trial.check_headers("OPTIONS", OK, "OPTIONS", "/page")
    trial.check_headers("a trailing slash", NOT_FOUND, "GET", "/page/")
    trial.check_headers("a trailing slash on a form", NOT_ALLOWED, "POST", "/manual-form/", good, origin=own)

    for style in ("typed", "manual"):
        trial.check_refused(f"wrong Host ({style})", style, "GET", f"/{style}?limit=1", host="evil.example")
        trial.check_refused(f"wrong Host, bad value ({style})", style, "GET", f"/{style}?limit=x", host="evil.example")
        path, write = f"/{style}-form", f"{style}-form entered"
        trial.check_refused(f"no token ({style})", write, "POST", path, "note=x", origin=own)
        trial.check_refused(f"wrong token ({style})", write, "POST", path, "note=x&csrf=no", origin=own)
        trial.check_refused(f"foreign Origin ({style})", write, "POST", path, good, origin="http://evil.example")
        trial.check_refused(f"no Origin ({style})", write, "POST", path, good)


def main() -> int:
    """Start the server, run every check, stop it, and print a summary.

    Returns:
        The process exit status.

    """
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with tempfile.TemporaryDirectory() as directory:
        log, output = Path(directory) / "handlers.log", Path(directory) / "server.log"
        log.touch()
        with output.open("wb") as sink:
            server = subprocess.Popen(  # noqa: S603 - this script, with arguments made here
                [sys.executable, __file__, "--serve", str(port), str(log)], stdout=sink, stderr=subprocess.STDOUT
            )
            try:
                for _ in range(100):
                    if server.poll() is not None:
                        break
                    with socket.socket() as probe:
                        if probe.connect_ex(("127.0.0.1", port)) == 0:
                            break
                    time.sleep(0.1)
                else:
                    server.kill()
                if server.poll() is not None:
                    print("server did not start:\n" + output.read_text(encoding="utf-8", errors="replace"))
                    return 1
                trial = Trial(port, log)
                check_basics(trial)
                check_security(trial)
                server.send_signal(signal.SIGTERM)
                code = server.wait(timeout=20)
                trial.report("SIGTERM ends it with exit status 0", code == 0, f"exit status {code}")
            finally:
                if server.poll() is None:
                    server.kill()
                    server.wait()
        failed = [name for name, passed in trial.results if not passed]
        print(json.dumps({"checks": len(trial.results), "failed": failed}, indent=2))
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve"]:
        serve(int(sys.argv[2]), Path(sys.argv[3]))
    else:
        sys.exit(main())
