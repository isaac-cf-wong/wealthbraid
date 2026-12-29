"""The MCP server: its tools, what it refuses, and that it answers as the command line does."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import AGENT, HUMAN
from mcp import Client, StdioServerParameters
from typer.testing import CliRunner

from wealthbraid.book.book import Book
from wealthbraid.cli.main import app
from wealthbraid.cli.mcp_server import PREVIEW_BYTES, PROPOSAL_TOOLS, READ_TOOLS, build_server
from wealthbraid.errors import NotFoundError, PolicyError

runner = CliRunner()
START = "from wealthbraid.cli.main import run; run()"
STATEMENT = "Date,Amount,Payee,Description\n2026-08-19,-62.50,Railway,Ticket\n2026-08-25,1250.00,Employer,Salary\n"
COLUMNS = {
    "date_column": "Date",
    "amount_column": "Amount",
    "payee_column": "Payee",
    "description_column": "Description",
}


@pytest.fixture(autouse=True)
def _no_settings(monkeypatch):
    for name in ("WEALTHBRAID_BOOK", "WEALTHBRAID_ACTOR", "WEALTHBRAID_JSON"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def files(tmp_path: Path) -> Path:
    folder = tmp_path / "statements"
    folder.mkdir()
    (folder / "august.csv").write_text(STATEMENT, encoding="utf-8")
    return folder


class Agent:
    """An MCP client of a server in this process."""

    def __init__(self, root: Path, *folders: Path) -> None:
        self.server = build_server(root, actor=AGENT, folders=folders)

    def raw(self, tool: str, /, **arguments):
        async def go():
            async with Client(self.server) as client:
                return await client.call_tool(tool, arguments)

        return asyncio.run(go())

    def call(self, tool: str, /, **arguments):
        result = self.raw(tool, **arguments)
        assert not result.is_error, result.content
        return json.loads(result.content[0].text)

    def error(self, tool: str, /, **arguments) -> dict:
        result = self.raw(tool, **arguments)
        assert result.is_error, result.content
        return json.loads(result.content[0].text)["error"]


def cli(root: Path, *args: str, stdin: str | None = None):
    return runner.invoke(app, ["--book", str(root), *args, "--json"], input=stdin, catch_exceptions=False)


def cli_error(root: Path, *args: str, stdin: str | None = None) -> dict:
    result = cli(root, "--actor", AGENT, *args, stdin=stdin)
    assert result.exit_code != 0
    return json.loads(result.stderr)["error"]


def approve(root: Path) -> None:
    book = Book(root)
    for operation in list(book.state().operations.values()):
        if operation.status == "pending":
            book.decide(operation.id, actor=HUMAN, verdict="approve")


# --- The process ---------------------------------------------------------------------------------


def test_the_command_serves_over_stdio_without_a_socket(funded_book, tmp_path):
    """The SDK's own client starts the command and calls a tool."""
    log = tmp_path / "bound"
    script = tmp_path / "serve.py"
    script.write_text(
        "import sys\n"
        "from wealthbraid.cli.main import run\n"
        "log = sys.argv.pop(1)\n"
        "sys.addaudithook(lambda event, args: open(log, 'a').close() if event == 'socket.bind' else None)\n"
        "run()\n",
        encoding="utf-8",
    )
    server = StdioServerParameters(
        command=sys.executable,
        args=[str(script), str(log), "--book", str(funded_book.root), "--actor", AGENT, "mcp"],
        env=dict(os.environ),
    )

    async def go():
        async with Client(server) as client:
            tools = (await client.list_tools()).tools
            return tools, await client.call_tool("status", {})

    tools, result = asyncio.run(go())
    assert {tool.name for tool in tools} == {*READ_TOOLS, *PROPOSAL_TOOLS}
    assert json.loads(result.content[0].text)["entries"] == 2
    # On Windows, asyncio itself binds a socket for a moment, to wake its loop up.
    if sys.platform != "win32":
        assert not log.exists()


