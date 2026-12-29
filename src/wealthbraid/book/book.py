"""The :class:`Book` facade: the only way records enter a book.

Every mutation is an *operation*. An operation records who proposed it, the
inputs and evidence it used, a reasoning summary, a confidence, and the exact
records it would add. A proposal is validated against the current book before it
is stored, so an agent learns immediately whether its changes could apply.

An operation's changes are written only after a decision:

* a human approves or rejects it (``decide``), or
* policy auto-approves it, which is allowed only when every change is
  non-sensitive (evidence, notes) and the book allows it.

Approval re-validates against the book as it is *now*; if the book moved on and
the changes no longer apply, nothing is written. Agents can never approve.

The rules are in the compiled core; this module is its Python interface.
"""

from __future__ import annotations

import datetime as dt
import mimetypes
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from wealthbraid import _core
from wealthbraid.book.config import BookConfig, find_book, load_config
from wealthbraid.book.schema import EvidenceData, dump_data, operation_json
from wealthbraid.book.state import BookState, OperationState
from wealthbraid.errors import ConflictError
from wealthbraid.store.store import RecordStore, utc_now


def check_actor(actor: str) -> str:
    """Validate a caller-supplied actor string.

    Args:
        actor: The actor, ``human:<name>`` or ``agent:<name>``.

    Returns:
        The actor unchanged.

    Raises:
        PolicyError: If the actor is malformed or claims a reserved ``system:`` identity.

    """
    _core.check_actor(actor)
    return actor


def _documents(operation: OperationState) -> set[str]:
    """The digests of the documents that an operation proposes."""
    return {change.data["sha256"] for change in operation.data.changes if change.kind == "evidence"}


