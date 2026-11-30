# Kaggriculture

Agent for the Kaggle [Kaggriculture](https://www.kaggle.com/competitions/kaggriculture)
simulation competition — a turn-based two-player farming game (30 days ×
24 turns = 720 steps). Most coins in the bank at the end wins.

**Final submission deadline: 2026-09-30.** Entry/merger deadline: 2026-09-23.

## Layout

```
main.py            submission entry point (must stay at the bundle root)
agent/
  game.py          game constants + market price model, pinned to the env source
  strategy.py      task generation, unit assignment, market orders
baselines/
  v1_strategy.py   frozen crop-only agent, the duel reference
tools/
  run_local.py     play episodes vs a baseline, report win rate
  duel.py          play two strategy modules head-to-head
  sweep.py         A/B a tunable head-to-head against current defaults
  tournament.py    round-robin over candidate economies, Bradley-Terry ranked
  gauntlet.py      score against a fixed diverse opponent pool
  scrape_ladder.py crawl the ladder's episode graph, mine top-team replays
  ladder_report.py aggregate mined replays into a meta census
  replay_deep.py   per-replay money curves, builds, sell/buy ledgers
  bundle.py        build submission.tar.gz
tests/
  test_game.py     verifies our constants against the installed environment
docs/
  RULES.md         full mechanics reference scraped from the competition page
  NOTES.md         where the docs are WRONG, plus exploitable findings
```

## Setup

```bash
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt
```

## Play a game

```bash
.venv/Scripts/python tools/run_local.py --games 6 --opponent self
```

`--opponent` accepts `pass`, `random`, `starter` (built-ins), `self`, or a path
to a `.py` file. Seats alternate between games so the result is not confounded by
first-player advantage. A full 720-turn game takes ~2.5s.

Dump a replay for the visualizer:

```bash
.venv/Scripts/python tools/run_local.py --games 1 --replay out/replay.json
```

> `kaggle_environments` prints a few hundred lines of OpenSpiel registry noise on
> import. It comes from a C++ extension at the file-descriptor level, so Python's
> `redirect_stdout` cannot suppress it. Harmless — ignore it.

## Tune

```bash
.venv/Scripts/python tools/sweep.py --param liquidation_days --values 0 2 4 6 --games 8
```

Each candidate value plays the current defaults **head-to-head**, alternating
seats on shared seeds. That is the only measurement worth trusting: both agents
sell into one shared market, so absolute scores move together and comparing them
across separate episodes will mislead you.

Sanity check: sweeping a value equal to the current default should come out near
0-0 with a margin of a few hundred coins. That is your noise floor — treat any
result smaller than it as meaningless.

Knobs live in `Tunables` at the top of `agent/strategy.py`. They are passed
explicitly rather than read from globals, precisely so two configurations can
play each other inside one episode.

## Test

```bash
.venv/Scripts/python -m pytest tests -q
```

These assert our transcribed crop/animal/market tables against the *installed*
environment source, so a mid-competition patch to the environment breaks the
build instead of silently degrading the agent.

## Current standing

| Opponent | Result |
|---|---|
| `starter` | 100% win, ~64.7k vs 3.5k |
| v1 (crop-only baseline) | 12-0, mean margin +14.3k |
| `self` | 50% (symmetric by construction) |

The v2 agent adds geese (CARE-doubled eggs + daily free fertilizer), fertilizer
sales, feed logistics with a protected cash cushion, supply-projected crop
selection, and mid-day shed drops — see [docs/NOTES.md](docs/NOTES.md) §8-9 for
the sweep evidence, including why *more* animals lose.

Measure changes with `tools/duel.py` (vs the frozen v1) or `tools/sweep.py`
(vs current defaults). Self-play win rate is pinned at ~50% because both seats
run identical code; absolute self-play scores are still useful as an economy
health check.

## Submit

```bash
.venv/Scripts/python tools/bundle.py
kaggle competitions submit kaggriculture -f submission.tar.gz -m "message"
```

Requires the Kaggle CLI authenticated (`~/.kaggle/access_token` or
`kaggle auth login`) and the competition rules accepted on the website.

Limits: 5 submissions/day, only the latest 2 stay active, 100 MiB, and the agent
runs on 1.6 vCPU / 6.5 GiB RAM.

Check progress:

```bash
kaggle competitions submissions kaggriculture
kaggle competitions leaderboard kaggriculture -s
```

## License

MIT — see [LICENSE](LICENSE). Use it freely; keep the copyright notice.