def test_stdout_holds_only_protocol_messages(funded_book):
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", START, "--book", str(funded_book.root), "--actor", AGENT, "mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
    )
    client = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}
    calls = [("status", {}), ("trace", {"record_id": "ent_none"}), ("nonsense", {}), ("report_networth", {})]
    requests = [("initialize", client)] + [("tools/call", {"name": n, "arguments": a}) for n, a in calls]
    replies = []
    try:
        for number, (method, params) in enumerate(requests):
            message = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
            replies.append(json.loads(process.stdout.readline()))
            if number == 0:
                process.stdin.write('{"jsonrpc": "2.0", "method": "notifications/initialized"}\n')
        rest, _ = process.communicate(timeout=30)
    finally:
        process.kill()
    assert [(reply["jsonrpc"], reply["id"]) for reply in replies] == [("2.0", n) for n in range(len(requests))]
    assert rest == ""
    assert process.returncode == 0


@pytest.mark.parametrize("actor", [HUMAN, "human:claude", None])
def test_it_starts_only_for_an_agent(book_root, actor):
    result = runner.invoke(app, ["--book", str(book_root), *(["--actor", actor] if actor else []), "mcp"])
    assert result.exit_code == 6
    assert "agent:<name>" in result.stderr


def test_no_server_can_be_built_for_a_human(book_root):
    with pytest.raises(PolicyError):
        build_server(book_root, actor=HUMAN)


def test_without_the_extra_the_command_names_it(book_root):
    """In a fresh process, where the SDK can't be imported, the other commands work."""
    block = "import sys; sys.modules['mcp'] = None; "
    base = [sys.executable, "-c", block + START, "--book", str(book_root), "--actor", AGENT]
    status = subprocess.run([*base, "status"], capture_output=True, text=True, check=False)  # noqa: S603
    assert status.returncode == 0, status.stderr
    served = subprocess.run([*base, "mcp"], capture_output=True, text=True, check=False)  # noqa: S603
    assert served.returncode == 2
    assert "wealthbraid[mcp]" in served.stderr
    assert served.stdout == ""


def test_a_folder_that_does_not_exist_stops_the_start(book_root, tmp_path):
    with pytest.raises(NotFoundError):
        build_server(book_root, actor=AGENT, folders=[tmp_path / "none"])


# --- Deciding stays with the human ---------------------------------------------------------------


def test_no_tool_approves_or_rejects(book_root):
    async def go():
        async with Client(Agent(book_root).server) as client:
            return (await client.list_tools()).tools

    tools = {tool.name: tool for tool in asyncio.run(go())}
    # A new tool has to be added here, by someone who has checked that it decides nothing.
    assert set(tools) == {
        *(
            "status",
            "accounts",
            "entries",
            "lines",
            "evidence",
            "review",
            "operation",
            "trace",
            "schema",
            "verify",
            "preview_file",
        ),
        *("report_balances", "report_income", "report_cashflow", "report_networth", "explain_change"),
        *("import_csv", "add_evidence", "categorize", "reconcile", "add_note", "propose"),
    }
    for tool in tools.values():
        assert tool.description
        assert tool.annotations.read_only_hint == (tool.name in READ_TOOLS)
        assert tool.input_schema["additionalProperties"] is False
        assert not {"approve", "actor", "book", "verdict"} & set(tool.input_schema["properties"])


OPEN = {
    "tool": "account.open",
    "summary": "Open an account",
    "reasoning": "Train tickets have no account yet.",
    "confidence": 0.9,
    "changes": [{"kind": "account.open", "data": {"account": "Expenses:Transport", "date": "2026-01-01"}}],
}


def test_a_proposal_waits_under_the_agents_name(book_root):
    agent = Agent(book_root)
    proposed = agent.call("propose", **OPEN)
    [operation] = Book(book_root).state().operations.values()
    assert (operation.id, operation.status, operation.record.actor) == (proposed["id"], "pending", AGENT)
    assert agent.call("operation", operation_id=proposed["id"])["status"] == "pending"
    approve(book_root)
    assert agent.call("operation", operation_id=proposed["id"])["status"] == "applied"


