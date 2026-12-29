"""Smoke tests before publishing to verify the wheel and source distribution."""

from __future__ import annotations

import importlib.util
import subprocess
import sys

import wealthbraid


def test_basic_import() -> None:
    """Test basic import."""
    print(f"Python version: {sys.version}")
    print(f"Package version: {wealthbraid.__version__}")

    # Ensure it's not importing the local folder
    if "site-packages" not in wealthbraid.__file__ and "dist" not in wealthbraid.__file__:
        print(f"Warning: Package imported from unexpected location: {wealthbraid.__file__}")


def test_cli_help() -> None:
    """Test CLI help."""
    # Ensure the 'my-tool' command was registered and runs
    result = subprocess.run(["wealthbraid", "--help"], capture_output=True, text=True, check=False)  # noqa: S607
    assert result.returncode == 0
    assert "usage:" in result.stdout.lower()


def test_skill_is_packaged() -> None:
    """Test that the skill for agents is in the package."""
    result = subprocess.run(["wealthbraid", "skill", "show"], capture_output=True, text=True, check=False)  # noqa: S607
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("---\nname: wealthbraid\n")


def test_mcp_extra_is_optional() -> None:
    """Test that the command line works without the MCP extra and names it when it is needed."""
    if importlib.util.find_spec("mcp"):
        return
    result = subprocess.run(["wealthbraid", "mcp"], capture_output=True, text=True, check=False)  # noqa: S607
    assert result.returncode == 2
    assert "wealthbraid[mcp]" in result.stderr


if __name__ == "__main__":
    test_basic_import()
    print("Smoke test passed: Package is importable.")

    test_cli_help()
    print("Smoke test passed: The CLI is executable.")

    test_skill_is_packaged()
    print("Smoke test passed: The skill is in the package.")

    test_mcp_extra_is_optional()
    print("Smoke test passed: The MCP extra is optional.")
