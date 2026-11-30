"""Aggregate mined ladder summaries into a meta report.

    python tools/ladder_report.py                 # all mined summaries
    python tools/ladder_report.py --top 20        # only ranks <= 20

Answers the questions our hand-picked replay sample could not: is the herd
build universal or a local fashion, does everyone buy feed wheat, how many
quadrants, and is the wheat carry trade real or two players' quirk.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import statistics
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUMMARY_DIR = os.path.join(ROOT, "ladder", "summaries")


def _end_times():
    """episode_id -> end_time, from the crawl index.

    Older summaries predate the `end_time` field, and the environment has been
    rebalanced mid-season, so dating a summary is the only way to know which
    ruleset it describes.
    """
    path = os.path.join(ROOT, "ladder", "index.json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        idx = json.load(f)
    return {str(k): str(v.get("end_time", "")) for k, v in idx.get("episodes", {}).items()}


def load(top, since=None):
    times = _end_times() if since else {}
    rows = []
    for p in sorted(glob.glob(os.path.join(SUMMARY_DIR, "*.json"))):
        with open(p, encoding="utf-8") as f:
            s = json.load(f)
        src = s.get("source", {})
        if top and src.get("rank", 999) > top:
            continue
        if since:
            eid = str(s.get("episode_id", os.path.basename(p)[:-5]))
            when = s.get("end_time") or times.get(eid, "")
            if when[:10] < since:
                continue
        # Keep only the winning seat, attributed to the ranked team.
        name = src.get("team_name")
        seats = s["seats"]
        seat = next((x for x in seats if x["name"] == name), None)
        if seat is None:
            seat = max(seats, key=lambda x: x["reward"] or 0)
        if (seat["reward"] or 0) <= 0:
            continue
        rows.append((src, seat))
    return rows


def pct(n, d):
    return f"{n}/{d} ({n / d:.0%})" if d else "n/a"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=0, help="only ranks <= this")
    ap.add_argument("--since", default=None, metavar="YYYY-MM-DD",
                    help="only episodes finishing on/after this date. Use the "
                         "last environment patch date so the census describes "
                         "one ruleset (2026-08-07 = town rebalance).")
    args = ap.parse_args()

    rows = load(args.top, args.since)
    if not rows:
        raise SystemExit("no summaries found - run tools/scrape_ladder.py mine")
    n = len(rows)
    label = f"top-{args.top}" if args.top else "all mined"
    if args.since:
        label += f", since {args.since}"
    print(f"=== ladder meta report ({label}): {n} winning games, "
          f"{len({s['team_id'] for s, _ in rows})} teams ===\n")

    scores = [seat["reward"] for _, seat in rows]
    print(f"winner coins: median {statistics.median(scores):,.0f}  "
          f"mean {statistics.mean(scores):,.0f}  "
          f"max {max(scores):,.0f}  min {min(scores):,.0f}\n")

    # --- Livestock ---
    print("--- livestock at day 16 ---")
    animal_users = Counter()
    counts = defaultdict(list)
    herd_sizes = []
    for _, seat in rows:
        c16 = next((c for c in seat["census"] if c["day"] == 16), None)
        if not c16:
            continue
        a = c16["animals"]
        herd_sizes.append(sum(a.values()))
        for k, v in a.items():
            animal_users[k] += 1
            counts[k].append(v)
    for k in ("COW", "SHEEP", "GOOSE"):
        if counts[k]:
            print(f"  {k:<6} used by {pct(animal_users[k], n):<14} "
                  f"median {statistics.median(counts[k]):.0f}  max {max(counts[k])}")
        else:
            print(f"  {k:<6} used by {pct(0, n)}")
    if herd_sizes:
        print(f"  total herd: median {statistics.median(herd_sizes):.0f}  "
              f"p90 {sorted(herd_sizes)[int(len(herd_sizes) * .9)]}  max {max(herd_sizes)}")
    zero = sum(1 for h in herd_sizes if h == 0)
    print(f"  no animals at all: {pct(zero, len(herd_sizes))}\n")

    # --- First purchase timing ---
    print("--- first purchase day (median) ---")
    firsts = defaultdict(list)
    for _, seat in rows:
        for item, d in (seat.get("first_buy_day") or {}).items():
            firsts[item].append(d)
    for item in ("COW", "SHEEP", "GOOSE", "STRAWBERRY", "MELON", "WHEAT"):
        if firsts.get(item):
            v = firsts[item]
            print(f"  {item:<11} day {statistics.median(v):>4.0f}   "
                  f"(bought in {pct(len(v), n)})")
    print()

    # --- Feed strategy ---
    print("--- feed wheat: bought vs grown ---")
    wheat_bought = [seat["buys"].get("WHEAT", 0) for _, seat in rows]
    big_buyers = sum(1 for w in wheat_bought if w >= 300)
    print(f"  median wheat bought: {statistics.median(wheat_bought):,.0f}")
    print(f"  buying >=300 wheat: {pct(big_buyers, n)}")
    wheat_tiles = []
    for _, seat in rows:
        c16 = next((c for c in seat["census"] if c["day"] == 16), None)
        if c16:
            wheat_tiles.append(c16["plants"].get("WHEAT", 0))
    if wheat_tiles:
        print(f"  wheat TILES at d16: median {statistics.median(wheat_tiles):.0f}  "
              f"max {max(wheat_tiles)}\n")

    # --- Land ---
    print("--- land ---")
    lands = [seat["land_buys"] for _, seat in rows]
    print(f"  land buys: {dict(sorted(Counter(lands).items()))}  "
          f"median {statistics.median(lands):.0f}")
    quads = []
    for _, seat in rows:
        c29 = next((c for c in seat["census"] if c["day"] == 29), None)
        if c29:
            quads.append(c29["quadrants"])
    print(f"  final quadrants: {dict(sorted(Counter(quads).items()))}\n")

    # --- Labor ---
    hires = [seat["hires"] for _, seat in rows]
    print("--- labor ---")
    print(f"  hires/game: median {statistics.median(hires):,.0f}  "
          f"p10 {sorted(hires)[len(hires) // 10]}  max {max(hires):,}\n")

    # --- Crops at d16 ---
    print("--- crop tiles at day 16 (median among users) ---")
    crop_users, crop_counts = Counter(), defaultdict(list)
    for _, seat in rows:
        c16 = next((c for c in seat["census"] if c["day"] == 16), None)
        if not c16:
            continue
        for k, v in c16["plants"].items():
            crop_users[k] += 1
            crop_counts[k].append(v)
    for k, cnt in crop_users.most_common():
        print(f"  {k:<11} {pct(cnt, n):<14} median {statistics.median(crop_counts[k]):.0f}"
              f"  max {max(crop_counts[k])}")
    print()

    # --- Wheat carry trade ---
    print("--- wheat carry trade (buy wheat, resell) ---")
    traders = 0
    ratios = []
    for _, seat in rows:
        b = seat["buys"].get("WHEAT", 0)
        s = seat["sells"].get("WHEAT", 0)
        if b >= 200 and s >= 0.5 * b:
            traders += 1
            ratios.append(s / b)
    print(f"  resell >=50% of wheat bought: {pct(traders, n)}")
    if ratios:
        print(f"  median resell ratio among them: {statistics.median(ratios):.2f}")
    extreme = [(seat["buys"].get("WHEAT", 0), src["team_name"], src["rank"])
               for src, seat in rows if seat["buys"].get("WHEAT", 0) > 3000]
    if extreme:
        print(f"  outlier wheat volumes (>3000): {sorted(extreme, reverse=True)[:5]}")
    print()

    # --- Revenue mix ---
    print("--- revenue mix: units sold per game (median) ---")
    sold = defaultdict(list)
    for _, seat in rows:
        for k, v in seat["sells"].items():
            sold[k].append(v)
    for k in sorted(sold, key=lambda k: -statistics.median(sold[k])):
        print(f"  {k:<11} sold by {pct(len(sold[k]), n):<14} "
              f"median {statistics.median(sold[k]):>6,.0f}")

    # --- Money curve ---
    print("\n--- median money curve (day 0,3,...,27) ---")
    curves = [seat["money_curve"] for _, seat in rows if seat.get("money_curve")]
    if curves:
        L = min(len(c) for c in curves)
        med = [statistics.median(c[i] for c in curves) for i in range(L)]
        print("  " + "  ".join(f"d{i * 3}:{v:>8,.0f}" for i, v in enumerate(med)))


if __name__ == "__main__":
    main()
