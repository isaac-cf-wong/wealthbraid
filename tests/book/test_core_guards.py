"""Guards of the compiled core that the public API does not reach on ordinary systems."""

from __future__ import annotations

import os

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


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a folder that may not be read")
def test_a_link_that_cannot_be_followed_does_not_pass_as_checked(book, tmp_path):
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    (hidden / "file").write_text("x")
    book.store.evidence_dir.mkdir(exist_ok=True)
    (book.store.evidence_dir / "link").symlink_to(hidden / "file")
    hidden.chmod(0)
    try:
        with pytest.raises(PermissionError):
            verify_book(book)
    finally:
        hidden.chmod(0o700)
