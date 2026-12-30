"""The frame every page shares: navigation, counts, identity, and assets that the CSP allows."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from conftest import AGENT, HUMAN, client_for, entry

from wealthbraid.web.app import create_app

BASE = "http://127.0.0.1:8765"
TEMPLATES = sorted((Path(__file__).parents[2] / "src" / "wealthbraid" / "web" / "templates").glob("*.html"))
NAVIGATION = {
    "/": "Overview",
    "/review": "Review",
    "/lines": "Unmatched",
    "/reconciliations": "Reconciliations",
    "/entries": "Ledger",
    "/reports": "Reports",
    "/operations": "History",
    "/verify": "Verify",
}


class _Navigation(HTMLParser):
    """Collect the links of the main navigation: address, whether it is current, and its text."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.links: list[dict] = []
        self._inside = self._in_link = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        named = dict(attrs)
        if tag == "nav" and named.get("aria-label") == "Main":
            self._inside = True
        elif tag == "a" and self._inside:
            self._in_link = True
            self.links.append({"href": named["href"], "current": named.get("aria-current") == "page", "text": []})

    def handle_endtag(self, tag):
        if tag == "nav":
            self._inside = False
        elif tag == "a":
            self._in_link = False

    def handle_data(self, data):
        if self._in_link and data.strip():
            self.links[-1]["text"].append(data.strip())


def _get(book, path):
    return client_for(create_app(book, port=8765), base_url=BASE, raise_server_exceptions=False).get(path)


@pytest.fixture
def waiting_book(funded_book):
    """A book with two pending proposals and one unmatched line."""
    book = funded_book
    evidence_id, _ = book.add_evidence(b"x", filename="s.csv", actor=AGENT, source="bank", description="d")
    line = {
        "evidence": evidence_id,
        "account": "Assets:Bank:Checking",
        "date": "2026-02-05",
        "amount": "-7.00",
        "commodity": "EUR",
        "description": "shop",
        "fingerprint": "f",
        "row": 2,
    }
    common = {"tool": "t", "reasoning": "r", "confidence": 0.5}
    book.propose(
        actor=HUMAN,
        summary="line",
        evidence=[evidence_id],
        changes=[{"kind": "line", "data": line}],
        approve=True,
        **common,
    )
    for day in ("2026-02-06", "2026-02-07"):
        change = {"kind": "entry", "data": entry(day, ("Expenses:Food", "1"), ("Assets:Bank:Checking", "-1"))}
        book.propose(actor=AGENT, summary=day, changes=[change], **common)
    return book


@pytest.mark.parametrize("path", NAVIGATION)
def test_every_page_has_the_navigation_and_marks_itself(funded_book, path):
    response = _get(funded_book, path)
    links = _Navigation(response.text).links
    assert response.status_code == 200
    assert {link["href"]: link["text"][0] for link in links} == NAVIGATION
    assert [link["href"] for link in links if link["current"]] == [path]
    assert f"<code>{HUMAN}</code>" in response.text
    assert len(re.findall(r"<h1\b", response.text)) == 1


def test_a_single_operation_belongs_to_the_history(funded_book):
    operation_id = next(iter(funded_book.state().operations))
    links = _Navigation(_get(funded_book, f"/operations/{operation_id}").text).links
    assert [link["href"] for link in links if link["current"]] == ["/operations"]


@pytest.mark.parametrize(("path", "status"), [("/trace/{entry}", 200), ("/trace/nope", 404)])
def test_pages_outside_the_navigation_mark_no_link(funded_book, path, status):
    response = _get(funded_book, path.format(entry=funded_book.state().sorted_entries()[0].id))
    links = _Navigation(response.text).links
    assert response.status_code == status
    assert [link["href"] for link in links] == list(NAVIGATION)
    assert not any(link["current"] for link in links)


def test_the_navigation_counts_what_waits(waiting_book, monkeypatch):
    counted = {"pending_operations": 2, "unmatched_lines": 1, "reconciliation_exceptions": 0, "issues": 0}

    def shown():
        return {link["href"]: link["text"][1:] for link in _Navigation(_get(waiting_book, "/entries").text).links}

    assert {href: text for href, text in shown().items() if text} == {"/review": ["2"], "/lines": ["1"]}
    monkeypatch.setattr(
        "wealthbraid.web.app.review_queue",
        lambda state: {"counts": {**counted, "reconciliation_exceptions": 3, "issues": 4}},
    )
    assert {href: text for href, text in shown().items() if text} == {
        "/review": ["2"],
        "/lines": ["1"],
        "/reconciliations": ["3"],
        "/verify": ["4"],
    }


def test_the_history_filter_marks_the_chosen_status(waiting_book):
    html = _get(waiting_book, "/operations?status=pending").text
    assert re.findall(r'<a class="tab" href="([^"]+)" aria-current="true">', html) == ["/operations?status=pending"]
    assert "2026-02-07" in html
    assert "salary and groceries" not in html


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda path: path.name)
def test_templates_hold_nothing_the_content_security_policy_blocks(template):
    source = template.read_text(encoding="utf-8")
    assert not re.search(r"<style\b|\sstyle\s*=", source, re.IGNORECASE)
    assert not re.search(r"\son[a-z]+\s*=", source, re.IGNORECASE)
    for tag in re.findall(r"<script\b[^>]*>|<link\b[^>]*>", source, re.IGNORECASE):
        assert re.search(r'\s(?:src|href)="/static/[^"/]+"', tag), tag


def test_the_stylesheet_loads_nothing():
    css = (TEMPLATES[0].parents[1] / "static" / "app.css").read_text(encoding="utf-8")
    assert "url(" not in css
    assert "@import" not in css
