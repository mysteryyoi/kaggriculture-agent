"""Score the current agent against a fixed, diverse opponent pool.

    python tools/gauntlet.py --games 4

Why this exists: duelling the agent against a mirror of itself (tools/duel.py
with A == B, or tools/sweep.py against current defaults) has a pathology —
identical agents harvest and dump on the same turns, so they crash prices for
each other and *any* desync scores well. That makes almost every deviation look
like an improvement.

This pool holds several structurally different economies fixed, so a change is
only rewarded if it beats strategies that are not just perturbed copies of the
candidate. Treat the aggregate win rate as the headline number and the
per-opponent breakdown as the diagnostic.

Add an opponent by appending to POOL. Keep entries stable over time — the pool
is a benchmark, and silently changing it invalidates comparisons with earlier
runs recorded in docs/NOTES.md.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    from kaggle_environments import make

from agent.strategy import DEFAULTS, act as v2_act  # noqa: E402
import baselines.v1_strategy as v1  # noqa: E402


def tuned(**overrides):
    """A v2 agent running a different economy."""
    tun = DEFAULTS.replace(**overrides)

    def _act(obs, config=None):
        return v2_act(obs, config, tun)
    return _act


# (name, act_callable_or_builtin_name). Fixed benchmark - do not reorder or edit
# casually; docs/NOTES.md records results against this exact pool.
POOL = [
    ("starter", "starter"),
    ("v1-crop-only", v1.act),
    ("v2-no-animals", tuned(animal_plan=[(0, {})])),
    ("v2-goose-heavy", tuned(animal_plan=[(0, {"GOOSE": 4}), (3, {"GOOSE": 10})])),
    ("v2-with-cows", tuned(animal_plan=[(0, {"GOOSE": 2}), (4, {"GOOSE": 4, "COW": 3})])),
    ("v2-hoarder", tuned(sell_floor_fraction=0.95, fragile_sell_floor_fraction=1.0,
                         liquidation_days=2)),
    ("v2-dumper", tuned(sell_floor_fraction=0.35, fragile_sell_floor_fraction=0.4,
                        liquidation_days=12)),
    ("v2-lean-labor", tuned(target_hands_by_day=[(0, 2), (3, 5)], max_hands=6)),
]


def wrap(fn):
    if isinstance(fn, str):
        return fn  # built-in agent name

    def _agent(obs, config=None):
        try:
            return fn(dict(obs), dict(config) if config else {})
        except Exception:
            import traceback
            traceback.print_exc()
            return {"farmer": ["PASS"], "hands": [], "market": []}
    return _agent


def candidate(obs, config=None):
    try:
        return v2_act(dict(obs), dict(config) if config else {})
    except Exception:
        import traceback
        traceback.print_exc()
        return {"farmer": ["PASS"], "hands": [], "market": []}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--games", type=int, default=4, help="games per opponent (seats alternate)")
    p.add_argument("--steps", type=int, default=720)
    p.add_argument("--seed", type=int, default=31337)
    p.add_argument("--only", default=None, help="substring filter on opponent name")
    args = p.parse_args()

    pool = [(n, a) for n, a in POOL if not args.only or args.only in n]

    print(f"gauntlet: {args.games} games vs each of {len(pool)} opponents\n")
    print(f"{'opponent':>16}  {'W-L-T':>9}  {'winrate':>8}  {'mean margin':>13}")
    print("-" * 54)

    total_w = total_l = total_t = 0
    all_margins = []
    rows = []
    for name, opp in pool:
        opp_agent = wrap(opp)
        w = t = 0
        margins = []
        for i in range(args.games):
            env = make("kaggriculture",
                       configuration={"episodeSteps": args.steps, "seed": args.seed + i})
            seat = i % 2
            env.run([candidate, opp_agent] if seat == 0 else [opp_agent, candidate])
            r = [s["reward"] for s in env.steps[-1]]
            margin = r[seat] - r[1 - seat]
            margins.append(margin)
            if margin > 0:
                w += 1
            elif margin == 0:
                t += 1
        losses = args.games - w - t
        total_w += w
        total_l += losses
        total_t += t
        all_margins += margins
        mean_margin = statistics.mean(margins)
        rows.append((mean_margin, name))
        print(f"{name:>16}  {w:>3}-{losses:<2}-{t:<2}  {w / args.games:>7.0%}  "
              f"{mean_margin:>+13,.0f}")

    n = total_w + total_l + total_t
    print("-" * 54)
    print(f"{'TOTAL':>16}  {total_w:>3}-{total_l:<2}-{total_t:<2}  {total_w / n:>7.0%}  "
          f"{statistics.mean(all_margins):>+13,.0f}")

    rows.sort()
    print(f"\nweakest matchup: {rows[0][1]} ({rows[0][0]:+,.0f})")


if __name__ == "__main__":
    main()
