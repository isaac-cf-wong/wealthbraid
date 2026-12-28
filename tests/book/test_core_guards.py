"""Guards of the compiled core that the public API does not reach on ordinary systems."""

from __future__ import annotations

import os
import re
import shutil

import pytest
from parity_state import Clock, start

from wealthbraid import _core
from wealthbraid.book.verify import verify_book

BANK, FOOD = (
    {"kind": "account.open", "data": {"account": name, "date": "2026-01-01"}}
    for name in ("Assets:Bank", "Expenses:Food")
)
OPERATION = {"tool": "t", "summary": "s", "reasoning": "r", "confidence": 1.0}


@pytest.fixture
def book(tmp_path):
    book = start(tmp_path / "book", Clock())
    book.propose(actor="human:a", changes=[BANK], approve=True, **OPERATION)
    return book


def test_a_proposal_cannot_choose_the_record_it_builds_on(book):
    head = book.state().head.id
    proposal = _core.Proposal("human:a", {**OPERATION, "changes": [FOOD], "base": "opr_other"}, False, None)
    operation = book.store.propose(proposal, auto_apply=False)
    assert book.state().operations[operation].data.base == head
    assert verify_book(book).ok


needs_permissions = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a folder that may not be read"
)


def _link(book, place, target):
    """Put a link at a place in the book, instead of what is there."""
    link = book.root / place
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_dir():
        shutil.rmtree(link)
    link.unlink(missing_ok=True)
    link.symlink_to(target)


LINKS = [
    ("evidence/link", "file"),
    ("evidence/link", "folder"),
    ("evidence", "folder"),
    ("records/HEAD", "file"),
    ("records/2026/link.jsonl", "file"),
    ("records/2025", "folder"),
    ("records/link", "file"),
    ("records/link", "folder"),
]


@needs_permissions
@pytest.mark.parametrize("empty", [False, True], ids=["records", "no records"])
@pytest.mark.parametrize(("place", "target"), LINKS)
def test_a_link_that_cannot_be_followed_does_not_pass_as_checked(book, tmp_path, place, target, empty):
    if empty:
        shutil.rmtree(book.root / "records")
    hidden = tmp_path / "hidden"
    (hidden / "folder").mkdir(parents=True)
    (hidden / "file").write_text("x")
    _link(book, place, hidden / target)
    hidden.chmod(0)
    try:
        with pytest.raises(PermissionError, match=re.escape(str(book.root / place))):
            verify_book(book)
    finally:
        hidden.chmod(0o700)


@pytest.mark.skipif(os.name == "nt", reason="needs a system on which anyone may make links")
@pytest.mark.parametrize(
    "place", ["evidence/link", "evidence", "records/2026/link.jsonl", "records/2025", "records/link"]
)
def test_a_link_that_leads_nowhere_is_ignored(book, tmp_path, place):
    for target in (tmp_path / "nothing", book.root / place):
        _link(book, place, target)
        assert verify_book(book).ok
