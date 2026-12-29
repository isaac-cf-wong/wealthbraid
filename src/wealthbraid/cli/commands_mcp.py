"""The command that serves a book to an AI agent over MCP."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from wealthbraid.cli.common import ACTOR_ENV, given_actor, handle_errors, open_book
from wealthbraid.errors import PolicyError, UsageError


@handle_errors
def mcp_command(
    files: Annotated[
        list[Path] | None,
        typer.Option(
            "--files", help="Folder whose files the agent may read, import or store (repeatable).", metavar="DIR"
        ),
    ] = None,
) -> None:
    """Serve the book to an AI agent over MCP on stdin and stdout (needs `wealthbraid[mcp]`)."""
    try:
        from wealthbraid.cli.mcp_server import build_server  # noqa: PLC0415
    except ModuleNotFoundError as exc:
        if (exc.name or "").partition(".")[0] != "mcp":
            raise
        raise UsageError('the MCP server needs an extra: install "wealthbraid[mcp]"') from exc
    actor = given_actor()
    if actor is None or not actor.startswith("agent:"):
        raise PolicyError(
            f"the MCP server acts for an agent and never for a human: pass --actor agent:<name> before `mcp`, "
            f"or set {ACTOR_ENV}" + (f"; got {actor}" if actor else "")
        )
    build_server(open_book().root, actor=actor, folders=files or []).run()


def register(app: typer.Typer) -> None:
    """Register the MCP command.

    Args:
        app: The root Typer app.

    """
    app.command("mcp")(mcp_command)
