"""Tests for the propose → decide → apply workflow and the approval policy."""

from __future__ import annotations

from decimal import Decimal

import pytest
from conftest import AGENT, HUMAN, StepClock, entry, open_accounts

from wealthbraid.book.book import Book
from wealthbraid.book.state import POLICY_ACTOR
from wealthbraid.engine.money import Commodity
from wealthbraid.errors import ConflictError, NotFoundError, PolicyError, ValidationError
from wealthbraid.services.review import review_queue
from wealthbraid.store.records import RecordKind

EUR = Commodity("EUR")


def _propose_entry(book: Book, actor: str = AGENT, **kwargs):
    data = kwargs.pop("data", entry("2026-02-10", ("Expenses:Food", "12.00"), ("Assets:Bank:Checking", "-12.00")))
    return book.propose(
        actor=actor,
        tool="entry.add",
        summary="lunch",
        changes=[{"kind": "entry", "data": data, "rationale": "receipt"}],
        reasoning="Card payment at a cafe.",
        confidence=0.7,
        **kwargs,
    )


def _checking(book: Book) -> Decimal:
    return book.state().ledger().balance("Assets:Bank:Checking").get(EUR)


def test_agent_proposal_waits_for_human_approval(funded_book):
    """A sensitive agent proposal is stored but does not touch balances until approved."""
    before = _checking(funded_book)
    operation = _propose_entry(funded_book)
    assert operation.status == "pending"
    assert operation.data.confidence == 0.7
    assert operation.record.actor == AGENT
    assert _checking(funded_book) == before

    decided = funded_book.decide(operation.id, actor=HUMAN, verdict="approve", note="looks right")
    assert decided.status == "applied"
    assert _checking(funded_book) == before - Decimal("12.00")
    (result_id,) = decided.results
    result = funded_book.state().by_id[result_id]
    assert result.kind is RecordKind.ENTRY
    assert result.operation == operation.id
    assert result.actor == AGENT
    assert decided.decision.actor == HUMAN
    assert decided.decision.data["note"] == "looks right"


def test_proposal_records_base_head(funded_book):
    """The operation remembers which head it was proposed against."""
    head = funded_book.state().head.id
    assert _propose_entry(funded_book).data.base == head


def test_staleness_counts_only_content_changes(funded_book):
    """Other proposals do not make an operation stale; applied changes do."""
    operation = _propose_entry(funded_book)
    other = _propose_entry(funded_book)
    assert funded_book.state().changed_since(operation) == []
    funded_book.decide(other.id, actor=HUMAN, verdict="reject")
    assert funded_book.state().changed_since(operation) == []
    applied = funded_book.decide(_propose_entry(funded_book).id, actor=HUMAN, verdict="approve")
    assert funded_book.state().changed_since(operation) == applied.results


@pytest.mark.parametrize("actor", [AGENT, "system:policy", "alice", "human:"])
def test_non_humans_cannot_approve(funded_book, actor):
    """Agents, reserved system actors, and malformed actors cannot approve."""
    operation = _propose_entry(funded_book)
    with pytest.raises(PolicyError):
        funded_book.decide(operation.id, actor=actor, verdict="approve")
    assert funded_book.state().operations[operation.id].status == "pending"


def test_agent_cannot_self_approve_at_proposal(funded_book):
    """Asking to approve on proposal is a policy error for agents and writes nothing."""
    count = len(funded_book.store.read_records())
    with pytest.raises(PolicyError):
        _propose_entry(funded_book, approve=True)
    assert len(funded_book.store.read_records()) == count


def test_non_sensitive_changes_are_auto_applied_by_policy(funded_book):
    """Notes do not change balances, so policy applies them and says so."""
    target = funded_book.state().sorted_entries()[0].id
    operation = funded_book.propose(
        actor=AGENT,
        tool="explain",
        summary="explain salary",
        changes=[{"kind": "note", "data": {"subjects": [target], "text": "Monthly salary.", "confidence": 0.9}}],
        reasoning="Payee is the employer.",
        confidence=0.9,
    )
    assert operation.status == "applied"
    assert operation.decision.actor == POLICY_ACTOR
    assert funded_book.state().notes[target] == operation.results


