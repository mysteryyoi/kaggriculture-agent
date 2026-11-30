"""Compare EXECUTION between our agent and top-ladder agents, from replays.

Census tools (`ladder_report.py`) answer "what did they build?" - and the answer
has been "the same thing we build" for three straight scrapes. This answers the
harder question: given the same build, what do they *do better*?

Replays record each seat's own `private` block, so shed occupancy and banked
volume are recoverable for BOTH players - not just ours. That makes the two
metrics that actually decide games measurable:

  banked / produced   how much of what the farm grows ever reaches the shed
                      (NOTES 29 measured us at ~50%)
  shed occupancy      time spent at the 100-item cap, where every further
                      harvest is silently discarded (NOTES 39)

    python tools/exec_diff.py ladder/raw/*.json
    python tools/exec_diff.py --local            # add a fresh self-play game
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent import game  # noqa: E402

TURNS = 24
OURS = "op_star_platinum"


def _tile_yields(farm):
    """{(x, y): yield_units} for every producing tile."""
    out = {}
    for y, row in enumerate(farm["tiles"]):
        for x, t in enumerate(row):
            if isinstance(t, dict) and ("animal" in t or t.get("kind") == "PLANT"):
                key = t.get("crop") or game.ANIMALS[t["animal"]].product
                out[(x, y)] = (key, int(t.get("yield_units", 0) or 0))
    return out


def analyse(steps, pid):
    """Produced / banked / shed occupancy for one seat over a whole episode."""
    produced = defaultdict(int)
    banked = defaultdict(int)
    occupancy = []
    prev_tiles = None
    prev_shed = None
    passes = acts = 0

    for i, step in enumerate(steps):
        obs = step[0]["observation"]
        farm = obs["farms"][pid]
        tiles = _tile_yields(farm)

        # Production: any increase in yield_units on a tile that stayed put.
        if prev_tiles is not None:
            for pos, (item, now) in tiles.items():
                was = prev_tiles.get(pos)
                if was and was[0] == item and now > was[1]:
                    produced[item] += now - was[1]
        prev_tiles = tiles

        priv = step[pid]["observation"].get("private") or {}
        shed = {k: v for k, v in (priv.get("shed") or {}).items()
                if isinstance(v, int)}
        if prev_shed is not None:
            for item, n in shed.items():
                if item in game.PRODUCTS and n > prev_shed.get(item, 0):
                    banked[item] += n - prev_shed.get(item, 0)
        prev_shed = shed
        if i % TURNS == 0:
            occupancy.append(sum(shed.values()))

        a = step[pid].get("action")
        if isinstance(a, dict):
            for u in [a.get("farmer")] + list(a.get("hands") or []):
                if isinstance(u, list) and u:
                    acts += 1
                    if u[0] == "PASS":
                        passes += 1

    money = [round(steps[min(d * TURNS, len(steps) - 1)][0]
                   ["observation"]["farms"][pid]["money"])
             for d in range(0, 30, 3)]
    return {"produced": dict(produced), "banked": dict(banked),
            "occupancy": occupancy, "money": money,
            "pass_rate": passes / max(1, acts), "unit_turns": acts,
            "reward": steps[-1][pid].get("reward")}


def summarise(label, r):
    prod = sum(r["produced"].get(p, 0) for p in game.PRODUCTS)
    bank = sum(r["banked"].get(p, 0) for p in game.PRODUCTS)
    occ = r["occupancy"]
    jam = sum(1 for n in occ if n >= 95)
    peak = max(occ) if occ else 0
    mean_occ = sum(occ) / max(1, len(occ))
    print(f"  {label:<26} reward {r['reward'] or 0:>9,.0f} | "
          f"produced {prod:>5} banked {bank:>5} ({bank / max(1, prod):>4.0%}) | "
          f"shed mean {mean_occ:>5.1f} peak {peak:>3} jam-days {jam:>2} | "
          f"PASS {r['pass_rate']:>4.0%}")
    return {"prod": prod, "bank": bank, "rate": bank / max(1, prod),
            "jam": jam, "mean_occ": mean_occ, "pass": r["pass_rate"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("replays", nargs="*", default=[])
    ap.add_argument("--local", action="store_true",
                    help="also run a fresh self-play game for comparison")
    a = ap.parse_args()

    paths = []
    for pat in (a.replays or [os.path.join(ROOT, "ladder", "raw", "*.json")]):
        paths.extend(sorted(glob.glob(pat)))

    winners, ours = [], []
    print("=== per-seat execution ===")
    for p in paths:
        try:
            d = json.load(open(p, encoding="utf-8"))
        except Exception as e:
            print(f"  !! {os.path.basename(p)}: {type(e).__name__}")
            continue
        steps = d["steps"]
        names = d.get("info", {}).get("TeamNames", ["seat0", "seat1"])
        rewards = [s.get("reward") or 0 for s in steps[-1]]
        win = 0 if rewards[0] >= rewards[1] else 1
        print(f"\n{os.path.basename(p)}  ({names[0]} {rewards[0]:,.0f} vs "
              f"{names[1]} {rewards[1]:,.0f})")
        for pid in (0, 1):
            tag = "WIN " if pid == win else "lose"
            label = f"{tag} {names[pid][:20]}"
            s = summarise(label, analyse(steps, pid))
            (ours if names[pid] == OURS else winners if pid == win else []).append(s)

    if a.local:
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            from kaggle_environments import make
        from main import agent as our_agent
        env = make("kaggriculture",
                   configuration={"episodeSteps": 720, "seed": 4242}, debug=False)
        env.run([our_agent, our_agent])
        print("\nlocal self-play seed 4242")
        ours.append(summarise("US (local)", analyse(env.steps, 0)))

    def avg(rows, key):
        return sum(r[key] for r in rows) / len(rows) if rows else float("nan")

    print("\n=== aggregate ===")
    for label, rows in (("top-10 winners", winners), ("us", ours)):
        if not rows:
            continue
        print(f"  {label:<16} n={len(rows):<3} banked/produced {avg(rows,'rate'):>5.0%}  "
              f"mean shed {avg(rows,'mean_occ'):>5.1f}  jam-days {avg(rows,'jam'):>4.1f}  "
              f"PASS {avg(rows,'pass'):>4.0%}")


if __name__ == "__main__":
    main()
