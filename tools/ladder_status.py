"""Our live ladder record: win rate, opponents, and rating trajectory.

    python tools/ladder_status.py                # all COMPLETE submissions
    python tools/ladder_status.py 55199231       # one submission

Distinguishes "the agent is weak" from "the agent hasn't played enough games
yet" - a new submission enters at 600 and has to climb, so a low rating with a
high win rate just means it needs episodes.
"""

from __future__ import annotations

import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kaggle.api.kaggle_api_extended import KaggleApi  # noqa: E402

COMP = "kaggriculture"


def main():
    api = KaggleApi()
    api.authenticate()

    subs = api.competition_submissions(COMP)
    wanted = set(sys.argv[1:])
    rows = []
    for s in subs:
        sid = str(s.ref)
        if wanted and sid not in wanted:
            continue
        if "COMPLETE" not in str(s.status):
            continue
        rows.append((sid, s.description or "", s.public_score))

    for sid, desc, score in rows:
        try:
            eps = api.competition_list_episodes(int(sid))
        except Exception as e:
            print(f"{sid}: episode list failed ({e})")
            continue

        w = l = t = 0
        pending = 0
        margins = []
        beat, lost_to = defaultdict(int), defaultdict(int)
        for ep in eps:
            agents = getattr(ep, "agents", None) or []
            mine = next((a for a in agents if str(a.submission_id) == sid), None)
            opp = next((a for a in agents if str(a.submission_id) != sid), None)
            if not mine or not opp or mine.reward is None or opp.reward is None:
                pending += 1
                continue
            oname = str(getattr(opp, "team_name", None) or opp.submission_id)
            margins.append(mine.reward - opp.reward)
            if mine.reward > opp.reward:
                w += 1
                beat[oname] += 1
            elif mine.reward < opp.reward:
                l += 1
                lost_to[oname] += 1
            else:
                t += 1

        played = w + l + t
        print(f"\n=== {sid}  rating {score} ===")
        print(f"  {desc[:88]}")
        print(f"  record: {w}W {l}L {t}T over {played} scored episodes"
              f"  ({w / played:.0%} win rate)" if played else "  no scored episodes yet")
        if pending:
            print(f"  ({pending} episodes still pending/unscored)")
        if margins:
            margins.sort()
            print(f"  coin margin: median {margins[len(margins) // 2]:+,.0f}  "
                  f"best {margins[-1]:+,.0f}  worst {margins[0]:+,.0f}")
        if lost_to:
            top = sorted(lost_to.items(), key=lambda kv: -kv[1])[:8]
            print("  lost to: " + ", ".join(f"{n} x{c}" for n, c in top))


if __name__ == "__main__":
    main()