def test_auto_apply_can_be_disabled(book_root):
    """With auto-apply off, even notes wait for a human."""
    config = book_root / "wealthbraid.toml"
    config.write_text(config.read_text().replace("auto_apply_non_sensitive = true", "auto_apply_non_sensitive = false"))
    book = Book(book_root, clock=StepClock())
    open_accounts(book, "Assets:Cash")
    subject = book.state().head.id
    operation = book.propose(
        actor=AGENT,
        tool="explain",
        summary="s",
        changes=[{"kind": "note", "data": {"subjects": [subject], "text": "t"}}],
        reasoning="r",
        confidence=0.5,
    )
    assert operation.status == "pending"


def test_policy_never_auto_applies_mixed_operations(funded_book):
    """One sensitive change makes the whole operation need approval."""
    target = funded_book.state().sorted_entries()[0].id
    operation = funded_book.propose(
        actor=AGENT,
        tool="mixed",
        summary="s",
        changes=[
            {"kind": "note", "data": {"subjects": [target], "text": "t"}},
            {"kind": "entry", "data": entry("2026-02-11", ("Expenses:Food", "1"), ("Assets:Bank:Checking", "-1"))},
        ],
        reasoning="r",
        confidence=0.5,
    )
    assert operation.status == "pending"


def test_invalid_proposal_is_refused_and_writes_nothing(funded_book):
    """Unbalanced or ill-typed changes fail at proposal time."""
    count = len(funded_book.store.read_records())
    with pytest.raises(ValidationError, match="does not balance"):
        _propose_entry(
            funded_book, data=entry("2026-02-10", ("Expenses:Food", "12.00"), ("Assets:Bank:Checking", "-11.00"))
        )
    with pytest.raises(ValidationError, match="floats are not accepted"):
        _propose_entry(funded_book, data=entry("2026-02-10", ("Expenses:Food", 12.0), ("Assets:Bank:Checking", "-12")))
    with pytest.raises(ValidationError, match="account not opened"):
        _propose_entry(funded_book, data=entry("2026-02-10", ("Expenses:Travel", "1"), ("Assets:Bank:Checking", "-1")))
    with pytest.raises(ValidationError, match="confidence"):
        funded_book.propose(
            actor=AGENT,
            tool="t",
            summary="s",
            reasoning="r",
            confidence=1.5,
            changes=[
                {"kind": "entry", "data": entry("2026-02-10", ("Expenses:Food", "1"), ("Assets:Bank:Checking", "-1"))}
            ],
        )
    assert len(funded_book.store.read_records()) == count


def test_rejection_records_decision_only(funded_book):
    """A rejected operation keeps its proposal and decision but produces no records."""
    operation = _propose_entry(funded_book)
    rejected = funded_book.decide(operation.id, actor=HUMAN, verdict="reject", note="duplicate")
    assert rejected.status == "rejected"
    assert rejected.results == []
    with pytest.raises(ConflictError):
        funded_book.decide(operation.id, actor=HUMAN, verdict="approve")


def test_approval_revalidates_against_current_book(funded_book):
    """Two proposals voiding the same entry: after the first is applied, the second cannot be."""
    target = funded_book.state().sorted_entries()[1].id
    void = {"kind": "correction", "data": {"target": target, "reason": "duplicate charge"}}
    first = funded_book.propose(actor=AGENT, tool="c", summary="s", changes=[void], reasoning="r", confidence=0.8)
    second = funded_book.propose(actor=AGENT, tool="c", summary="s", changes=[void], reasoning="r", confidence=0.8)
    funded_book.decide(first.id, actor=HUMAN, verdict="approve")
    count = len(funded_book.store.read_records())
    with pytest.raises(ValidationError, match="no longer apply"):
        funded_book.decide(second.id, actor=HUMAN, verdict="approve")
    assert len(funded_book.store.read_records()) == count
    assert funded_book.state().operations[second.id].status == "pending"


def _void(book: Book, target: str, reason: str = "duplicate charge"):
    change = {"kind": "correction", "data": {"target": target, "reason": reason}}
    return book.propose(actor=AGENT, tool="c", summary="s", changes=[change], reasoning="r", confidence=0.8)


