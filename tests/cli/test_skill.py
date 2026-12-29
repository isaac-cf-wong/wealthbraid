"""The skill for agents: its format, that its commands work, and installing it."""

from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from wealthbraid.book.book import Book
from wealthbraid.cli import commands_skill
from wealthbraid.cli.commands_skill import skill_text
from wealthbraid.cli.main import app

runner = CliRunner()
HUMAN = "human:alice"
FENCE_RE = re.compile(r"^```(\w+)\n(.*?)^```$", re.MULTILINE | re.DOTALL)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty home folder, with the current folder elsewhere and no book in sight."""
    home = tmp_path / "home"
    work = tmp_path / "work"
    home.mkdir()
    work.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.chdir(work)
    for name in ("WEALTHBRAID_BOOK", "WEALTHBRAID_ACTOR", "WEALTHBRAID_JSON"):
        monkeypatch.delenv(name, raising=False)
    return home


def skill(*args: str):
    return runner.invoke(app, ["skill", *args], catch_exceptions=False)


def installed(*args: str) -> list[tuple[str, str]]:
    result = skill("install", *args, "--json")
    assert result.exit_code == 0, result.output
    return [(item["path"], item["status"]) for item in json.loads(result.stdout)["installed"]]


# --- The file ------------------------------------------------------------------------------------


def test_the_skill_follows_the_specification():
    text = skill_text()
    assert len(text.splitlines()) < 500
    assert text.isascii(), "a console on Windows may not print other characters"
    header = re.match(r"---\n(.*?)\n---\n", text, re.DOTALL)[1]
    fields = dict(re.findall(r"^([a-z-]+):\s*(.*(?:\n[ ]+.*)*)", header, re.MULTILINE))
    assert set(fields) == {"name", "description", "license", "compatibility"}
    assert fields["name"] == "wealthbraid"
    description = " ".join(fields["description"].split())
    assert 1 <= len(description) <= 1024
    # An unquoted YAML value may hold neither of these.
    assert ": " not in description
    assert " #" not in description
    assert 1 <= len(fields["compatibility"]) <= 500


def test_show_prints_the_skill():
    result = skill("show")
    assert result.exit_code == 0
    assert result.stdout == skill_text()
    assert json.loads(skill("show", "--json").stdout)["content"] == skill_text()


def _check_command(words: list[str]) -> None:
    """Follow the words of a command through the command tree, checking subcommands and options."""
    node = typer.main.get_command(app)
    options = {name for param in node.params for name in param.opts}
    skip = False
    for word in words:
        if skip:
            skip = False
        elif word.startswith("--"):
            if word == "--help":
                continue
            assert word in options, f"{word} in {' '.join(words)}"
            param = next(p for p in node.params if word in p.opts)
            skip = not getattr(param, "is_flag", False)
        elif hasattr(node, "commands"):
            if word.isupper():  # a placeholder
                return
            assert word in node.commands, f"{word} in {' '.join(words)}"
            node = node.commands[word]
            options = {name for param in node.params for name in param.opts}


def _all_options(node) -> set[str]:
    options = {name for param in node.params for name in param.opts}
    return options.union(*(_all_options(child) for child in getattr(node, "commands", {}).values()))


def test_commands_named_in_the_text_exist():
    text = FENCE_RE.sub("", skill_text())
    codes = [" ".join(code.split()) for code in re.findall(r"`([^`]+)`", text)]
    commands = [code for code in codes if code.startswith("wealthbraid ")]
    assert len(commands) > 15
    for command in commands:
        _check_command(shlex.split(command)[1:])
    known = _all_options(typer.main.get_command(app))
    options = [code.split()[0] for code in codes if code.startswith("--")]
    assert len(options) > 5
    assert set(options) <= known


@pytest.mark.parametrize(
    "command", ["wealthbraid nonsense", "wealthbraid ops nonsense", "wealthbraid status --nonsense"]
)
def test_the_check_notices_a_command_that_does_not_exist(command):
    with pytest.raises(AssertionError):
        _check_command(shlex.split(command)[1:])


def _fields(data) -> set[str]:
    """Collect the names in a JSON document, each alone and after the one it is in."""
    if isinstance(data, list):
        return set().union(*(_fields(item) for item in data))
    names = set()
    for key, value in data.items() if isinstance(data, dict) else ():
        names |= {key, *_fields(value)}
        if isinstance(value, dict):
            names |= {f"{key}.{inner}" for inner in value}
    return names


def _run(words, stdin=""):
    result = runner.invoke(app, words, input=stdin, catch_exceptions=False)
    assert result.exit_code == 0, (words, result.output)
    return result.stdout


def _approve_what_waits(root):
    for operation in [o for o in Book(root).state().operations.values() if o.status == "pending"]:
        assert operation.record.actor == "agent:assistant"
        _run(["--actor", HUMAN, "ops", "approve", operation.id])


def _write_statements(work):
    (work / "statement.csv").write_text(
        "Date,Amount,Payee,Description\n2026-08-19,-62.50,Corner shop,Card\n2026-08-25,1250.00,Employer,Salary\n",
        encoding="utf-8",
    )
    (work / "statements").mkdir()
    (work / "statements" / "202501.pdf").write_bytes(b"%PDF-1.4 synthetic")


def test_the_loop_works_as_written(tmp_path, monkeypatch):
    """Run every shell command of the skill in order, with a human who approves what waits."""
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.delenv("WEALTHBRAID_JSON", raising=False)
    monkeypatch.delenv("WEALTHBRAID_ACTOR", raising=False)
    root = tmp_path / "book"
    monkeypatch.setenv("WEALTHBRAID_BOOK", str(root))
    _run(["init", str(root), "--user", "alice"])
    accounts = ["Income:Salary", "Expenses:Groceries"]
    _run(["--actor", HUMAN, "open", *accounts, "--date", "2026-01-01", "--approve"])
    _write_statements(work)

    ran = []
    for language, template in FENCE_RE.findall(skill_text()):
        block = template
        state = Book(root).state()
        # The later steps need what the user approved in the earlier ones.
        line = next(iter(state.lines), "lin_ID")
        ids = {
            "lin_ID": line,
            "ent_ID": state.line_matches.get(line, "ent_ID"),
            "evd_ID": next(iter(state.evidence), "evd_ID"),
        }
        for placeholder, value in ids.items():
            block = block.replace(placeholder, value)
        if language == "json":
            picks = json.loads(block)
            other = [line for line in state.lines if line != picks[0]["line"]]
            picks += [{**picks[0], "line": line, "account": "Income:Salary"} for line in other]
            picks[-1]["narration"] = "Salary for August"
            (work / "picks.json").write_text(json.dumps(picks), encoding="utf-8")
            continue
        assert language == "bash"
        command, _, stdin = block.partition(" <<'JSON'\n")
        for line in command.splitlines():
            program, *words = shlex.split(line)
            assert program == "wealthbraid"
            ran.append((words, json.loads(_run(words, stdin.removesuffix("JSON\n")))))
        _approve_what_waits(root)

    results = {" ".join(word for word in words if not word.startswith("-")): data for words, data in ran}
    assert len(ran) > 15
    [reconciled] = [data for command, data in results.items() if " reconcile " in command]
    assert reconciled["comparison"]["difference"] == "0.00"
    [picked] = [data for command, data in results.items() if "picks.json" in command]
    change = picked["operation"]["changes"][0]
    assert change["rationale"] == "The payee is a railway company. (confidence 0.85)"
    assert picked["operation"]["changes"][-1]["data"]["narration"] == "Salary for August"
    # Fields that the text names, apart from file names and a kind of change that look the same.
    codes = re.findall(r"`([a-z]+(?:[._][a-z]+)+)`", FENCE_RE.sub("", skill_text()))
    fields = set(codes) - {"wealthbraid.toml", "picks.json", "account.open"}
    assert len(fields) >= 4
    assert fields <= _fields([data for _, data in ran])
    final = Book(root).state()
    assert not final.integrity_issues
    assert len(final.entries) == 3
    assert {o.status for o in final.operations.values()} == {"applied"}
    # The accounts and the opening balance need one approval, before the import.
    agents = [o for o in final.operations.values() if o.record.actor == "agent:assistant"]
    tools = [o.data.tool for o in agents if o.sensitive]
    assert tools[:2] == ["agent.open-accounts", "import.csv"]


# --- Installing ----------------------------------------------------------------------------------

FOLDERS = {
    "claude": ".claude/skills",
    "codex": ".agents/skills",
    "copilot": ".agents/skills",
    "gemini": ".agents/skills",
    "opencode": ".agents/skills",
}


@pytest.mark.parametrize(("agent", "folder"), FOLDERS.items())
@pytest.mark.parametrize("project", [False, True])
def test_install_writes_to_the_folder_of_the_agent(home, agent, folder, project):
    base = Path.cwd() if project else home
    path = base / folder / "wealthbraid" / "SKILL.md"
    assert installed(agent, *(["--project"] if project else [])) == [(str(path), "created")]
    assert path.read_text(encoding="utf-8").startswith(skill_text())
    others = [p for p in home.parent.rglob("*") if p.is_file() and p != path]
    assert others == []


def test_install_takes_another_folder(home, tmp_path):
    path = tmp_path / "other" / "wealthbraid" / "SKILL.md"
    assert installed("--dir", str(tmp_path / "other")) == [(str(path), "created")]
    assert path.exists()
    assert list(home.iterdir()) == []


def test_agents_that_share_a_folder_get_one_file(home):
    paths = [path for path, _ in installed("codex", "gemini", "claude")]
    assert paths == [str(home / folder / "wealthbraid" / "SKILL.md") for folder in (".agents/skills", ".claude/skills")]


@pytest.mark.parametrize("args", [[], ["--project"], ["--project", "--dir", "x"], ["nonsense"]])
def test_install_needs_a_place(home, args):
    assert skill("install", *args).exit_code == 2
    assert [p for p in home.parent.rglob("*") if p.is_file()] == []


def test_install_again_updates_an_unedited_copy(home, monkeypatch):
    monkeypatch.setattr(commands_skill, "__version__", "0.0.1")
    monkeypatch.setattr(commands_skill, "skill_text", lambda: "An older text.\n")
    [(path, _)] = installed("claude")
    assert installed("claude") == [(path, "unchanged")]
    monkeypatch.undo()
    monkeypatch.setattr(Path, "home", lambda: home)
    assert installed("claude") == [(path, "updated")]
    assert Path(path).read_text(encoding="utf-8").startswith(skill_text())


def test_changed_line_endings_are_no_edit(home):
    [(path, _)] = installed("claude")
    Path(path).write_bytes(Path(path).read_bytes().replace(b"\n", b"\r\n"))
    assert installed("claude") == [(path, "updated")]


@pytest.mark.parametrize(
    "edit",
    [
        lambda content: content.replace(b"wealthbraid keeps", b"wealthbraid has", 1),
        lambda content: content + b"My own rule.\n",
        lambda content: content.rpartition(b"\n<!--")[0],
        lambda _: b"",
        lambda _: b"\xff another file",
    ],
    ids=["inside", "after the stamp", "stamp removed", "empty", "foreign"],
)
def test_an_edited_copy_is_replaced_only_by_force(home, edit):
    [(path, _)] = installed("claude")
    edited = edit(Path(path).read_bytes())
    Path(path).write_bytes(edited)

    # The other folder is left alone too.
    result = skill("install", "codex", "claude", "--json")
    assert result.exit_code == 7
    assert json.loads(result.stderr)["error"]["code"] == "conflict"
    assert Path(path).read_bytes() == edited
    assert not (home / ".agents").exists()

    assert installed("claude", "--force") == [(path, "updated")]
    assert installed("claude") == [(path, "unchanged")]


def _link(path: Path, target: Path, *, directory: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.symlink_to(target, target_is_directory=directory)
    except OSError:
        pytest.skip("this system does not let the test make links")


@pytest.mark.parametrize("target", ["missing", "foreign", "ours"])
def test_a_link_in_place_of_the_file_is_never_written_through(home, tmp_path, target):
    path = home / ".claude" / "skills" / "wealthbraid" / "SKILL.md"
    other = tmp_path / "other.md"
    if target == "foreign":
        other.write_text("Something else.\n", encoding="utf-8")
    elif target == "ours":
        other.write_bytes(commands_skill._stamped("An older text.\n"))
    before = other.read_bytes() if other.exists() else None
    _link(path, other)

    assert skill("install", "claude").exit_code == 7
    assert path.is_symlink()
    assert installed("claude", "--force") == [(str(path), "updated")]
    assert not path.is_symlink()
    assert (other.read_bytes() if other.exists() else None) == before


def test_a_linked_skills_folder_is_used(home, tmp_path):
    """People who keep their settings elsewhere link the folder; that is where the skill belongs."""
    (tmp_path / "dotfiles").mkdir()
    _link(home / ".claude" / "skills", tmp_path / "dotfiles", directory=True)
    installed("claude")
    assert (tmp_path / "dotfiles" / "wealthbraid" / "SKILL.md").exists()


@pytest.mark.parametrize("obstacle", ["file", "read-only folder"])
def test_nothing_is_installed_if_one_place_fails(home, monkeypatch, obstacle):
    monkeypatch.setattr(commands_skill, "skill_text", lambda: "An older text.\n")
    [(path, _)] = installed("codex")
    before = Path(path).read_bytes()
    monkeypatch.undo()
    monkeypatch.setattr(Path, "home", lambda: home)
    skills = home / ".claude" / "skills"
    skills.parent.mkdir()
    if obstacle == "file":
        skills.write_text("", encoding="utf-8")
    else:
        if os.name == "nt" or os.geteuid() == 0:
            pytest.skip("folder permissions do not stop this user")
        skills.mkdir(mode=0o500)

    assert skill("install", "codex", "claude").exit_code in (1, 2)
    assert Path(path).read_bytes() == before
    assert [p.name for p in Path(path).parent.iterdir()] == ["SKILL.md"]


def test_other_files_in_the_folder_stay(home, monkeypatch):
    """Not even a file with the name that the command would use for its own temporary file is touched."""
    monkeypatch.setattr(commands_skill.secrets, "token_hex", lambda _: "taken")
    folder = home / ".claude" / "skills" / "wealthbraid"
    folder.mkdir(parents=True)
    (folder / ".SKILL.md.taken").write_text("Someone else's.", encoding="utf-8")
    assert skill("install", "claude").exit_code == 1
    assert [p.name for p in folder.iterdir()] == [".SKILL.md.taken"]
    monkeypatch.undo()
    monkeypatch.setattr(Path, "home", lambda: home)
    installed("claude")
    assert sorted(p.name for p in folder.iterdir()) == [".SKILL.md.taken", "SKILL.md"]


def test_an_unchanged_copy_is_not_written_again(home):
    [(path, _)] = installed("claude")
    os.utime(path, (1, 1))
    assert installed("claude") == [(path, "unchanged")]
    assert Path(path).stat().st_mtime == 1


def test_two_agents_whose_folders_are_one_get_one_file(home):
    """One skills folder can be a link to the other, to keep one copy for all agents."""
    (home / ".claude" / "skills").mkdir(parents=True)
    _link(home / ".agents" / "skills", home / ".claude" / "skills", directory=True)
    path = str(home / ".claude" / "skills" / "wealthbraid" / "SKILL.md")
    assert installed("claude", "codex") == [(path, "created")]
    assert installed("claude", "--dir", str(home / ".agents" / "skills")) == [(path, "unchanged")]
