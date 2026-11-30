"""Run Kaggriculture episodes locally and report win rate.

    python tools/run_local.py --games 10 --opponent starter
    python tools/run_local.py --games 4 --opponent main.py --replay out/replay.json
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# kaggle_environments dumps a few hundred lines of OpenSpiel game registry noise
# to stdout on import. Swallow it so the results are readable.
import contextlib  # noqa: E402
import io  # noqa: E402

with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    from kaggle_environments import make  # noqa: E402

from main import agent as our_agent  # noqa: E402

BUILTINS = {"pass", "random", "starter"}


def resolve(name):
    if name in BUILTINS:
        return name
    if name in ("self", "us", "main.py"):
        return our_agent
    return name  # treat as a path to a .py file


def run(games, opponent, steps, seed, replay_path, quiet):
    opp = resolve(opponent)
    results = []
    for i in range(games):
        cfg = {"episodeSteps": steps}
        if seed is not None:
            cfg["seed"] = seed + i
        env = make("kaggriculture", configuration=cfg, debug=not quiet)
        # Alternate seats so we measure strategy, not first-player advantage.
        agents = [our_agent, opp] if i % 2 == 0 else [opp, our_agent]
        our_seat = 0 if i % 2 == 0 else 1

        t0 = time.time()
        env.run(agents)
        elapsed = time.time() - t0

        final = env.steps[-1]
        rewards = [s["reward"] for s in final]
        statuses = [s["status"] for s in final]
        ours, theirs = rewards[our_seat], rewards[1 - our_seat]
        outcome = "WIN " if ours > theirs else ("LOSS" if ours < theirs else "TIE ")
        results.append((outcome, ours, theirs, elapsed, statuses))

        print(f"game {i + 1:>3}  seat {our_seat}  {outcome}  "
              f"us={ours:>10,.0f}  them={theirs:>10,.0f}  "
              f"{elapsed:5.1f}s  {statuses}")

        if replay_path and i == 0:
            os.makedirs(os.path.dirname(replay_path) or ".", exist_ok=True)
            with open(replay_path, "w") as f:
                json.dump(env.toJSON(), f)
            print(f"  replay -> {replay_path}")

    wins = sum(1 for r in results if r[0] == "WIN ")
    ties = sum(1 for r in results if r[0] == "TIE ")
    ours = [r[1] for r in results]
    theirs = [r[2] for r in results]
    errors = [r[4] for r in results if any(s not in ("DONE", "ACTIVE", "INACTIVE") for s in r[4])]

    print("\n" + "=" * 64)
    print(f"vs {opponent}: {wins}W {games - wins - ties}L {ties}T over {games} games "
          f"({wins / games:.0%} win rate)")
    print(f"our money   mean={statistics.mean(ours):,.0f}  median={statistics.median(ours):,.0f}  "
          f"min={min(ours):,.0f}  max={max(ours):,.0f}")
    print(f"their money mean={statistics.mean(theirs):,.0f}")
    if errors:
        print(f"!! {len(errors)} game(s) had a non-DONE status: {errors}")
    return wins, games


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--games", type=int, default=6)
    p.add_argument("--opponent", default="starter",
                   help="pass | random | starter | self | path/to/agent.py")
    p.add_argument("--steps", type=int, default=720)
    p.add_argument("--seed", type=int, default=1234, help="base seed; +1 per game")
    p.add_argument("--replay", default=None, help="write game 1's replay JSON here")
    p.add_argument("--quiet", action="store_true", help="disable env debug output")
    a = p.parse_args()
    run(a.games, a.opponent, a.steps, a.seed, a.replay, a.quiet)


if __name__ == "__main__":
    main()