@pytest.mark.parametrize("extra", [{"approve": True}, {"actor": HUMAN}])
def test_an_argument_that_would_decide_is_refused(book_root, extra):
    assert Agent(book_root).error("propose", **OPEN, **extra)["code"] == "usage"
    assert not Book(book_root).state().operations


def test_a_misspelled_argument_is_refused(funded_book):
    """The SDK alone would drop it and answer for the whole book."""
    error = Agent(funded_book.root).error("entries", konto="Expenses")
    assert error["code"] == "usage"
    assert "konto" in error["message"]
    assert "account" in error["message"]


@pytest.mark.parametrize(
    ("tool", "arguments", "named"),
    [
        ("report_networth", {}, "as_of"),
        ("report_balances", {"account": 5}, "account"),
        ("add_note", {"subjects": ["ent_x"], "text": "t", "confidence": 2}, "confidence"),
        ("categorize", {"assignments": [{"line": "lin_x", "other": "A"}], "reasoning": "r"}, "assignments.0.account"),
    ],
)
def test_a_missing_or_malformed_argument_is_a_usage_error(funded_book, tool, arguments, named):
    error = Agent(funded_book.root).error(tool, **arguments)
    assert error["code"] == "usage"
    assert f"{named}: " in error["message"]


def test_an_unexpected_failure_is_logged_and_says_nothing_more(funded_book, monkeypatch, caplog):
    def fail(*args, **kwargs):
        raise RuntimeError("private detail")

    monkeypatch.setattr(Book, "state", fail)
    result = Agent(funded_book.root).raw("accounts")
    assert result.is_error
    assert "private detail" not in result.content[0].text
    assert "private detail" in caplog.text


# --- Files ---------------------------------------------------------------------------------------


@pytest.fixture
def secret(tmp_path: Path) -> Path:
    path = tmp_path / "secret.csv"
    path.write_text(STATEMENT, encoding="utf-8")
    return path


def refused(agent: Agent, root: Path, file: str) -> None:
    before = Book(root).state().head
    for tool in ("add_evidence", "import_csv", "preview_file"):
        assert agent.error(tool, file=file)["code"] == "policy"
    assert Book(root).state().head == before


@pytest.mark.parametrize(
    "name", ["{secret}", "../secret.csv", "x/../../secret.csv", "{files}/../secret.csv", "..", "/"]
)
def test_a_path_outside_the_folders_is_refused(funded_book, files, secret, name):
    refused(Agent(funded_book.root, files), funded_book.root, name.format(secret=secret, files=files))


def test_a_folder_with_a_longer_name_is_outside(funded_book, files, tmp_path):
    other = tmp_path / "statements-private"
    other.mkdir()
    (other / "a.csv").write_text(STATEMENT, encoding="utf-8")
    refused(Agent(funded_book.root, files), funded_book.root, str(other / "a.csv"))


def link(path: Path, target: Path) -> None:
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:
        pytest.skip("this system does not allow links")


def test_a_link_out_of_the_folders_is_refused(funded_book, files, secret, tmp_path):
    link(files / "file.csv", secret)
    link(files / "folder", tmp_path)
    agent = Agent(funded_book.root, files)
    refused(agent, funded_book.root, "file.csv")
    refused(agent, funded_book.root, str(files / "file.csv"))
    refused(agent, funded_book.root, "folder/secret.csv")


def test_without_a_folder_every_path_is_refused(funded_book, files, monkeypatch):
    monkeypatch.chdir(files)
    for name in ("august.csv", str(files / "august.csv")):
        refused(Agent(funded_book.root), funded_book.root, name)


