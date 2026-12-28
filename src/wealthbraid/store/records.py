"""Record envelopes, canonical JSON, and content-derived identifiers.

Every fact in a book is a :class:`Record`: an immutable envelope carrying a
kind, the actor who caused it, the operation it belongs to (if any), and a
kind-specific ``data`` payload. Records form a single hash chain: each record's
``prev`` is the identifier of the record before it, and its ``id`` is derived
from the SHA-256 digest of its canonical JSON form (everything except ``id``).
Rewriting or reordering any earlier record therefore changes every later
identifier, which :func:`wealthbraid.book.verify.verify_book` detects.
"""

from __future__ import annotations

import enum
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from wealthbraid import _core

SCHEMA_VERSION = 1


class RecordKind(enum.Enum):
    """The kinds of record a book can contain.

    The enum value is the stable string stored on disk.
    """

    ACCOUNT_OPEN = "account.open"
    ACCOUNT_CLOSE = "account.close"
    EVIDENCE = "evidence"
    LINE = "line"
    ENTRY = "entry"
    CORRECTION = "correction"
    PRICE = "price"
    RECONCILIATION = "reconciliation"
    NOTE = "note"
    OPERATION = "operation"
    DECISION = "decision"
    APPLIED = "applied"

    @property
    def prefix(self) -> str:
        """Return the identifier prefix for this kind.

        Returns:
            A three-letter prefix such as ``"ent"``.

        """
        return _core.kind_prefix(self.value)


def canonical_json(value: Any) -> str:
    """Serialise a JSON-compatible value canonically.

    Keys are sorted, separators carry no whitespace, and non-ASCII text is kept
    verbatim, so equal values always produce byte-identical output.

    Args:
        value: A JSON-compatible value (no floats should appear in records).

    Returns:
        The canonical JSON text.

    """
    return _core.canonical_json(value)


def compute_id(kind: RecordKind, body: Mapping[str, Any]) -> str:
    """Derive a record identifier from its kind and envelope body.

    Args:
        kind: The record kind, which supplies the prefix.
        body: The envelope without its ``id`` field.

    Returns:
        An identifier such as ``"ent_3f2a…"``.

    """
    return _core.record_id(kind.prefix, body)


@dataclass(frozen=True)
class Record:
    """An immutable, content-addressed record in a book's log.

    Attributes:
        id: The content-derived identifier.
        seq: The 1-based position of the record in the log.
        prev: The identifier of the previous record, or ``None`` for the first.
        kind: The record kind.
        recorded_at: UTC timestamp (ISO-8601, seconds precision) of the write.
        actor: Who caused the record, e.g. ``"human:alice"`` or ``"agent:claude"``.
        operation: The operation this record resulted from, if any.
        data: The kind-specific payload.
        v: The record schema version.

    """

    id: str
    seq: int
    prev: str | None
    kind: RecordKind
    recorded_at: str
    actor: str
    operation: str | None
    data: Mapping[str, Any] = field(default_factory=dict)
    v: int = SCHEMA_VERSION

    def body(self) -> dict[str, Any]:
        """Return the hashed envelope: every field except ``id``.

        Returns:
            A JSON-compatible dictionary.

        """
        return {
            "v": self.v,
            "seq": self.seq,
            "prev": self.prev,
            "kind": self.kind.value,
            "recorded_at": self.recorded_at,
            "actor": self.actor,
            "operation": self.operation,
            "data": self.data,
        }

    def to_json(self) -> dict[str, Any]:
        """Return the full on-disk representation, ``id`` first.

        Returns:
            A JSON-compatible dictionary.

        """
        return {"id": self.id, **self.body()}

    def to_line(self) -> str:
        """Serialise the record as one canonical JSON line (without newline).

        Returns:
            The canonical JSON text.

        """
        return canonical_json(self.to_json())

    def expected_id(self) -> str:
        """Recompute the identifier this record's content implies.

        Returns:
            The identifier derived from :meth:`body`.

        """
        return compute_id(self.kind, self.body())

    @classmethod
    def create(  # noqa: PLR0913 - keyword-only envelope fields
        cls,
        *,
        seq: int,
        prev: str | None,
        kind: RecordKind,
        recorded_at: str,
        actor: str,
        operation: str | None,
        data: Mapping[str, Any],
    ) -> Record:
        """Build a record and derive its identifier.

        Args:
            seq: The log position.
            prev: The previous record's identifier.
            kind: The record kind.
            recorded_at: The UTC write timestamp.
            actor: The actor string.
            operation: The originating operation, if any.
            data: The kind-specific payload.

        Returns:
            The new :class:`Record`.

        """
        return cls.from_core(
            _core.create_record(
                seq=seq,
                prev=prev,
                kind=kind.value,
                recorded_at=recorded_at,
                actor=actor,
                operation=operation,
                data=data,
            )
        )

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> Record:
        """Parse a record from its on-disk representation.

        Args:
            raw: The decoded JSON object.

        Returns:
            The parsed :class:`Record` (its identifier is not verified here).

        Raises:
            ValueError: If this is no mapping, a field is missing or has the wrong type, or the kind is unknown.

        """
        if not isinstance(raw, Mapping):
            # Callers catch one class for every malformed record.
            raise ValueError(f"Malformed record: a mapping is needed, not {type(raw).__name__}")  # noqa: TRY004
        return cls.from_core(_core.parse_record(dict(raw)))

    @classmethod
    def from_core(cls, fields: _core.RecordFields) -> Record:
        """Wrap a record that the compiled core returned.

        Args:
            fields: The fields, in the order of this class.

        Returns:
            The :class:`Record`.

        """
        record_id, seq, prev, kind, recorded_at, actor, operation, data, v = fields
        return cls(record_id, seq, prev, RecordKind(kind), recorded_at, actor, operation, data, v)

    def to_core(self) -> _core.RecordFields:
        """Return the fields as the compiled core takes them.

        Returns:
            The fields, in the order of this class.

        """
        return (
            self.id,
            self.seq,
            self.prev,
            self.kind.value,
            self.recorded_at,
            self.actor,
            self.operation,
            self.data,
            self.v,
        )
