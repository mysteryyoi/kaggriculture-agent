"""Given identical farm assets, who extracts more - and why?

    python tools/execution_audit.py loss/v11/episode-89923707-replay.json

Strategy analysis is exhausted: the top of the ladder is a monoculture (8 cow /
6 sheep, 40 strawberry / 10 melon / 3 wheat) and we already field exactly that,
yet rate ~950 against their ~2900. The remaining difference is EXECUTION - how
many of the actions an asset can absorb actually land, and when.

For each seat this reports, per day:
  * assets held (animals, plants)
  * the action mix its units produced
  * COVERAGE: care/feed per animal, water per plant - the fraction of the
    per-asset daily opportunity actually taken
  * product left unharvested on tiles at end of day (extraction latency)
  * product actually banked into the shed

Coverage is the key column. An animal can absorb exactly one FEED, one CARE and
one COLLECT_FERTILIZER per day; a plant one WATER. Anything below 1.0 is
opportunity permanently lost - those actions cannot be made up later.
"""

from __future__ import annotations

import json
import os
import sys
from collections import defaultdict

TPD = 24
MOVES = {"NORTH", "SOUTH", "EAST", "WEST"}


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def audit(path, days=(6, 10, 14, 18, 22, 26)):
    data = load(path)
    steps = data["steps"]
    names = data.get("info", {}).get("TeamNames", ["seat0", "seat1"])
    final = steps[-1]
    rewards = [s.get("reward") for s in final]
    winner = 0 if (rewards[0] or 0) >= (rewards[1] or 0) else 1

    print(f"\n=== {os.path.basename(path)} ===")
    print(f"  {names[0]} {rewards[0]:,.0f}  vs  {names[1]} {rewards[1]:,.0f}"
          f"   (winner {names[winner]})")

    # Per-day action counts and asset counts per seat.
    acts = [defaultdict(lambda: defaultdict(int)) for _ in range(2)]
    assets = [dict() for _ in range(2)]
    leftover = [defaultdict(int) for _ in range(2)]

    for t in range(1, len(steps)):
        day = (t - 1) // TPD
        for p in (0, 1):
            a = steps[t][p].get("action") or {}
            units = [a.get("farmer") or ["PASS"]] + (a.get("hands") or [])
            for u in units:
                op = u[0] if isinstance(u, list) and u else "PASS"
                key = "MOVE" if op in MOVES else op
                acts[p][day][key] += 1
                if op == "HARVEST":
                    # Distinguish animal vs plant harvests by what is on the tile.
                    pass

    for day in range(30):
        t = min(day * TPD + TPD - 1, len(steps) - 1)
        for p in (0, 1):
            farm = steps[t][p if False else 0]["observation"]["farms"][p]
            n_an = n_pl = held = 0
            for row in farm["tiles"]:
                for tile in row:
                    if not isinstance(tile, dict):
                        continue
                    if tile.get("animal"):
                        n_an += 1
                        held += tile.get("yield_units", 0)
                    elif tile.get("kind") == "PLANT":
                        n_pl += 1
                        held += tile.get("yield_units", 0)
            assets[p][day] = (n_an, n_pl)
            leftover[p][day] = held

    hdr = f"  {'day':>4} | {'animals':>7} {'plants':>6} | {'CARE':>5} {'FEED':>5} {'FERT':>5} {'WATER':>6} {'HARV':>5} | {'care/an':>8} {'feed/an':>8} {'wat/pl':>7} | {'left':>5}"
    for p in (0, 1):
        tag = "W" if p == winner else "L"
        print(f"\n  [{tag}] {names[p]}")
        print(hdr)
        for day in days:
            if day not in assets[p]:
                continue
            n_an, n_pl = assets[p][day]
            d = acts[p][day]
            care, feed = d.get("CARE", 0), d.get("FEED", 0)
            fert, water = d.get("COLLECT_FERTILIZER", 0), d.get("WATER", 0)
            harv = d.get("HARVEST", 0)
            cpa = care / n_an if n_an else 0
            fpa = feed / n_an if n_an else 0
            wpp = water / n_pl if n_pl else 0
            print(f"  d{day:>3} | {n_an:>7} {n_pl:>6} | {care:>5} {feed:>5} {fert:>5} "
                  f"{water:>6} {harv:>5} | {cpa:>8.2f} {fpa:>8.2f} {wpp:>7.2f} | "
                  f"{leftover[p][day]:>5}")

    # Whole-game coverage summary.
    print("\n  whole-game coverage (1.00 = every asset served every day):")
    for p in (0, 1):
        tot_care = tot_feed = tot_fert = tot_water = tot_harv = 0
        an_days = pl_days = 0
        for day in range(30):
            n_an, n_pl = assets[p].get(day, (0, 0))
            an_days += n_an
            pl_days += n_pl
            d = acts[p][day]
            tot_care += d.get("CARE", 0)
            tot_feed += d.get("FEED", 0)
            tot_fert += d.get("COLLECT_FERTILIZER", 0)
            tot_water += d.get("WATER", 0)
            tot_harv += d.get("HARVEST", 0)
        tag = "W" if p == winner else "L"
        print(f"    [{tag}] {names[p][:20]:>20}: "
              f"care {tot_care / max(1, an_days):.2f}  feed {tot_feed / max(1, an_days):.2f}  "
              f"fert {tot_fert / max(1, an_days):.2f}  water {tot_water / max(1, pl_days):.2f}  "
              f"| harvests {tot_harv}  animal-days {an_days}  plant-days {pl_days}")


def main():
    args = sys.argv[1:]
    if not args:
        sys.exit("usage: execution_audit.py <replay.json> [...]")
    import glob
    paths = []
    for a in args:
        paths += sorted(glob.glob(a)) if "*" in a else (
            sorted(glob.glob(os.path.join(a, "*.json"))) if os.path.isdir(a) else [a])
    for p in paths:
        audit(p)


if __name__ == "__main__":
    main()