def test_files_in_the_folders_can_be_stored(funded_book, files, tmp_path):
    more = tmp_path / "receipts"
    (more / "2026").mkdir(parents=True)
    (more / "2026" / "a.txt").write_text("a receipt", encoding="utf-8")
    alias = tmp_path / "alias"
    names = ["august.csv", str(files / "august.csv"), "2026/a.txt", str(more / "2026" / "a.txt")]
    folders = [files, more]
    if sys.platform != "win32":
        link(alias, files)
        folders.append(alias)
        names.append(str(alias / "august.csv"))
    agent = Agent(funded_book.root, *folders)
    stored = [agent.call("add_evidence", file=name)["evidence"] for name in names]
    assert len(set(stored)) == 2
    assert agent.error("add_evidence", file="none.csv")["code"] == "not_found"
    assert agent.error("add_evidence", file="2026")["code"] == "not_found"
    assert agent.error("add_evidence", file="a\0b")["code"] == "usage"
    assert agent.error("add_evidence", file="")["code"] == "usage"


def test_a_preview_shows_the_first_lines(funded_book, files):
    agent = Agent(funded_book.root, files)
    path = str((files / "august.csv").resolve())
    lines = STATEMENT.splitlines()
    assert agent.call("preview_file", file="august.csv") == {"file": path, "lines": lines, "more": False}
    assert agent.call("preview_file", file="august.csv", lines=2) == {"file": path, "lines": lines[:2], "more": True}
    (files / "bom.csv").write_bytes(b"\xef\xbb\xbfDate\r\n")
    assert agent.call("preview_file", file="bom.csv")["lines"] == ["Date"]
    # The part that is read may end within a character.
    for size in (PREVIEW_BYTES - 1, PREVIEW_BYTES):
        (files / "long.csv").write_text("x" * size + "\u20ac\nend", encoding="utf-8")
        preview = agent.call("preview_file", file="long.csv")
        assert preview["lines"] == ["x" * size]
        assert preview["more"]
    for content in (b"\xff\xfe\x00", b"\xe9"):
        (files / "other.csv").write_bytes(content)
        assert agent.error("preview_file", file="other.csv")["code"] == "usage"


# --- The same answers as the command line ---------------------------------------------------------


def test_errors_are_those_of_the_command_line(funded_book, monkeypatch):
    root = funded_book.root
    agent = Agent(root)
    ids = [entry["id"] for entry in agent.call("entries")]
    errors = {}

    errors["not_found"] = agent.error("trace", record_id="ent_none")
    assert errors["not_found"] == cli_error(root, "trace", "ent_none")

    bad = {**OPEN, "changes": [{"kind": "account.open", "data": {"account": "Food", "date": "2026-01-01"}}]}
    errors["validation"] = agent.error("propose", **bad)
    assert errors["validation"] == cli_error(root, "propose", "-", stdin=json.dumps(bad))

    # A book whose settings make evidence wait for approval.
    settings = root / "wealthbraid.toml"
    text = settings.read_text(encoding="utf-8")
    settings.write_text(text.replace("non_sensitive = true", "non_sensitive = false"), encoding="utf-8")
    document = root.parent / "a.txt"
    document.write_text("a receipt", encoding="utf-8")
    errors["conflict"] = Agent(root, root.parent).error("add_evidence", file="a.txt")
    other = cli_error(root, "evidence", "add", str(document))
    waiting = [o for o in Book(root).state().operations if o in errors["conflict"]["message"] + other["message"]]
    for operation in waiting:
        errors["conflict"]["message"] = errors["conflict"]["message"].replace(operation, "ID")
        other["message"] = other["message"].replace(operation, "ID")
    assert len(waiting) == 2
    assert errors["conflict"] == other

    # No tool can ask for an approval, so the request is changed on its way to the book.
    propose = Book.propose
    with monkeypatch.context() as patch:
        patch.setattr(Book, "propose", lambda self, **fields: propose(self, **{**fields, "approve": True}))
        errors["policy"] = agent.error("propose", **OPEN)
        assert errors["policy"] == cli_error(root, "propose", "-", stdin=json.dumps(OPEN))

    [segment] = [path for path in root.glob("**/*.jsonl") if "45.20" in path.read_text(encoding="utf-8")]
    segment.write_text(segment.read_text(encoding="utf-8").replace("45.20", "54.20"), encoding="utf-8")
    errors["integrity"] = agent.error("propose", **OPEN)
    assert errors["integrity"] == cli_error(root, "propose", "-", stdin=json.dumps(OPEN))

    assert {code: error["code"] for code, error in errors.items()} == {code: code for code in errors}
    # A read leaves the damaged record out and says so, next to the answer.
    answer = agent.raw("entries")
    assert len(json.loads(answer.content[0].text)) < len(ids)
    assert "integrity checks" in answer.content[1].text
    assert agent.call("verify")["ok"] is False


