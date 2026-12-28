"""What a state hands out: snapshots that compare, copy and pickle like the values they stand for."""

from __future__ import annotations

import copy
import pickle

import pytest
from parity_state import Clock, snapshot, start

from wealthbraid.book.state import BookState


def _pickled(value):
    return pickle.loads(pickle.dumps(value))  # noqa: S301 - made right here


@pytest.fixture
def records(tmp_path):
    """Return the log of a book in which an entry is corrected and another one added at the end."""
    book = start(tmp_path / "book", Clock())

    def propose(kind, **data):
        operation = book.propose(
            actor="human:a",
            tool="t",
            summary="s",
            changes=[{"kind": kind, "data": data}],
            reasoning="r",
            confidence=1.0,
            approve=True,
        )
        return operation.results[0]

    def entry(amount):
        postings = [("Expenses:Food", amount), ("Assets:Bank", f"-{amount}")]
        legs = [{"account": account, "amount": number, "commodity": "EUR"} for account, number in postings]
        return {"date": "2026-01-05", "postings": legs}

    for account in ("Assets:Bank", "Expenses:Food"):
        propose("account.open", account=account, date="2026-01-01")
    propose("evidence", sha256="ab" * 32, filename="f", size=1)
    typo = propose("entry", **entry("99.90"))
    propose("correction", target=typo, reason="typo", replacement=entry("9.99"))
    propose("entry", **entry("1.00"))
    return list(book.state().records)


@pytest.mark.parametrize("duplicate", [_pickled, copy.deepcopy, copy.copy])
def test_a_state_and_its_contents_can_be_pickled_and_copied(records, duplicate):
    for state in (BookState(), BookState.from_records(records)):
        assert snapshot(duplicate(state)) == snapshot(state)
        assert duplicate(state.records) == state.records
        for name in ("by_id", "accounts", "evidence", "entries", "operations", "notes", "produced"):
            assert duplicate(getattr(state, name)) == getattr(state, name)


def test_a_copy_does_not_follow_the_original(records):
    state = BookState.from_records(records[:-1])
    twin = copy.copy(state)
    state.apply(records[-1])
    assert (len(state.records), len(twin.records)) == (len(records), len(records) - 1)


def test_states_with_the_same_records_are_equal(records):
    assert BookState() == BookState()
    state = BookState.from_records(records)
    assert state == BookState.from_records(records)
    assert state != BookState.from_records(records[:-1])
    assert state != records


def test_records_compare_with_lists(records):
    state = BookState.from_records(records)
    assert state.records == records
    assert records == state.records
    assert state.records == BookState.from_records(records).records
    assert state.records != records[:-1]
    assert state.records != tuple(records)
    assert repr(state.records) == repr(records)


def test_what_was_handed_out_does_not_change_with_the_state(records):
    # Whatever the place in the log, what was handed out there keeps showing the book at that place.
    for count in range(len(records)):
        state = BookState.from_records(records[:count])
        ledger = state.ledger()
        names = ("records", "by_id", "accounts", "evidence", "lines", "entries", "operations", "issues")
        held = {name: getattr(state, name) for name in names}
        for record in records[count:]:
            state.apply(record)
        fresh = BookState.from_records(records[:count])
        assert {name: _plain(value) for name, value in held.items()} == {
            name: _plain(getattr(fresh, name)) for name in names
        }
        assert ledger.transactions() == fresh.ledger().transactions()
        assert ledger.account_balances() == fresh.ledger().account_balances()
        assert snapshot(state) == snapshot(BookState.from_records(records))


def _plain(value):
    return dict(value) if hasattr(value, "keys") else list(value)
