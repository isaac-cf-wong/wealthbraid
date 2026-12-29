"""Web UI tests: pages render, approvals are recorded as the configured human, and writes are protected."""

from __future__ import annotations

import re

import pytest
from conftest import AGENT, client_for, entry

from wealthbraid.web.app import create_app

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def client(funded_book):
    return client_for(create_app(funded_book, port=8765), base_url=BASE, client=("127.0.0.1", 50000))


def _token(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def _pending(book):
    return book.propose(
        actor=AGENT,
        tool="categorize",
        summary="Lunch at cafe",
        reasoning="Card payment near office.",
        confidence=0.4,
        changes=[
            {
                "kind": "entry",
                "data": entry("2026-02-10", ("Expenses:Food", "12.00"), ("Assets:Bank:Checking", "-12.00")),
            }
        ],
    )


@pytest.mark.parametrize(
    "path", ["/", "/review", "/operations", "/lines", "/reconciliations", "/entries", "/reports", "/verify"]
)
def test_pages_render(client, path):
    response = client.get(path)
    assert response.status_code == 200
    assert "wealthbraid" in response.text
    assert "default-src 'self'" in response.headers["content-security-policy"]


def test_review_shows_reasoning_confidence_and_approves_as_configured_human(client, funded_book):
    operation = _pending(funded_book)
    page = client.get("/review")
    assert "Card payment near office." in page.text
    assert "agent:claude" in page.text
    assert 'value="0.4"' in page.text

    response = client.post(
        f"/operations/{operation.id}/decide",
        data={"verdict": "approve", "note": "fine", "csrf": _token(page.text)},
        headers={"origin": BASE, "hx-request": "true"},
    )
    assert response.status_code == 200
    assert "applied" in response.text
    decided = funded_book.state().operations[operation.id]
    assert decided.status == "applied"
    assert decided.decision.actor == "human:alice"


def test_review_flags_obsolete_proposals_and_rejects_them_in_bulk(client, funded_book):
    target = funded_book.state().sorted_entries()[1].id
    void = {"kind": "correction", "data": {"target": target, "reason": "duplicate"}}
    first, second = (
        funded_book.propose(actor=AGENT, tool="c", summary="s", changes=[void], reasoning="r", confidence=0.8)
        for _ in range(2)
    )
    live = _pending(funded_book)
    funded_book.decide(first.id, actor="human:alice", verdict="approve")

    page = client.get("/review")
    assert "Reject all 1 obsolete" in page.text
    assert f"Can no longer apply: cannot correct {target}: voided by" in page.text
    obsolete_card = page.text.split(f'id="op-{second.id}"')[1].split("</article>")[0]
    live_card = page.text.split(f'id="op-{live.id}"')[1].split("</article>")[0]
    assert 'value="approve"' not in obsolete_card
    assert 'value="approve"' in live_card

    refused = client.post("/review/reject-obsolete", data={"csrf": "wrong"}, headers={"origin": BASE})
    assert refused.status_code == 403
    assert funded_book.state().operations[second.id].status == "pending"

    response = client.post(
        "/review/reject-obsolete", data={"csrf": _token(page.text)}, headers={"origin": BASE}, follow_redirects=False
    )
    assert response.status_code == 303
    state = funded_book.state()
    assert state.operations[second.id].status == "rejected"
    assert state.operations[second.id].decision.actor == "human:alice"
    assert state.operations[live.id].status == "pending"
    assert "obsolete" not in client.get("/review").text


def _ids(html: str) -> list[str]:
    return re.findall(r'name="operation" value="([^"]+)"', html)


def test_review_approves_all_listed_proposals_but_not_later_ones(client, funded_book):
    target = funded_book.state().sorted_entries()[1].id
    void = {"kind": "correction", "data": {"target": target, "reason": "duplicate"}}
    first, stale = (
        funded_book.propose(actor=AGENT, tool="c", summary="s", changes=[void], reasoning="r", confidence=0.8)
        for _ in range(2)
    )
    funded_book.decide(first.id, actor="human:alice", verdict="approve")
    shown = [_pending(funded_book), _pending(funded_book)]

    page = client.get("/review")
    assert "Approve all 2" in page.text
    assert _ids(page.text) == [op.id for op in shown]
    late = _pending(funded_book)

    refused = client.post(
        "/review/approve-all", data={"csrf": "wrong", "operation": _ids(page.text)}, headers={"origin": BASE}
    )
    assert refused.status_code == 403
    assert funded_book.state().operations[shown[0].id].status == "pending"

    response = client.post(
        "/review/approve-all",
        data={"csrf": _token(page.text), "operation": _ids(page.text), "note": " ok "},
        headers={"origin": BASE},
        follow_redirects=False,
    )
    assert response.status_code == 303
    state = funded_book.state()
    for op in shown:
        assert state.operations[op.id].status == "applied"
        assert state.operations[op.id].decision.actor == "human:alice"
        assert state.operations[op.id].decision.data["note"] == "ok"
    assert state.operations[late.id].status == "pending"
    assert state.operations[stale.id].status == "pending"
    assert "Approve all" not in client.get("/review").text


def test_review_approve_all_reports_failure_and_approves_nothing(client, funded_book):
    target = funded_book.state().sorted_entries()[1].id
    void = {"kind": "correction", "data": {"target": target, "reason": "duplicate"}}
    first, second = (
        funded_book.propose(actor=AGENT, tool="c", summary="s", changes=[void], reasoning="r", confidence=0.8)
        for _ in range(2)
    )
    page = client.get("/review")
    assert _ids(page.text) == [first.id, second.id]
    response = client.post(
        "/review/approve-all",
        data={"csrf": _token(page.text), "operation": _ids(page.text)},
        headers={"origin": BASE},
    )
    assert response.status_code == 409
    assert f"cannot approve {second.id} (s); nothing was approved" in response.text
    state = funded_book.state()
    assert state.operations[first.id].status == "pending"
    assert state.operations[second.id].status == "pending"


def test_write_without_token_or_from_other_origin_is_refused(client, funded_book):
    operation = _pending(funded_book)
    token = _token(client.get("/review").text)
    assert (
        client.post(f"/operations/{operation.id}/decide", data={"verdict": "approve", "csrf": "wrong"}).status_code
        == 403
    )
    cross = client.post(
        f"/operations/{operation.id}/decide",
        data={"verdict": "approve", "csrf": token},
        headers={"origin": "http://evil.example"},
    )
    assert cross.status_code == 403
    assert funded_book.state().operations[operation.id].status == "pending"


def test_non_loopback_host_header_is_refused(funded_book):
    rebinding = client_for(create_app(funded_book), base_url="http://attacker.example", client=("127.0.0.1", 50000))
    assert rebinding.get("/").status_code == 400


def test_trace_and_evidence_download(client, funded_book):
    evidence_id, _ = funded_book.add_evidence(b"<script>alert(1)</script>", filename="x.html", actor=AGENT)
    response = client.get(f"/evidence/{evidence_id}")
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["content-disposition"].startswith("attachment")
    entry_id = funded_book.state().sorted_entries()[0].id
    page = client.get(f"/trace/{entry_id}")
    assert page.status_code == 200
    assert "Proposed by" in page.text
    assert client.get("/trace/ent_missing").status_code == 404


def test_categorize_line_from_ui(client, funded_book):
    evidence_id, _ = funded_book.add_evidence(b"csv", filename="s.csv", actor=AGENT)
    lines = funded_book.propose(
        actor=AGENT,
        tool="import",
        summary="s",
        reasoning="r",
        confidence=1.0,
        changes=[
            {
                "kind": "line",
                "data": {
                    "evidence": evidence_id,
                    "account": "Assets:Bank:Checking",
                    "date": "2026-02-05",
                    "amount": "-7.00",
                    "commodity": "EUR",
                    "description": "BAKERY",
                    "fingerprint": "f",
                    "row": 2,
                },
            }
        ],
    )
    funded_book.decide(lines.id, actor="human:alice", verdict="approve")
    page = client.get("/lines")
    assert "BAKERY" in page.text
    line_id = funded_book.state().unmatched_lines()[0]
    response = client.post(
        f"/lines/{line_id}/categorize",
        data={"account": "Expenses:Food", "csrf": _token(page.text)},
        headers={"origin": BASE},
        follow_redirects=False,
    )
    assert response.status_code == 303
    state = funded_book.state()
    assert state.unmatched_lines() == []
    matched = state.entries[state.line_matches[line_id]]
    assert state.operations[state.by_id[matched.id].operation].decision.actor == "human:alice"


def test_a_rejection_names_the_document_that_it_left(client, funded_book):
    digest = funded_book.store.put_evidence(b"x")
    document = {"sha256": digest, "filename": "x.txt", "media_type": "text/plain", "size": 1}
    account = {"kind": "account.open", "data": {"account": "Assets:New", "date": "2026-01-01"}}
    operation = funded_book.propose(
        actor=AGENT,
        tool="t",
        summary="s",
        changes=[{"kind": "evidence", "data": document}, account],
        reasoning="r",
        confidence=0.5,
    )
    path = str(funded_book.store.evidence_path(digest))
    page = client.get("/review").text
    assert path not in page
    card = client.post(
        f"/operations/{operation.id}/decide",
        data={"verdict": "reject", "note": "", "csrf": _token(page)},
        headers={"origin": BASE, "hx-request": "true"},
    ).text
    assert "rejected by" in card
    for shown in (card, client.get(f"/operations/{operation.id}").text):
        assert f"<code>{path}</code>" in shown


def test_a_rejection_in_bulk_names_every_document_that_it_left(client, funded_book):
    target = funded_book.state().sorted_entries()[1].id
    void = {"kind": "correction", "data": {"target": target, "reason": "duplicate"}}
    paths = []
    for name in (b"one", b"two"):
        digest = funded_book.store.put_evidence(name)
        document = {"sha256": digest, "filename": "x.txt", "media_type": "text/plain", "size": 3}
        funded_book.propose(
            actor=AGENT,
            tool="t",
            summary="s",
            changes=[void, {"kind": "evidence", "data": document}],
            reasoning="r",
            confidence=0.5,
        )
        paths.append(str(funded_book.store.evidence_path(digest)))
    funded_book.propose(
        actor="human:alice", tool="t", summary="s", changes=[void], reasoning="r", confidence=1.0, approve=True
    )
    page = client.get("/review").text
    response = client.post("/review/reject-obsolete", data={"csrf": _token(page)}, headers={"origin": BASE})
    for path in paths:
        assert path not in page
        assert f"<code>{path}</code>" in response.text
    assert "obsolete" not in response.text
