# CLAUDE.md

Agent for the Kaggle **Kaggriculture** simulation competition. Two-player
turn-based farming game, 720 turns, most coins at the end wins.

## Ground rules for working here

- **The environment source is the spec, not the competition page.** They
  disagree — see [docs/NOTES.md](docs/NOTES.md). Read
  `.venv/Lib/site-packages/kaggle_environments/envs/kaggriculture/kaggriculture.py`
  before reasoning about any mechanic.
- **Never let the agent raise.** A crash forfeits the whole episode; a bad turn
  costs one action. `main.py` wraps `act()` in a catch-all that falls back to
  `PASS`. Keep that intact.
- **Benchmark against `self`, not `starter`.** Beating `starter` 41k-to-3k is
  meaningless — the ladder is full of real agents, and the shared market means
  scores collapse when both sides are competent.
- **Run `tools/verify.py` before trusting any measurement.** Kaggle patches
  `kaggriculture.py` mid-season and the venv does not update itself — we once
  spent a week tuning on 1.32.2 while the ladder ran 1.32.6
  ([docs/NOTES.md](docs/NOTES.md) §35). `verify.py` checks, in order: is the
  installed environment the one the ladder runs, do the constants still hold,
  does our world model match the engine at runtime, and does our reasoning
  match it state by state. Live replays carry the authoritative
  `module_version`; PyPI is the early warning.
- Constants live in `agent/game.py` and are pinned by `tests/test_game.py`. If a
  test there fails, Kaggle patched the environment — update the constants, don't
  loosen the test. That suite covers static tables and pure helpers; the
  *behavioural* rules are pinned separately in `tests/test_env_contract.py`, and
  our predicates are checked against the engine by `tools/model_audit.py`.
  The 1.32.6 drift got through because only the first of those three existed.
- A ladder census is only valid within one ruleset. Pass `--since <patch date>`
  to `scrape_ladder.py mine` and `ladder_report.py`.
- **Measured-and-rejected candidates live in `baselines/v14_*`.** They are
  controls, not baselines to beat: do not tune against them, do not promote from
  them, and read their docstrings before re-proposing the same idea.

## Commands

```bash
.venv/Scripts/python tools/verify.py                                # FIRST
.venv/Scripts/python tools/run_local.py --games 6 --opponent self   # benchmark
.venv/Scripts/python tools/sweep.py --param X --values A B --games 8  # A/B a knob
.venv/Scripts/python -m pytest tests -q                             # verify constants
.venv/Scripts/python tools/bundle.py                                # build submission
```

Tune with `sweep.py`, not by eyeballing `run_local.py` scores — the shared market
moves both players' absolute scores together, so only head-to-head margins mean
anything. The noise floor is a few hundred coins; verify it by sweeping a value
equal to the current default and checking the margin comes out near zero.

## Architecture

`agent/strategy.py` is stateless per turn: build a list of `Task`s from the board,
sort by priority, greedily assign each to the nearest free unit (farmer + hands),
and separately build a market order queue (max 10/turn). No cross-turn state, so
the agent cannot desync from the observation.

Tunables are grouped at the top of `strategy.py`.

## Gotchas that have already bitten

- A newly planted crop starts at `consecutive_unwatered = 1` — **it must be
  watered the same day it is planted** or it becomes a weed that evening.
- If the total `PLANT` requests for a crop in one turn exceed the seeds held, the
  environment silently drops **all** of them. Cap plant assignments at seed count.
- `hands` in the action dict must line up positionally with `farm["hands"]`.
- The shed caps at 100 items and end-of-day overflow is **discarded**, not held.
- Only `WHEAT` and `FERTILIZER` can be bought back from the market.
