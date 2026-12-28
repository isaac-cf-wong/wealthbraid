"""Books on disk must stay as v0.2.0 wrote them, and what it wrote must stay readable."""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path
from types import MappingProxyType

import pytest
from parity_books import HUMAN, write_books

from wealthbraid.book.book import Book
from wealthbraid.book.verify import verify_book
from wealthbraid.errors import IntegrityError
from wealthbraid.store.records import Record, RecordKind, canonical_json, compute_id
from wealthbraid.store.store import RecordStore

# Written by the pure Python store of v0.2.0. Never regenerate it from the current code.
RECORDED = json.loads((Path(__file__).parents[1] / "data" / "books_v0_2_0.json").read_text(encoding="utf-8"))


@pytest.fixture
def old_books(tmp_path: Path) -> Path:
    """The recorded files, on disk again."""
    for name, text in RECORDED.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
    return tmp_path


def _append(store: RecordStore, data: dict) -> None:
    with store.lock():
        pending = store.begin(recorded_at="2026-09-01T00:00:00Z")
        pending.add(RecordKind.NOTE, data, actor=HUMAN)
        pending.commit()


def test_the_same_operations_write_the_same_bytes(tmp_path):
    written = write_books(tmp_path)
    assert list(written) == list(RECORDED)
    assert written == RECORDED


def test_the_recorded_books_use_every_kind_of_record(old_books):
    kinds = {record.kind for record in RecordStore(old_books / "book").iter_records()}
    assert kinds == set(RecordKind)


def test_an_old_book_verifies_and_can_be_continued(old_books):
    root = old_books / "book"
    (root / "wealthbraid.toml").write_text('[book]\nname = "Parity"\ncurrency = "EUR"\n\n[user]\nname = "alice"\n')
    book = Book(root, clock=lambda: dt.datetime(2027, 6, 1, tzinfo=dt.UTC))
    assert verify_book(book).problems == []
    count = len(book.store.read_records())
    book.propose(
        actor=HUMAN,
        tool="t",
        summary="s",
        reasoning="r",
        confidence=1.0,
        changes=[{"kind": "account.open", "data": {"account": "Assets:New", "date": "2026-01-01"}}],
        approve=True,
    )
    assert len(book.store.read_records()) == count + 4
    assert verify_book(book).problems == []


def test_records_are_read_as_written(old_books):
    for name in ("book", "log"):
        store = RecordStore(old_books / name)
        lines = "".join(segment.read_text(encoding="utf-8") for segment in store.segments())
        assert "".join(record.to_line() + "\n" for record in store.iter_records()) == lines


def test_text_with_unicode_line_separators_does_not_block_the_log(tmp_path):
    """v0.2.0 split the last line at such characters, and could then no longer append."""
    store = RecordStore(tmp_path)
    data = {"text": "a\u2028b\x85c\x1cd"}
    _append(store, data)
    _append(store, {"next": 1})
    assert [record.data for record in store.read_records()] == [data, {"next": 1}]


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('"seq":1', '"seq":"1"', "field 'seq' must be an integer"),
        ('"kind":"note"', '"kind":"memo"', "unknown record kind 'memo'"),
        ('"actor":"human:alice",', "", "missing field 'actor'"),
        ('"n":1', '"n":01', "not valid JSON"),
        ('"n":1', '"n":"\\ud800"', "unpaired surrogate"),
        ('"n":1', f'"n":{"9" * 5000}', "Exceeds the limit"),
        ('"n":1', f'"n":{"[" * 200}{"]" * 200}', "nested too deeply"),
    ],
)
def test_a_damaged_line_is_reported_with_its_place(tmp_path, old, new, message):
    store = RecordStore(tmp_path)
    _append(store, {"n": 1})
    (segment,) = store.segments()
    text = segment.read_text(encoding="utf-8")
    assert old in text
    segment.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(IntegrityError, match=message) as error:
        store.read_records()
    assert str(error.value).startswith(f"{segment.relative_to(tmp_path)}:1: ")
    with pytest.raises(IntegrityError, match=message) as error:
        store.head()
    assert str(error.value).startswith(f"{segment.relative_to(tmp_path)}: unreadable last record: ")


# The texts and identifiers were written by v0.2.0.
@pytest.mark.parametrize(
    ("data", "text", "record_id"),
    [
        ({10: "b", 2: "a", -3: "c"}, '{"-3":"c","10":"b","2":"a"}', "not_0c1f541d629f9cf5f01095e11a659fa4"),
        (
            {"in": [{None: 1}, {True: 1, False: 2}, {1.5: 1, 1e16: 2}]},
            '{"in":[{"null":1},{"false":2,"true":1},{"1.5":1,"1e+16":2}]}',
            "not_11d91cf866b832f6e77cf0e4ff4de6c2",
        ),
        (
            {"x": {"b": (1, 2), "a": {2: [], 10: {}}}},
            '{"x":{"a":{"10":{},"2":[]},"b":[1,2]}}',
            "not_7c969aa1269532b8c5aee54135a9a179",
        ),
    ],
)
def test_keys_that_are_not_text_are_stored_as_v0_2_0_did(tmp_path, data, text, record_id):
    record = Record.create(
        seq=1,
        prev=None,
        kind=RecordKind.NOTE,
        recorded_at="2026-09-01T00:00:00Z",
        actor=HUMAN,
        operation=None,
        data=data,
    )
    assert canonical_json(record.data) == text
    assert record.id == record.expected_id() == record_id
    store = RecordStore(tmp_path)
    with store.lock():
        pending = store.begin(recorded_at="2026-09-01T00:00:00Z")
        assert pending.add(RecordKind.NOTE, data, actor=HUMAN) == record
        pending.commit()
    assert store.segments()[0].read_text(encoding="utf-8") == record.to_line() + "\n"
    assert store.read_records() == [record]


