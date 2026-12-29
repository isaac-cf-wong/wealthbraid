"""Whole-book verification: the audit a human or agent runs to trust a book.

Verification rebuilds everything from the files on disk and checks that:

* every line parses and every record's id matches its content;
* sequence numbers are consecutive and each ``prev`` links to the record before it;
* the head anchor names the last record, so records deleted from the end of
  the log are noticed, and no unexpected files sit under ``records/``;
* every evidence blob exists and still hashes to its recorded digest, and every
  other file under ``evidence/`` has the bytes of a document that a record or a
  proposal names, whatever was decided on the proposal;
* the projection raises no invariant issues (balancing, accounts, provenance);
* no operation was approved without its changes being applied.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from wealthbraid.book.book import Book


@dataclass(frozen=True)
class Problem:
    """A verification finding.

    Attributes:
        check: The check that failed (``chain``, ``id``, ``anchor``, ``evidence``, ``ledger``,
            ``operation``, ``file``).
        record: The record concerned, if any.
        message: What is wrong.

    """

    check: str
    record: str | None
    message: str


@dataclass
class VerifyReport:
    """The outcome of :func:`verify_book`."""

    records: int = 0
    head: str | None = None
    problems: list[Problem] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """Report whether the book passed every check.

        Returns:
            ``True`` if no problems were found.

        """
        return not self.problems


def verify_book(book: Book) -> VerifyReport:
    """Run every check against a book.

    Args:
        book: The book to verify.

    Returns:
        The :class:`VerifyReport`.

    """
    records, head, problems = book.store.verify()
    return VerifyReport(records, head, [Problem(*problem) for problem in problems])