PERIOD = {"start": "2026-01-01", "end": "2026-02-28"}
RANGE = ["--from", "2026-01-01", "--to", "2026-02-28"]


@pytest.mark.parametrize(
    ("tool", "arguments", "command"),
    [
        ("status", {}, ["status"]),
        ("accounts", {}, ["accounts"]),
        ("entries", {}, ["entries"]),
        ("entries", {"account": "Expenses", **PERIOD}, ["entries", "--account", "Expenses", *RANGE]),
        ("entries", {"end": "2026-01-31"}, ["entries", "--to", "2026-01-31"]),
        ("lines", {}, ["lines"]),
        ("lines", {"unmatched": True, "account": "Assets:Bank:Checking"}, ["lines", "--unmatched"]),
        ("lines", {"account": "Assets:Other"}, ["lines", "--account", "Assets:Other"]),
        ("evidence", {}, ["evidence", "list"]),
        ("review", {}, ["review"]),
        ("report_balances", {}, ["report", "balances"]),
        (
            "report_balances",
            {"as_of": "2026-01-31", "account": "Assets"},
            ["report", "balances", "--as-of", "2026-01-31", "--account", "Assets"],
        ),
        ("report_income", PERIOD, ["report", "income", *RANGE]),
        ("report_cashflow", {**PERIOD, "currency": "USD"}, ["report", "cashflow", *RANGE, "--currency", "USD"]),
        ("report_networth", {"as_of": "2026-01-31"}, ["report", "networth", "--as-of", "2026-01-31"]),
        ("explain_change", {"account": "Assets", **PERIOD}, ["explain", "change", "Assets", *RANGE]),
        ("schema", {}, ["schema"]),
        ("schema", {"kind": "entry"}, ["schema", "entry"]),
        ("verify", {}, ["verify"]),
    ],
)
def test_reading_gives_what_the_command_line_prints(funded_book, files, tool, arguments, command):
    root = funded_book.root
    agent = Agent(root, files)
    agent.call("import_csv", file="august.csv", account="Assets:Bank:Checking", **COLUMNS)
    approve(root)
    answer = agent.call(tool, **arguments)
    printed = cli(root, *command)
    assert printed.exit_code == 0, printed.output
    assert answer == json.loads(printed.stdout)


def test_a_past_view_can_be_repeated(funded_book):
    root = funded_book.root
    agent = Agent(root)
    before = agent.call("report_balances")
    at = before["basis"]["as_of_record"]
    agent.call("propose", **OPEN)
    approve(root)
    assert agent.call("report_balances")["basis"]["as_of_record"] != at
    assert agent.call("report_balances", at=at)["accounts"] == before["accounts"]
    assert "Expenses:Transport" not in [account["account"] for account in agent.call("accounts", at=at)]
    entry = agent.call("entries")[0]["id"]
    assert agent.call("trace", record_id=entry) == json.loads(cli(root, "trace", entry).stdout)


