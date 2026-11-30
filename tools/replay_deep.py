"""Deep-dive a replay: money curves, asset builds, sell patterns per seat.

    python tools/replay_deep.py loss/"top wins"
    python tools/replay_deep.py loss/89473591.json
"""

from __future__ import annotations

import glob
import json
import os
import sys
from collections import defaultdict


def census(farm):
    animals, plants = defaultdict(int), defaultdict(int)
    coops = pastures = weeds = 0
    for row in farm["tiles"]:
        for t in row:
            if isinstance(t, dict):
                if t.get("animal"):
                    animals[t["animal"]] += 1
                elif t.get("kind") == "PLANT":
                    plants[t["crop"]] += 1
                elif t.get("kind") == "WEED":
                    weeds += 1
                elif t.get("kind") == "COOP":
                    coops += 1
                elif t.get("kind") == "PASTURE":
                    pastures += 1
    return dict(animals), dict(plants), weeds, coops, pastures


def analyze(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    steps = data["steps"]
    names = data.get("info", {}).get("TeamNames", ["seat0", "seat1"])
    final = steps[-1]
    rewards = [s.get("reward") for s in final]

    print(f"\n### {os.path.basename(path)}")
    winner = 0 if (rewards[0] or 0) >= (rewards[1] or 0) else 1
    print(f"  {names[0]} = {rewards[0]:,.0f}  vs  {names[1]} = {rewards[1]:,.0f}"
          f"   -> winner: {names[winner]}")

    # Money at checkpoints.
    for pid in (0, 1):
        curve = []
        for d in (3, 6, 9, 12, 15, 18, 21, 24, 27, 29):
            idx = min(d * 24 + 23, len(steps) - 1)
            curve.append(f"{steps[idx][0]['observation']['farms'][pid]['money']:>8,.0f}")
        tag = "W" if pid == winner else "L"
        print(f"  [{tag}] {names[pid][:20]:>20} money: " + " ".join(curve))

    # Census at d8 / d16 / d29 for both.
    for d in (8, 16, 29):
        idx = min(d * 24, len(steps) - 1)
        farms = steps[idx][0]["observation"]["farms"]
        for pid in (0, 1):
            a, p, w, c, pa = census(farms[pid])
            tag = "W" if pid == winner else "L"
            print(f"  [{tag}] d{d:>2} {names[pid][:14]:>14}: animals={a} plants={p} "
                  f"weeds={w} empty_structs={c + pa}")

    # Cumulative sells + buys by product, and hire/land counts, per seat.
    for pid in (0, 1):
        sells, buys = defaultdict(int), defaultdict(int)
        hires = land = 0
        first_animal_buy = {}
        for si, step in enumerate(steps[1:], start=1):
            a = step[pid].get("action") or {}
            for order in (a.get("market") or []):
                if not (isinstance(order, list) and order):
                    continue
                if order[0] == "SELL" and len(order) >= 3:
                    sells[order[1]] += int(order[2])
                elif order[0] == "BUY_PRODUCT" and len(order) >= 3:
                    buys[order[1]] += int(order[2])
                elif order[0] == "BUY_ANIMAL" and len(order) >= 3:
                    buys[order[1]] += int(order[2])
                    first_animal_buy.setdefault(order[1], (si - 1) // 24)
                elif order[0] == "HIRE":
                    hires += 1
                elif order[0] == "BUY_LAND":
                    land += 1
        tag = "W" if pid == winner else "L"
        print(f"  [{tag}] {names[pid][:14]:>14} sells={dict(sells)}")
        print(f"       buys={dict(buys)} hires={hires} land={land} "
              f"first_animal_buy_day={first_animal_buy}")
    return names[winner], rewards[winner]


def main():
    paths = []
    for a in sys.argv[1:]:
        if os.path.isdir(a):
            paths += sorted(glob.glob(os.path.join(a, "*.json")))
        else:
            paths += sorted(glob.glob(a))
    if not paths:
        sys.exit("no replays found")
    winners = []
    for p in paths:
        try:
            winners.append(analyze(p))
        except Exception as e:
            print(f"  !! failed on {p}: {e}")
    print("\n=== winner scores ===")
    for name, score in winners:
        print(f"  {score:>10,.0f}  {name}")


if __name__ == "__main__":
    main()
