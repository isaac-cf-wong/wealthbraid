"""Which widgets the overview shows: the settings file ``dashboard.toml``.

The file lies beside ``wealthbraid.toml``. It holds a preference and nothing
about the book, so it is not part of the record log. A book without it shows
:data:`DEFAULT`. Mistakes in it never keep the overview from opening: what
cannot be read is reported and left out, and the file stays as it is until the
layout is saved.
"""

from __future__ import annotations

import json
import os
import secrets
import stat
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from wealthbraid.errors import StorageError, UsageError
from wealthbraid.services.charts import PERIODS

FILE_NAME = "dashboard.toml"
WIDTHS = ("half", "full")
MOST_WIDGETS = 24
DEFAULT_PERIOD = "12m"
_HEADER = """\
# What the overview of the web UI shows, from top to bottom. The page
# "Customize" writes this file. You may edit it as well.
"""


@dataclass(frozen=True)
class Kind:
    """A kind of widget.

    Attributes:
        title: Its name.
        about: The question it answers.
        period: Whether it covers a period that can be chosen.
        account: Which accounts it can be limited to: ``""`` for any, an account
            for those below it, or ``None`` if it takes no account.

    """

    title: str
    about: str
    period: bool = True
    account: str | None = None


KINDS = {
    "figures": Kind("Key figures", "Net worth, this month, and what waits for you", period=False),
    "net-worth": Kind("Net worth", "How has what you own, less what you owe, changed?"),
    "income-spending": Kind("Income and spending", "Do you spend less than you earn?"),
    "spending-category": Kind("Spending by category", "Where does the money go?", account="Expenses"),
    "spending-trend": Kind("Spending trend", "Which category grows?", account="Expenses"),
    "month-average": Kind("This month against the average", "Is this month unusual?", account="Expenses"),
    "savings-rate": Kind("Savings rate", "How much of your income do you keep?"),
    "assets": Kind("Assets by account", "Where is what you own?", period=False),
    "account-balance": Kind("Balance of an account", "How has one account changed?", account=""),
    "holdings": Kind("Holdings by commodity", "How much do you hold in each currency?", period=False),
    "recent": Kind("Recent activity", "The latest operations", period=False),
}


@dataclass(frozen=True)
class Widget:
    """One widget of the overview.

    Attributes:
        type: A key of :data:`KINDS`.
        width: ``half`` or ``full``.
        period: A key of :data:`~wealthbraid.services.charts.PERIODS`.
        account: The account it is limited to, if any.

    """

    type: str
    width: str = "half"
    period: str = DEFAULT_PERIOD
    account: str | None = None

    @property
    def kind(self) -> Kind:
        """What kind of widget this is."""
        return KINDS[self.type]


DEFAULT = (
    Widget("figures", "full"),
    Widget("net-worth"),
    Widget("income-spending"),
    Widget("spending-category"),
    Widget("spending-trend"),
    Widget("recent", "full"),
)


def _widget(raw: Any) -> tuple[Widget | None, list[str]]:
    """Read one widget, and say what is wrong with it."""
    if not isinstance(raw, dict):
        return None, ["is not a table"]
    if not isinstance(raw.get("type"), str) or raw["type"] not in KINDS:
        return None, [f"unknown type {raw.get('type')!r}; it is not shown"]
    widget, problems = Widget(raw["type"]), []
    for key, value in raw.items():
        if key == "type":
            continue
        allowed = {"width": WIDTHS, "period": tuple(PERIODS)}.get(key)
        if (key == "period" and not widget.kind.period) or (key == "account" and widget.kind.account is None):
            problems.append(f"this widget takes no {key}, so {value!r} is not used")
        elif key == "account" and isinstance(value, str):
            widget = replace(widget, account=value or None)
        elif allowed and value in allowed:
            widget = replace(widget, **{key: value})
        elif allowed:
            problems.append(f"unknown {key} {value!r}; one of {', '.join(allowed)} is needed")
        else:
            problems.append(f"account {value!r} is not text" if key == "account" else f"unknown setting {key!r}")
    return widget, problems


def read(root: Path) -> tuple[tuple[Widget, ...], list[str]]:
    """Read the layout of a book's overview.

    Args:
        root: The book directory.

    Returns:
        The widgets, and one sentence for each mistake in the file.

    """
    path = root / FILE_NAME
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return DEFAULT, []
    except (OSError, ValueError, RecursionError) as exc:
        return DEFAULT, [f"{FILE_NAME} cannot be read, so the default is shown: {exc}"]
    problems = [f"{FILE_NAME}: unknown setting {key!r}" for key in raw if key != "widget"]
    listed = raw.get("widget", [])
    if not isinstance(listed, list):
        return DEFAULT, [*problems, f"{FILE_NAME}: widgets must be listed under [[widget]], so the default is shown"]
    if len(listed) > MOST_WIDGETS:
        problems.append(f"{FILE_NAME}: only the first {MOST_WIDGETS} widgets are shown")
    widgets = []
    for number, item in enumerate(listed[:MOST_WIDGETS], start=1):
        widget, wrong = _widget(item)
        problems += [f"{FILE_NAME}, widget {number}: {problem}" for problem in wrong]
        if widget:
            widgets.append(widget)
    return tuple(widgets), problems


def from_fields(rows: Iterable[tuple[str, str, str, str]]) -> tuple[Widget, ...]:
    """Make widgets from the fields of a form.

    Args:
        rows: The type, width, period and account of each widget; an empty field means the default.

    Returns:
        The widgets.

    Raises:
        UsageError: If a field has a value that does not exist, or there are too many widgets.

    """
    widgets = []
    for number, row in enumerate(rows, start=1):
        raw = {key: value for key, value in zip(("type", "width", "period", "account"), row, strict=True) if value}
        widget, problems = _widget(raw)
        if widget is None or problems:
            raise UsageError(f"widget {number}: {'; '.join(problems)}")
        widgets.append(widget)
    if len(widgets) > MOST_WIDGETS:
        raise UsageError(f"the overview holds at most {MOST_WIDGETS} widgets")
    return tuple(widgets)


def _text(value: str) -> str:
    """Write a TOML string: like JSON, but the delete character must be escaped too."""
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def write(root: Path, widgets: Sequence[Widget]) -> None:
    """Save the layout of a book's overview.

    Args:
        root: The book directory.
        widgets: The widgets, in order.

    Raises:
        StorageError: If the file cannot be written.

    """
    blocks = [_HEADER] if widgets else [_HEADER, "widget = []\n"]
    for widget in widgets:
        lines = ["[[widget]]", f"type = {_text(widget.type)}", f"width = {_text(widget.width)}"]
        if widget.kind.period:
            lines.append(f"period = {_text(widget.period)}")
        if widget.kind.account is not None and widget.account:
            lines.append(f"account = {_text(widget.account)}")
        blocks.append("\n".join(lines) + "\n")
    # A link to a file kept elsewhere stays a link.
    path = (root / FILE_NAME).resolve()
    draft = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    try:
        try:
            with draft.open("x", encoding="utf-8", newline="\n") as file:
                file.write("\n".join(blocks))
            if path.exists():
                # The owner must be able to read what was saved.
                draft.chmod(stat.S_IMODE(path.stat().st_mode) | stat.S_IRUSR)
            os.replace(draft, path)
        finally:
            draft.unlink(missing_ok=True)
    except OSError as exc:
        raise StorageError(f"cannot save {FILE_NAME}: {exc.strerror}") from exc