def test_an_import_profile_of_the_book_is_used(funded_book, files):
    settings = funded_book.root / "wealthbraid.toml"
    profile = '\n[import.profiles.bank]\naccount = "Assets:Bank:Checking"\ndate = "Date"\namount = "Amount"\n'
    settings.write_text(settings.read_text(encoding="utf-8") + profile, encoding="utf-8")
    agent = Agent(funded_book.root, files)
    assert "unknown import profile" in agent.error("import_csv", file="august.csv", profile="other")["message"]
    result = agent.call("import_csv", file="august.csv", profile="bank", description_column="Description")
    assert result["new_lines"] == 2
    assert result["operation"]["changes"][0]["data"]["description"] == "Ticket"


# --- The loop ------------------------------------------------------------------------------------


def test_the_loop_works_with_tools_only(book_root, files):
    """From an empty book to a reconciled month; only the approvals are made outside."""
    agent = Agent(book_root, files)
    bank = "Assets:Bank:Checking"
    assert agent.call("accounts") == []
    assert "Date, Amount" in agent.error("import_csv", file="august.csv", account=bank)["message"]
    assert "not opened" in agent.error("import_csv", file="august.csv", account=bank, **COLUMNS)["message"]
    names = [bank, "Expenses:Transport", "Income:Salary", "Equity:Opening-Balances"]
    changes = [{"kind": "account.open", "data": {"account": name, "date": "2026-01-01"}} for name in names]
    postings = [
        {"account": bank, "amount": "1000.00", "commodity": "EUR"},
        {"account": "Equity:Opening-Balances", "amount": "-1000.00", "commodity": "EUR"},
    ]
    changes.append({"kind": "entry", "data": {"date": "2026-07-31", "postings": postings}})
    agent.call("propose", **{**OPEN, "changes": changes})
    approve(book_root)

    imported = agent.call("import_csv", file="august.csv", account=bank, **COLUMNS)
    assert imported["new_lines"] == 2
    assert agent.call("lines", unmatched=True) == []
    approve(book_root)

    lines = agent.call("lines", unmatched=True)
    accounts = {"Railway": "Expenses:Transport", "Employer": "Income:Salary"}
    picks = [
        {"line": line["id"], "account": accounts[line["payee"]], "confidence": 0.9, "rationale": "A clear name."}
        for line in lines
    ]
    assert agent.call("categorize")["operation"] is None
    assert agent.error("categorize", assignments=picks)["code"] == "usage"
    unknown = [{**pick, "sureness": 0.1} for pick in picks]
    assert agent.raw("categorize", assignments=unknown, reasoning="Clear names.").is_error
    picks[0]["narration"] = "My own words"
    chosen = agent.call("categorize", assignments=picks, reasoning="Clear names.")
    assert chosen["uncategorized_lines"] == []
    narrations = [change["data"].get("narration") for change in chosen["operation"]["changes"]]
    assert narrations == ["My own words", lines[1]["description"]]
    approve(book_root)

    checked = agent.call(
        "reconcile", account=bank, date="2026-08-31", balance="2187.50", evidence=[imported["evidence"]]
    )
    assert checked["comparison"]["difference"] == "0.00"
    approve(book_root)
    entry = agent.call("entries", account="Expenses")[0]["id"]
    agent.call("add_note", subjects=[entry], text="A monthly ticket.", confidence=0.8)

    income = agent.call("report_income", start="2026-08-01", end="2026-08-31")
    assert income["net_income"] == {"EUR": "1187.50"}
    state = Book(book_root).state()
    assert not state.integrity_issues
    assert {operation.record.actor for operation in state.operations.values()} == {AGENT}
    assert {operation.status for operation in state.operations.values()} == {"applied"}


def test_the_instructions_fit_the_book(book_root, files):
    text = build_server(book_root, actor=AGENT, folders=[files]).instructions
    assert f"--actor {HUMAN} ops approve" in text
    assert str(book_root.resolve()) in text
    assert str(files.resolve()) in text
    assert "--files DIR" in build_server(book_root, actor=AGENT).instructions
    assert "`sensitive` is true if" in text
    assert "`preview_file` shows the first lines." in text
