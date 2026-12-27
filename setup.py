"""The one build setting that pyproject.toml cannot express: which Pythons a built wheel serves."""

from __future__ import annotations

import sys

from setuptools import setup

# The core uses the stable ABI (the abi3 feature in Cargo.toml), so one wheel serves every later
# Python. Python 3.15 and later name such a file in a way that 3.13 and 3.14 do not look for, so a
# wheel built there must not claim to support them. Release wheels are built with 3.13.
setup(options={"bdist_wheel": {"py_limited_api": "cp313" if sys.version_info < (3, 15) else "cp315"}})
