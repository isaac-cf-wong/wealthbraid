"""Statements as evidence: record a folder of them, and show which months are missing."""

from __future__ import annotations

import fnmatch
import os
import re
import secrets
import shutil
import stat
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from wealthbraid.book.book import Book
from wealthbraid.book.state import BookState
from wealthbraid.errors import NotFoundError, UsageError, ValidationError

_MONTH = re.compile(r"(?<![0-9])((?:19|20)[0-9]{2})[-_.]?(0[1-9]|1[0-2])(?:[-_.]?(?:0[1-9]|[12][0-9]|3[01]))?(?![0-9])")
# The month first. After a day, as in 01-02-2025, it does not count: nobody can tell which number is the month.
_MONTH_FIRST = re.compile(
    r"(?<![0-9])(?<!(?<![0-9])[0-9][-_.])(?<!(?<![0-9])[0-9]{2}[-_.])(0[1-9]|1[0-2])[-_.]?((?:19|20)[0-9]{2})(?![0-9])"
)
# The year and the month in the form of a file name. The MM in a word such as SUMMER is not a month.
_PLACEHOLDER = re.compile(r"YYYY|(?<=YYYY)MM|(?<![A-Z])MM(?![A-Z])|(?<![A-Z])MM(?=YYYY)")
_START = "<!-- wealthbraid evidence coverage: start -->"
_END = "<!-- wealthbraid evidence coverage: end -->"


def add_folder(book: Book, folder: Path, *, actor: str, source: str, pattern: str) -> dict[str, Any]:
    """Record the files of a folder as evidence, all in one operation.

    Subfolders and files whose name starts with a dot are not looked at. A file
    that cannot be recorded does not keep the others from being recorded.

    Args:
        book: The book.
        folder: The folder.
        actor: Who is adding the documents.
        source: Where they came from, e.g. a bank name.
        pattern: The form of the file names; see :func:`name_pattern`.

    Returns:
        ``files``, one item per file with its ``status``: ``registered``,
        ``present`` (the book has these bytes), ``waiting`` (for approval) or
        ``refused``; and the ``operation`` that adds documents, if any.

    Raises:
        NotFoundError: If there is no such folder, or no file in it.

    """
    if not folder.is_dir():
        raise NotFoundError(f"folder not found: {folder}")
    names = name_pattern(pattern)
    known = _known(book.state())
    files, documents = [], []
    for path in sorted(path for path in folder.iterdir() if not path.name.startswith(".")):
        document = None
        try:
            if not stat.S_ISREG(path.stat().st_mode):
                continue
            reason = _name_problem(path.name, names, pattern)
            if not reason:
                document = book.store_document(path.read_bytes(), filename=path.name, source=source)
        except OSError as exc:
            reason = f"cannot be read or stored: {exc.strerror}"
        if document is None:
            files.append({"file": _printable(path.name), "status": "refused", "reason": reason})
            continue
        row = {"file": path.name, "sha256": document.sha256}
        if document.sha256 in known:
            status, filename = known[document.sha256]
            files.append({**row, "status": status, "recorded_as": filename})
        else:
            known[document.sha256] = ("present", path.name)
            documents.append(document)
            files.append({**row, "status": "registered"})
    if not files:
        raise NotFoundError(f"no files in {folder}")
    operation = book.record_documents(documents, actor=actor) if documents else None
    recorded = book.state().evidence_by_sha
    for row in files:
        if row["status"] != "refused":
            row["evidence"] = recorded.get(row["sha256"])
            if row["evidence"] is None:
                row["status"] = "waiting"
    return {"files": files, "operation": operation.id if operation else None}


def _name_problem(name: str, names: re.Pattern[str], pattern: str) -> str | None:
    """Why a file cannot be recorded under its name; ``None`` if it can."""
    if name != _printable(name):
        return "the name is not valid UTF-8"
    return None if names.fullmatch(name) else f"the name does not match {pattern}"


def _printable(name: str) -> str:
    """A file name, with the bytes that are not UTF-8 written out."""
    return name.encode(errors="backslashreplace").decode()


def _known(state: BookState) -> dict[str, tuple[str, str]]:
    """The status and the file name of every document that is recorded or waits for approval, by digest."""
    pending = (operation for operation in state.operations.values() if operation.status == "pending")
    changes = (change.data for operation in pending for change in operation.data.changes if change.kind == "evidence")
    known = {data["sha256"]: ("waiting", data["filename"]) for data in changes}
    return known | {data.sha256: ("present", data.filename) for data in state.evidence.values()}