def test_a_record_is_read_from_any_mapping():
    raw = {"id": "x", "seq": 1, "prev": None, "kind": "note", "recorded_at": "t", "actor": HUMAN, "data": {}}
    assert Record.from_json(MappingProxyType(raw)) == Record.from_json(raw)
    for other in (list(raw.items()), None, 3):
        with pytest.raises(ValueError, match="a mapping is needed"):
            Record.from_json(other)


def test_evidence_can_be_any_bytes(tmp_path):
    store = RecordStore(tmp_path)
    digest = store.put_evidence(b"abc")
    assert store.put_evidence(bytearray(b"abc")) == store.put_evidence(memoryview(b"abc")) == digest
    with pytest.raises(TypeError):
        store.put_evidence(3)
    with pytest.raises(BufferError):
        store.put_evidence(memoryview(b"abcdef")[::2])
    assert store.evidence_path("aé1") == tmp_path / "evidence" / "sha256" / "aé" / "aé1"


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux allows such names")
def test_system_errors_keep_a_path_that_is_not_utf8(tmp_path):
    root = Path(os.fsdecode(os.fsencode(tmp_path) + b"/\xfe"))
    root.mkdir()
    (root / "records").write_text("a file where a folder belongs")
    with pytest.raises(OSError, match="records") as error:
        _append(RecordStore(root), {"n": 1})
    assert os.fsencode(error.value.filename).startswith(os.fsencode(root))


def test_a_segment_that_is_not_utf8_is_an_integrity_error(tmp_path):
    store = RecordStore(tmp_path)
    _append(store, {"n": 1})
    (segment,) = store.segments()
    segment.write_bytes(segment.read_bytes().replace(b"human", b"hum\xffn"))
    with pytest.raises(IntegrityError, match="utf-8"):
        store.read_records()


@pytest.mark.parametrize("space", ["\u00a0", "\u2003", "\x85", "\x1c"])
def test_a_line_of_other_white_space_is_damage(tmp_path, space):
    """v0.2.0 skipped such a line, which the store never writes."""
    store = RecordStore(tmp_path)
    _append(store, {"n": 1})
    (segment,) = store.segments()
    with segment.open("a", encoding="utf-8", newline="") as file:
        file.write(" \t\n")
    assert len(store.read_records()) == store.head().seq == 1
    with segment.open("a", encoding="utf-8", newline="") as file:
        file.write(space + "\n")
    for read in (store.read_records, store.head, store.begin):
        with pytest.raises(IntegrityError, match="not valid JSON"):
            read()


def test_nothing_is_appended_after_a_torn_line(tmp_path):
    """The rest of the line would hide the new record."""
    store = RecordStore(tmp_path)
    _append(store, {"n": 1})
    (segment,) = store.segments()
    torn = segment.read_bytes().rstrip(b"\n")
    segment.write_bytes(torn)
    with pytest.raises(IntegrityError, match="truncated"):
        _append(store, {"n": 2})
    assert segment.read_bytes() == torn


def test_nothing_is_appended_after_a_record_python_cannot_read(tmp_path):
    store = RecordStore(tmp_path)
    _append(store, {"n": 1})
    (segment,) = store.segments()
    damaged = segment.read_bytes().replace(b'"n":1', b'"n":' + b"9" * 5000)
    segment.write_bytes(damaged)
    with pytest.raises(IntegrityError, match="Exceeds the limit"):
        _append(store, {"n": 2})
    assert segment.read_bytes() == damaged


class _LowersTheLimit(dict):
    """A dict that makes Python refuse long integers while its items are read."""

    def items(self):
        sys.set_int_max_str_digits(640)
        return super().items()


def test_a_record_that_could_not_be_returned_is_not_staged(tmp_path):
    store = RecordStore(tmp_path)
    limit = sys.get_int_max_str_digits()
    pending = store.begin(recorded_at="2026-09-01T00:00:00Z")
    try:
        with pytest.raises(ValueError, match="Exceeds the limit"):
            pending.add(RecordKind.NOTE, {"n": 10**1000, "then": _LowersTheLimit(x=1)}, actor=HUMAN)
    finally:
        sys.set_int_max_str_digits(limit)
    assert pending.commit() == []
    assert store.read_records() == []


@pytest.mark.parametrize("text", ["", "[]", '{"seq": 1}', '{"seq": "1", "id": "x"}', "\ufffd"])
def test_an_unreadable_anchor_is_an_integrity_error(tmp_path, text):
    store = RecordStore(tmp_path)
    assert store.read_anchor() is None
    _append(store, {"n": 1})
    store.anchor_path.write_text(text, encoding="utf-8")
    with pytest.raises(IntegrityError, match="HEAD is unreadable"):
        store.read_anchor()


def test_a_timestamp_cannot_name_a_folder_outside_the_log(tmp_path):
    store = RecordStore(tmp_path)
    with store.lock():
        pending = store.begin(recorded_at="../x/evil")
        pending.add(RecordKind.NOTE, {}, actor=HUMAN)
        with pytest.raises(ValueError, match="not a timestamp"):
            pending.commit()
    assert not (tmp_path / "records").exists()


def test_system_errors_keep_their_class_and_path(tmp_path):
    (tmp_path / "records").write_text("a file where a folder belongs")
    with pytest.raises(OSError, match="records") as error:
        _append(RecordStore(tmp_path), {"n": 1})
    assert error.value.filename is not None


def test_every_kind_has_its_own_prefix():
    prefixes = {kind.prefix for kind in RecordKind}
    assert len(prefixes) == len(RecordKind)
    assert all(compute_id(kind, {}).startswith(f"{kind.prefix}_") for kind in RecordKind)
