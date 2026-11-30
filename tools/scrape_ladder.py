"""Crawl the ladder's episode graph and mine top-team replays for strategy data.

    # discover who's who, no downloads (fast, cheap)
    python tools/scrape_ladder.py crawl --leaderboard lb.csv --top 50

    # download + summarize replays of the top teams' WINS, keeping only summaries
    python tools/scrape_ladder.py mine --top 20 --per-team 3

    # keep the full replay JSONs too (27 MB each - watch disk)
    python tools/scrape_ladder.py mine --top 10 --per-team 2 --keep-raw

How it works: Kaggle exposes `list_submission_episodes(submission_id)` for ANY
submission, and each episode's `agents` carry both players' team_id/
submission_id. So starting from our own submissions we can breadth-first walk
the entire ladder, then pull `get_episode_replay(episode_id)` for any episode
we find. No scraping of HTML, no auth tricks - it is the same public API the
CLI uses.

Replays are ~28 MB each, so by default we download, extract a compact summary,
and delete the raw file. Politeness: a fixed delay between API calls, and
already-seen episodes are skipped via the on-disk index.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from kaggle.api.kaggle_api_extended import KaggleApi  # noqa: E402

OUT_DIR = os.path.join(ROOT, "ladder")
INDEX = os.path.join(OUT_DIR, "index.json")
SUMMARY_DIR = os.path.join(OUT_DIR, "summaries")
RAW_DIR = os.path.join(OUT_DIR, "raw")

# Our own submissions - crawl seeds. Newest first; the two active slots matter
# most because they are the ones currently drawing opponents from the ladder.
OUR_SUBS = [55282289, 55262696, 55258682, 55234596, 55199231,
            55180141, 55179681, 55149772, 55149540, 55146892]

DELAY = 1.5  # seconds between API calls; be a good citizen


def api_client():
    api = KaggleApi()
    api.authenticate()
    return api


def load_index():
    if os.path.exists(INDEX):
        with open(INDEX, encoding="utf-8") as f:
            return json.load(f)
    return {"teams": {}, "episodes": {}, "mined": []}


def save_index(idx):
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(INDEX, "w", encoding="utf-8") as f:
        json.dump(idx, f, indent=1)


def read_leaderboard(path):
    """-> {team_id: (rank, name, score)} from a Kaggle leaderboard CSV."""
    out = {}
    # utf-8-sig: Kaggle's leaderboard CSVs carry a BOM, which would otherwise
    # turn the first column's key into "﻿Rank".
    with open(path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            out[int(row["TeamId"])] = (int(row["Rank"]), row["TeamName"],
                                       float(row["Score"]))
    return out


def crawl(api, idx, seeds, max_subs, verbose=True):
    """BFS the episode graph, recording team -> best-known submission id."""
    seen_subs = set()
    queue = list(seeds)
    while queue and len(seen_subs) < max_subs:
        sub = queue.pop(0)
        if sub in seen_subs:
            continue
        seen_subs.add(sub)
        try:
            eps = api.competition_list_episodes(sub)
        except Exception as e:
            if verbose:
                print(f"  !! sub {sub}: {type(e).__name__} {str(e)[:80]}")
            continue
        time.sleep(DELAY)
        for e in eps:
            agents = [{"team_id": a.team_id, "team_name": a.team_name,
                       "submission_id": a.submission_id, "reward": a.reward,
                       "index": a.index} for a in e.agents]
            idx["episodes"][str(e.id)] = {
                "id": e.id, "state": str(e.state), "type": str(e.type),
                "end_time": str(e.end_time), "agents": agents,
            }
            for a in agents:
                t = str(a["team_id"])
                prev = idx["teams"].get(t)
                # Keep the newest (highest) submission id we have seen.
                if prev is None or a["submission_id"] > prev["submission_id"]:
                    idx["teams"][t] = {"team_name": a["team_name"],
                                       "submission_id": a["submission_id"]}
                if a["submission_id"] not in seen_subs:
                    queue.append(a["submission_id"])
        if verbose:
            print(f"  crawled sub {sub}: +{len(eps)} eps  "
                  f"(teams {len(idx['teams'])}, episodes {len(idx['episodes'])}, "
                  f"queue {len(queue)})")
    return idx


def summarize_replay(path, meta):
    """Compact strategy fingerprint from a full replay - the part worth keeping."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    steps = data["steps"]
    names = data.get("info", {}).get("TeamNames", ["seat0", "seat1"])
    final = steps[-1]
    rewards = [s.get("reward") for s in final]

    # Record which ruleset the game was played under. Kaggle patches the
    # environment mid-season, so a summary without this is not comparable to
    # one mined a week later.
    out = {"episode_id": meta["id"], "team_names": names, "rewards": rewards,
           "module_version": data.get("module_version"),
           "end_time": str(meta.get("end_time", "")),
           "seats": []}

    for pid in (0, 1):
        money = []
        for d in range(0, 30, 3):
            i = min(d * 24 + 23, len(steps) - 1)
            money.append(round(steps[i][0]["observation"]["farms"][pid]["money"]))
        sells, buys = defaultdict(int), defaultdict(int)
        hires = land = 0
        first_buy_day = {}
        for si, step in enumerate(steps[1:], start=1):
            a = step[pid].get("action") or {}
            for o in (a.get("market") or []):
                if not (isinstance(o, list) and o):
                    continue
                if o[0] == "SELL" and len(o) >= 3:
                    sells[o[1]] += int(o[2])
                elif o[0] in ("BUY_PRODUCT", "BUY_ANIMAL", "BUY_SEED") and len(o) >= 3:
                    buys[o[1]] += int(o[2])
                    first_buy_day.setdefault(o[1], (si - 1) // 24)
                elif o[0] == "HIRE":
                    hires += 1
                elif o[0] == "BUY_LAND":
                    land += 1
        census = []
        for d in (8, 16, 29):
            i = min(d * 24, len(steps) - 1)
            farm = steps[i][0]["observation"]["farms"][pid]
            animals, plants = defaultdict(int), defaultdict(int)
            for row in farm["tiles"]:
                for t in row:
                    if isinstance(t, dict):
                        if t.get("animal"):
                            animals[t["animal"]] += 1
                        elif t.get("kind") == "PLANT":
                            plants[t["crop"]] += 1
            census.append({"day": d, "animals": dict(animals), "plants": dict(plants),
                           "quadrants": len(farm.get("unlocked_quadrants", []))})
        out["seats"].append({
            "name": names[pid] if pid < len(names) else f"seat{pid}",
            "reward": rewards[pid], "money_curve": money,
            "sells": dict(sells), "buys": dict(buys),
            "first_buy_day": first_buy_day, "hires": hires, "land_buys": land,
            "census": census,
        })
    return out


def mine(api, idx, lb, top_n, per_team, keep_raw, since=None):
    """Download + summarize episodes that top-ranked teams WON.

    `since` (an ISO date string) drops episodes that finished earlier. Kaggle
    patches the environment mid-season - the 2026-08-07 town rebalance changed
    what a good economy even looks like - so a census that mixes episodes from
    either side of a patch is measuring two different games at once.
    """
    os.makedirs(SUMMARY_DIR, exist_ok=True)
    if keep_raw:
        os.makedirs(RAW_DIR, exist_ok=True)

    ranked = sorted(((r, tid) for tid, (r, _, _) in lb.items()))[:top_n]
    target_teams = {tid for _, tid in ranked}
    mined = set(idx.get("mined", []))

    # Pick each target team's biggest wins from what the crawl found.
    by_team = defaultdict(list)
    stale = 0
    for ep in idx["episodes"].values():
        if "COMPLETED" not in ep["state"] or len(ep["agents"]) != 2:
            continue
        if since and str(ep.get("end_time", ""))[:10] < since:
            stale += 1
            continue
        win = max(ep["agents"], key=lambda a: a["reward"] or 0)
        lose = min(ep["agents"], key=lambda a: a["reward"] or 0)
        if (win["reward"] or 0) <= (lose["reward"] or 0):
            continue
        if win["team_id"] in target_teams:
            by_team[win["team_id"]].append((win["reward"], ep))

    todo = []
    for tid, rows in by_team.items():
        rows.sort(key=lambda r: -(r[0] or 0))
        for _, ep in rows[:per_team]:
            if str(ep["id"]) not in mined:
                todo.append((tid, ep))

    print(f"targets: {len(target_teams)} teams, {len(by_team)} with known wins, "
          f"{len(todo)} episodes to mine"
          + (f" ({stale} skipped as older than {since})" if since else "") + "\n")

    for n, (tid, ep) in enumerate(todo, 1):
        rank, name, score = lb[tid]
        eid = ep["id"]
        dest = RAW_DIR if keep_raw else OUT_DIR
        f = os.path.join(dest, f"episode-{eid}-replay.json")
        try:
            api.competition_episode_replay(eid, path=dest, quiet=True)
            summary = summarize_replay(f, ep)
            summary["source"] = {"team_id": tid, "team_name": name,
                                 "rank": rank, "lb_score": score}
            with open(os.path.join(SUMMARY_DIR, f"{eid}.json"), "w",
                      encoding="utf-8") as fh:
                json.dump(summary, fh, indent=1)
            size = os.path.getsize(f) / 1e6
            if not keep_raw:
                os.remove(f)
            mined.add(str(eid))
            idx["mined"] = sorted(mined)
            save_index(idx)
            print(f"[{n:>3}/{len(todo)}] rank {rank:>3} {name[:22]:<22} "
                  f"ep {eid} {size:.0f}MB -> summary")
        except Exception as e:
            print(f"[{n:>3}/{len(todo)}] ep {eid}: {type(e).__name__} {str(e)[:90]}")
            if os.path.exists(f):
                os.remove(f)
        time.sleep(DELAY)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["crawl", "mine"])
    p.add_argument("--leaderboard", default=None,
                   help="leaderboard CSV; defaults to newest in repo root")
    p.add_argument("--top", type=int, default=50)
    p.add_argument("--per-team", type=int, default=3)
    p.add_argument("--max-subs", type=int, default=120,
                   help="crawl: how many submissions to expand")
    p.add_argument("--keep-raw", action="store_true")
    p.add_argument("--since", default=None, metavar="YYYY-MM-DD",
                   help="mine: ignore episodes that finished before this date. "
                        "Use the date of the last environment patch so the "
                        "census describes one ruleset (2026-08-07 = town rebalance).")
    args = p.parse_args()

    lb_path = args.leaderboard
    if lb_path is None:
        cands = [f for f in os.listdir(ROOT) if f.startswith("kaggriculture-publicleaderboard")
                 and f.endswith(".csv")]
        if not cands:
            sys.exit("no leaderboard CSV found; pass --leaderboard "
                     "(unzip the one from the competition page)")
        lb_path = os.path.join(ROOT, sorted(cands)[-1])
    lb = read_leaderboard(lb_path)
    print(f"leaderboard: {len(lb)} teams from {os.path.basename(lb_path)}")

    api = api_client()
    idx = load_index()

    if args.mode == "crawl":
        seeds = list(OUR_SUBS)
        # Seed with any submissions we already know for top teams.
        for tid, (rank, _, _) in sorted(lb.items(), key=lambda kv: kv[1][0]):
            if rank > args.top:
                continue
            known = idx["teams"].get(str(tid))
            if known:
                seeds.append(known["submission_id"])
        crawl(api, idx, seeds, args.max_subs)
        save_index(idx)
        covered = sum(1 for tid, (r, _, _) in lb.items()
                      if r <= args.top and str(tid) in idx["teams"])
        print(f"\nteams known: {len(idx['teams'])}, episodes: {len(idx['episodes'])}")
        print(f"top-{args.top} coverage: {covered}/{min(args.top, len(lb))}")
    else:
        mine(api, idx, lb, args.top, args.per_team, args.keep_raw, args.since)


if __name__ == "__main__":
    main()
