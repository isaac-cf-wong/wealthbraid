"""Books must mean what they meant to v0.2.0: the same state, the same refusals, the same findings."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path

import pytest
from parity_state import Clock, plain, play, report, snapshot, start

from wealthbraid.book.book import Book

# Written by v0.2.0: an ordinary book, and random ones with forged records. Never regenerate them from the current code.
CASES = [
    case
    for name in ("ordinary_book_v0_2_0.json", "states_v0_2_0.json")
    for case in json.loads((Path(__file__).parents[1] / "data" / name).read_text(encoding="utf-8"))
]


def _describe(book: Book) -> dict:
    """Describe the state of a book, or the error when its log cannot be read, and what verification finds."""
    try:
        state = snapshot(book.state())
    except Exception as error:  # noqa: BLE001 - recorded, whatever it is
        state = [type(error).__name__, str(error)]
    return plain({"state": state, "report": report(book)})


def _recorded(found: dict) -> dict:
    """Return what v0.2.0 found, with paths in messages as this system writes them; it was recorded on Linux."""

    def native(value: list) -> list:
        separator = json.dumps(os.sep)[1:-1]
        text = re.sub(r"\b(records|evidence)/[\w./]+", lambda path: path[0].replace("/", separator), json.dumps(value))
        return json.loads(text)

    # The state is a list, an error and its message, when the log could not be read.
    state = found["state"]
    return {"state": native(state) if isinstance(state, list) else state, "report": native(found["report"])}


@pytest.mark.parametrize("case", CASES)
def test_the_same_operations_have_the_same_outcome(tmp_path, case):
    clock = Clock()
    book = start(tmp_path / "book", clock)
    for action, outcome in case["actions"]:
        clock.now = dt.datetime.fromisoformat(action["at"])
        assert plain(play(book, action)) == outcome, action
    files = {
        path.relative_to(book.root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (book.root / "records").rglob("*")
        if path.is_file()
    }
    assert files == case["files"]
    assert _describe(book) == _recorded(case)


@pytest.mark.parametrize("log", [log for case in CASES for log in case["tampered"]])
def test_a_tampered_log_means_the_same(tmp_path, log):
    book = start(tmp_path / "book", Clock())
    for name, text in log["files"].items():
        path = book.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
    assert _describe(book) == _recorded(log)