def test_correction_of_voided_target_is_reported_obsolete(funded_book):
    """Once a duplicate void is applied, the other void of the same entry is obsolete; others are not."""
    target = funded_book.state().sorted_entries()[1].id
    first, second = _void(funded_book, target), _void(funded_book, target, reason="other wording")
    unrelated = _propose_entry(funded_book)
    state = funded_book.state()
    assert state.obsolete_reasons(state.operations[second.id]) == []
    (void_id,) = funded_book.decide(first.id, actor=HUMAN, verdict="approve").results
    state = funded_book.state()
    assert state.obsolete_reasons(state.operations[second.id]) == [f"cannot correct {target}: voided by {void_id}"]
    assert state.obsolete_reasons(state.operations[unrelated.id]) == []
    queue = review_queue(state)
    assert queue["counts"]["obsolete_operations"] == 1
    assert {op["id"]: bool(op["obsolete"]) for op in queue["pending_operations"]} == {
        second.id: True,
        unrelated.id: False,
    }


def test_correction_of_superseded_target_is_obsolete(funded_book):
    """A correction aimed at a version another correction replaced names the replacement."""
    original = funded_book.state().sorted_entries()[1]
    fixed = entry("2026-02-03", ("Expenses:Food", "45.00"), ("Assets:Bank:Checking", "-45.00"))
    change = {"kind": "correction", "data": {"target": original.id, "reason": "amount", "replacement": fixed}}
    stale = _void(funded_book, original.id)
    applied = funded_book.propose(actor=AGENT, tool="c", summary="s", changes=[change], reasoning="r", confidence=0.8)
    (fixed_id,) = funded_book.decide(applied.id, actor=HUMAN, verdict="approve").results
    state = funded_book.state()
    assert state.obsolete_reasons(state.operations[stale.id]) == [
        f"stale correction: {original.id} was already superseded by {fixed_id}"
    ]


def test_correction_of_record_produced_in_same_operation_is_not_obsolete(funded_book):
    """A "$N" target names a record the operation itself produces, so it is never reported."""
    operation = funded_book.propose(
        actor=AGENT,
        tool="c",
        summary="s",
        changes=[
            {"kind": "entry", "data": entry("2026-02-10", ("Expenses:Food", "1"), ("Assets:Bank:Checking", "-1"))},
            {"kind": "correction", "data": {"target": "$0", "reason": "undo"}},
        ],
        reasoning="r",
        confidence=0.8,
    )
    state = funded_book.state()
    assert state.obsolete_reasons(state.operations[operation.id]) == []


def test_reject_obsolete_rejects_only_obsolete_operations_in_one_append(funded_book):
    """Every obsolete proposal is rejected with its reason; live ones stay pending; agents cannot do it."""
    target = funded_book.state().sorted_entries()[1].id
    first, second, third = (_void(funded_book, target) for _ in range(3))
    unrelated = _propose_entry(funded_book)
    funded_book.decide(first.id, actor=HUMAN, verdict="approve")
    with pytest.raises(PolicyError):
        funded_book.reject_obsolete(actor=AGENT)
    count = len(funded_book.store.read_records())
    assert funded_book.reject_obsolete(actor=HUMAN, note="cleanup") == [second.id, third.id]
    records = funded_book.store.read_records()
    assert [r.kind for r in records[count:]] == [RecordKind.DECISION, RecordKind.DECISION]
    assert len({r.recorded_at for r in records[count:]}) == 1
    state = funded_book.state()
    for operation_id in (second.id, third.id):
        decision = state.operations[operation_id].decision
        assert state.operations[operation_id].status == "rejected"
        assert decision.actor == HUMAN
        assert decision.data["note"].startswith(f"cleanup (obsolete: cannot correct {target}: voided by ")
    assert state.operations[unrelated.id].status == "pending"
    assert state.issues == []
    assert funded_book.reject_obsolete(actor=HUMAN) == []
    assert len(funded_book.store.read_records()) == count + 2