def name_pattern(pattern: str) -> re.Pattern[str]:
    """Turn the form of a file name into a regular expression.

    Args:
        pattern: A name in which ``YYYY`` stands for a year, ``MM`` for a month,
            ``*`` for any text and ``?`` for one character. The letters are
            capitals, and an ``MM`` inside a word in capitals is part of that
            word. Everything else stands for itself, in upper or lower case.
            Without a dot in the pattern, any extension may follow.

    Returns:
        The expression for the whole name.

    Raises:
        UsageError: If the pattern is empty.

    """
    if not pattern:
        raise UsageError("the pattern is empty")
    # Neither a pattern nor a file name can hold a null character, so it marks the placeholders for the translation.
    marked = _PLACEHOLDER.sub(lambda found: f"\0{found[0][0]}", pattern.replace("[", "[[]"))
    parts = [marked] if "." in marked else [marked, f"{marked}.*"]
    expression = "|".join(fnmatch.translate(part) for part in parts)
    return re.compile(
        expression.replace("\0Y", "(?:19|20)[0-9][0-9]").replace("\0M", "(?:0[1-9]|1[0-2])"), re.IGNORECASE
    )


def coverage(state: BookState) -> list[dict[str, Any]]:
    """Show which months the recorded statements of each source cover.

    Args:
        state: The book state.

    Returns:
        One item per source, sorted by name, with the number of ``statements``,
        the ``first`` and ``last`` month, the ``missing`` months in between, and
        the number of ``other`` documents, whose name does not give one month.

    """
    sources: dict[str | None, list[str | None]] = {}
    for document in state.evidence.values():
        sources.setdefault(document.source or None, []).append(_month(document.filename))
    rows = []
    for source, found in sorted(sources.items(), key=lambda item: item[0] or ""):
        months = [month for month in found if month]
        first, last = min(months, default=None), max(months, default=None)
        rows.append(
            {
                "source": source,
                "statements": len(months),
                "first": first,
                "last": last,
                "missing": [month for month in _months(first, last) if month not in months] if first and last else [],
                "other": len(found) - len(months),
            }
        )
    return rows


def _month(filename: str) -> str | None:
    """The month in a file name, as ``YYYY-MM``; ``None`` unless there is exactly one."""
    year_first = _MONTH.findall(filename)
    month_first = [(year, month) for month, year in _MONTH_FIRST.findall(filename)]
    # 01-2025_02-2025 also holds 2025_02; the reading that finds more is right, and 01_2025-03 is the third month.
    months = {"-".join(found) for found in (month_first if len(month_first) > len(year_first) else year_first)}
    return months.pop() if len(months) == 1 else None


def _months(first: str, last: str) -> Iterator[str]:
    year, month = (int(part) for part in first.split("-"))
    while (text := f"{year}-{month:02}") <= last:
        yield text
        year, month = (year, month + 1) if month < 12 else (year + 1, 1)  # noqa: PLR2004


def write_coverage(path: Path, rows: Iterable[dict[str, Any]]) -> bool:
    """Put the coverage into a Markdown document and leave the rest of it alone.

    The table stands between two comments. A document without them gets both at
    its end, and a document that does not exist is created.

    Args:
        path: The document.
        rows: The output of :func:`coverage`.

    Returns:
        Whether the document changed.

    Raises:
        ValidationError: If the document has only one of the comments, has them
            more than once, or has them in the wrong order.

    """
    old = path.read_bytes().decode() if path.exists() else ""
    newline = "\r\n" if "\r\n" in old else "\n"
    table = ["| Source | Statements | First | Last | Missing | Other files |", "| --- | --- | --- | --- | --- | --- |"]
    table += [
        f"| {_cell(row['source'] or '(none)')} | {row['statements']} | {row['first'] or ''} | {row['last'] or ''} "
        f"| {', '.join(row['missing'])} | {row['other']} |"
        for row in rows
    ]
    block = newline.join([_START, "", *table, "", _END])
    if (old.count(_START), old.count(_END)) == (0, 0):
        gap = "" if not old else newline if old.endswith("\n") else newline * 2
        new = old + gap + block + newline
    else:
        before, start, rest = old.partition(_START)
        _, end, after = rest.partition(_END)
        if not (start and end) or _START in rest or _END in before or _END in after:
            raise ValidationError(f"{path}: needs one {_START} followed by one {_END}; repair or remove them")
        new = before + block + after
    if new == old:
        return False
    _replace(path, new.encode())
    return True


def _replace(path: Path, content: bytes) -> None:
    """Write a file so that a failure, such as a full disk, leaves the old one as it was.

    The new file gets the permissions of the old one, but not its access control list, if it has one.
    """
    path = path.resolve()  # A link stays a link.
    exists = path.exists()
    if exists:
        path.open("r+b").close()  # Replacing would also work for a file that may not be written.
    draft = path.with_name(f".wealthbraid-{secrets.token_hex(8)}.tmp")
    # The draft of a private document is private from the start; a new document is a file like any other.
    file = open(draft, "xb", opener=_open_private if exists else None)  # noqa: SIM115
    try:
        with file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        if exists:
            shutil.copymode(path, draft)
        draft.replace(path)
    finally:
        draft.unlink(missing_ok=True)


def _open_private(name: str, flags: int) -> int:
    """Open a file that only its owner may use if it is new."""
    return os.open(name, flags, 0o600)


def _cell(text: str) -> str:
    """Keep a text from ending its table cell or starting a comment."""
    text = " ".join(text.split())
    for character, replacement in (("\\", "\\\\"), ("&", "&amp;"), ("<", "&lt;"), ("|", "\\|")):
        text = text.replace(character, replacement)
    return text
