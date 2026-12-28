"""Synthetic books whose files must stay byte-identical to what v0.2.0 wrote.

``tests/data/books_v0_2_0.json`` holds the return value of :func:`write_books` under v0.2.0. This module
therefore uses only names that v0.2.0 has.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from wealthbraid.book.book import Book
from wealthbraid.book.config import init_book
from wealthbraid.store.records import RecordKind
from wealthbraid.store.store import RecordStore

HUMAN = "human:alice"
AGENT = "agent:claude"


class _Clock:
    """Advances nine days per call, so that the log spans several months and a year's end."""

    def __init__(self) -> None:
        self.now = dt.datetime(2026, 10, 20, 23, 59, 59, tzinfo=dt.UTC)

    def __call__(self) -> dt.datetime:
        current = self.now
        self.now += dt.timedelta(days=9)
        return current


def _propose(book: Book, *changes: tuple[str, dict], actor: str = HUMAN, approve: bool = True, **extra):
    return book.propose(
        actor=actor,
        tool="parity",
        summary=extra.pop("summary", "a change"),
        reasoning="synthetic",
        confidence=extra.pop("confidence", 1.0),
        changes=[{"kind": kind, "data": data} for kind, data in changes],
        approve=approve,
        **extra,
    )


def _entry(date: str, account: str, amount: str, **extra) -> dict:
    return {
        "date": date,
        "postings": [
            {"account": account, "amount": amount, "commodity": "EUR"},
            {"account": "Assets:Bank", "amount": f"-{amount}", "commodity": "EUR"},
        ],
        **extra,
    }


def _write_book(root: Path) -> None:
    """Use every kind of record through the book's own operations."""
    book = Book(init_book(root, name="Parity", currency="EUR", user="alice"), clock=_Clock())
    accounts = ("Assets:Bank", "Expenses:Food", "Equity:Old")
    _propose(book, *(("account.open", {"account": name, "date": "2026-01-01"}) for name in accounts))
    evidence, _ = book.add_evidence(b"date,amount\n2026-02-03,-45.20\n", filename="s.csv", actor=AGENT, source="Bank")
    line = {
        "evidence": evidence,
        "account": "Assets:Bank",
        "date": "2026-02-03",
        "amount": "-45.20",
        "commodity": "EUR",
        "description": 'CAFÉ "Zoë" \\ 北京 \U0001f600',
        "fingerprint": "f1",
        "row": 1,
    }
    line_id = _propose(book, ("line", line)).results[0]
    entry = _propose(
        book,
        ("entry", _entry("2026-02-03", "Expenses:Food", "45.20", payee="Zoë\t\n", lines=[line_id])),
        ("price", {"date": "2026-02-03", "base": "USD", "quote": "EUR", "rate": "0.92"}),
        ("note", {"subjects": ["$0"], "text": "cites the entry", "confidence": 1e-05}),
        inputs={"big": 12345678901234567890, "float": 1e16, "none": None, "nested": [{"b": [], "a": {}}, True]},
    ).results[0]
    waiting = _propose(
        book, ("entry", _entry("2026-02-04", "Expenses:Food", "10")), actor=AGENT, approve=False, confidence=0.35
    )
    refused = _propose(book, ("entry", _entry("2026-02-05", "Expenses:Food", "11")), actor=AGENT, approve=False)
    book.decide(refused.id, actor=HUMAN, verdict="reject", note="not mine")
    book.decide(waiting.id, actor=HUMAN, verdict="approve")
    replacement = _entry("2026-02-03", "Expenses:Food", "45.20", payee="Zoë", lines=[line_id])
    _propose(book, ("correction", {"target": entry, "replacement": replacement, "reason": "payee"}))
    _propose(book, ("account.close", {"account": "Equity:Old", "date": "2026-12-31"}))
    balance = {"statement_balance": "-55.20", "ledger_balance": "-55.20", "difference": "0"}
    _propose(
        book,
        ("reconciliation", {"account": "Assets:Bank", "date": "2026-02-28", "commodity": "EUR", **balance}),
    )


def _write_log(root: Path) -> None:
    """Use the store directly: several records per append, a clock that goes back, unusual data."""
    store = RecordStore(root)
    for recorded_at, payloads in [
        ("2026-09-30T23:59:59Z", [{"n": 1}, {"n": 2}, {}]),
        ("2026-08-01T00:00:00Z", [{"late": True}]),
        ("2027-01-01T00:00:00Z", [{"text": "\x00\x1f\x7f/\ud7ff\uffff", "": -0.0, "é": [1.5, 1e-7, -3]}]),
        ("2026-12-31T00:00:00Z", [{"z": None, "a": [[], {}]}]),
    ]:
        with store.lock():
            pending = store.begin(recorded_at=recorded_at)
            for payload in payloads:
                pending.add(RecordKind.NOTE, payload, actor=HUMAN, operation="opr_x" if payload else None)
            pending.commit()
    store.put_evidence(b"")


def write_books(root: Path) -> dict[str, str]:
    """Write both books and return the text of every file in their logs and evidence stores."""
    _write_book(root / "book")
    _write_log(root / "log")
    return {
        path.relative_to(root).as_posix(): path.read_bytes().decode()
        for folder in ("book/records", "book/evidence", "log/records", "log/evidence")
        for path in sorted((root / folder).rglob("*"))
        if path.is_file()
    }
