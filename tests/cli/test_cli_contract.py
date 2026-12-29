"""The agent-facing CLI contract: identity, error shapes, exit codes, and output stability."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from wealthbraid.cli import main as cli_main
from wealthbraid.cli.main import app

runner = CliRunner()
HUMAN = ["--actor", "human:alice"]
AGENT = ["--actor", "agent:claude"]


def wb(book: Path, *args: str, stdin: str | None = None, env: dict | None = None):
    return runner.invoke(app, ["--book", str(book), *args], input=stdin, env=env, catch_exceptions=False)


def error_of(result) -> dict:
    assert result.stdout == ""
    return json.loads(result.stderr)["error"]


@pytest.fixture
def cli_book(tmp_path: Path) -> Path:
    root = tmp_path / "book"
    assert runner.invoke(app, ["init", str(root), "--user", "alice"]).exit_code == 0
    result = wb(
        root, *HUMAN, "open", "Assets:Bank:Checking", "Expenses:Food", "--date", "2026-01-01", "--approve", "--json"
    )
    assert result.exit_code == 0, result.output
    return root


def _pending(book: Path) -> str:
    result = wb(
        book,
        *AGENT,
        "add",
        "--date",
        "2026-02-01",
        "-p",
        "Expenses:Food 5",
        "-p",
        "Assets:Bank:Checking",
        "--reasoning",
        "r",
        "--json",
    )
    return json.loads(result.stdout)["id"]


# -- identity -------------------------------------------------------------------------


class _Terminal:
    def isatty(self) -> bool:
        return True


def test_terminal_does_not_imply_a_human(cli_book, monkeypatch):
    """Even with a TTY attached, a command without an explicit actor gets no identity."""
    from wealthbraid.book.book import Book
    from wealthbraid.cli import common
    from wealthbraid.errors import PolicyError

    monkeypatch.setattr(sys, "stdin", _Terminal())
    monkeypatch.setattr(sys, "stdout", _Terminal())
    monkeypatch.delenv("WEALTHBRAID_ACTOR", raising=False)
    monkeypatch.setattr(common.OPTIONS, "actor", None)
    with pytest.raises(PolicyError):
        common.resolve_actor(Book(cli_book))


@pytest.mark.parametrize("actor", ["banana", "system:policy", "human:alice\n"])
def test_invalid_actor_is_refused_even_for_reads(cli_book, actor):
    result = runner.invoke(app, ["--book", str(cli_book), "--actor", actor, "status", "--json"])
    assert result.exit_code == 6


def _set_default_actor(book: Path, value: str) -> None:
    settings = book / "wealthbraid.toml"
    text = settings.read_text()
    assert text.count("[user]\n") == 1
    settings.write_text(text.replace("[user]\n", f"[user]\nactor = {value}\n"))


def _records(book: Path) -> list[dict]:
    return [json.loads(line) for path in sorted((book / "records").rglob("*.jsonl")) for line in path.open()]


def _add_document(book: Path, *actor: str, env: dict | None = None) -> str:
    """Add a new document and return the actor that the log names for it."""
    document = book.parent / "document.txt"
    document.write_text(f"synthetic {len(_records(book))}")
    result = wb(book, *actor, "evidence", "add", str(document), "--json", env=env)
    assert result.exit_code == 0, result.output
    return next(record["actor"] for record in reversed(_records(book)) if record["kind"] == "operation")


def test_the_book_setting_is_the_last_source_of_the_actor(cli_book, monkeypatch):
    monkeypatch.delenv("WEALTHBRAID_ACTOR", raising=False)
    _set_default_actor(cli_book, '"human:setting"')
    variable = {"WEALTHBRAID_ACTOR": "agent:variable"}
    assert _add_document(cli_book) == "human:setting"
    assert _add_document(cli_book, env=variable) == "agent:variable"
    assert _add_document(cli_book, "--actor", "agent:option", env=variable) == "agent:option"
    assert _add_document(cli_book, "--actor", "agent:option") == "agent:option"


@pytest.mark.parametrize(("option", "env"), [((), {}), (("--actor", ""), {}), ((), {"WEALTHBRAID_ACTOR": ""})])
def test_a_write_without_any_actor_names_the_three_sources(cli_book, monkeypatch, option, env):
    """An empty option or variable is a mistake and does not fall back to the setting."""
    monkeypatch.delenv("WEALTHBRAID_ACTOR", raising=False)
    if option or env:
        _set_default_actor(cli_book, '"human:alice"')
    document = cli_book.parent / "document.txt"
    document.write_text("synthetic")
    before = _records(cli_book)
    result = wb(cli_book, *option, "evidence", "add", str(document), "--json", env=env)
    assert result.exit_code == 6
    message = error_of(result)["message"]
    for source in ("--actor", "WEALTHBRAID_ACTOR", "`actor` under [user] in wealthbraid.toml"):
        assert source in message
    assert _records(cli_book) == before


ENTRY = ["--date", "2026-02-02", "-p", "Expenses:Food 5", "-p", "Assets:Bank:Checking", "--reasoning", "r"]
PROPOSAL = {
    "tool": "t",
    "summary": "s",
    "reasoning": "r",
    "confidence": 0.5,
    "changes": [{"kind": "account.open", "data": {"account": "Assets:Cash", "date": "2026-01-01"}}],
}
DECISIONS = {
    "ops approve": ["ops", "approve", "OPERATION"],
    "ops reject": ["ops", "reject", "OPERATION"],
    "ops reject-obsolete": ["ops", "reject-obsolete"],
    "propose": ["propose", "-", "--approve"],
    "open": ["open", "Assets:Cash", "--date", "2026-01-01", "--approve"],
    "close": ["close", "Expenses:Food", "--date", "2026-03-01", "--approve"],
    "add": ["add", *ENTRY, "--approve"],
    "correct": ["correct", "ENTRY", "--reason", "r", "--payee", "Shop", "--approve"],
    "void": ["void", "ENTRY", "--reason", "r", "--approve"],
    "price": ["price", "USD", "0.9", "EUR", "--date", "2026-02-01", "--approve"],
}


@pytest.mark.parametrize("command", DECISIONS)
def test_the_book_setting_never_decides(cli_book, monkeypatch, command):
    monkeypatch.delenv("WEALTHBRAID_ACTOR", raising=False)
    entry = json.loads(wb(cli_book, *HUMAN, "add", *ENTRY, "--approve", "--json").stdout)["results"][0]
    _set_default_actor(cli_book, '"human:alice"')
    names = {"OPERATION": _pending(cli_book), "ENTRY": entry}
    arguments = [names.get(argument, argument) for argument in DECISIONS[command]]
    before = _records(cli_book)
    result = wb(cli_book, *arguments, "--json", stdin=json.dumps(PROPOSAL))
    assert result.exit_code == 6, result.output
    assert "does not count for decisions" in error_of(result)["message"]
    assert _records(cli_book) == before
    # The same command is fine when it names the human, so nothing else refused it.
    named = wb(cli_book, *HUMAN, *arguments, "--json", stdin=json.dumps(PROPOSAL))
    assert named.exit_code == 0, named.output


def test_every_command_that_can_approve_is_checked():
    """A new command with ``--approve`` has to join the test above."""
    import typer

    def walk(command, path):
        for name, child in getattr(command, "commands", {}).items():
            yield from walk(child, [*path, name])
        if any("--approve" in getattr(parameter, "opts", []) for parameter in command.params):
            yield path

    found = list(walk(typer.main.get_command(app), []))
    tested = [arguments for arguments in DECISIONS.values() if "--approve" in arguments]
    assert len(found) == len(tested)
    assert all(any(arguments[: len(path)] == path for arguments in tested) for path in found)


def test_the_book_setting_does_not_start_the_mcp_server(cli_book, monkeypatch):
    pytest.importorskip("mcp")
    monkeypatch.delenv("WEALTHBRAID_ACTOR", raising=False)
    _set_default_actor(cli_book, '"agent:setting"')
    assert wb(cli_book, "mcp").exit_code == 6


@pytest.mark.parametrize("value", ['"alice"', '"system:policy"', '""', "5"])
def test_a_wrong_default_actor_is_a_usage_error(cli_book, value):
    _set_default_actor(cli_book, value)
    result = wb(cli_book, "status", "--json")
    assert result.exit_code == 2
    assert "user.actor" in error_of(result)["message"]


# -- rejected documents and the version ---------------------------------------------------


def test_a_rejection_names_the_document_that_it_left(cli_book, tmp_path):
    settings = cli_book / "wealthbraid.toml"
    settings.write_text(settings.read_text().replace("sensitive = true", "sensitive = false"))
    document = tmp_path / "document.txt"
    document.write_text("synthetic")
    assert wb(cli_book, *AGENT, "evidence", "add", str(document)).exit_code == 7
    (pending,) = json.loads(wb(cli_book, "ops", "list", "--json").stdout)
    (path,) = [str(path) for path in (cli_book / "evidence").rglob("*") if path.is_file()]
    rejected = wb(cli_book, *HUMAN, "ops", "reject", pending["id"])
    assert "rejected by human:alice" in rejected.stdout
    assert path in rejected.stdout
    assert wb(cli_book, "verify").exit_code == 0


def test_reject_obsolete_names_the_documents_that_it_left(cli_book):
    """A proposal brings a document and voids an entry that was voided in the meantime."""
    from wealthbraid.book.book import Book

    entry = json.loads(wb(cli_book, *HUMAN, "add", *ENTRY, "--approve", "--json").stdout)["results"][0]
    digest = Book(cli_book).store.put_evidence(b"synthetic")
    data = {"sha256": digest, "filename": "a.txt", "media_type": "text/plain", "size": 9}
    void = {"kind": "correction", "data": {"target": entry, "reason": "r"}}
    late = {**PROPOSAL, "changes": [void, {"kind": "evidence", "data": data}]}
    assert wb(cli_book, *AGENT, "propose", "-", stdin=json.dumps(late)).exit_code == 0
    assert wb(cli_book, *HUMAN, "void", entry, "--reason", "r", "--approve").exit_code == 0
    result = json.loads(wb(cli_book, *HUMAN, "ops", "reject-obsolete", "--json").stdout)
    assert len(result["rejected"]) == 1
    assert result["leftover_files"] == [str(Book(cli_book).store.evidence_path(digest))]


def test_version_works_outside_a_book(tmp_path, monkeypatch):
    from importlib.metadata import version

    monkeypatch.chdir(tmp_path)
    for name in ("WEALTHBRAID_BOOK", "WEALTHBRAID_JSON"):
        monkeypatch.delenv(name, raising=False)
    result = runner.invoke(app, ["--version"])
    assert (result.exit_code, result.stdout) == (0, version("wealthbraid") + "\n")
    in_json = [(["--version"], {"WEALTHBRAID_JSON": "1"}), (["--version", "--json"], {}), (["--json", "--version"], {})]
    for arguments, env in in_json:
        result = runner.invoke(app, arguments, env=env)
        assert (result.exit_code, json.loads(result.stdout)) == (0, {"version": version("wealthbraid")})


def test_json_may_come_before_the_command(cli_book):
    assert json.loads(wb(cli_book, "--json", "ops", "list").stdout) == []
    assert error_of(wb(cli_book, "--json", "ops", "show", "opr_none"))["code"] == "not_found"
    # The next command in the same process does not inherit it.
    assert wb(cli_book, "ops", "list").stdout == "no operations\n"


# -- error shapes -----------------------------------------------------------------------


def test_missing_input_files_are_not_found(cli_book, tmp_path):
    missing = str(tmp_path / "missing.json")
    for args in (["propose", missing], ["categorize", "--assignments", missing, "--reasoning", "r"]):
        result = wb(cli_book, *AGENT, *args, "--json")
        assert result.exit_code == 3, result.output
        assert error_of(result)["code"] == "not_found"


def test_directory_and_non_utf8_inputs_are_usage_errors(cli_book, tmp_path):
    binary = tmp_path / "p.json"
    binary.write_bytes(b"\xff\xfe\x00")
    for path in (tmp_path, binary):
        result = wb(cli_book, *AGENT, "propose", str(path), "--json")
        assert result.exit_code == 2, result.output
        assert error_of(result)["code"] == "usage"


@pytest.mark.parametrize(
    "argv",
    [["status", "--nope", "--json"], ["frobnicate", "--json"], ["show", "--json"]],
)
def test_click_usage_errors_are_json_when_requested(argv, capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli_main.run(argv)
    assert exit_info.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["code"] == "usage"


@pytest.mark.parametrize("argv", [["--nope"], ["frobnicate"], ["ops", "show"]])
def test_a_usage_error_does_not_inherit_json_from_an_earlier_call(argv, capsys, monkeypatch):
    monkeypatch.delenv("WEALTHBRAID_JSON", raising=False)
    with pytest.raises(SystemExit):
        cli_main.run(["--json", "--version"])
    capsys.readouterr()
    with pytest.raises(SystemExit) as exit_info:
        cli_main.run(argv)
    assert exit_info.value.code == 2
    assert "\nError: " in "\n" + capsys.readouterr().err


def test_actor_after_subcommand_gets_a_placement_hint(capsys):
    with pytest.raises(SystemExit):
        cli_main.run(["ops", "approve", "opr_x", "--actor", "human:alice", "--json"])
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "before the command" in message


def test_conflict_exit_code(cli_book):
    operation = _pending(cli_book)
    assert wb(cli_book, *HUMAN, "ops", "reject", operation, "--json").exit_code == 0
    result = wb(cli_book, *HUMAN, "ops", "approve", operation, "--json")
    assert result.exit_code == 7
    assert error_of(result)["code"] == "conflict"


def test_void_and_correct_unknown_entry_are_both_not_found(cli_book):
    for args in (["void", "ent_nope", "--reason", "x"], ["correct", "ent_nope", "--reason", "x"]):
        result = wb(cli_book, *HUMAN, *args, "--json")
        assert result.exit_code == 3
        assert error_of(result)["code"] == "not_found"


def test_unknown_schema_kind_is_usage():
    result = runner.invoke(app, ["schema", "bogus", "--json"])
    assert result.exit_code == 2


# -- output stability ----------------------------------------------------------------------


def test_entries_json_has_a_stable_key_set(cli_book):
    wb(
        cli_book,
        *HUMAN,
        "add",
        "--date",
        "2026-02-01",
        "-p",
        "Expenses:Food 5",
        "-p",
        "Assets:Bank:Checking",
        "--approve",
    )
    wb(
        cli_book,
        *HUMAN,
        "add",
        "--date",
        "2026-02-02",
        "--payee",
        "P",
        "--narration",
        "N",
        "--tag",
        "t",
        "-p",
        "Expenses:Food 6",
        "-p",
        "Assets:Bank:Checking",
        "--approve",
    )
    rows = json.loads(wb(cli_book, "entries", "--json").stdout)
    assert len({tuple(sorted(row)) for row in rows}) == 1


def test_reads_warn_when_the_book_fails_integrity(cli_book):
    segment = next((cli_book / "records").rglob("*.jsonl"))
    segment.write_text(segment.read_text().replace("Expenses:Food", "Expenses:Fool", 1))
    result = wb(cli_book, "report", "balances", "--json")
    assert result.exit_code == 0
    assert json.loads(result.stdout)["basis"]["integrity_issues"] >= 1
    assert "verify" in result.stderr


@pytest.mark.parametrize("command", [["status"], ["log"], ["review"], ["ops", "list"]])
def test_at_is_available_on_read_commands(cli_book, command):
    head = json.loads(wb(cli_book, "status", "--json").stdout)["head"]
    result = wb(cli_book, *command, "--at", head, "--json")
    assert result.exit_code == 0, result.output


def test_negative_limit_is_rejected(cli_book):
    assert wb(cli_book, "log", "--limit", "-1", "--json").exit_code == 2


@pytest.mark.parametrize("value", ["20260101", "2026-W01-1"])
def test_dates_must_be_plain_iso(cli_book, value):
    result = wb(
        cli_book, *HUMAN, "add", "--date", value, "-p", "Expenses:Food 5", "-p", "Assets:Bank:Checking", "--json"
    )
    assert result.exit_code == 2


def test_init_refuses_a_non_empty_directory(tmp_path):
    (tmp_path / "data.txt").write_text("x")
    assert runner.invoke(app, ["init", str(tmp_path), "--json"]).exit_code == 2
    assert runner.invoke(app, ["init", str(tmp_path), "--force", "--json"]).exit_code == 0


def test_empty_book_env_is_an_error(cli_book, monkeypatch):
    """An empty WEALTHBRAID_BOOK is a mistake, not a request to search upwards."""
    monkeypatch.chdir(cli_book)
    result = runner.invoke(app, ["status", "--json"], env={"WEALTHBRAID_BOOK": ""})
    assert result.exit_code == 3


def test_scenario_template_supports_json():
    result = runner.invoke(app, ["scenario", "template", "--json"])
    assert result.exit_code == 0
    assert "annual_return" in json.loads(result.stdout)["template"]


def test_serve_refuses_non_loopback_hosts(cli_book):
    for host in ("0.0.0.0", "::1", "192.168.1.5"):  # noqa: S104 - asserting these are refused
        result = wb(cli_book, "serve", "--host", host)
        assert result.exit_code == 6
    assert "--allow-remote" not in runner.invoke(app, ["serve", "--help"]).stdout
