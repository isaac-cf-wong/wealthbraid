"""Canonical JSON and record ids must stay byte-identical: every existing book depends on them."""

from __future__ import annotations

import json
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


def test_keys_that_are_not_text_are_written_as_json_writes_them():
    assert canonical_json({None: 1}) == '{"null":1}'
    assert canonical_json({True: 1}) == '{"true":1}'
    assert canonical_json({10: "b", 2: "a"}) == '{"10":"b","2":"a"}'


@pytest.mark.parametrize("value", [{1, 2}, object(), {"a": b"x"}, {(1,): 2}, {1: "a", "1": "b"}])
def test_other_values_are_refused(value):
    with pytest.raises(TypeError):
        canonical_json(value)


def test_unpaired_surrogates_have_no_id():
    with pytest.raises(UnicodeEncodeError):
        compute_id(RecordKind.NOTE, {"text": "\ud800"})


def test_deep_nesting_is_an_error_not_a_crash():
    value = []
    for _ in range(100_000):
        value = [value]
    with pytest.raises(RecursionError):
        canonical_json(value)
