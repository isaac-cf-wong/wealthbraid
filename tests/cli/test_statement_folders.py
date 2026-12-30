"""Recording a folder of statements, and showing which months are missing."""

from __future__ import annotations

import json
import os
import sys

import pytest
from conftest import AGENT, HUMAN
from typer.testing import CliRunner

from wealthbraid.book.book import Book
from wealthbraid.book.verify import verify_book
from wealthbraid.cli.main import app
from wealthbraid.errors import UsageError
from wealthbraid.services.evidence import _START, _month, coverage, name_pattern, write_coverage


def _pdf(text: str) -> bytes:
    """A one-page PDF with a text on it."""
    content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
    font = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 {font} >> >> >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
    ]
    body, offsets = "%PDF-1.4\n", []
    for number, value in enumerate(objects, 1):
        offsets.append(len(body))
        body += f"{number} 0 obj\n{value}\nendobj\n"
    table = "".join(f"{offset:010} 00000 n \n" for offset in offsets)
    size = len(objects) + 1
    end = f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{len(body)}\n%%EOF\n"
    return f"{body}xref\n0 {size}\n0000000000 65535 f \n{table}{end}".encode()


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "statements"
    folder.mkdir()
    for name in ("202501.pdf", "202502.pdf"):
        (folder / name).write_bytes(_pdf(name))
    return folder


@pytest.fixture
def run(book, monkeypatch):
    for name in ("WEALTHBRAID_BOOK", "WEALTHBRAID_ACTOR", "WEALTHBRAID_JSON"):
        monkeypatch.delenv(name, raising=False)

    def run(*args, code=0, as_json=True):
        arguments = ["--book", str(book.root), "--actor", AGENT, "evidence", *map(str, args)]
        result = CliRunner().invoke(app, arguments + ["--json"] * as_json, catch_exceptions=False)
        assert result.exit_code == code, result.output
        return json.loads(result.stdout or result.stderr) if as_json else result.stdout

    return run


def _statuses(report):
    return {row["file"]: row["status"] for row in report["files"]}


# -- add-dir ------------------------------------------------------------------------------


def test_a_folder_is_recorded_once(book, folder, run):
    report = run("add-dir", folder, "--source", "Bank")
    assert _statuses(report) == {"202501.pdf": "registered", "202502.pdf": "registered"}
    state = book.state()
    assert {(row["file"], row["evidence"]) for row in report["files"]} == {
        (document.filename, evidence) for evidence, document in state.evidence.items()
    }
    assert {(d.source, d.media_type) for d in state.evidence.values()} == {("Bank", "application/pdf")}
    assert state.operations[report["operation"]].record.actor == AGENT

    again = run("add-dir", folder, "--source", "Bank")
    assert _statuses(again) == {"202501.pdf": "present", "202502.pdf": "present"}
    assert again["operation"] is None
    assert book.state().head == state.head
    assert verify_book(book).ok


def test_a_badly_named_file_is_reported_and_the_others_are_recorded(book, folder, run):
    (folder / "2025-03.pdf").write_bytes(_pdf("bad name"))
    report = run("add-dir", folder, "--source", "Bank", code=4)
    assert _statuses(report) == {"202501.pdf": "registered", "202502.pdf": "registered", "2025-03.pdf": "refused"}
    assert {d.filename for d in book.state().evidence.values()} == {"202501.pdf", "202502.pdf"}
    text = run("add-dir", folder, "--source", "Bank", code=4, as_json=False)
    assert "refused     2025-03.pdf  (the name does not match YYYYMM)" in text
    assert text.splitlines()[-1] == "0 registered, 2 present, 0 waiting, 1 refused"
    assert verify_book(book).ok


def test_the_same_bytes_under_two_names_are_recorded_once(book, folder, run):
    """A month saved twice is shown, because the second name hides a missing month."""
    (folder / "202502.pdf").write_bytes((folder / "202501.pdf").read_bytes())
    report = run("add-dir", folder, "--source", "Bank")
    assert _statuses(report) == {"202501.pdf": "registered", "202502.pdf": "present"}
    assert report["files"][1]["recorded_as"] == "202501.pdf"
    assert report["files"][0]["evidence"] == report["files"][1]["evidence"]
    assert "202502.pdf  (as 202501.pdf)" in run("add-dir", folder, "--source", "Bank", as_json=False)


