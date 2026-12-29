"""Skill commands: print or install the skill that teaches agents this command line."""

from __future__ import annotations

import hashlib
import re
import secrets
from enum import StrEnum
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Any

import typer

from wealthbraid.cli.common import JsonOption, emit, handle_errors, json_wanted
from wealthbraid.errors import ConflictError, UsageError
from wealthbraid.version import __version__

skill_app = typer.Typer(help="A skill file that teaches AI agents to use this command line.", no_args_is_help=True)

SKILL_NAME = "wealthbraid"
_STAMP_RE = re.compile(rb"(.*)\n<!-- wealthbraid \S+ sha256:([0-9a-f]{64}) -->\n", re.DOTALL)


class Agent(StrEnum):
    """An agent whose skills folder is known."""

    CLAUDE = "claude"
    CODEX = "codex"
    COPILOT = "copilot"
    GEMINI = "gemini"
    OPENCODE = "opencode"


# Relative to the home folder or to a project, as the agents' own documentation gives them.
_SKILL_FOLDERS = {
    Agent.CLAUDE: Path(".claude", "skills"),
    Agent.CODEX: Path(".agents", "skills"),
    Agent.COPILOT: Path(".agents", "skills"),
    Agent.GEMINI: Path(".agents", "skills"),
    Agent.OPENCODE: Path(".agents", "skills"),
}


def skill_text() -> str:
    """Return the skill that ships with this version.

    Returns:
        The content of ``SKILL.md``.

    """
    return files("wealthbraid").joinpath("skills", SKILL_NAME, "SKILL.md").read_text(encoding="utf-8")


def _stamped(text: str) -> bytes:
    """Add a last line with the version and the digest of the text, by which an unedited copy is recognised."""
    content = text.encode()
    return content + f"\n<!-- wealthbraid {__version__} sha256:{hashlib.sha256(content).hexdigest()} -->\n".encode()


def _is_unedited(content: bytes) -> bool:
    # Git may have changed the line endings of a copy that is kept in a repository.
    match = _STAMP_RE.fullmatch(content.replace(b"\r\n", b"\n"))
    return match is not None and hashlib.sha256(match[1]).hexdigest() == match[2].decode()


def _write_all(paths: list[Path], content: bytes) -> None:
    """Write the same content to every path, or change none of them if a folder can't be written to.

    A link in place of a file is replaced, never followed.
    """
    parts: dict[Path, Path] = {}
    try:
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_name(f".{path.name}.{secrets.token_hex(8)}")
            with part.open("xb") as file:
                parts[path] = part
                file.write(content)
        for path, part in parts.items():
            part.replace(path)
    finally:
        for part in parts.values():
            part.unlink(missing_ok=True)


@handle_errors
def skill_show_command(as_json: JsonOption = False) -> None:
    """Print the skill."""
    if json_wanted(as_json):
        emit({"name": SKILL_NAME, "version": __version__, "content": skill_text()}, as_json=True)
    else:
        typer.echo(skill_text(), nl=False)


@handle_errors
def skill_install_command(
    agents: Annotated[list[Agent] | None, typer.Argument(help="The agents to install it for.")] = None,
    project: Annotated[
        bool, typer.Option("--project", help="Install for the current folder only, not for all your projects.")
    ] = False,
    directory: Annotated[
        Path | None, typer.Option("--dir", help="Another skills folder, for an agent that is not listed.")
    ] = None,
    force: Annotated[
        bool, typer.Option("--force", help="Replace a file that was edited or is not from this command.")
    ] = False,
    as_json: JsonOption = False,
) -> None:
    """Install the skill for one or more agents, or update it."""
    if not agents and directory is None:
        raise UsageError(f"name an agent ({', '.join(Agent)}) or a skills folder with --dir")
    if project and not agents:
        raise UsageError("--project needs an agent; --dir already names the folder")
    base = Path.cwd() if project else Path.home()
    folders = [base / _SKILL_FOLDERS[agent] for agent in agents or []]
    if directory is not None:
        folders.append(directory.expanduser().absolute())

    # Several agents can share a folder, also through a link from one to the other.
    paths: dict[Path, Path] = {}
    for folder in folders:
        paths.setdefault((folder / SKILL_NAME).resolve(), folder / SKILL_NAME / "SKILL.md")

    content = _stamped(skill_text())
    installed = []
    # Every file is checked before the first one is written.
    # This command never makes a link in place of the file, so one that is there counts as foreign.
    for path in paths.values():
        status = "created"
        if path.is_symlink() or path.exists():
            existing = None if path.is_symlink() else path.read_bytes()
            if not force and (existing is None or not _is_unedited(existing)):
                raise ConflictError(
                    f"{path} was edited or not written by this command; nothing was installed. "
                    "Pass --force to replace it"
                )
            status = "unchanged" if existing == content else "updated"
        installed.append({"path": str(path), "status": status})
    _write_all([Path(item["path"]) for item in installed if item["status"] != "unchanged"], content)

    def text(d: dict[str, Any]) -> str:
        return "\n".join(f"{item['status']}: {item['path']}" for item in d["installed"])

    emit({"name": SKILL_NAME, "version": __version__, "installed": installed}, as_json, text)


def register(app: typer.Typer) -> None:
    """Register the skill commands.

    Args:
        app: The root Typer app.

    """
    skill_app.command("show")(skill_show_command)
    skill_app.command("install")(skill_install_command)
    app.add_typer(skill_app, name="skill")
