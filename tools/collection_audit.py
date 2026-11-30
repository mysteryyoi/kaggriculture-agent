"""Where does uncollected product die, and is distance the cause?

    python tools/collection_audit.py [seed ...]

We bank roughly half of what we grow (NOTES 29). The leading hypothesis is
travel: assignment scores a pair as `priority - task_travel_penalty * distance`,
so a harvest 5 tiles from a worker scores 60 - 20 = 40 and loses to a nearby
watering at 70 - 4 = 66 - every turn, forever. If that is right, losses should
concentrate on tiles far from the shed hub.

Tracks, per tile:
  * peak yield_units it ever carried
  * whether it was ever harvested (yield dropping to 0 with a unit present)
  * yield destroyed by decay (yield falling while the plant rots) or lost to
    the cap (production while already at max)
and buckets all of it by Manhattan distance from the nearest shed-access tile.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    from kaggle_environments import make

import agent.strategy as S
from agent.game import ANIMALS, CROPS, MARKET_PARAMS, shed_access_tiles


def mk(tun):
    def _a(obs, config=None):
        try:
            return S.act(dict(obs), dict(config) if config else {}, tun)
        except Exception:
            import traceback
            traceback.print_exc()
            return {"farmer": ["PASS"], "hands": [], "market": []}
    return _a


def hub_distance(pos, board=10):
    return min(abs(pos[0] - t[0]) + abs(pos[1] - t[1])
               for t in shed_access_tiles(board))


def audit(seed):
    env = make("kaggriculture", configuration={"episodeSteps": 720, "seed": seed})
    env.run([mk(S.DEFAULTS), mk(S.DEFAULTS)])
    steps = env.steps

    prev = {}                       # pos -> (item, yield, kind)
    harvested = defaultdict(float)  # dist -> units collected
    decayed = defaultdict(float)    # dist -> units rotted away
    capped = defaultdict(float)     # dist -> turns spent at cap
    produced = defaultdict(float)
    value_lost = defaultdict(float)

    for t in range(len(steps)):
        farm = steps[t][0]["observation"]["farms"][0]
        seen = set()
        for y, row in enumerate(farm["tiles"]):
            for x, tile in enumerate(row):
                pos = (x, y)
                if not isinstance(tile, dict):
                    continue
                if tile.get("animal"):
                    item = ANIMALS[tile["animal"]].product
                    cap = ANIMALS[tile["animal"]].max_held
                elif tile.get("kind") == "PLANT":
                    item = tile["crop"]
                    cap = CROPS[item].max_yield
                else:
                    continue
                seen.add(pos)
                cur = tile.get("yield_units", 0)
                d = hub_distance(pos)
                base = MARKET_PARAMS[item]["base"]
                if pos in prev:
                    p_item, p_yield, _ = prev[pos]
                    if p_item == item:
                        if cur > p_yield:
                            produced[d] += cur - p_yield
                        elif cur < p_yield:
                            # Drop to 0 in one step = harvested; gradual = decay.
                            if cur == 0:
                                harvested[d] += p_yield
                            else:
                                decayed[d] += p_yield - cur
                                value_lost[d] += (p_yield - cur) * base
                if cur >= cap:
                    capped[d] += 1
                prev[pos] = (item, cur, tile.get("kind"))
        # A tile that vanished (weed/removed) while holding yield lost it.
        for pos in list(prev):
            if pos not in seen:
                p_item, p_yield, _ = prev.pop(pos)
                if p_yield > 0:
                    d = hub_distance(pos)
                    decayed[d] += p_yield
                    value_lost[d] += p_yield * MARKET_PARAMS[p_item]["base"]

    dists = sorted(set(produced) | set(harvested) | set(decayed))
    print(f"\nseed {seed}")
    print(f"  {'dist':>4} {'produced':>9} {'harvested':>10} {'lost':>8} "
          f"{'collect%':>9} {'turns@cap':>10} {'value lost':>11}")
    tot_p = tot_h = tot_l = tot_v = 0.0
    for d in dists:
        p, h, l = produced[d], harvested[d], decayed[d]
        tot_p += p
        tot_h += h
        tot_l += l
        tot_v += value_lost[d]
        pct = 100 * h / p if p else 0
        print(f"  {d:>4} {p:>9,.0f} {h:>10,.0f} {l:>8,.0f} {pct:>8.0f}% "
              f"{capped[d]:>10,.0f} {value_lost[d]:>11,.0f}")
    print(f"  {'ALL':>4} {tot_p:>9,.0f} {tot_h:>10,.0f} {tot_l:>8,.0f} "
          f"{100*tot_h/max(1,tot_p):>8.0f}% {'':>10} {tot_v:>11,.0f}")


def main():
    seeds = [int(a) for a in sys.argv[1:]] or [606000, 131313]
    for s in seeds:
        audit(s)


if __name__ == "__main__":
    main()
