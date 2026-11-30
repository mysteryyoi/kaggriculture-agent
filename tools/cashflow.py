"""Executed per-day cash flow for both seats of a replay.

    python tools/cashflow.py loss/v11/episode-89923707-replay.json

Why executed and not requested: an agent's recorded `market` list is what it
ASKED for. The engine fills SELL/BUY orders one unit at a time and drops the
rest when the shed runs out or cash runs out, so requested quantities can be
wildly larger than what actually happened. Comparing requested volumes is how
NOTES 18 reached a wrong conclusion about wheat.

This reconstructs executions by differencing the authoritative state between
consecutive observations:
  * money delta per player per turn  -> actual cash in/out
  * shed delta per player per item   -> actual units gained/lost
Both are recorded in the replay, so no simulation of the price curve is needed.

CAUTION on indexing: kaggle_environments stores steps[t].action as the action
that PRODUCED steps[t].observation. State at index t therefore already includes
the effect of steps[t].action.
"""

from __future__ import annotations

import json
import os
import sys
from collections import defaultdict

TPD = 24


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def analyse(path, upto_day=None):
    data = load(path)
    steps = data["steps"]
    names = data.get("info", {}).get("TeamNames", ["seat0", "seat1"])

    # money[p][t] and shed[p][t]
    money = [[], []]
    shed = [[], []]
    for st in steps:
        farms = st[0]["observation"]["farms"]
        for p in (0, 1):
            money[p].append(float(farms[p]["money"]))
            shed[p].append(dict(st[p]["observation"]["private"]["shed"]))

    n = len(steps)
    # Per-day: cash earned (positive money deltas), cash spent (negative),
    # and per-item shed inflow (production arriving) / outflow (sold or used).
    per_day = [defaultdict(lambda: defaultdict(float)) for _ in range(2)]
    for t in range(1, n):
        day = (t - 1) // TPD
        if upto_day is not None and day > upto_day:
            break
        for p in (0, 1):
            dm = money[p][t] - money[p][t - 1]
            if dm > 0:
                per_day[p][day]["cash_in"] += dm
            else:
                per_day[p][day]["cash_out"] += -dm
            a = shed[p][t - 1]
            b = shed[p][t]
            for item in set(a) | set(b):
                d = b.get(item, 0) - a.get(item, 0)
                if d > 0:
                    per_day[p][day][f"in:{item}"] += d
                elif d < 0:
                    per_day[p][day][f"out:{item}"] += -d

    final = steps[-1]
    rewards = [s.get("reward") for s in final]
    winner = 0 if (rewards[0] or 0) >= (rewards[1] or 0) else 1

    print(f"\n=== {os.path.basename(path)} ===")
    print(f"  {names[0]} {rewards[0]:,.0f}   vs   {names[1]} {rewards[1]:,.0f}"
          f"   (winner: {names[winner]})")

    days = sorted(per_day[0])
    print(f"\n  {'day':>4} | {'CASH IN':>28} | {'CASH IN':>28}")
    print(f"  {'':>4} | {names[0][:26]:>28} | {names[1][:26]:>28}")
    print("  " + "-" * 66)
    cum = [0.0, 0.0]
    for d in days:
        row = []
        for p in (0, 1):
            ci = per_day[p][d]["cash_in"]
            cum[p] += ci
            row.append(f"{ci:>10,.0f} (cum {cum[p]:>9,.0f})")
        tag = "W" if winner == 0 else "L"
        print(f"  d{d:>3} | {row[0]:>28} | {row[1]:>28}")

    # Which items actually reached the shed, whole game.
    print("\n  executed shed INFLOW (units produced/bought into shed):")
    for p in (0, 1):
        tot = defaultdict(float)
        for d in per_day[p]:
            for k, v in per_day[p][d].items():
                if k.startswith("in:"):
                    tot[k[3:]] += v
        tag = "W" if p == winner else "L"
        line = "  ".join(f"{k} {int(v)}" for k, v in
                         sorted(tot.items(), key=lambda kv: -kv[1]) if v >= 5)
        print(f"    [{tag}] {names[p][:18]:>18}: {line}")

    print("\n  executed shed OUTFLOW (units sold or consumed):")
    for p in (0, 1):
        tot = defaultdict(float)
        for d in per_day[p]:
            for k, v in per_day[p][d].items():
                if k.startswith("out:"):
                    tot[k[4:]] += v
        tag = "W" if p == winner else "L"
        line = "  ".join(f"{k} {int(v)}" for k, v in
                         sorted(tot.items(), key=lambda kv: -kv[1]) if v >= 5)
        print(f"    [{tag}] {names[p][:18]:>18}: {line}")


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    upto = None
    for a in sys.argv[1:]:
        if a.startswith("--upto="):
            upto = int(a.split("=", 1)[1])
    if not args:
        sys.exit("usage: cashflow.py <replay.json> [...] [--upto=DAY]")
    for p in args:
        analyse(p, upto)


if __name__ == "__main__":
    main()