class Book:
    """A wealthbraid book on disk."""

    def __init__(self, root: Path, *, clock: Callable[[], dt.datetime] = utc_now) -> None:
        """Open a book directory.

        Args:
            root: The book directory (must contain ``wealthbraid.toml``).
            clock: Source of write timestamps; injectable for deterministic tests.

        """
        self.root = Path(root)
        self.config: BookConfig = load_config(self.root)
        self.store = RecordStore(self.root, clock=clock)

    @classmethod
    def discover(cls, explicit: Path | None = None, **kwargs: Any) -> Book:
        """Open the book found by :func:`~wealthbraid.book.config.find_book`.

        Args:
            explicit: An explicit book path, if given.
            **kwargs: Passed to :class:`Book`.

        Returns:
            The opened book.

        """
        return cls(find_book(explicit=explicit), **kwargs)

    # -- reading ------------------------------------------------------------

    def state(self, *, at: str | None = None) -> BookState:
        """Project the book's records into state.

        Args:
            at: Stop after this record id, reproducing the book as it was then.

        Returns:
            The :class:`BookState`.

        Raises:
            NotFoundError: If ``at`` is not a record in the book.

        """
        return BookState(self.store.replay(at=at))

    # -- operations ---------------------------------------------------------

    def propose(  # noqa: PLR0913 - keyword-only; mirrors the operation record's fields
        self,
        *,
        actor: str,
        tool: str,
        summary: str,
        changes: Sequence[Mapping[str, Any]],
        reasoning: str,
        confidence: float,
        evidence: Sequence[str] = (),
        inputs: Mapping[str, Any] | None = None,
        approve: bool = False,
        note: str | None = None,
    ) -> OperationState:
        """Record an operation, applying it at once when allowed.

        Args:
            actor: The proposer (``human:<name>`` or ``agent:<name>``).
            tool: The operation name, e.g. ``"categorize"``.
            summary: A one-line description of the proposal.
            changes: Proposed records as ``{"kind", "data", "rationale"?}`` mappings.
            reasoning: Why these changes are proposed.
            confidence: The proposer's confidence in ``[0, 1]``.
            evidence: Evidence record ids supporting the proposal.
            inputs: The parameters and settings the operation used.
            approve: Approve immediately; only a human proposer may do this.
            note: The approval note, when ``approve`` is set.

        Returns:
            The stored operation with its resulting status.

        Raises:
            PolicyError: If a non-human asks to approve.
            ValidationError: If the proposal is malformed or its changes cannot apply.

        """
        payload = {
            "tool": tool,
            "summary": summary,
            "inputs": dict(inputs or {}),
            "evidence": list(evidence),
            "reasoning": reasoning,
            "confidence": confidence,
            "changes": list(changes),
        }
        proposal = _core.Proposal(actor, operation_json(payload), approve, note)
        with self.store.lock():
            operation_id = self.store.propose(proposal, auto_apply=self.config.auto_apply)
        return self.state().operations[operation_id]

    def decide(self, operation_id: str, *, actor: str, verdict: str, note: str | None = None) -> OperationState:
        """Approve or reject a pending operation.

        Args:
            operation_id: The operation id.
            actor: The deciding human.
            verdict: ``"approve"`` or ``"reject"``.
            note: An optional note explaining the decision.

        Returns:
            The operation with its new status.

        Raises:
            PolicyError: If the actor is not a human.
            NotFoundError: If the operation does not exist.
            ConflictError: If the operation was already decided.
            ValidationError: If approved changes no longer apply to the book.

        """
        with self.store.lock():
            self.store.decide(operation_id, actor=actor, verdict=verdict, note=note)
        return self.state().operations[operation_id]

    def approve_many(self, operation_ids: Sequence[str], *, actor: str, note: str | None = None) -> list[str]:
        """Approve several pending operations together, or none of them.

        The operations are approved in proposal order, each checked against the
        book as the earlier ones leave it, so two proposals that make the same
        change cannot both pass. If any one fails, nothing is written. All
        decisions are written in one append.

        Args:
            operation_ids: The operations to approve; duplicates are ignored.
            actor: The deciding human.
            note: An optional note recorded on every decision.

        Returns:
            The ids of the approved operations, in proposal order.

        Raises:
            PolicyError: If the actor is not a human.
            NotFoundError: If an operation does not exist.
            ConflictError: If an operation was already decided.
            ValidationError: If an operation no longer applies to the book.

        """
        with self.store.lock():
            return self.store.approve_many(operation_ids, actor=actor, note=note)

    def reject_obsolete(self, *, actor: str, note: str | None = None) -> list[str]:
        """Reject every pending operation that can no longer apply.

        An operation is obsolete when :meth:`BookState.obsolete_reasons` finds a
        reason, for example a correction whose target another operation already
        voided. All rejections are written in one append; each decision note
        records the reasons.

        Args:
            actor: The deciding human.
            note: An optional note, recorded before the reasons.

        Returns:
            The ids of the rejected operations, in proposal order.

        Raises:
            PolicyError: If the actor is not a human.

        """
        with self.store.lock():
            return self.store.reject_obsolete(actor=actor, note=note)

    def leftover_documents(self, operations: Iterable[OperationState], state: BookState | None = None) -> list[Path]:
        """Find the files that rejected operations left behind.

        A proposal stores its documents before anyone decides on it, and a
        rejection deletes nothing.

        Args:
            operations: The operations to look at; only rejected ones count.
            state: The book state; read from the book when omitted.

        Returns:
            Sorted paths of stored documents that neither an evidence record nor
            a pending proposal needs.

        """
        rejected = {digest for op in operations if op.status == "rejected" for digest in _documents(op)}
        if not rejected:
            return []
        state = state or self.state()
        rejected -= set(state.evidence_by_sha)
        for operation in state.operations.values():
            if operation.status == "pending":
                rejected -= _documents(operation)
        return sorted(path for path in map(self.store.evidence_path, rejected) if path.is_file())

    def add_evidence(
        self,
        content: bytes,
        *,
        filename: str,
        actor: str,
        source: str | None = None,
        description: str | None = None,
    ) -> tuple[str, OperationState | None]:
        """Store a source document and record it as evidence.

        Adding identical bytes again returns the existing evidence record.

        Args:
            content: The document bytes.
            filename: The original file name.
            actor: Who is adding the document.
            source: Where it came from, e.g. a bank name.
            description: A free-text description.

        Returns:
            The evidence record id and the operation that created it (``None`` if it already existed).

        Raises:
            ConflictError: If the book requires approval even for evidence.

        """
        check_actor(actor)
        data = self.store_document(content, filename=filename, source=source, description=description)
        existing = self.state().evidence_by_sha.get(data.sha256)
        if existing is not None:
            return existing, None
        operation = self.record_documents([data], actor=actor)
        if operation.status != "applied":
            raise ConflictError(
                f"evidence operation {operation.id} awaits approval; approve it before citing the evidence"
            )
        return operation.results[0], operation

    def store_document(
        self, content: bytes, *, filename: str, source: str | None = None, description: str | None = None
    ) -> EvidenceData:
        """Store the bytes of a document, without recording it yet.

        Args:
            content: The document bytes.
            filename: The original file name.
            source: Where it came from, e.g. a bank name.
            description: A free-text description.

        Returns:
            What :meth:`record_documents` needs.

        """
        return EvidenceData(
            sha256=self.store.put_evidence(content),
            filename=Path(filename).name,
            media_type=mimetypes.guess_type(filename)[0] or "application/octet-stream",
            size=len(content),
            source=source,
            description=description,
        )

    def record_documents(self, documents: Sequence[EvidenceData], *, actor: str) -> OperationState:
        """Propose evidence records for stored documents, all in one operation.

        Args:
            documents: Documents from :meth:`store_document` that the book has no record of.
            actor: Who is adding them.

        Returns:
            The operation, which is applied unless the book requires approval even for evidence.

        """
        names = [document.filename for document in documents]
        one = len(names) == 1
        return self.propose(
            actor=actor,
            tool="evidence.add",
            summary=f"Add evidence {names[0]}" if one else f"Add {len(names)} documents as evidence",
            changes=[{"kind": "evidence", "data": dump_data(document)} for document in documents],
            reasoning=f"Store the source document{'' if one else 's'} so later records can cite {'it' if one else 'them'}.",
            confidence=1.0,
            inputs={"filename": names[0]} if one else {"filenames": names},
        )
