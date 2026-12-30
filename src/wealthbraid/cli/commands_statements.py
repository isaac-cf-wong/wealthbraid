"""Statement commands: evidence, CSV import, statement lines, categorization, reconciliation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer

from wealthbraid.cli.common import (
    OPTIONS,
    AtOption,
    JsonOption,
    emit,
    handle_errors,
    open_book,
    operation_json,
    operation_text,
    parse_date,
    read_input,
    read_state,
    resolve_actor,
    table,
)
from wealthbraid.errors import ConflictError, NotFoundError, UsageError, ValidationError
from wealthbraid.services.categorize import categorize, parse_assignments
from wealthbraid.services.evidence import add_folder, coverage, write_coverage
from wealthbraid.services.importing import column_mapping, import_csv
from wealthbraid.services.reconcile import reconcile, reconciliation_status
from wealthbraid.services.views import evidence_view, import_view, lines_view

evidence_app = typer.Typer(help="Source documents stored immutably by digest.", no_args_is_help=True)
import_app = typer.Typer(help="Import statements as evidence plus statement lines.", no_args_is_help=True)


@handle_errors
def evidence_add_command(
    file: Annotated[Path, typer.Argument(help="The document to store.")],
    source: Annotated[str | None, typer.Option(help="Where it came from, e.g. the bank.")] = None,
    description: Annotated[str | None, typer.Option(help="What the document is.")] = None,
    as_json: JsonOption = False,
) -> None:
    """Store a document as evidence (idempotent: the same bytes give the same record)."""
    if not file.is_file():
        raise NotFoundError(f"file not found: {file}")
    book = open_book()
    evidence_id, operation = book.add_evidence(
        file.read_bytes(), filename=file.name, actor=resolve_actor(book), source=source, description=description
    )
    data = {"evidence": evidence_id, "created": operation is not None, "operation": operation.id if operation else None}
    emit(data, as_json, lambda d: f"{d['evidence']} ({'stored' if d['created'] else 'already stored'})")


@handle_errors
def evidence_list_command(at: AtOption = None, as_json: JsonOption = False) -> None:
    """List evidence records."""
    data = evidence_view(read_state(at))
    emit(
        data,
        as_json,
        lambda rows: table(
            [(r["id"], r["filename"], r["size"], r["source"] or "", r["sha256"][:16]) for r in rows],
            ["id", "filename", "bytes", "source", "sha256"],
            right=[2],
        ),
    )


@handle_errors
def evidence_add_dir_command(
    folder: Annotated[Path, typer.Argument(help="The folder with the documents. Its subfolders are not looked at.")],
    source: Annotated[str, typer.Option(help="Where the documents came from, e.g. the bank.")],
    pattern: Annotated[
        str,
        typer.Option(
            help="The form of the file names: YYYY is a year, MM a month (in capitals), * any text, ? one character. "
            "Without a dot in it, any extension may follow."
        ),
    ] = "YYYYMM",
    as_json: JsonOption = False,
) -> None:
    """Store the documents of a folder as evidence; a second run adds only what is new.

    Prints the result for every file. Exits with 4 if a file was refused, otherwise with 7 if documents wait for
    approval.
    """
    book = open_book()
    report = add_folder(book, folder, actor=resolve_actor(book), source=source, pattern=pattern)

    def text(data: dict[str, Any]) -> str:
        rows, statuses = data["files"], [row["status"] for row in data["files"]]
        lines = []
        for row in rows:
            recorded_as = row.get("recorded_as", row["file"])
            detail = row.get("reason") or (f"as {recorded_as}" if recorded_as != row["file"] else "")
            lines.append(f"{row['status']:<10}  {row['file']}" + (f"  ({detail})" if detail else ""))
        counts = [f"{statuses.count(status)} {status}" for status in ("registered", "present", "waiting", "refused")]
        lines.append(", ".join(counts))
        if "waiting" in statuses:
            lines.append("a human has to approve what is waiting: `wealthbraid review` or the web UI")
        return "\n".join(lines)

    emit(report, as_json, text)
    statuses = {row["status"] for row in report["files"]}
    if "refused" in statuses:
        raise typer.Exit(ValidationError.exit_code)
    if "waiting" in statuses:
        raise typer.Exit(ConflictError.exit_code)


@handle_errors
def evidence_coverage_command(
    write: Annotated[
        Path | None,
        typer.Option(help="Also put the table into this Markdown file; text around the table stays as it is."),
    ] = None,
    at: AtOption = None,
    as_json: JsonOption = False,
) -> None:
    """Show which months the recorded statements of each source cover, and which are missing.

    The month comes from the file name, such as 202501.pdf, bank-2025-01-31.csv or 01-2025.pdf. Any such number counts,
    so an account number such as 202501 is taken for a month too.
    """
    data: dict[str, Any] = {"sources": coverage(read_state(at))}
    if write:
        data |= {"file": str(write), "changed": write_coverage(write, data["sources"])}

    def text(d: dict[str, Any]) -> str:
        shown = (
            table(
                [
                    (
                        r["source"] or "(none)",
                        r["statements"],
                        r["first"] or "",
                        r["last"] or "",
                        r["other"],
                        ", ".join(r["missing"]),
                    )
                    for r in d["sources"]
                ],
                ["source", "statements", "first", "last", "other", "missing"],
                right=[1, 4],
            )
            if d["sources"]
            else "no evidence"
        )
        if "file" in d:
            shown += f"\n{d['file']}: {'updated' if d['changed'] else 'unchanged'}"
        return shown

    emit(data, as_json, text)


@handle_errors
def import_csv_command(
    file: Annotated[Path, typer.Argument(help="CSV statement.")],
    account: Annotated[str | None, typer.Option(help="Statement account (overrides the profile).")] = None,
    profile: Annotated[str | None, typer.Option(help="Import profile from wealthbraid.toml.")] = None,
    commodity: Annotated[str | None, typer.Option(help="Statement currency (default: profile, then book).")] = None,
    source: Annotated[str | None, typer.Option(help="Where the statement came from.")] = None,
    date_column: Annotated[str | None, typer.Option(help="Date column header.")] = None,
    amount_column: Annotated[str | None, typer.Option(help="Signed amount column header.")] = None,
    description_column: Annotated[str | None, typer.Option(help="Description column header.")] = None,
    payee_column: Annotated[str | None, typer.Option(help="Payee column header.")] = None,
    reference_column: Annotated[str | None, typer.Option(help="Bank reference column header.")] = None,
    date_format: Annotated[str | None, typer.Option(help="strptime date format, e.g. %d/%m/%Y.")] = None,
    delimiter: Annotated[str | None, typer.Option(help="Field delimiter.")] = None,
    decimal_comma: Annotated[bool | None, typer.Option(help="Amounts use a decimal comma.")] = None,
    as_json: JsonOption = False,
) -> None:
    """Import a CSV statement: stores the file and records one statement line per new row."""
    book = open_book()
    mapping = column_mapping(
        book.config,
        profile,
        name="command-line",
        date=date_column,
        amount=amount_column,
        description=description_column,
        payee=payee_column,
        external_id=reference_column,
        date_format=date_format,
        delimiter=delimiter,
        decimal_comma=decimal_comma,
    )
    result = import_csv(
        book, file, actor=resolve_actor(book), profile=mapping, account=account, commodity=commodity, source=source
    )
    data = import_view(result, book=OPTIONS.book)
    emit(
        data,
        as_json,
        lambda d: (
            f"Imported {d['new_lines']} new statement lines from {d['rows']} rows "
            f"({len(d['duplicate_rows'])} duplicates skipped); evidence {d['evidence']}."
            + ("\nNext: `wealthbraid categorize` to propose entries." if d["new_lines"] else "")
        ),
    )


@handle_errors
def lines_command(
    unmatched: Annotated[bool, typer.Option(help="Only lines no entry accounts for.")] = False,
    account: Annotated[str | None, typer.Option(help="Only lines of this statement account.")] = None,
    at: AtOption = None,
    as_json: JsonOption = False,
) -> None:
    """List statement lines and the entries matching them."""
    data = lines_view(read_state(at), unmatched=unmatched, account=account)
    emit(
        data,
        as_json,
        lambda rows: table(
            [
                (
                    r["id"],
                    r["date"],
                    r["account"],
                    r["amount"],
                    r["commodity"],
                    r["description"],
                    r["matched_by"] or "-",
                )
                for r in rows
            ],
            ["id", "date", "account", "amount", "", "description", "matched by"],
            right=[3],
        ),
    )


@handle_errors
def categorize_command(
    assignments: Annotated[
        Path | None,
        typer.Option(
            help='JSON file ("-" for stdin): [{"line": "lin_…", "account": "Expenses:…", "confidence": 0.8, '
            '"rationale": "…"}], each with an optional "narration" in place of the statement\'s text. '
            "Without it, the book's rules are used."
        ),
    ] = None,
    reasoning: Annotated[str | None, typer.Option(help="Reasoning summary (required with --assignments).")] = None,
    limit: Annotated[int | None, typer.Option(help="Categorize at most this many lines.")] = None,
    as_json: JsonOption = False,
) -> None:
    """Propose entries for unmatched statement lines (always waits for approval)."""
    book = open_book()
    parsed = None
    if assignments is not None:
        raw_text = read_input(assignments)
        try:
            raw = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise UsageError(f"assignments are not valid JSON: {exc}") from exc
        if not isinstance(raw, list):
            raise UsageError("assignments must be a JSON array")
        parsed = parse_assignments(raw)
    operation, remaining = categorize(
        book, actor=resolve_actor(book), assignments=parsed, reasoning=reasoning, limit=limit
    )
    data = {"operation": operation_json(operation) if operation else None, "uncategorized_lines": remaining}

    def text(d: dict[str, Any]) -> str:
        head = operation_text(d["operation"]) if d["operation"] else "No lines matched; nothing proposed."
        return f"{head}\n{len(d['uncategorized_lines'])} unmatched statement lines have no proposal yet."

    emit(data, as_json, text)


@handle_errors
def reconcile_command(
    account: Annotated[str, typer.Argument(help="Statement account.")],
    date: Annotated[str, typer.Option(help="Statement date (YYYY-MM-DD).")],
    balance: Annotated[str, typer.Option(help="Closing balance printed on the statement.")],
    commodity: Annotated[str | None, typer.Option(help="Statement currency (default: book currency).")] = None,
    evidence: Annotated[list[str] | None, typer.Option(help="Evidence id of the statement (repeatable).")] = None,
    note: Annotated[str | None, typer.Option(help="Note for the reviewer.")] = None,
    as_json: JsonOption = False,
) -> None:
    """Compare a statement balance with the ledger and propose a reconciliation checkpoint."""
    book = open_book()
    comparison, operation = reconcile(
        book,
        actor=resolve_actor(book),
        account=account,
        date=parse_date(date, "--date"),
        statement_balance=balance,
        commodity=commodity,
        evidence=evidence or [],
        note=note,
    )
    data = {"comparison": comparison, "operation": operation_json(operation)}

    def text(d: dict[str, Any]) -> str:
        c = d["comparison"]
        lines = [
            (
                f"{c['account']} on {c['date']}: statement {c['statement_balance']} vs ledger {c['ledger_balance']} "
                f"{c['commodity']} → difference {c['difference']}"
            ),
        ]
        if c["unmatched_lines"]:
            lines.append(
                f"{len(c['unmatched_lines'])} unmatched statement lines total {c['unmatched_total']}"
                + (" (exactly the difference)" if c["unmatched_explains_difference"] else "")
            )
        lines.append(operation_text(d["operation"]))
        return "\n".join(lines)

    emit(data, as_json, text)


@handle_errors
def reconciliations_command(at: AtOption = None, as_json: JsonOption = False) -> None:
    """Re-check every recorded reconciliation against the current ledger."""
    rows = reconciliation_status(read_state(at))
    emit(
        rows,
        as_json,
        lambda data: table(
            [
                (
                    r["id"],
                    r["account"],
                    r["date"],
                    r["statement_balance"],
                    r["current_ledger_balance"] or "too large",
                    r["status"],
                )
                for r in data
            ],
            ["id", "account", "date", "statement", "ledger now", "status"],
            right=[3, 4],
        ),
    )


def register(app: typer.Typer) -> None:
    """Register statement commands.

    Args:
        app: The root Typer app.

    """
    evidence_app.command("add")(evidence_add_command)
    evidence_app.command("add-dir")(evidence_add_dir_command)
    evidence_app.command("list")(evidence_list_command)
    evidence_app.command("coverage")(evidence_coverage_command)
    import_app.command("csv")(import_csv_command)
    app.add_typer(evidence_app, name="evidence")
    app.add_typer(import_app, name="import")
    app.command("lines")(lines_command)
    app.command("categorize")(categorize_command)
    app.command("reconcile")(reconcile_command)
    app.command("reconciliations")(reconciliations_command)
