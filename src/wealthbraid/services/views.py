"""JSON views of a book, shared by the command line and the MCP server."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from wealthbraid.book.book import Book
from wealthbraid.book.state import BookState, OperationState
from wealthbraid.book.verify import verify_book
from wealthbraid.services.importing import ImportResult
from wealthbraid.services.review import review_queue


def status_view(book: Book, state: BookState) -> dict[str, Any]:
    """Summarise a book.

    Args:
        book: The book.
        state: Its state.

    Returns:
        The book's name and size, and the counts of what needs review.

    """
    return {
        "book": str(book.root),
        "name": book.config.name,
        "currency": book.config.currency,
        "head": state.head.id if state.head else None,
        "records": len(state.records),
        "accounts": len(state.accounts),
        "entries": len(state.entries),
        "evidence": len(state.evidence),
        "statement_lines": len(state.lines),
        "integrity_issues": len(state.integrity_issues),
        "needs_review": review_queue(state)["counts"],
    }


def verify_view(book: Book) -> dict[str, Any]:
    """Check a book's files.

    Args:
        book: The book.

    Returns:
        Whether the book is sound, and the problems found.

    """
    report = verify_book(book)
    return {
        "ok": report.ok,
        "records": report.records,
        "head": report.head,
        "problems": [{"check": p.check, "record": p.record, "message": p.message} for p in report.problems],
    }


def accounts_view(state: BookState) -> list[dict[str, Any]]:
    """List the accounts by name.

    Args:
        state: The book state.

    Returns:
        One item per account.

    """
    return [
        {
            "account": a.name,
            "opened": a.opened.isoformat(),
            "closed": a.closed.isoformat() if a.closed else None,
            "commodities": list(a.commodities),
            "description": a.description,
            "record": a.open_record,
        }
        for a in sorted(state.accounts.values(), key=lambda a: a.name)
    ]


def entries_view(
    state: BookState,
    *,
    account: str | None = None,
    start: dt.date = dt.date.min,
    end: dt.date = dt.date.max,
) -> list[dict[str, Any]]:
    """List the current version of each entry.

    Args:
        state: The book state.
        account: Only entries that touch this account or one below it.
        start: The first date.
        end: The last date.

    Returns:
        One item per entry, by date.

    """
    return [
        {
            "id": version.id,
            "origin": version.origin,
            "corrected": len(version.history) > 1,
            **version.data.model_dump(mode="json"),
        }
        for version in state.sorted_entries()
        if start <= version.data.date <= end
        and (
            not account
            or any(p.account == account or p.account.startswith(account + ":") for p in version.data.postings)
        )
    ]


def evidence_view(state: BookState) -> list[dict[str, Any]]:
    """List the evidence records.

    Args:
        state: The book state.

    Returns:
        One item per document.

    """
    return [{"id": eid, **evidence.model_dump(mode="json")} for eid, evidence in state.evidence.items()]


def lines_view(state: BookState, *, unmatched: bool = False, account: str | None = None) -> list[dict[str, Any]]:
    """List statement lines and the entries that match them.

    Args:
        state: The book state.
        unmatched: Only lines that no entry accounts for.
        account: Only lines of this statement account.

    Returns:
        One item per line.

    """
    ids = state.unmatched_lines() if unmatched else sorted(state.lines, key=lambda i: (state.lines[i].date, i))
    return [
        {"id": line_id, "matched_by": state.line_matches.get(line_id), **state.lines[line_id].model_dump(mode="json")}
        for line_id in ids
        if account is None or state.lines[line_id].account == account
    ]


def import_view(result: ImportResult, *, book: Path | None = None) -> dict[str, Any]:
    """Summarise an import.

    Args:
        result: The import's result.
        book: The book's folder, if it was named.

    Returns:
        The evidence id, the row counts and the proposed operation.

    """
    return {
        "evidence": result.evidence,
        "rows": result.rows,
        "new_lines": result.new_lines,
        "duplicate_rows": result.duplicates,
        "operation": operation_view(result.operation, book=book) if result.operation else None,
    }


def operation_view(operation: OperationState, *, book: Path | None = None) -> dict[str, Any]:
    """Summarise an operation.

    Args:
        operation: The operation.
        book: The book's folder, if it was named.

    Returns:
        A JSON-compatible summary including provenance and status.

    """
    return {
        "id": operation.id,
        "status": operation.status,
        "tool": operation.data.tool,
        "summary": operation.data.summary,
        "actor": operation.record.actor,
        "proposed_at": operation.record.recorded_at,
        "reasoning": operation.data.reasoning,
        "confidence": operation.data.confidence,
        "evidence": operation.data.evidence,
        "inputs": operation.data.inputs,
        "book": str(book.resolve()) if book else None,
        "base": operation.data.base,
        "sensitive": operation.sensitive,
        "changes": [change.model_dump(mode="json", exclude_none=True) for change in operation.data.changes],
        "decision": (
            {
                "id": operation.decision.id,
                "actor": operation.decision.actor,
                "verdict": operation.decision.data.get("verdict"),
                "note": operation.decision.data.get("note"),
                "decided_at": operation.decision.recorded_at,
            }
            if operation.decision
            else None
        ),
        "results": operation.results,
    }
