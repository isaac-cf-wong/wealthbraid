"""Guards of the compiled core that the public API does not reach on ordinary systems."""

from __future__ import annotations

import errno
import os
import re
import shutil
import subprocess
import sys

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


@needs_permissions
def test_a_linked_folder_of_a_year_is_searched_like_any_other(book, tmp_path):
    """The log is read through such a link, so what else is there must not pass either."""
    year = tmp_path / "elsewhere"
    (book.root / "records" / "2026").rename(year)
    _link(book, "records/2026", year)
    assert verify_book(book).ok
    (year / "extra").write_text("x")
    assert [problem.message for problem in verify_book(book).problems] == [
        "unexpected file in the record log: records/2026/extra"
    ]
    (year / "extra").unlink()
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    (year / "link.jsonl").symlink_to(hidden / "file")
    hidden.chmod(0)
    try:
        with pytest.raises(PermissionError, match=r"link\.jsonl"):
            verify_book(book)
    finally:
        hidden.chmod(0o700)


@pytest.mark.skipif(os.name == "nt", reason="needs a system on which anyone may make links")
def test_a_folder_of_a_year_that_leads_back_to_the_log_is_searched_once(book):
    _link(book, "records/2025", book.root / "records")
    messages = {problem.message for problem in verify_book(book).problems}
    assert "unexpected file in the record log: records/2025/HEAD" in messages


@pytest.mark.skipif(os.name == "nt", reason="needs a system on which anyone may make links")
@pytest.mark.parametrize(
    "place", ["evidence/link", "evidence", "records/2026/link.jsonl", "records/2025", "records/link"]
)
def test_a_link_that_leads_nowhere_is_ignored(book, tmp_path, place):
    for target in (tmp_path / "nothing", book.root / place):
        _link(book, place, target)
        assert verify_book(book).ok


@pytest.mark.skipif(sys.platform != "linux", reason="needs a system that follows at most 40 links")
@pytest.mark.parametrize("place", ["evidence/link", "evidence", "records/HEAD", "records/2026/link.jsonl"])
def test_a_chain_of_links_that_is_too_long_does_not_pass_as_checked(book, tmp_path, place):
    target = tmp_path / "file"
    target.write_text("x")
    for number in range(44):
        link = tmp_path / f"link{number}"
        link.symlink_to(target)
        target = link
    _link(book, place, target)
    with pytest.raises(OSError, match=re.escape(str(book.root / place))) as error:
        verify_book(book)
    assert error.value.errno == errno.ELOOP


@pytest.mark.skipif(os.name == "nt", reason="needs a system on which anyone may make links")
def test_a_loop_of_several_links_is_ignored(book, tmp_path):
    """The loop is found also behind a link that is not part of it, and through relative links."""
    (tmp_path / "a").symlink_to("b")
    (tmp_path / "b").symlink_to(tmp_path / "a")
    _link(book, "evidence/link", tmp_path / "a")
    assert verify_book(book).ok


@pytest.mark.skipif(os.name == "nt", reason="needs a system on which anyone may make links")
@pytest.mark.parametrize(
    "target", ["link/", "link/.", "./link", "link/x", "link/..", "../evidence/link/", "folder/link"]
)
def test_every_form_of_a_loop_is_ignored(book, target):
    _link(book, "evidence/link", target)
    (book.root / "evidence" / "folder").symlink_to(".")
    assert verify_book(book).ok


@pytest.mark.skipif(sys.platform != "linux", reason="needs a system that follows at most 40 links")
@pytest.mark.parametrize("length", [45, 3000])
def test_passing_a_link_again_is_not_a_loop(book, tmp_path, length):
    """A long chain is not taken for a loop because it goes through one folder link each time."""
    (tmp_path / "again").symlink_to(".")
    (tmp_path / "0").write_text("x")
    for number in range(length):
        (tmp_path / str(number + 1)).symlink_to(f"again/{number}")
    _link(book, "evidence/link", tmp_path / str(length))
    with pytest.raises(OSError, match="evidence/link"):
        verify_book(book)


@pytest.mark.skipif(sys.platform != "linux", reason="needs a limit on the memory of a process")
def test_a_document_is_not_read_whole(book):
    """A process that may use 64 MiB more than it has checks a document of 512 MiB."""
    with (book.root / "evidence" / "large").open("wb") as file:
        file.truncate(512 << 20)
    script = """
import resource, sys
from wealthbraid.book.book import Book
from wealthbraid.book.verify import verify_book

book = Book(sys.argv[1])
used = int(open("/proc/self/statm").read().split()[0]) * resource.getpagesize()
resource.setrlimit(resource.RLIMIT_AS, (used + (64 << 20),) * 2)
print([problem.message for problem in verify_book(book).problems])
"""
    command = [sys.executable, "-c", script, book.root]
    result = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603 - our own script
    assert result.stdout == "['file without an evidence record: evidence/large']\n", result.stderr
