"""Canonical JSON and record ids must stay byte-identical: every existing book depends on them."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from wealthbraid.store.records import RecordKind, canonical_json, compute_id

# Written by the pure Python implementation of v0.2.0. Never regenerate it from the current code.
RECORDED = json.loads((Path(__file__).parents[1] / "data" / "canonical_json_v0_2_0.json").read_text(encoding="utf-8"))
CASES = RECORDED["cases"]


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_output_matches_v0_2_0(case):
    value = json.loads(case["input"])
    assert canonical_json(value) == case["canonical"]
    assert compute_id(RecordKind(case["kind"]), value) == case["id"]


@pytest.mark.parametrize(("value", "text"), [(float("nan"), "NaN"), (float("inf"), "Infinity"), ((1, 2), "[1,2]")])
def test_values_json_cannot_hold_are_written_as_before(value, text):
    assert canonical_json(value) == text


class _OwnItems(dict):
    """A dict that answers for its own items."""

    def items(self):
        return [("z", 1)]


# The texts were written by v0.2.0: such keys are sorted as they are, before they become text.
@pytest.mark.parametrize(
    ("value", "text"),
    [
        ({None: 1}, '{"null":1}'),
        ({True: 1, False: 2}, '{"false":2,"true":1}'),
        ({10: "b", 2: "a", -3: "c"}, '{"-3":"c","2":"a","10":"b"}'),
        ({1.5: 1, 1e22: 2, 3: 3}, '{"1.5":1,"3":3,"1e+22":2}'),
        (_OwnItems(a=2), '{"z":1}'),
    ],
)
def test_unusual_dicts_are_written_as_before(value, text):
    assert canonical_json(value) == text


@pytest.mark.parametrize("value", [{1, 2}, object(), {"a": b"x"}, {(1,): 2}, {1: "a", "1": "b"}, {None: 1, True: 2}])
def test_other_values_are_refused(value):
    with pytest.raises(TypeError):
        canonical_json(value)


@pytest.mark.parametrize("text", ["\ud800", "\ud83d\ude00"])
def test_surrogates_are_refused(text):
    """v0.2.0 gave such text no id either, but its canonical_json returned a str that UTF-8 cannot hold."""
    with pytest.raises(UnicodeEncodeError):
        canonical_json({"text": text})
    with pytest.raises(UnicodeEncodeError):
        compute_id(RecordKind.NOTE, {"text": text})


def _nested(depth):
    value = []
    for _ in range(depth):
        value = [value]
    return value


def test_the_deepest_value_fits_a_small_stack():
    code = (
        "import threading\n"
        "from wealthbraid._core import canonical_json\n"
        "value = []\n"
        "for _ in range(200): value = [value]\n"
        "threading.stack_size(256 * 1024)\n"
        "thread = threading.Thread(target=lambda: print(len(canonical_json(value))))\n"
        "thread.start(); thread.join()\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)  # noqa: S603
    assert (result.returncode, result.stdout.strip()) == (0, "402"), result.stderr


def test_nesting_has_a_limit():
    """v0.2.0 went much deeper, and raised ValueError for a list that holds itself."""
    assert canonical_json(_nested(200)) == "[" * 201 + "]" * 201
    itself = []
    itself.append(itself)
    for value in (_nested(201), _nested(100_000), itself):
        with pytest.raises(RecursionError):
            canonical_json(value)
