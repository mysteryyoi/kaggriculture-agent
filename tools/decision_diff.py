"""Replay a top agent's observations through OUR policy and diff the decisions.

    python tools/decision_diff.py ladder/episodes/89932472.json

Every comparison we have made so far was aggregate - censuses, coverage rates,
production totals. They tell us *that* a 2900-rated agent extracts more, never
*which decision* differs. This does the direct thing: for each turn of their
replay we hand our `act()` the exact observation they saw, and compare the
action we would have chosen against the one they actually played.

Important caveat, stated up front: this is a SINGLE-STEP counterfactual. We feed
their observation, so the board is one they created - after the first divergence
we are answering "what would we do in a position we would never have reached?".
That is still the sharpest signal available (it isolates policy from trajectory)
but a disagreement is not automatically a mistake by either side.

Reports, for the seat we are imitating:
  * overall agreement rate on the action VERB per unit
  * a confusion matrix: what they did vs what we would have done
  * how the disagreements move over the season
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import agent.strategy as S  # noqa: E402

MOVES = {"NORTH", "SOUTH", "EAST", "WEST"}
TPD = 24


def verb(action):
    if not (isinstance(action, list) and action):
        return "PASS"
    op = action[0]
    return "MOVE" if op in MOVES else op


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("replay")
    ap.add_argument("--seat", type=int, default=None,
                    help="seat to imitate; default = the winner")
    args = ap.parse_args()

    with open(args.replay, encoding="utf-8") as f:
        data = json.load(f)
    steps = data["steps"]
    names = data.get("info", {}).get("TeamNames", ["seat0", "seat1"])
    final = steps[-1]
    rewards = [s.get("reward") for s in final]
    seat = args.seat
    if seat is None:
        seat = 0 if (rewards[0] or 0) >= (rewards[1] or 0) else 1

    print(f"replay {os.path.basename(args.replay)}")
    print(f"  imitating seat {seat} = {names[seat]}  "
          f"({rewards[seat]:,.0f} vs {rewards[1-seat]:,.0f})")

    confusion = Counter()
    agree = disagree = 0
    by_day = defaultdict(lambda: [0, 0])
    theirs_total = Counter()
    ours_total = Counter()
    market_theirs = Counter()
    market_ours = Counter()
    errors = 0

    for t in range(1, len(steps)):
        rec = steps[t][seat]
        obs = rec.get("observation")
        their_action = rec.get("action")
        if not obs or not isinstance(their_action, dict):
            continue
        # The replay stores the action that PRODUCED this observation, so pair
        # their action with the PREVIOUS step's observation.
        prev_obs = steps[t - 1][seat].get("observation")
        if not prev_obs or "farms" not in prev_obs:
            continue
        day = prev_obs.get("day", (t - 1) // TPD)

        try:
            ours = S.act(dict(prev_obs), {"episodeSteps": len(steps),
                                          "turnsPerDay": TPD, "boardSize": 10})
        except Exception:
            errors += 1
            continue

        their_units = [their_action.get("farmer") or ["PASS"]] + \
                      (their_action.get("hands") or [])
        our_units = [ours.get("farmer") or ["PASS"]] + (ours.get("hands") or [])
        for i in range(min(len(their_units), len(our_units))):
            tv, ov = verb(their_units[i]), verb(our_units[i])
            theirs_total[tv] += 1
            ours_total[ov] += 1
            confusion[(tv, ov)] += 1
            if tv == ov:
                agree += 1
                by_day[day][0] += 1
            else:
                disagree += 1
                by_day[day][1] += 1

        for o in (their_action.get("market") or []):
            if isinstance(o, list) and o:
                market_theirs[o[0]] += 1
        for o in (ours.get("market") or []):
            if isinstance(o, list) and o:
                market_ours[o[0]] += 1

    total = agree + disagree
    if not total:
        sys.exit("no comparable turns - is this a full replay?")
    print(f"  compared {total:,} unit-decisions   agreement "
          f"{agree/total:.1%}   (act() errors: {errors})")

    print("\n  action mix (per unit-decision):")
    print(f"    {'verb':>20} {'THEIRS':>8} {'OURS':>8} {'diff':>8}")
    for v in sorted(set(theirs_total) | set(ours_total),
                    key=lambda k: -(theirs_total[k] + ours_total[k])):
        a, b = theirs_total[v], ours_total[v]
        print(f"    {v:>20} {a:>8,} {b:>8,} {b - a:>+8,}")

    print("\n  top disagreements (they did -> we would have):")
    for (tv, ov), n in confusion.most_common(40):
        if tv == ov or n < total * 0.004:
            continue
        print(f"    {tv:>20} -> {ov:<20} {n:>6,}  ({n/total:.1%})")

    print("\n  market order mix (orders issued):")
    for v in sorted(set(market_theirs) | set(market_ours),
                    key=lambda k: -(market_theirs[k] + market_ours[k])):
        print(f"    {v:>20} theirs {market_theirs[v]:>6,}   ours {market_ours[v]:>6,}")

    print("\n  agreement by day:")
    row = []
    for d in sorted(by_day):
        a, b = by_day[d]
        row.append(f"d{d}:{a/(a+b):.0%}" if a + b else f"d{d}:-")
    print("    " + "  ".join(row))


if __name__ == "__main__":
    main()
