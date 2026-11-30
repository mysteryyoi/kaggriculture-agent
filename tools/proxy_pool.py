"""Turn mined top-team replay profiles into playable local opponents.

    python tools/proxy_pool.py --list
    python tools/proxy_pool.py --games 2 --top 12

The problem this solves: every local benchmark we have (self-play, tools/duel.py)
pits our agent against our own lineage or a fork of it. Those instruments
saturated around +4k while the actual ladder put us at rank 233 - they were
measuring the wrong thing.

These opponents are reconstructed from real top-team replays: each profile's
day-16 census (herd composition, crop footprint), hire rate and land purchases
are mapped onto our own strategy's Tunables, so the opponent *plays like them*
even though we cannot run their code. It is a proxy, not a clone - execution
quality is ours, only the economic shape is theirs. That still makes it a far
better yardstick than another copy of ourselves.

The profile CSV is NOT in this repository - it is derived from mined ladder
replays. Regenerate it with tools/scrape_ladder.py followed by
tools/ladder_report.py, or point PROXY_CSV at your own census export.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import io
import os
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    from kaggle_environments import make

from agent.strategy import DEFAULTS, act  # noqa: E402

PROXY_CSV = os.path.join(ROOT, "gpt", "artifacts", "replay_proxies", "top50.csv")


def _f(row, key, default=0.0):
    v = row.get(key)
    if v in (None, ""):
        return default
    try:
        return float(v)
    except ValueError:
        return default


def load_profiles(limit=None, min_score=0.0):
    if not os.path.exists(PROXY_CSV):
        sys.exit(
            f"missing {PROXY_CSV}\n"
            "Build it with tools/scrape_ladder.py then tools/ladder_report.py, "
            "or point PROXY_CSV at your own replay census."
        )
    with open(PROXY_CSV, encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))

    profiles = []
    for r in rows:
        score = _f(r, "score_median")
        if score < min_score:
            continue
        cow = round(_f(r, "census_mean.16.animals.COW"))
        sheep = round(_f(r, "census_mean.16.animals.SHEEP"))
        goose = round(_f(r, "census_mean.16.animals.GOOSE"))
        straw = round(_f(r, "census_mean.16.crops.STRAWBERRY"))
        melon = round(_f(r, "census_mean.16.crops.MELON"))
        wheat = round(_f(r, "census_mean.16.crops.WHEAT"))
        herd = cow + sheep + goose
        tiles = straw + melon + wheat
        if herd == 0 or tiles == 0:
            continue  # profile too sparse to reconstruct

        hires_per_day = _f(r, "hires_per_day_mean", 10.0)
        lands = round(_f(r, "land_buys_mean", 2.0))

        # Ramp the herd: a full day-0 splurge bankrupts the feed pipeline
        # (NOTES 14), so approach the observed day-16 composition in stages.
        def stage(frac):
            d = {}
            for name, n in (("COW", cow), ("SHEEP", sheep), ("GOOSE", goose)):
                v = max(0, round(n * frac))
                if v:
                    d[name] = v
            return d

        overrides = {
            "animal_plan": [(0, stage(0.4)), (3, stage(0.7)), (7, stage(1.0))],
            "animal_cap": max(1, herd),
            "crop_plan": [
                (0, {k: v for k, v in (("MELON", melon), ("WHEAT", wheat)) if v}),
                (3, {k: v for k, v in (("STRAWBERRY", straw), ("MELON", melon),
                                       ("WHEAT", wheat)) if v}),
            ],
            "max_crop_tiles": tiles,
            "max_quadrants": max(1, min(4, 1 + lands)),
            "target_hands_by_day": [(0, max(2, round(hires_per_day * 0.4))),
                                    (3, max(3, round(hires_per_day)))],
            "max_hands": max(4, round(hires_per_day) + 4),
        }
        profiles.append({
            "name": (r.get("team_name") or "?")[:18],
            "label": r.get("prototype.label") or "?",
            "score": score,
            "overrides": overrides,
            "shape": f"{cow}c/{sheep}s/{goose}g  {straw}st/{melon}me/{wheat}wh",
        })

    profiles.sort(key=lambda p: -p["score"])
    return profiles[:limit] if limit else profiles


def make_agent(overrides):
    tun = DEFAULTS.replace(**overrides)

    def _agent(obs, config=None):
        try:
            return act(dict(obs), dict(config) if config else {}, tun)
        except Exception:
            import traceback
            traceback.print_exc()
            return {"farmer": ["PASS"], "hands": [], "market": []}
    return _agent


OUR_TUN = DEFAULTS


def ours(obs, config=None):
    try:
        return act(dict(obs), dict(config) if config else {}, OUR_TUN)
    except Exception:
        import traceback
        traceback.print_exc()
        return {"farmer": ["PASS"], "hands": [], "market": []}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--list", action="store_true")
    p.add_argument("--top", type=int, default=12)
    p.add_argument("--games", type=int, default=2)
    p.add_argument("--steps", type=int, default=720)
    p.add_argument("--seed", type=int, default=131313)
    p.add_argument("--min-score", type=float, default=120000.0)
    p.add_argument("--set", nargs="*", default=[], metavar="KEY=VALUE",
                   help="override OUR Tunables, e.g. --set max_crop_tiles=51")
    args = p.parse_args()

    if args.set:
        import ast
        global OUR_TUN
        ov = {}
        for kv in args.set:
            k, _, v = kv.partition("=")
            try:
                ov[k] = ast.literal_eval(v)
            except (ValueError, SyntaxError):
                ov[k] = v
        OUR_TUN = DEFAULTS.replace(**ov)
        print(f"our overrides: {list(ov)}")

    profiles = load_profiles(args.top, args.min_score)
    if args.list:
        print(f"{'team':>18} {'proto':>16} {'replay score':>13}  shape")
        for pr in profiles:
            print(f"{pr['name']:>18} {pr['label']:>16} {pr['score']:>13,.0f}  {pr['shape']}")
        return

    print(f"gauntlet vs {len(profiles)} replay-derived opponents, "
          f"{args.games} games each\n")
    print(f"{'opponent':>18} {'proto':>16} {'W-L':>7} {'mean margin':>13}")
    print("-" * 60)

    tw = tl = 0
    all_margins = []
    rows = []
    for pr in profiles:
        opp = make_agent(pr["overrides"])
        w = 0
        margins = []
        for i in range(args.games):
            env = make("kaggriculture",
                       configuration={"episodeSteps": args.steps, "seed": args.seed + i})
            seat = i % 2
            env.run([ours, opp] if seat == 0 else [opp, ours])
            r = [s["reward"] for s in env.steps[-1]]
            m = r[seat] - r[1 - seat]
            margins.append(m)
            if m > 0:
                w += 1
        losses = args.games - w
        tw += w
        tl += losses
        all_margins += margins
        mm = statistics.mean(margins)
        rows.append((mm, pr["name"]))
        print(f"{pr['name']:>18} {pr['label']:>16} {w:>3}-{losses:<3} {mm:>+13,.0f}")

    print("-" * 60)
    n = tw + tl
    print(f"{'TOTAL':>18} {'':>16} {tw:>3}-{tl:<3} "
          f"{statistics.mean(all_margins):>+13,.0f}   ({tw / n:.0%} win rate)")
    rows.sort()
    print(f"\nworst matchups: " + ", ".join(f"{n_} ({m:+,.0f})" for m, n_ in rows[:3]))


if __name__ == "__main__":
    main()
