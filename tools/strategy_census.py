"""What behaviour actually separates a 2500-rated agent from a 1000-rated one?

    python tools/strategy_census.py                 # correlations + tiers
    python tools/strategy_census.py --clusters      # also group into archetypes

Every previous analysis in this project asked "what do the winners do?" and
copied the answer. That fails for a structural reason: the top-20 census is
what EVERYONE copies, so matching it cannot differentiate us - and indeed our
census build landed at the same 46% as every other build we shipped.

This asks a different question: across agents spanning the whole rating range,
which measured behaviours CORRELATE with rating? A behaviour shared by the top
20 and the bottom 200 explains nothing. A behaviour that tracks rating is a
lead.

Reads the compact summaries written by tools/scrape_ladder.py mine, joins them
to leaderboard rating by team name, and reports Spearman correlation (rank
based, so it is not distorted by the heavy tail in coin scores).
"""

from __future__ import annotations

import argparse
import csv
import glob
import json
import os
import statistics
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUMMARY_DIR = os.path.join(ROOT, "ladder", "summaries")


def latest_leaderboard():
    cands = glob.glob(os.path.join(ROOT, "ladder", "lb*", "*.csv"))
    cands += glob.glob(os.path.join(ROOT, "ladder", "*.csv"))
    if not cands:
        sys.exit("no leaderboard csv found under ladder/")
    path = max(cands, key=os.path.getmtime)
    out = {}
    with open(path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            out[row["TeamName"]] = (int(row["Rank"]), float(row["Score"]))
    return path, out


def spearman(xs, ys):
    """Rank correlation; robust to the heavy tail in coin values."""
    n = len(xs)
    if n < 8:
        return None

    def ranks(v):
        order = sorted(range(n), key=lambda i: v[i])
        r = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and v[order[j + 1]] == v[order[i]]:
                j += 1
            avg = (i + j) / 2.0 + 1
            for k in range(i, j + 1):
                r[order[k]] = avg
            i = j + 1
        return r

    rx, ry = ranks(xs), ranks(ys)
    mx, my = statistics.mean(rx), statistics.mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = sum((a - mx) ** 2 for a in rx) ** 0.5
    dy = sum((b - my) ** 2 for b in ry) ** 0.5
    return num / (dx * dy) if dx and dy else None


def features_from_summary(s):
    """Flatten one mined replay summary into behaviour features for the WINNER."""
    src = s.get("source", {})
    name = src.get("team_name")
    seats = s.get("seats") or []
    seat = next((x for x in seats if x.get("name") == name), None)
    if seat is None:
        seat = max(seats, key=lambda x: x.get("reward") or 0) if seats else None
    if seat is None or not seat.get("reward"):
        return None, None

    f = {"score": float(seat["reward"])}
    census = {c.get("day"): c for c in (seat.get("census") or [])}

    for day in (8, 16, 29):
        c = census.get(day)
        if not c:
            continue
        animals = c.get("animals") or {}
        plants = c.get("plants") or {}
        f[f"cows_d{day}"] = animals.get("COW", 0)
        f[f"sheep_d{day}"] = animals.get("SHEEP", 0)
        f[f"geese_d{day}"] = animals.get("GOOSE", 0)
        f[f"herd_d{day}"] = sum(animals.values())
        f[f"straw_d{day}"] = plants.get("STRAWBERRY", 0)
        f[f"melon_d{day}"] = plants.get("MELON", 0)
        f[f"wheat_d{day}"] = plants.get("WHEAT", 0)
        f[f"carrot_d{day}"] = plants.get("CARROT", 0)
        f[f"tomato_d{day}"] = plants.get("TOMATO", 0)
        f[f"crops_d{day}"] = sum(plants.values())
        f[f"weeds_d{day}"] = c.get("weeds", 0)
        f[f"quadrants_d{day}"] = c.get("quadrants", 0)

    f["hires"] = seat.get("hires", 0)
    f["land_buys"] = seat.get("land_buys", 0)

    sells = seat.get("sells") or {}
    buys = seat.get("buys") or {}
    for k in ("WHEAT", "STRAWBERRY", "MELON", "MILK", "WOOL", "EGG",
              "FERTILIZER", "CARROT", "TOMATO"):
        f[f"sell_{k}"] = sells.get(k, 0)
    f["buy_wheat"] = buys.get("WHEAT", 0)
    f["wheat_churn"] = min(buys.get("WHEAT", 0), sells.get("WHEAT", 0))
    f["net_wheat"] = buys.get("WHEAT", 0) - sells.get("WHEAT", 0)

    curve = seat.get("money_curve") or []
    for i, lbl in ((1, "money_d3"), (2, "money_d6"), (3, "money_d9"),
                   (4, "money_d12"), (6, "money_d18"), (8, "money_d24")):
        if len(curve) > i:
            f[lbl] = curve[i]
    if len(curve) > 4 and curve[4]:
        f["late_multiple"] = f["score"] / max(1.0, curve[4])   # d29 / d12
    return name, f


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-games", type=int, default=1)
    args = ap.parse_args()

    lb_path, lb = latest_leaderboard()
    files = sorted(glob.glob(os.path.join(SUMMARY_DIR, "*.json")))
    if not files:
        sys.exit("no summaries - run tools/scrape_ladder.py mine first")

    per_team = defaultdict(list)
    for p in files:
        try:
            with open(p, encoding="utf-8") as fh:
                s = json.load(fh)
        except Exception:
            continue
        name, f = features_from_summary(s)
        if name and f and name in lb:
            per_team[name].append(f)

    rows = []
    for name, fs in per_team.items():
        if len(fs) < args.min_games:
            continue
        keys = set().union(*(set(f) for f in fs))
        agg = {k: statistics.median([f[k] for f in fs if k in f])
               for k in keys if any(k in f for f in fs)}
        agg["_rating"] = lb[name][1]
        agg["_rank"] = lb[name][0]
        agg["_name"] = name
        agg["_games"] = len(fs)
        rows.append(agg)

    if len(rows) < 8:
        sys.exit(f"only {len(rows)} teams matched - mine more replays first")

    print(f"leaderboard: {os.path.basename(lb_path)}")
    print(f"teams with replays: {len(rows)}  "
          f"(rating {min(r['_rating'] for r in rows):.0f}"
          f"-{max(r['_rating'] for r in rows):.0f})\n")

    ratings = [r["_rating"] for r in rows]
    feats = sorted({k for r in rows for k in r if not k.startswith("_")})
    scored = []
    for k in feats:
        pairs = [(r[k], r["_rating"]) for r in rows if k in r]
        if len(pairs) < 8:
            continue
        xs = [p[0] for p in pairs]
        if len(set(xs)) < 3:
            continue
        rho = spearman(xs, [p[1] for p in pairs])
        if rho is not None:
            scored.append((abs(rho), rho, k, len(pairs)))
    scored.sort(reverse=True)

    print("BEHAVIOUR vs RATING (Spearman; |rho| > ~0.3 is a real lead)")
    print(f"  {'feature':>18} {'rho':>7} {'n':>4}   {'low-tier median':>16} {'high-tier median':>17}")
    print("  " + "-" * 70)
    rows.sort(key=lambda r: r["_rating"])
    lo = rows[: max(3, len(rows) // 3)]
    hi = rows[-max(3, len(rows) // 3):]
    for _, rho, k, n in scored[:26]:
        lov = [r[k] for r in lo if k in r]
        hiv = [r[k] for r in hi if k in r]
        lom = statistics.median(lov) if lov else float("nan")
        him = statistics.median(hiv) if hiv else float("nan")
        print(f"  {k:>18} {rho:>+7.2f} {n:>4}   {lom:>16,.0f} {him:>17,.0f}")

    print(f"\n  tier ratings: low median {statistics.median([r['_rating'] for r in lo]):.0f}"
          f"   high median {statistics.median([r['_rating'] for r in hi]):.0f}")

    print("\nTOP 10 BY RATING (what the very best actually field):")
    for r in sorted(rows, key=lambda r: -r["_rating"])[:10]:
        print(f"  #{r['_rank']:>4} {r['_rating']:>7.0f} {r['_name'][:20]:>20}  "
              f"cows {r.get('cows_d16', 0):>2} sheep {r.get('sheep_d16', 0):>2} "
              f"geese {r.get('geese_d16', 0):>2} | straw {r.get('straw_d16', 0):>2} "
              f"melon {r.get('melon_d16', 0):>2} wheat {r.get('wheat_d16', 0):>2} "
              f"| hires {r.get('hires', 0):>3} land {r.get('land_buys', 0)} "
              f"| score {r.get('score', 0):>8,.0f}")


if __name__ == "__main__":
    main()
