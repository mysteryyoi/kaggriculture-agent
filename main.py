"""Kaggriculture submission entry point.

Loading notes (both paths must work):

* `kaggle_environments` loads a `.py` agent via `exec(compile(src), {})`, so
  `__file__` is **not defined** in this module's namespace — touching it
  unguarded raises `NameError`, and the harness then silently degrades the agent
  to PASS for every turn. It does append the file's directory to `sys.path`
  itself, so imports resolve without our help.
* Kaggle's runner unpacks the bundle into `/kaggle_simulations/agent/` and the
  process CWD is not guaranteed to be the bundle root, so we still add our own
  directory when we can work out what it is.

It also takes the *last* callable defined in the module, so `agent` must be
defined after every other function here.
"""

import os
import sys
import traceback

try:
    _HERE = os.path.dirname(os.path.abspath(__file__))
except NameError:  # exec'd without __file__ (kaggle_environments local runner)
    _HERE = None

for _candidate in (_HERE, "/kaggle_simulations/agent"):
    if _candidate and os.path.isdir(_candidate) and _candidate not in sys.path:
        sys.path.insert(0, _candidate)

from agent.strategy import DEFAULTS, act  # noqa: E402

# A bundle may ship an optional variant.py with `OVERRIDES = {...}` to run a
# different Tunables configuration without touching the strategy source. This
# lets us keep two differently-tuned submissions live from one codebase.
try:
    from variant import OVERRIDES  # noqa: E402
    _TUN = DEFAULTS.replace(**OVERRIDES)
except ImportError:
    _TUN = DEFAULTS


def agent(obs, config=None):
    """Never raise: a crash forfeits the episode, a PASS only forfeits a turn."""
    try:
        return act(dict(obs), dict(config) if config else {}, _TUN)
    except Exception:
        traceback.print_exc()
        try:
            n_hands = len(obs["farms"][obs["player"]].get("hands", []))
        except Exception:
            n_hands = 0
        return {"farmer": ["PASS"], "hands": [["PASS"]] * n_hands, "market": []}