def test_a_book_that_wants_approval_gets_one_proposal(book, folder, run):
    settings = book.root / "wealthbraid.toml"
    settings.write_text(settings.read_text().replace("sensitive = true", "sensitive = false"))
    waiting = {"202501.pdf": "waiting", "202502.pdf": "waiting"}
    report = run("add-dir", folder, "--source", "Bank", code=7)
    assert _statuses(report) == waiting
    (folder / "202503.pdf").write_bytes(_pdf("later"))
    later = run("add-dir", folder, "--source", "Bank", code=7)
    assert _statuses(later) == {**waiting, "202503.pdf": "waiting"}
    assert len(book.state().operations[later["operation"]].data.changes) == 1
    assert run("add-dir", folder, "--source", "Bank", code=7)["operation"] is None
    for operation in (report, later):
        Book(book.root).decide(operation["operation"], actor=HUMAN, verdict="approve")
    assert set(_statuses(run("add-dir", folder, "--source", "Bank")).values()) == {"present"}
    assert len(book.state().evidence) == 3
    assert verify_book(book).ok


def test_only_the_files_of_the_folder_itself_are_looked_at(folder, run):
    (folder / ".hidden").write_text("x")
    (folder / "2024").mkdir()
    (folder / "2024" / "202412.pdf").write_bytes(_pdf("older"))
    assert set(_statuses(run("add-dir", folder, "--source", "Bank"))) == {"202501.pdf", "202502.pdf"}


def test_a_folder_without_files_is_an_error(book, tmp_path, run):
    (tmp_path / "empty").mkdir()
    for name in ("empty", "missing"):
        assert run("add-dir", tmp_path / name, "--source", "Bank", code=3)["error"]["code"] == "not_found"
    assert book.state().head is None


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a file that may not be read")
def test_a_file_that_may_not_be_read_does_not_stop_the_others(folder, run):
    (folder / "202501.pdf").chmod(0)
    report = run("add-dir", folder, "--source", "Bank", code=4)
    assert _statuses(report) == {"202501.pdf": "refused", "202502.pdf": "registered"}


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a folder that may not be read")
def test_a_link_that_cannot_be_followed_does_not_stop_the_others(folder, run, tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "a.pdf").write_bytes(_pdf("locked"))
    (folder / "202503.pdf").symlink_to(locked / "a.pdf")
    (folder / ".hidden.pdf").symlink_to(locked / "a.pdf")
    (folder / "202504.pdf").symlink_to(tmp_path / "missing.pdf")
    locked.chmod(0)
    try:
        report = run("add-dir", folder, "--source", "Bank", code=4)
    finally:
        locked.chmod(0o700)
    refused = {"202503.pdf": "refused", "202504.pdf": "refused"}
    assert _statuses(report) == {"202501.pdf": "registered", "202502.pdf": "registered", **refused}


@pytest.mark.skipif(sys.platform != "linux", reason="needs a system that allows any bytes in a file name")
def test_a_name_that_is_not_utf_8_does_not_stop_the_others(folder, run):
    (folder / os.fsdecode(b"202412.\xff.pdf")).write_bytes(_pdf("odd"))
    report = run("add-dir", folder, "--source", "Bank", code=4)
    assert _statuses(report) == {
        "202412.\\udcff.pdf": "refused",
        "202501.pdf": "registered",
        "202502.pdf": "registered",
    }
    assert "not valid UTF-8" in run("add-dir", folder, "--source", "Bank", code=4, as_json=False)


@pytest.mark.parametrize(
    ("pattern", "fits", "others"),
    [
        ("YYYYMM", ["202501.pdf", "199912.CSV", "202501"], ["202513.pdf", "202500.pdf", "2025-01.pdf", "a202501.pdf"]),
        ("YYYYMM.pdf", ["202501.pdf", "202501.PDF"], ["202501.csv", "202501xpdf", "202501.pdf.txt"]),
        ("bank-YYYY-MM-??.*", ["bank-2025-01-31.pdf"], ["bank-2025-01.pdf", "bank-2025-13-31.pdf"]),
        ("*.pdf", ["anything.pdf"], ["anything.csv"]),
        ("a+b YYYY", ["a+b 2025.pdf"], ["aab 2025.pdf", "a+b MM.pdf"]),
        ("SUMMER-YYYY.pdf", ["SUMMER-2025.pdf", "summer-2025.pdf"], ["SU01ER-2025.pdf"]),
        ("COMM-MM-YYYY", ["COMM-01-2025.pdf"], ["CO01-01-2025.pdf", "COMM-MM-2025.pdf"]),
        ("BANKYYYYMMX", ["BANK202501X.pdf"], ["BANK202513X.pdf"]),
        ("MMYYYY", ["012025.pdf"], ["132025.pdf", "202501.pdf"]),
        ("bankMM_YY", ["bank01_YY.pdf"], ["bank01_25.pdf", "bankMM_YY.pdf"]),
        ("yyyymm", ["yyyymm.pdf"], ["202501.pdf"]),
        ("[MM]YYYY", ["[01]2025.pdf"], ["M2025.pdf", "012025.pdf"]),
        ("[YYYY-MM", ["[2025-01.pdf"], ["2025-01.pdf"]),
        ("[!a]*", ["[!a]b.pdf"], ["b.pdf"]),
        ("(YYYY|MM)", ["(2025|01).pdf"], ["2025.pdf", "01.pdf"]),
        ("*" * 40 + "YYYY" + "*x" * 40, ["2025" + "x" * 200 + ".pdf"], ["2025" + "y" * 200 + ".pdf"]),
    ],
)
def test_the_pattern_covers_the_whole_name(pattern, fits, others):
    expression = name_pattern(pattern)
    assert [name for name in [*fits, *others] if expression.fullmatch(name)] == fits


