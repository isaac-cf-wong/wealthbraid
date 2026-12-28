"""Operations on a book and a description of its state, for comparing versions.

``tests/data/states_v0_2_0.json`` holds what v0.2.0 made of them. This module therefore uses only names
that v0.2.0 has.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from wealthbraid.book.book import Book
from wealthbraid.book.config import init_book
from wealthbraid.book.state import BookState
from wealthbraid.book.verify import verify_book
from wealthbraid.errors import WealthbraidError
from wealthbraid.store.records import RecordKind


class Clock:
    """Tells the time it was set to."""

    def __init__(self) -> None:
        self.now = dt.datetime(2026, 1, 28, tzinfo=dt.UTC)

    def __call__(self) -> dt.datetime:
        return self.now


def start(root: Path, clock: Callable[[], dt.datetime]) -> Book:
    """Create an empty book."""
    return Book(init_book(root, name="B", currency="EUR", user="a"), clock=clock)


def _forge(book: Book, *, kind: str, data: dict, actor: str, operation: str | None) -> list[str]:
    """Append a record that no proposal would let through."""
    pending = book.store.begin()
    record = pending.add(RecordKind(kind), data, actor=actor, operation=operation)
    pending.commit()
    return [record.id]


def play(book: Book, action: dict[str, Any]) -> tuple[str, Any]:
    """Do something to a book, and return the resulting ids or the error."""
    arguments = {key: value for key, value in action.items() if key not in ("at", "do")}
    name = action["do"]
    try:
        result = _forge(book, **arguments) if name == "forge" else getattr(book, name)(**arguments)
    except WealthbraidError as error:
        return type(error).__name__, str(error)
    return "ok", [result.id, *result.results] if name in ("propose", "decide") else result


def plain(value: Any) -> Any:
    """Reduce a value to what JSON can hold."""
    return json.loads(json.dumps(value, default=str))


def snapshot(state: BookState) -> dict[str, Any]:
    """Describe everything that a state tells, in the order in which it tells it."""

    def dump(model: Any) -> dict[str, Any]:
        return model.model_dump(mode="json", exclude_defaults=True)

    ledger = state.ledger()
    texts = ("evidence_by_sha", "line_fingerprints", "line_matches", "superseded", "voided", "account_records")
    return {
        "head": state.head.id if state.head else None,
        "records": [record.id for record in state.records],
        "by_id": list(state.by_id),
        "accounts": [asdict(account) for account in state.accounts.values()],
        "evidence": [[key, dump(data)] for key, data in state.evidence.items()],
        "lines": [[key, dump(data)] for key, data in state.lines.items()],
        "entries": [[key, v.id, v.origin, dump(v.data), v.history] for key, v in state.entries.items()],
        "prices": [[key, dump(data)] for key, data in state.prices],
        "reconciliations": [[key, dump(data)] for key, data in state.reconciliations],
        **{name: list(getattr(state, name).items()) for name in (*texts, "notes", "produced")},
        "operations": [
            {
                "id": operation.id,
                "status": operation.status,
                "results": operation.results,
                "sensitive": operation.sensitive,
                "data": dump(operation.data),
                "decision": operation.decision.id if operation.decision else None,
                "applied": operation.applied.id if operation.applied else None,
                "changed_since": state.changed_since(operation),
                "obsolete_reasons": state.obsolete_reasons(operation),
            }
            for operation in state.operations.values()
        ],
        "issues": [[issue.record, issue.message] for issue in state.issues],
        "integrity_issues": [[issue.record, issue.message] for issue in state.integrity_issues],
        "unmatched_lines": state.unmatched_lines(),
        "pending_line_proposals": list(state.pending_line_proposals().items()),
        "sorted_entries": [version.id for version in state.sorted_entries()],
        "current_versions": [state.current_version(record.id) for record in state.records],
        "balances": [
            [name, [str(amount) for amount in inventory.amounts()]]
            for name, inventory in ledger.account_balances().items()
        ],
        "transactions": [
            [t.id, t.date, t.payee, [[p.account, str(p.amount)] for p in t.postings]] for t in ledger.transactions()
        ],
        "sorted_prices": [[p.date, str(p.base), str(p.rate)] for p in ledger.prices()],
    }


def report(book: Book) -> list[Any]:
    """Describe what verification finds."""
    found = verify_book(book)
    return [found.records, found.head, [[p.check, p.record, p.message] for p in found.problems]]
