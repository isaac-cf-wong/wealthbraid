"""Where the compiled core deliberately does not do what v0.2.0 did with malformed input."""

from __future__ import annotations

import pytest
from parity_state import Clock, play, start

from wealthbraid.book.schema import parse_data
from wealthbraid.errors import ValidationError
from wealthbraid.store.records import RecordKind

LINE = {
    "evidence": "evd_1",
    "account": "Assets:Bank",
    "date": "2026-01-05",
    "amount": "1.00",
    "commodity": "EUR",
    "fingerprint": "f",
}


@pytest.fixture
def book(tmp_path):
    return start(tmp_path / "book", Clock())


def _propose(book, *changes):
    arguments = {"actor": "human:a", "tool": "t", "summary": "s", "reasoning": "r", "confidence": 1.0}
    return play(book, {"do": "propose", "changes": list(changes), "approve": True, **arguments})


@pytest.mark.parametrize("row", ["0-5", "00-5", "0-0"])
def test_zeros_before_a_sign_are_not_a_number(row):
    # Pydantic drops the zeros and reads what follows.
    with pytest.raises(ValidationError, match="unable to parse string as an integer"):
        parse_data(RecordKind.LINE, {**LINE, "row": row})


def test_the_first_bad_reference_goes_by_the_name_of_its_field(book):
    # v0.2.0 named the first one in the order in which the caller wrote the fields.
    data = {"text": "t", "subjects": ["$7"], "evidence": ["$5"]}
    kind, message = _propose(book, {"kind": "note", "data": data})
    assert (kind, message) == ("ValidationError", "reference $5 points at a change that has not been produced yet")


def test_a_text_in_place_of_a_list_of_lines_names_no_lines(book):
    # v0.2.0 took every letter for the id of a statement line. Only a forged proposal can hold this.
    replacement = {"date": "2026-01-05", "postings": [], "lines": "abc"}
    change = {"kind": "correction", "data": {"target": "ent_1", "reason": "r", "replacement": replacement}}
    data = {"tool": "t", "summary": "s", "reasoning": "r", "confidence": 1.0, "changes": [change]}
    outcome, _ = play(book, {"do": "forge", "kind": "operation", "data": data, "actor": "human:a", "operation": None})
    assert outcome == "ok"
    assert len(book.state().operations) == 1
    assert book.state().pending_line_proposals() == {}


def test_correcting_an_account_whose_opening_was_voided_is_refused(book):
    # v0.2.0 crashed with a KeyError.
    account = {"account": "Assets:Old", "date": "2026-02-01"}
    _, [_, opened] = _propose(book, {"kind": "account.open", "data": account})
    _, [_, closed] = _propose(book, {"kind": "account.close", "data": {**account, "date": "2026-03-01"}})
    assert _propose(book, {"kind": "correction", "data": {"target": opened, "reason": "r"}})[0] == "ok"
    kind, message = _propose(book, {"kind": "correction", "data": {"target": closed, "reason": "r"}})
    assert (kind, message) == ("ValidationError", "proposal cannot be applied: account not opened: Assets:Old")
