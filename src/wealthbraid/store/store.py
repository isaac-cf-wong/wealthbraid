"""The on-disk, append-only record log and content-addressed evidence store.

Layout of a book directory::

    wealthbraid.toml                 settings (see wealthbraid.book.config)
    records/2026/09.jsonl            append-only log segments, one record per line
    records/HEAD                     anchor: sequence number and id of the newest record
    evidence/sha256/ab/abcdef…       immutable evidence blobs named by digest
    .wealthbraid/                    local, regenerable state (lock file); git-ignored

Records are only ever appended. A write takes an exclusive lock, computes the
new records' identifiers against the current head of the chain, and appends all
of them in a single write followed by ``fsync``, then updates the head anchor.
The anchor lets verification notice records deleted from the end of the log,
which the hash chain alone cannot. Nothing in this module can modify or delete
an existing record or evidence blob.

The work is done by the compiled core; this module is its Python interface.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from wealthbraid import _core
from wealthbraid.store.records import Record, RecordKind


def utc_now() -> dt.datetime:
    """Return the current UTC time truncated to whole seconds.

    Returns:
        A timezone-aware UTC datetime.

    """
    return dt.datetime.now(dt.UTC).replace(microsecond=0)


def format_timestamp(moment: dt.datetime) -> str:
    """Format a datetime as the canonical UTC timestamp string.

    Args:
        moment: A timezone-aware datetime.

    Returns:
        A string such as ``"2026-09-16T12:00:00Z"``.

    """
    return moment.astimezone(dt.UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


class RecordStore:
    """Append-only access to a book's record log and evidence blobs."""

    def __init__(self, root: Path, *, clock: Callable[[], dt.datetime] = utc_now) -> None:
        """Open the store rooted at a book directory.

        Args:
            root: The book directory.
            clock: Source of write timestamps; injectable for deterministic tests.

        """
        self.root = Path(root)
        self._clock = clock
        self._core = _core.RecordStore(self.root)

    # -- paths ------------------------------------------------------------

    @property
    def records_dir(self) -> Path:
        """Return the directory holding log segments.

        Returns:
            The ``records`` directory path.

        """
        return self._core.records_dir()

    @property
    def evidence_dir(self) -> Path:
        """Return the directory holding evidence blobs.

        Returns:
            The ``evidence`` directory path.

        """
        return self._core.evidence_dir()

    def segments(self) -> list[Path]:
        """Return the log segment files in chain order.

        Returns:
            Segment paths sorted by ``YYYY/MM`` name.

        """
        return self._core.segments()

    @property
    def anchor_path(self) -> Path:
        """Return the path of the head anchor file.

        Returns:
            ``records/HEAD``.

        """
        return self._core.anchor_path()

    def read_anchor(self) -> dict[str, Any] | None:
        """Read the head anchor.

        Returns:
            ``{"seq": int, "id": str}``, or ``None`` if no anchor has been written.

        Raises:
            IntegrityError: If the anchor exists but is unreadable.

        """
        anchor = self._core.read_anchor()
        return None if anchor is None else {"seq": anchor[0], "id": anchor[1]}

    def stray_files(self) -> list[Path]:
        """Return files under ``records/`` that are neither segments nor the anchor.

        Returns:
            Sorted paths relative to the book root.

        """
        return self._core.stray_files()

    # -- reading ----------------------------------------------------------

    def iter_records(self) -> Iterator[Record]:
        """Yield every record in log order.

        Yields:
            Parsed records, without identifier or chain verification.

        Raises:
            IntegrityError: If a line is not a complete, valid record.

        """
        for fields in self._core.records():
            yield Record.from_core(fields)

    def read_records(self) -> list[Record]:
        """Return every record in log order.

        Returns:
            The full list of records.

        """
        return list(self.iter_records())

    def head(self) -> Record | None:
        """Return the last record in the log, if any.

        Returns:
            The most recent record, or ``None`` for an empty log.

        Raises:
            IntegrityError: If the last line is not a complete, valid record.

        """
        fields = self._core.head()
        return None if fields is None else Record.from_core(fields)

    # -- writing ----------------------------------------------------------

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Hold the book's exclusive write lock.

        Yields:
            Nothing; the lock is held for the duration of the block.

        A lock left behind by a process that no longer exists is recovered
        automatically. On release, the lock file is removed only if it still
        names this process.

        Raises:
            ConflictError: If another live process holds the lock.

        """
        self._core.lock()
        try:
            yield
        finally:
            self._core.unlock()

    def begin(self, *, recorded_at: str | None = None) -> PendingAppend:
        """Start collecting records to append against the current head.

        The caller must hold :meth:`lock` until :meth:`PendingAppend.commit`.

        Args:
            recorded_at: The timestamp for the staged records; defaults to now.

        Returns:
            A :class:`PendingAppend` bound to the current head.

        """
        return PendingAppend(self._core.begin(recorded_at or self._now()))

    # -- evidence ---------------------------------------------------------

    def evidence_path(self, sha256: str) -> Path:
        """Return where the blob with a given digest is stored.

        Args:
            sha256: The lowercase hex SHA-256 digest.

        Returns:
            The blob path (which may not exist).

        """
        return self._core.evidence_path(sha256)

    def put_evidence(self, content: bytes) -> str:
        """Store an evidence blob by digest; storing the same bytes twice is a no-op.

        Args:
            content: The raw file content; a ``bytearray`` or ``memoryview`` works too.

        Returns:
            The SHA-256 digest of ``content``.

        Raises:
            IntegrityError: If a different blob already occupies the digest's path.
            BufferError: If ``content`` is a view with gaps.

        """
        if not isinstance(content, bytes):
            view = memoryview(content)
            if not view.contiguous:
                raise BufferError("evidence must be one contiguous block of bytes")
            content = bytes(view)
        return self._core.put_evidence(content)

    def read_evidence(self, sha256: str) -> bytes:
        """Read an evidence blob.

        Args:
            sha256: The blob digest.

        Returns:
            The blob content.

        Raises:
            NotFoundError: If no blob with that digest is stored.

        """
        return self._core.read_evidence(sha256)

    # -- the whole book ---------------------------------------------------

    def replay(self, *, at: str | None = None) -> _core.BookState:
        """Fold the log into state; :class:`~wealthbraid.book.state.BookState` wraps the result.

        Args:
            at: Stop after this record id, if given.

        Returns:
            The core's state.

        Raises:
            NotFoundError: If ``at`` is not a record in the log.
            IntegrityError: If a line is not a complete, valid record.

        """
        return self._core.state(at)

    def verify(self) -> tuple[int, str | None, list[tuple[str, str | None, str]]]:
        """Audit the log and the evidence; see :func:`~wealthbraid.book.verify.verify_book`.

        Returns:
            The number of records, the head record id, and the check, record and message of each problem.

        """
        return self._core.verify()

    # The caller must hold :meth:`lock` for the following.

    def propose(self, proposal: _core.Proposal, *, auto_apply: bool) -> str:
        """Store a proposal, and apply it when that is allowed.

        Args:
            proposal: The checked proposal.
            auto_apply: Whether changes that need no person may be applied at once.

        Returns:
            The operation id.

        """
        return self._core.propose(proposal, self._now(), auto_apply)

    def decide(self, operation_id: str, *, actor: str, verdict: str, note: str | None) -> None:
        """Approve or reject a pending operation.

        Args:
            operation_id: The operation id.
            actor: The deciding human.
            verdict: ``"approve"`` or ``"reject"``.
            note: An optional note.

        """
        self._core.decide(operation_id, self._now(), actor, verdict, note)

    def approve_many(self, operation_ids: Sequence[str], *, actor: str, note: str | None) -> list[str]:
        """Approve several pending operations, or none of them.

        Args:
            operation_ids: The operation ids.
            actor: The deciding human.
            note: An optional note.

        Returns:
            The approved operation ids, in proposal order.

        """
        return self._core.approve_many(list(operation_ids), self._now(), actor, note)

    def reject_obsolete(self, *, actor: str, note: str | None) -> list[str]:
        """Reject every pending operation that can no longer apply.

        Args:
            actor: The deciding human.
            note: An optional note.

        Returns:
            The rejected operation ids, in proposal order.

        """
        return self._core.reject_obsolete(self._now(), actor, note)

    def _now(self) -> str:
        return format_timestamp(self._clock())


class PendingAppend:
    """Records staged for a single atomic append to the log."""

    def __init__(self, core: _core.PendingAppend) -> None:
        """Wrap an append that the compiled core has started.

        Args:
            core: The core's pending append.

        """
        self._core = core
        self.records: list[Record] = []

    def add(self, kind: RecordKind, data: Mapping[str, Any], *, actor: str, operation: str | None = None) -> Record:
        """Stage a record; its identifier is available immediately.

        Args:
            kind: The record kind.
            data: The kind-specific payload.
            actor: The actor string.
            operation: The originating operation, if any.

        Returns:
            The staged :class:`Record`.

        """
        record = Record.from_core(self._core.add(kind.value, data, actor=actor, operation=operation))
        self.records.append(record)
        return record

    def commit(self) -> list[Record]:
        """Append every staged record in one write and ``fsync``.

        Returns:
            The records written.

        """
        self._core.commit()
        return list(self.records)
