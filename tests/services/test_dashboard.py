"""The settings file of the overview."""

from __future__ import annotations

import os
import sys
import tomllib

import pytest

from wealthbraid.errors import StorageError, UsageError
from wealthbraid.services import dashboard
from wealthbraid.services.dashboard import DEFAULT, FILE_NAME, KINDS, Widget


def _read(root, text):
    (root / FILE_NAME).write_bytes(text if isinstance(text, bytes) else text.encode())
    return dashboard.read(root)


def test_a_book_without_the_file_shows_the_default(tmp_path):
    assert dashboard.read(tmp_path) == (DEFAULT, [])
    assert [widget.type for widget in DEFAULT] == [
        "figures",
        "net-worth",
        "income-spending",
        "spending-category",
        "spending-trend",
        "recent",
    ]


@pytest.mark.parametrize(
    "widgets",
    [
        (),
        DEFAULT,
        tuple(Widget(kind) for kind in KINDS),
        (Widget("account-balance", "full", "all", "Assets:Bank"), Widget("account-balance", "half", "3m", "Assets")),
        (Widget("account-balance", account='A"\\\n\t\x00\x1f\x7f\x80é\U0001f600'),),
    ],
)
def test_what_is_saved_is_read_back(tmp_path, widgets):
    dashboard.write(tmp_path, widgets)
    assert dashboard.read(tmp_path) == (widgets, [])
    assert os.listdir(tmp_path) == [FILE_NAME]


@pytest.mark.parametrize("text", ["[[widget", b"\xff\xfe", "widget = 3", "a = " + "[" * 100_000])
def test_a_file_that_cannot_be_read_gives_the_default_and_a_reason(tmp_path, text):
    widgets, problems = _read(tmp_path, text)
    assert widgets == DEFAULT
    assert len(problems) == 1
    assert problems[0].startswith(FILE_NAME)


def test_a_folder_in_place_of_the_file_is_reported(tmp_path):
    (tmp_path / FILE_NAME).mkdir()
    widgets, (problem,) = dashboard.read(tmp_path)
    assert widgets == DEFAULT
    assert "cannot be read" in problem
    with pytest.raises(StorageError, match="cannot save"):
        dashboard.write(tmp_path, DEFAULT)
    assert os.listdir(tmp_path) == [FILE_NAME]


@pytest.mark.parametrize(
    ("line", "widget", "problem"),
    [
        ('type = "pie"', None, "unknown type 'pie'"),
        ("type = []", None, "unknown type []"),
        ('width = "half"', None, "unknown type None"),
        ('type = "net-worth"\nperiod = "week"', Widget("net-worth"), "unknown period 'week'"),
        ('type = "net-worth"\nwidth = 2', Widget("net-worth"), "unknown width 2"),
        ('type = "net-worth"\nwidth = []', Widget("net-worth"), "unknown width []"),
        ('type = "net-worth"\naccount = 1', Widget("net-worth"), "this widget takes no account"),
        ('type = "account-balance"\naccount = 1', Widget("account-balance"), "account 1 is not text"),
        ('type = "recent"\nperiod = "3m"', Widget("recent"), "this widget takes no period"),
        ('type = "net-worth"\naccount = "Assets"', Widget("net-worth"), "this widget takes no account"),
        ('type = "net-worth"\ncolour = "red"', Widget("net-worth"), "unknown setting 'colour'"),
    ],
)
def test_a_mistake_in_one_widget_leaves_the_others(tmp_path, line, widget, problem):
    widgets, problems = _read(tmp_path, f'[[widget]]\n{line}\n[[widget]]\ntype = "recent"\n')
    assert widgets == (*([widget] if widget else []), Widget("recent"))
    assert len(problems) == 1
    assert problems[0].startswith(f"{FILE_NAME}, widget 1: ")
    assert problem in problems[0]


def test_other_mistakes_are_reported(tmp_path):
    assert _read(tmp_path, "widget = [1]\ncolour = 1") == (
        (),
        [f"{FILE_NAME}: unknown setting 'colour'", f"{FILE_NAME}, widget 1: is not a table"],
    )
    widgets, problems = _read(tmp_path, '[[widget]]\ntype = "recent"\n' * 25)
    assert len(widgets) == 24
    assert problems == [f"{FILE_NAME}: only the first 24 widgets are shown"]


def test_form_fields_make_widgets():
    rows = [("net-worth", "full", "3m", ""), ("recent", "", "", "")]
    assert dashboard.from_fields(rows) == (Widget("net-worth", "full", "3m"), Widget("recent"))
    for row in (
        ("pie", "", "", ""),
        ("recent", "wide", "", ""),
        ("net-worth", "", "week", ""),
        ("", "", "", ""),
        ("recent", "", "3m", ""),
    ):
        with pytest.raises(UsageError, match="widget 1"):
            dashboard.from_fields([row])
    assert len(dashboard.from_fields([("recent", "", "", "")] * 24)) == 24
    with pytest.raises(UsageError, match="at most 24"):
        dashboard.from_fields([("recent", "", "", "")] * 25)


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX modes and links")
def test_saving_keeps_the_mode_and_a_link(tmp_path):
    real = tmp_path / "elsewhere.toml"
    real.write_text("")
    real.chmod(0o640)
    book = tmp_path / "book"
    book.mkdir()
    (book / FILE_NAME).symlink_to(real)
    dashboard.write(book, DEFAULT)
    assert (book / FILE_NAME).is_symlink()
    assert real.stat().st_mode & 0o777 == 0o640
    assert len(tomllib.loads(real.read_text())["widget"]) == len(DEFAULT)


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX modes")
def test_what_is_saved_can_be_read_whatever_the_mode_was(tmp_path):
    path = tmp_path / FILE_NAME
    for mode in range(0o1000):
        path.touch()
        path.chmod(mode)
        dashboard.write(tmp_path, DEFAULT)
        assert path.stat().st_mode & 0o777 == mode | 0o400
        path.unlink()
