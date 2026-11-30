"""Summarize downloaded ladder replays: who won, money curves, economies used.

    python tools/replay_stats.py replays/*.json
    python tools/replay_stats.py replays        # a directory works too

Identifies which seat is ours by matching the submission id in the replay's
info block when present; otherwise prints both seats' stats and leaves the
attribution to the reader.
"""

from __future__ import annotations

import glob
import json
import os
import sys


def farm_census(farm):
    animals, plants = {}, {}
    weeds = 0
    for row in farm["tiles"]:
        for t in row:
            if isinstance(t, dict):
                if t.get("animal"):
                    animals[t["animal"]] = animals.get(t["animal"], 0) + 1
                elif t.get("kind") == "PLANT":
                    plants[t["crop"]] = plants.get(t["crop"], 0) + 1
                elif t.get("kind") == "WEED":
                    weeds += 1
    return animals, plants, weeds


def summarize(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    steps = data["steps"]
    info = data.get("info", {})
    team_names = info.get("TeamNames", ["?", "?"])
    final = steps[-1]
    rewards = [s.get("reward") for s in final]
    statuses = [s.get("status") for s in final]

    # Money trajectory + peak-day census from the last step's shared farm view.
    obs0 = final[0]["observation"]
    farms = obs0["farms"]

    print(f"\n=== {os.path.basename(path)} ===")
    print(f"teams: {team_names}   statuses: {statuses}")
    for i, farm in enumerate(farms):
        animals, plants, weeds = farm_census(farm)
        name = team_names[i] if i < len(team_names) else f"seat{i}"
        print(f"  seat {i} ({name}): final={rewards[i]:>10,.0f}  "
              f"quadrants={len(farm.get('unlocked_quadrants', []))}  "
              f"animals={animals}  plants={plants}  weeds={weeds}")

    # Money at a few checkpoints (day 5/10/15/20/25) from intermediate steps.
    tpd = 24
    checkpoints = [5, 10, 15, 20, 25]
    lines = {0: [], 1: []}
    for d in checkpoints:
        idx = min(d * tpd, len(steps) - 1)
        f0 = steps[idx][0]["observation"]["farms"]
        for i in (0, 1):
            lines[i].append(f"d{d}:{f0[i]['money']:>8,.0f}")
    for i in (0, 1):
        print(f"  seat {i} money: " + "  ".join(lines[i]))
    return rewards, team_names


def main():
    args = sys.argv[1:]
    paths = []
    for a in args:
        if os.path.isdir(a):
            paths += sorted(glob.glob(os.path.join(a, "*.json")))
        else:
            paths += sorted(glob.glob(a))
    if not paths:
        sys.exit("no replay files found")
    for p in paths:
        summarize(p)


if __name__ == "__main__":
    main()
