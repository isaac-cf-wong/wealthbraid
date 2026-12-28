"""Payloads made of Python objects rather than JSON. Every test here also passes with v0.2.0, except where it says so."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest
from parity_state import Clock, start

from wealthbraid.book.schema import dump_data, parse_data
from wealthbraid.errors import ValidationError
from wealthbraid.store.records import RecordKind

DAY = dt.date(2026, 1, 2)
OPEN = {"kind": "account.open", "data": {"account": "Assets:Bank", "date": DAY}}
EVIDENCE = {"sha256": "ab" * 32, "filename": "f", "size": 1}
OPERATION = {"tool": "t", "summary": "s", "reasoning": "r", "confidence": 1.0}


@pytest.fixture
def book(tmp_path):
    return start(tmp_path / "book", Clock())


def _propose(book, *changes, **fields):
    return book.propose(**{"actor": "human:a", "approve": True, "changes": changes, **OPERATION, **fields})


def _posting(amount):
    return {"account": "Assets:Bank", "amount": amount, "commodity": "EUR"}


@pytest.mark.parametrize(
    ("kind", "data", "message"),
    [
        (RecordKind.ENTRY, {"date": DAY, "postings": [_posting("1")] * 2, "metadata": {1: "x"}}, "metadata.1.[key]"),
        (RecordKind.EVIDENCE, {**EVIDENCE, "filename": DAY}, "filename"),
        (RecordKind.NOTE, {"subjects": ["s"], "text": Decimal("1.5")}, "text"),
    ],
)
def test_a_text_field_takes_no_other_object(book, kind, data, message):
    expected = f"invalid {kind.value} data: {message}: Input should be a valid string"
    with pytest.raises(ValidationError) as caught:
        parse_data(kind, data)
    assert str(caught.value) == expected
    with pytest.raises(ValidationError) as caught:
        _propose(book, {"kind": kind.value, "data": data})
    assert str(caught.value) == expected
    assert not book.state().records


@pytest.mark.parametrize("text", [b"\xff", "\ud800"])
def test_text_that_is_not_unicode_is_refused(book, text):
    with pytest.raises(ValidationError, match=r"^invalid note data: text: Input should be a valid string"):
        _propose(book, OPEN, {"kind": "note", "data": {"subjects": ["s"], "text": text}})


def test_dates_and_decimals_are_taken_where_they_belong(book):
    data = {"date": DAY, "postings": (_posting(Decimal("1.50")), _posting(-1), _posting("-0.50"))}
    entry = dump_data(parse_data(RecordKind.ENTRY, data))
    assert entry["date"] == "2026-01-02"
    assert [posting["amount"] for posting in entry["postings"]] == ["1.50", "-1", "-0.50"]
    operation = _propose(book, OPEN, {"kind": "entry", "data": data})
    assert operation.status == "applied"
    assert operation.data.changes[1].data == entry


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_numbers_that_json_does_not_have_are_stored_as_null(book, value):
    operation = _propose(book, OPEN, inputs={"x": [value, 1.5]})
    assert operation.data.inputs == {"x": [None, 1.5]}
    assert '"inputs":{"x":[null,1.5]}' in operation.record.to_line()


def test_inputs_have_text_for_keys(book):
    with pytest.raises(ValidationError) as caught:
        _propose(book, OPEN, inputs={1: "a"})
    assert str(caught.value) == "invalid operation: inputs.1.[key]: Input should be a valid string"


def test_a_change_that_is_malformed_is_named(book):
    with pytest.raises(ValidationError, match=r"^change 1: kind: Input should be 'account.open'"):
        _propose(book, OPEN, {"kind": "nonsense", "data": {"date": DAY}})


@pytest.mark.parametrize("text", [DAY, (DAY,), Decimal("1.5"), Path("a"), {1}])
@pytest.mark.parametrize("container", [list, tuple])
def test_a_text_field_takes_no_other_object_beside_a_reference(book, container, text):
    """v0.2.0 raised TypeError when the reference was in a list."""
    note = {"kind": "note", "data": {"subjects": container(["$0"]), "text": text}}
    with pytest.raises(ValidationError) as caught:
        _propose(book, OPEN, note)
    assert str(caught.value) == "invalid note data: text: Input should be a valid string"
    assert not book.state().records


@pytest.mark.parametrize("container", [list, tuple])
def test_a_date_beside_a_reference_is_taken(book, container):
    """v0.2.0 raised TypeError when the reference was in a list."""
    evidence = {"kind": "evidence", "data": EVIDENCE}
    entry = {"date": DAY, "postings": [_posting("1"), _posting("-1")], "evidence": container(["$1"])}
    operation = _propose(book, OPEN, evidence, {"kind": "entry", "data": entry})
    assert operation.status == "applied"
    assert operation.data.changes[2].data["date"] == "2026-01-02"


# The texts were written by v0.2.0, which checked a change at once unless a list held a reference.
@pytest.mark.parametrize(
    ("subjects", "extra", "stored"),
    [
        (("$0",), {}, {"subjects": ["$0"], "text": "t"}),
        (["$0"], {}, {"confidence": None, "subjects": ["$0"], "text": "t"}),
        (("$0",), {"bogus": 1}, "invalid note data: bogus: Extra inputs are not permitted"),
        (("$0",), {"text": 3}, "invalid note data: text: Input should be a valid string"),
    ],
)
def test_a_reference_in_a_tuple_does_not_put_off_the_check(book, subjects, extra, stored):
    note = {"kind": "note", "data": {"subjects": subjects, "text": "t", "confidence": None, **extra}}
    if isinstance(stored, str):
        with pytest.raises(ValidationError) as caught:
            _propose(book, OPEN, note)
        assert str(caught.value) == stored
    else:
        assert _propose(book, OPEN, note).data.changes[1].data == stored


def test_an_integer_that_python_does_not_write_is_refused(book):
    """v0.2.0 raised ValueError."""
    for number in (10**4300, -(10**4300)):
        with pytest.raises(ValidationError, match=r"^invalid operation: Exceeds the limit \(4300 digits\)"):
            _propose(book, OPEN, inputs={"x": number})
    assert _propose(book, OPEN, inputs={"x": 10**4299}).status == "applied"


@pytest.mark.parametrize("number", ["nan", "inf", "-inf"])
@pytest.mark.parametrize("container", [list, tuple])
def test_a_number_that_json_cannot_hold_is_refused_beside_a_reference(book, container, number):
    note = {"subjects": container(["$0"]), "text": "t", "confidence": float(number)}
    with pytest.raises(ValidationError, match=r"invalid note data: confidence: Input should be (less|greater) than"):
        _propose(book, OPEN, {"kind": "note", "data": note})
    entry = {"date": "2026-01-02", "postings": [_posting("1"), _posting("-1")], "payee": float(number)}
    entry["evidence"] = container(["$1"])
    with pytest.raises(ValidationError, match="invalid entry data: payee: Input should be a valid string"):
        _propose(book, OPEN, {"kind": "evidence", "data": EVIDENCE}, {"kind": "entry", "data": entry})
    assert not book.state().records


@pytest.mark.parametrize("depth", [200, 254, 300, 2000])
def test_inputs_that_are_nested_too_deeply_are_refused(book, depth):
    """v0.2.0 stored them up to a depth of 254, and raised ValueError beyond."""
    value = []
    for _ in range(depth):
        value = [value]
    with pytest.raises(ValidationError, match=r"^invalid operation: .*(nested too deeply|depth exceeded)"):
        _propose(book, OPEN, inputs={"x": value})
    assert not book.state().records


# Each has a date or a decimal, and refers to an account (0), a document (1), or a line (2).
LINE = {
    "account": "Assets:Bank",
    "date": "2026-01-02",
    "amount": "1.50",
    "commodity": "EUR",
    "fingerprint": "f",
    "row": 1,
}
BALANCE = {"statement_balance": "1.50", "ledger_balance": "0.00", "difference": "1.50"}
POSTINGS = [_posting("1.50"), {**_posting("-1.50"), "account": "Equity:Opening"}]
REFERRING = [
    ("line", {**LINE, "evidence": "$1"}),
    ("entry", {"date": "2026-01-02", "postings": POSTINGS, "lines": ["$2"]}),
    ("entry", {"date": "2026-01-02", "postings": POSTINGS, "evidence": ("$1",)}),
    ("correction", {"target": "$0", "replacement": {"account": "Assets:Bank", "date": "2026-01-02"}, "reason": "r"}),
    ("correction", {"target": "$2", "replacement": {**LINE, "evidence": "$1", "row": 2}, "reason": "r"}),
    (
        "reconciliation",
        {"account": "Assets:Bank", "date": "2026-01-02", "commodity": "EUR", **BALANCE, "unmatched_lines": ["$2"]},
    ),
]


def _typed(value):
    """Return data with its dates and amounts as Python objects."""
    if isinstance(value, dict):
        return {key: _typed(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_typed(item) for item in value]
    return {"2026-01-02": DAY, "1.50": Decimal("1.50"), "-1.50": Decimal("-1.50")}.get(value, value)


@pytest.mark.parametrize(("kind", "data"), REFERRING)
def test_a_change_that_refers_takes_dates_and_decimals_like_text(tmp_path, kind, data):
    """v0.2.0 raised TypeError for the objects, unless the reference was in a tuple."""
    line = {"kind": "line", "data": {**LINE, "evidence": "$1", "fingerprint": "g"}}
    other = {"kind": "account.open", "data": {"account": "Equity:Opening", "date": "2026-01-02"}}
    before = [OPEN, {"kind": "evidence", "data": EVIDENCE}, line, other]
    lines = []
    for number, value in enumerate((data, _typed(data))):
        book = start(tmp_path / str(number), Clock())
        assert _propose(book, *before, {"kind": kind, "data": value}).status == "applied"
        lines.append([record.to_line() for record in book.store.read_records()])
    assert lines[0] == lines[1]


@pytest.mark.parametrize(
    ("field", "value"), [("description", Decimal("1.50")), ("evidence", ["$1"]), ("evidence", ("$1",))]
)
def test_a_line_that_refers_still_takes_no_other_object_as_text(book, field, value):
    line = {**LINE, "evidence": "$1", "date": DAY, field: value}
    changes = [OPEN, {"kind": "evidence", "data": EVIDENCE}, {"kind": "line", "data": line}]
    with pytest.raises(ValidationError) as caught:
        _propose(book, *changes)
    assert str(caught.value) == f"invalid line data: {field}: Input should be a valid string"
