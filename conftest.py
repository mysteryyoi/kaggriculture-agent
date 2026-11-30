"""Repo-wide pytest setup.

Point pytest's temp root at a repo-local directory. The default
(`<system temp>/pytest-of-<user>`) is not readable in every environment this
repo gets run in - on this machine it raises PermissionError before a single
test runs, so `pytest tests` fails while `pytest --basetemp=... tests` passes.
That is a confusing way to lose ten minutes, and it made `tools/verify.py`
report a red suite that was actually green.

Set before the tmpdir plugin resolves its root, which happens the first time a
test requests `tmp_path`/`tmpdir` - so module import time is early enough.
"""

import os
import pathlib

_TMP_ROOT = pathlib.Path(__file__).parent / ".pytest_tmp"
_TMP_ROOT.mkdir(exist_ok=True)
os.environ.setdefault("PYTEST_DEBUG_TEMPROOT", str(_TMP_ROOT))