def test_an_empty_pattern_is_refused():
    with pytest.raises(UsageError):
        name_pattern("")


# -- coverage -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "month"),
    [
        ("202501.pdf", "2025-01"),
        ("bank-2025-01-31.pdf", "2025-01"),
        ("012025.pdf", "2025-01"),
        ("bank_01-2025.pdf", "2025-01"),
        ("01_2025-03.pdf", "2025-03"),
        ("01-2025_02-2025.pdf", None),
        ("01-2025_to_2025-02.pdf", None),
        ("2025-02_to_01-2025.pdf", None),
        ("2025-02__2025-03__012025__012025__012025.pdf", None),
        ("012025_2025-01.pdf", "2025-01"),
        ("2025-01_2025-02.pdf", None),
        ("01-02-2025.pdf", None),
        ("1-02-2025.pdf", None),
        ("31012025.pdf", None),
        ("132025.pdf", None),
    ],
)
def test_the_month_of_a_file_name(name, month):
    assert _month(name) == month


def _record(book, source, *names):
    for name in names:
        book.add_evidence(f"{source} {name}".encode(), filename=name, actor=AGENT, source=source)


def test_coverage_shows_the_gaps_of_each_source(book, run):
    _record(book, "Whole", "202411.pdf", "202412.pdf", "202501.pdf")
    _record(book, "Gaps", "statement-2024-11-30.pdf", "2025_02.csv", "20250331.pdf", "2025-03 copy.pdf")
    _record(book, "Mixed", "202510.pdf", "terms.pdf", "2025-01_2025-03.pdf", "202513.pdf", "12345202501.pdf")
    _record(book, None, "contract.pdf")
    keys = ("source", "statements", "first", "last", "missing", "other")
    assert [tuple(row[key] for key in keys) for row in run("coverage")["sources"]] == [
        (None, 0, None, None, [], 1),
        ("Gaps", 4, "2024-11", "2025-03", ["2024-12", "2025-01"], 0),
        ("Mixed", 1, "2025-10", "2025-10", [], 4),
        ("Whole", 3, "2024-11", "2025-01", [], 0),
    ]
    text = run("coverage", as_json=False)
    assert "2024-12, 2025-01" in text
    assert "(none)" in text


def test_coverage_of_an_empty_book(run, tmp_path):
    assert run("coverage") == {"sources": []}
    assert run("coverage", as_json=False).strip() == "no evidence"
    assert run("coverage", "--write", tmp_path / "new.md")["changed"]


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_write_changes_only_its_block(book, run, tmp_path, newline):
    _record(book, "A | <!-- b", "202501.pdf", "202503.pdf")
    path = tmp_path / "coverage.md"
    before, after = f"# Mine{newline}{newline}Text é.{newline}", f"{newline}More text.{newline}"
    path.write_bytes(before.encode())
    assert run("coverage", "--write", path)["changed"]
    first = path.read_bytes().decode()
    assert first.startswith(before)
    assert "2025-02" in first
    path.write_bytes((first + after).encode())

    _record(book, "A | <!-- b", "202502.pdf", "202505.pdf")
    report = run("coverage", "--write", path)
    assert (report["file"], report["changed"]) == (str(path), True)
    second = path.read_bytes().decode()
    assert second.startswith(before)
    assert second.endswith(after)
    assert "2025-02" not in second
    assert "2025-04" in second
    assert second.count("\n") == second.count(newline)

    assert not run("coverage", "--write", path)["changed"]
    assert path.read_bytes().decode() == second


def test_write_refuses_a_damaged_block(book, run, tmp_path):
    _record(book, "Bank", "202501.pdf")
    path = tmp_path / "coverage.md"
    run("coverage", "--write", path)
    good = path.read_text()
    end = good.rstrip("\n").splitlines()[-1]
    for damaged in (
        good.replace(end, ""),
        good.replace(_START, ""),
        good + good,
        f"{end}\n{good.replace(end, '')}",
        good + end,
        good.replace(end, _START + end),
    ):
        path.write_text(damaged)
        assert run("coverage", "--write", path, code=4)["error"]["code"] == "validation"
        assert path.read_text() == damaged