def test_approve_many_approves_in_proposal_order_in_one_append(funded_book):
    """Every listed proposal is applied, in proposal order, by the human, with the shared note."""
    first = _propose_entry(funded_book)
    second = _propose_entry(
        funded_book, data=entry("2026-02-11", ("Expenses:Food", "3.00"), ("Assets:Bank:Checking", "-3.00"))
    )
    untouched = _propose_entry(funded_book)
    before = _checking(funded_book)
    with pytest.raises(PolicyError):
        funded_book.approve_many([first.id], actor=AGENT)
    count = len(funded_book.store.read_records())
    assert funded_book.approve_many([second.id, first.id, second.id], actor=HUMAN, note="batch") == [
        first.id,
        second.id,
    ]
    records = funded_book.store.read_records()[count:]
    assert [r.kind for r in records] == [
        RecordKind.DECISION, RecordKind.ENTRY, RecordKind.APPLIED,
        RecordKind.DECISION, RecordKind.ENTRY, RecordKind.APPLIED,
    ]  # fmt: skip
    assert [r.data["operation"] for r in records if r.kind == RecordKind.DECISION] == [first.id, second.id]
    assert len({r.recorded_at for r in records}) == 1
    state = funded_book.state()
    for operation_id in (first.id, second.id):
        assert state.operations[operation_id].status == "applied"
        assert state.operations[operation_id].decision.actor == HUMAN
        assert state.operations[operation_id].decision.data["note"] == "batch"
    assert state.operations[untouched.id].status == "pending"
    assert _checking(funded_book) == before - Decimal("15.00")
    assert state.issues == []
    assert funded_book.approve_many([], actor=HUMAN) == []


def test_approve_many_writes_nothing_when_one_proposal_fails(funded_book):
    """Two voids of one entry each apply alone, but not together: the batch names the second and writes nothing."""
    target = funded_book.state().sorted_entries()[1].id
    first, second = _void(funded_book, target), _void(funded_book, target)
    live = _propose_entry(funded_book)
    count = len(funded_book.store.read_records())
    with pytest.raises(
        ValidationError, match=rf"cannot approve {second.id} \(s\); nothing was approved: cannot correct"
    ):
        funded_book.approve_many([live.id, first.id, second.id], actor=HUMAN)
    assert len(funded_book.store.read_records()) == count
    assert {op.status for op in funded_book.state().operations.values() if op.id in (first.id, second.id, live.id)} == {
        "pending"
    }


def test_approve_many_refuses_unknown_or_decided_operations(funded_book):
    """A missing or already-decided operation refuses the whole batch."""
    live, decided = _propose_entry(funded_book), _propose_entry(funded_book)
    funded_book.decide(decided.id, actor=HUMAN, verdict="reject")
    count = len(funded_book.store.read_records())
    with pytest.raises(ConflictError, match="already rejected"):
        funded_book.approve_many([live.id, decided.id], actor=HUMAN)
    with pytest.raises(NotFoundError):
        funded_book.approve_many([live.id, "opr_missing"], actor=HUMAN)
    assert len(funded_book.store.read_records()) == count
    assert funded_book.state().operations[live.id].status == "pending"


def test_change_references_resolve_to_produced_ids(funded_book):
    """ "$0" in a later change becomes the id of the record produced by change 0."""
    digest = funded_book.store.put_evidence(b"receipt")
    operation = funded_book.propose(
        actor=AGENT,
        tool="receipt",
        summary="s",
        changes=[
            {"kind": "evidence", "data": {"sha256": digest, "filename": "r.txt", "size": 7}},
            {"kind": "note", "data": {"subjects": ["$0"], "text": "Receipt for lunch."}},
        ],
        reasoning="r",
        confidence=1.0,
    )
    evidence_id, note_id = operation.results
    state = funded_book.state()
    assert evidence_id.startswith("evd_")
    assert state.by_id[note_id].data["subjects"] == [evidence_id]


def test_add_evidence_is_idempotent(book):
    """The same document added twice yields one evidence record."""
    first, operation = book.add_evidence(b"a,b\n1,2\n", filename="s.csv", actor=AGENT, source="Bank")
    again, none = book.add_evidence(b"a,b\n1,2\n", filename="other.csv", actor=AGENT)
    assert first == again
    assert operation.status == "applied"
    assert none is None
    assert book.state().evidence[first].media_type == "text/csv"


def test_state_at_reproduces_history(funded_book):
    """Projecting up to an earlier record reproduces the balances seen then."""
    head_before = funded_book.state().head.id
    balance_before = _checking(funded_book)
    operation = _propose_entry(funded_book, actor=HUMAN, approve=True)
    assert operation.status == "applied"
    assert funded_book.state(at=head_before).ledger().balance("Assets:Bank:Checking").get(EUR) == balance_before
