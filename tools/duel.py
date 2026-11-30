"""Duel two strategy modules head-to-head in shared episodes.

    python tools/duel.py --a agent.strategy --b baselines.v1_strategy --games 8

Both modules must expose act(obs, config=None, ...). Seats alternate, seeds are
shared, and only the margin between the two matters — absolute scores are
coupled through the shared market.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import io
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    from kaggle_environments import make


def wrap(act):
    def _agent(obs, config=None):
        try:
            return act(dict(obs), dict(config) if config else {})
        except Exception:
            import traceback
            traceback.print_exc()
            return {"farmer": ["PASS"], "hands": [], "market": []}
    return _agent


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--a", default="agent.strategy", help="module for side A (the candidate)")
    p.add_argument("--b", default="baselines.v1_strategy", help="module for side B")
    p.add_argument("--games", type=int, default=8)
    p.add_argument("--steps", type=int, default=720)
    p.add_argument("--seed", type=int, default=9000)
    args = p.parse_args()

    act_a = wrap(importlib.import_module(args.a).act)
    act_b = wrap(importlib.import_module(args.b).act)

    wins = ties = 0
    margins, a_scores, b_scores = [], [], []
    for i in range(args.games):
        env = make("kaggriculture",
                   configuration={"episodeSteps": args.steps, "seed": args.seed + i})
        a_seat = i % 2
        env.run([act_a, act_b] if a_seat == 0 else [act_b, act_a])
        rewards = [s["reward"] for s in env.steps[-1]]
        a, b = rewards[a_seat], rewards[1 - a_seat]
        margin = a - b
        margins.append(margin)
        a_scores.append(a)
        b_scores.append(b)
        if margin > 0:
            wins += 1
        elif margin == 0:
            ties += 1
        print(f"game {i + 1:>2}  seat {a_seat}  A={a:>10,.0f}  B={b:>10,.0f}  "
              f"margin={margin:>+10,.0f}")

    losses = args.games - wins - ties
    print("\n" + "=" * 60)
    print(f"A ({args.a}) vs B ({args.b}): {wins}W {losses}L {ties}T")
    print(f"mean margin {statistics.mean(margins):+,.0f}   "
          f"A mean {statistics.mean(a_scores):,.0f}   B mean {statistics.mean(b_scores):,.0f}")


if __name__ == "__main__":
    main()