def test_a_failed_write_leaves_the_document_as_it_was(book, tmp_path):
    resource = pytest.importorskip("resource")
    path = tmp_path / "coverage.md"
    text = "My text.\n" * 200
    path.write_text(text)
    _record(book, "Bank", "202501.pdf")
    rows = coverage(book.state())
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (512, limits[1]))
    try:
        with pytest.raises(OSError, match="too large"):
            write_coverage(path, rows)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)
    assert path.read_text() == text
    assert not list(tmp_path.glob(".*.tmp"))


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs permissions that count")
def test_write_keeps_the_link_and_the_permissions_of_a_document(book, tmp_path):
    path, link = tmp_path / "coverage.md", tmp_path / "link.md"
    path.write_text("Mine.\n")
    path.chmod(0o640)
    link.symlink_to(path)
    _record(book, "Bank", "202501.pdf")
    assert write_coverage(link, coverage(book.state()))
    assert link.is_symlink()
    assert path.stat().st_mode & 0o777 == 0o640
    assert _START in path.read_text()

    path.chmod(0o440)
    before = path.read_text()
    _record(book, "Bank", "202502.pdf")
    with pytest.raises(PermissionError):
        write_coverage(link, coverage(book.state()))
    assert path.read_text() == before
    assert not list(tmp_path.glob(".*.tmp"))


@pytest.mark.skipif(os.name != "posix", reason="Windows limits the whole path")
def test_write_works_for_the_longest_name(tmp_path):
    path = tmp_path / ("a" * 252 + ".md")
    assert write_coverage(path, [])
    path.write_text("Mine.\n")
    assert write_coverage(path, [])
    assert path.read_text().startswith("Mine.\n")
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX permissions")
def test_a_private_document_is_private_while_it_is_written(tmp_path, monkeypatch):
    path, other = tmp_path / "coverage.md", tmp_path / "other"
    path.write_text("Mine.\n")
    path.chmod(0o600)
    modes = []
    monkeypatch.setattr(os, "fsync", lambda number: modes.append(os.fstat(number).st_mode & 0o777))
    assert write_coverage(path, [])
    assert modes == [0o600]
    # A new document gets the permissions of any new file.
    other.touch()
    assert write_coverage(tmp_path / "new.md", [])
    assert (tmp_path / "new.md").stat().st_mode == other.stat().st_mode


def test_write_keeps_the_group_of_a_document(tmp_path):
    path = tmp_path / "coverage.md"
    path.write_text("Mine.\n")
    others = set(os.getgroups() if hasattr(os, "getgroups") else ()) - {path.stat().st_gid}
    if not others:
        pytest.skip("needs a user with two groups")
    os.chown(path, -1, min(others))
    path.chmod(0o640)
    before = path.stat()
    assert write_coverage(path, [])
    after = path.stat()
    assert (after.st_uid, after.st_gid, after.st_mode) == (before.st_uid, min(others), before.st_mode)


@pytest.mark.skipif(not hasattr(os, "chown"), reason="needs POSIX groups")
def test_a_document_whose_group_cannot_be_kept_is_left_alone(tmp_path, monkeypatch):
    path = tmp_path / "coverage.md"
    path.write_text("Mine.\n")
    others = set(os.getgroups()) - {path.stat().st_gid}
    if not others:
        pytest.skip("needs a user with two groups")
    os.chown(path, -1, min(others))

    def refuse(*_args):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "chown", refuse)
    with pytest.raises(PermissionError):
        write_coverage(path, [])
    assert path.read_text() == "Mine.\n"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(not hasattr(os, "chown"), reason="needs POSIX groups")
@pytest.mark.parametrize("mode", [0o000, 0o040, 0o200, 0o440, 0o640])
def test_a_draft_that_changes_hands_can_be_read_by_nobody(tmp_path, monkeypatch, mode):
    """Its new owner may be someone who may not read the document, if an administrator writes it."""
    path = tmp_path / "coverage.md"
    path.write_text("Mine.\n")
    others = set(os.getgroups()) - {path.stat().st_gid}
    if not others:
        pytest.skip("needs a user with two groups")
    os.chown(path, -1, min(others))
    chown, seen = os.chown, []

    def look(draft, *ids):
        # Only an administrator could open the document in these modes, so it gets its mode here.
        path.chmod(mode)
        chown(draft, *ids)
        seen.append(draft.stat().st_mode & 0o777)

    monkeypatch.setattr(os, "chown", look)
    assert write_coverage(path, [])
    assert seen == [0]
    assert path.stat().st_mode & 0o777 == mode
