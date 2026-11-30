"""A/B one tunable head-to-head against the current defaults.

    python tools/sweep.py --param liquidation_days --values 0 1 2 3 5 --games 8

Each candidate value plays the default configuration directly, alternating
seats, on a shared set of seeds. Head-to-head is the only measurement that
means anything here: both agents sell into one market, so absolute scores move
together and comparing them across separate episodes is misleading.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import io
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    from kaggle_environments import make

from agent.strategy import DEFAULTS, Tunables, act  # noqa: E402


def make_agent(tun: Tunables):
    def _agent(obs, config=None):
        try:
            return act(dict(obs), dict(config) if config else {}, tun)
        except Exception:
            import traceback
            traceback.print_exc()
            return {"farmer": ["PASS"], "hands": [], "market": []}
    return _agent


def duel(tun_a: Tunables, tun_b: Tunables, games: int, steps: int, seed: int):
    """Return (wins_for_a, ties, margins) with seats alternating."""
    a, b = make_agent(tun_a), make_agent(tun_b)
    wins = ties = 0
    margins = []
    for i in range(games):
        env = make("kaggriculture", configuration={"episodeSteps": steps, "seed": seed + i})
        a_seat = i % 2
        env.run([a, b] if a_seat == 0 else [b, a])
        rewards = [s["reward"] for s in env.steps[-1]]
        margin = rewards[a_seat] - rewards[1 - a_seat]
        margins.append(margin)
        if margin > 0:
            wins += 1
        elif margin == 0:
            ties += 1
    return wins, ties, margins


def parse_value(text: str):
    try:
        return ast.literal_eval(text)
    except (ValueError, SyntaxError):
        return text


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--param", required=True, help="tunable name, e.g. liquidation_days")
    p.add_argument("--values", nargs="+", required=True,
                   help="values to try; parsed as Python literals")
    p.add_argument("--games", type=int, default=8)
    p.add_argument("--steps", type=int, default=720)
    p.add_argument("--seed", type=int, default=4242)
    args = p.parse_args()

    if args.param not in Tunables.__slots__:
        sys.exit(f"unknown tunable {args.param!r}; choose from {list(Tunables.__slots__)}")

    baseline = getattr(DEFAULTS, args.param)
    print(f"{args.param}: candidate vs default ({baseline!r}), "
          f"{args.games} games x {args.steps} steps\n")
    print(f"{'value':>14}  {'W-L-T':>9}  {'winrate':>8}  {'mean margin':>13}")
    print("-" * 52)

    rows = []
    for raw in args.values:
        value = parse_value(raw)
        candidate = DEFAULTS.replace(**{args.param: value})
        wins, ties, margins = duel(candidate, DEFAULTS, args.games, args.steps, args.seed)
        losses = args.games - wins - ties
        winrate = wins / args.games
        mean_margin = statistics.mean(margins)
        rows.append((mean_margin, value, wins, losses, ties, winrate))
        flag = "  <- default" if value == baseline else ""
        print(f"{str(value):>14}  {wins:>3}-{losses:<2}-{ties:<2}  {winrate:>7.0%}  "
              f"{mean_margin:>+13,.0f}{flag}")

    rows.sort(reverse=True)
    print(f"\nbest: {args.param}={rows[0][1]!r} (mean margin {rows[0][0]:+,.0f})")
    print("Margins of a few hundred coins are noise - widen --games before acting.")


if __name__ == "__main__":
    main()
