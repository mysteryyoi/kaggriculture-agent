"""Fetch individual episodes from Kaggle's official daily episode datasets.

    python tools/episode_fetch.py --list
    python tools/episode_fetch.py --ids 89533495 89534042 --date 2026-08-02
    python tools/episode_fetch.py --top 10 --per-team 2      # uses ladder/index.json

Why this exists: `tools/scrape_ladder.py` walks the competition API's episode
graph, which rate-limits hard (429s) and only reaches episodes reachable by BFS
from our own submissions. Kaggle also publishes every day's episodes as a
dataset - `kaggriculture-episodes-YYYY-MM-DD`, ~800-930 episodes each. The
daily archive is ~21 GB, but individual episode files are addressable by name,
so we can pull exactly the ones we want with no rate limiting and no crawling.

The index dataset `kaggle/kaggriculture-episodes-index` carries one row per day
with the daily slug and its episode count.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KAGGLE = os.path.join(ROOT, ".venv", "Scripts", "kaggle.exe")
INDEX_DS = "kaggle/kaggriculture-episodes-index"
DAILY_FMT = "kaggle/kaggriculture-episodes-{date}"
MANIFEST = os.path.join(ROOT, "ladder", "ds", "manifest.csv")
CRAWL_INDEX = os.path.join(ROOT, "ladder", "index.json")
DEST = os.path.join(ROOT, "ladder", "episodes")


def run(args, **kw):
    # errors="replace": the CLI writes progress bars that are not valid cp1252,
    # and a decode error here would mask an otherwise successful download.
    return subprocess.run(args, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", **kw)


def refresh_manifest():
    out_dir = os.path.dirname(MANIFEST)
    os.makedirs(out_dir, exist_ok=True)
    r = run([KAGGLE, "datasets", "download", INDEX_DS, "-p", out_dir, "--unzip", "--force"])
    if r.returncode != 0:
        print(r.stderr.strip()[:400])
    return os.path.exists(MANIFEST)


def read_manifest():
    if not os.path.exists(MANIFEST):
        refresh_manifest()
    if not os.path.exists(MANIFEST):
        return []
    with open(MANIFEST, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def fetch_episode(episode_id, date, dest=DEST):
    """Pull one episode json out of a daily dataset. Returns the path or None."""
    os.makedirs(dest, exist_ok=True)
    target = os.path.join(dest, f"{episode_id}.json")
    if os.path.exists(target):
        return target
    slug = DAILY_FMT.format(date=date)
    r = run([KAGGLE, "datasets", "download", slug, "-f", f"{episode_id}.json",
             "-p", dest, "--force"])
    if r.returncode != 0:
        return None
    # Kaggle may hand back a zip for single-file requests.
    zipped = target + ".zip"
    if os.path.exists(zipped):
        import zipfile
        with zipfile.ZipFile(zipped) as z:
            z.extractall(dest)
        os.remove(zipped)
    return target if os.path.exists(target) else None


def episodes_for_top_teams(top, per_team):
    """(episode_id, team_name, rank) for the highest-scoring wins of top teams.

    Uses the crawl index for episode->team attribution; the daily datasets do
    not expose participants without downloading the episode itself.
    """
    if not os.path.exists(CRAWL_INDEX):
        sys.exit("ladder/index.json missing - run tools/scrape_ladder.py crawl first")
    with open(CRAWL_INDEX, encoding="utf-8") as f:
        idx = json.load(f)
    eps = idx.get("episodes", idx)
    if isinstance(eps, dict):
        eps = list(eps.values())

    import glob
    lbs = sorted(glob.glob(os.path.join(ROOT, "ladder", "lb", "*.csv")),
                 key=os.path.getmtime)
    if not lbs:
        sys.exit("no leaderboard csv in ladder/lb/")
    rank_of = {}
    with open(lbs[-1], encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            rank_of[row["TeamName"]] = int(row["Rank"])

    best = {}
    for ep in eps:
        agents = ep.get("agents") or []
        if len(agents) != 2:
            continue
        scored = [a for a in agents if a.get("reward") is not None]
        if len(scored) != 2:
            continue
        win = max(scored, key=lambda a: a["reward"])
        name = win.get("team_name")
        if name not in rank_of or rank_of[name] > top:
            continue
        eid = ep.get("episode_id") or ep.get("id")
        best.setdefault(name, []).append((win["reward"], eid))

    out = []
    for name, lst in best.items():
        lst.sort(reverse=True)
        for _, eid in lst[:per_team]:
            out.append((eid, name, rank_of[name]))
    out.sort(key=lambda t: t[2])
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--list", action="store_true", help="show the daily-dataset manifest")
    p.add_argument("--ids", nargs="*", default=[], help="explicit episode ids")
    p.add_argument("--date", default=None, help="daily dataset date, YYYY-MM-DD")
    p.add_argument("--top", type=int, default=0, help="fetch wins by top-N teams")
    p.add_argument("--per-team", type=int, default=2)
    args = p.parse_args()

    rows = read_manifest()
    if args.list or not (args.ids or args.top):
        print(f"{'date':>12} {'episodes':>9} {'GB':>6} {'top_avg':>9} {'median_avg':>11}")
        for r in rows:
            gb = float(r["total_bytes"]) / 1e9
            print(f"{r['date']:>12} {r['episode_count']:>9} {gb:>6.1f} "
                  f"{float(r['top_avg_score']):>9.0f} {float(r['median_avg_score']):>11.0f}")
        if not (args.ids or args.top):
            return

    dates = [r["date"] for r in rows]
    if args.date:
        dates = [args.date]
    else:
        dates = list(reversed(dates))  # newest first

    targets = [(i, None, None) for i in args.ids]
    if args.top:
        targets = episodes_for_top_teams(args.top, args.per_team)
        print(f"\n{len(targets)} target episodes from top-{args.top} teams")

    ok = 0
    for eid, name, rank in targets:
        got = None
        for d in dates:
            got = fetch_episode(eid, d)
            if got:
                break
        label = f"rank {rank:>3} {name}" if name else ""
        if got:
            ok += 1
            size = os.path.getsize(got) / 1e6
            print(f"  ok   {eid}  {size:>5.1f} MB  {label}")
        else:
            print(f"  MISS {eid}  (not in any daily dataset)  {label}")
    print(f"\n{ok}/{len(targets)} fetched into {DEST}")


if __name__ == "__main__":
    main()
