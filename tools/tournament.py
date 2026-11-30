"""Round-robin tournament between candidate agent economies.

    python tools/tournament.py --games 4                 # full round-robin
    python tools/tournament.py --games 6 --only reactive # subset by name
    python tools/tournament.py --list                    # show the roster

Every candidate plays every other candidate `--games` times (seats alternate,
seeds shared across pairings so everyone faces the same worlds). Ranking is by
Bradley-Terry fit on wins — the same procedure Kaggle uses for the final
leaderboard — with raw win totals and mean margins shown for diagnostics.

Ties (exact coin equality) are excluded from the BT fit, matching its
win/loss formulation; they are rare and reported in the pair grid.

The CANDIDATES roster is the experiment definition. Add variants freely — the
tournament is self-contained and does not touch strategy DEFAULTS.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import itertools
import os
import statistics
import sys
from typing import Dict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    from kaggle_environments import make

from agent.strategy import DEFAULTS, act as v2_act  # noqa: E402

# ---------------------------------------------------------------------------
# Roster: name -> Tunables overrides
# ---------------------------------------------------------------------------

CANDIDATES: Dict[str, dict] = {
    # The submitted v2 config.
    "default": {},
    # Reactive selling at increasing strength (the dumper fix).
    "reactive-06": {"glut_response": 0.6},
    "reactive-12": {"glut_response": 1.2},
    # Animal economy variants.
    "goose-lite": {"animal_plan": [(0, {"GOOSE": 1}), (3, {"GOOSE": 2})]},
    "cows-late": {"animal_plan": [(0, {"GOOSE": 2}), (4, {"GOOSE": 4, "COW": 2})]},
    "no-animals": {"animal_plan": [(0, {})]},
    # Sell-policy extremes.
    "hoarder": {"sell_floor_fraction": 0.9, "fragile_sell_floor_fraction": 1.0,
                "liquidation_days": 3},
    "dumper": {"sell_floor_fraction": 0.4, "fragile_sell_floor_fraction": 0.45,
               "liquidation_days": 10},
    # Crop-mix biases.
    "melon-max": {"crop_bias": {"MELON": 1.6}},
    "staples": {"crop_bias": {"WHEAT": 1.4, "CARROT": 1.3, "MELON": 0.7}},
    # Labor extremes.
    "labor-max": {"target_hands_by_day": [(0, 6), (2, 10), (5, 14)], "max_hands": 15},
    # Combination: reactive selling + the goose-lite flock.
    "rx-goose-lite": {"glut_response": 0.6,
                      "animal_plan": [(0, {"GOOSE": 1}), (3, {"GOOSE": 2})]},
    # --- Round 2: herd economies modeled on real ladder winners -----------
    # (10-cow farms scored 55-105k against us; town shops absorb the milk.)
    "cow-herd": {"animal_plan": [(0, {"GOOSE": 2}), (2, {"GOOSE": 2, "COW": 4}),
                                 (6, {"GOOSE": 2, "COW": 8}),
                                 (12, {"GOOSE": 2, "COW": 10})],
                 "wheat_tiles_per_animal": 1.2},
    "cow-strawberry": {"animal_plan": [(0, {"GOOSE": 2}), (2, {"GOOSE": 2, "COW": 4}),
                                       (6, {"GOOSE": 2, "COW": 8})],
                       "crop_bias": {"STRAWBERRY": 1.5, "WHEAT": 1.1},
                       "wheat_tiles_per_animal": 1.2},
    "sheep-cow-mix": {"animal_plan": [(0, {"GOOSE": 2}), (3, {"COW": 4, "SHEEP": 3}),
                                      (8, {"COW": 7, "SHEEP": 6})],
                      "wheat_tiles_per_animal": 1.3},
    "rx-cow-herd": {"glut_response": 0.6,
                    "animal_plan": [(0, {"GOOSE": 2}), (2, {"GOOSE": 2, "COW": 4}),
                                    (6, {"GOOSE": 2, "COW": 8}),
                                    (12, {"GOOSE": 2, "COW": 10})],
                    "wheat_tiles_per_animal": 1.2},
    # --- Round 4: the top-ladder meta observed in loss/"top wins" ---------
    # Every 80-155k winner: cow+sheep bought day 0, feed wheat BOUGHT not
    # grown, prime tiles on strawberry/melon, only 3 quadrants.
    "herd-rush": {"animal_plan": [(0, {"COW": 4, "SHEEP": 2}),
                                  (3, {"COW": 6, "SHEEP": 4}),
                                  (8, {"COW": 8, "SHEEP": 6})],
                  "wheat_tiles_per_animal": 0.0,
                  "animal_cap": 14},
    "herd-rush-q3": {"animal_plan": [(0, {"COW": 4, "SHEEP": 2}),
                                     (3, {"COW": 6, "SHEEP": 4}),
                                     (8, {"COW": 8, "SHEEP": 6})],
                     "wheat_tiles_per_animal": 0.0,
                     "animal_cap": 14,
                     "max_quadrants": 3},
    # Gentler opening: 3 cows + 1 sheep day 0 (1,700 of 3,000) so fertilizer
    # income starts flowing before the rest of the herd is bought.
    "herd-ramp-q3": {"animal_plan": [(0, {"COW": 3, "SHEEP": 1}),
                                     (2, {"COW": 5, "SHEEP": 3}),
                                     (5, {"COW": 7, "SHEEP": 5}),
                                     (9, {"COW": 8, "SHEEP": 6})],
                     "wheat_tiles_per_animal": 0.0,
                     "animal_cap": 14,
                     "max_quadrants": 3},
    # --- Round 5: gaps vs the scraped top-50 meta (NOTES §15) -------------
    # Wheat is the #1 sold commodity up there (median 839 units/game, 93-100%
    # of winners) via a buy-low/resell carry trade we currently don't run.
    "mm-30": {"market_maker_fraction": 0.3},
    "mm-60": {"market_maker_fraction": 0.6},
    "mm-90": {"market_maker_fraction": 0.9},
    # They run ~10 melon tiles alongside 40 strawberry; we bias melon at 1.0.
    "melon-mix": {"crop_bias": {"STRAWBERRY": 1.5, "MELON": 1.3, "WHEAT": 1.1}},
    # They keep ~3 wheat tiles as a feed hedge; we grow none.
    "wheat-hedge": {"wheat_tiles_per_animal": 0.25},
    "mm60-melon": {"market_maker_fraction": 0.6,
                   "crop_bias": {"STRAWBERRY": 1.5, "MELON": 1.3, "WHEAT": 1.1}},
    # --- Round 6: aggressive selling dominated round 5 (dumper 75-3). With a
    # 14-animal herd the shed (cap 100, overflow DISCARDED) is the real
    # constraint, and the top-50 census shows enormous sales volume. Sweep the
    # floors properly and combine with the other round-5 winners.
    "r6-floor30": {"sell_floor_fraction": 0.30, "fragile_sell_floor_fraction": 0.35,
                   "liquidation_days": 10},
    "r6-floor40": {"sell_floor_fraction": 0.40, "fragile_sell_floor_fraction": 0.45,
                   "liquidation_days": 10},
    "r6-floor55": {"sell_floor_fraction": 0.55, "fragile_sell_floor_fraction": 0.60,
                   "liquidation_days": 10},
    "r6-f40-melon": {"sell_floor_fraction": 0.40, "fragile_sell_floor_fraction": 0.45,
                     "liquidation_days": 10,
                     "crop_bias": {"STRAWBERRY": 1.5, "MELON": 1.3, "WHEAT": 1.1}},
    "r6-f40-melon-mm": {"sell_floor_fraction": 0.40, "fragile_sell_floor_fraction": 0.45,
                        "liquidation_days": 10, "market_maker_fraction": 0.6,
                        "crop_bias": {"STRAWBERRY": 1.5, "MELON": 1.3, "WHEAT": 1.1}},
    "r6-f40-mm90": {"sell_floor_fraction": 0.40, "fragile_sell_floor_fraction": 0.45,
                    "liquidation_days": 10, "market_maker_fraction": 0.9},
    # Same ramp but keep a small wheat patch as a feed hedge.
    "herd-ramp-hedge": {"animal_plan": [(0, {"COW": 3, "SHEEP": 1}),
                                        (2, {"COW": 5, "SHEEP": 3}),
                                        (5, {"COW": 7, "SHEEP": 5}),
                                        (9, {"COW": 8, "SHEEP": 6})],
                        "wheat_tiles_per_animal": 0.5,
                        "animal_cap": 14,
                        "max_quadrants": 3},
    "herd-rush-mm": {"animal_plan": [(0, {"COW": 4, "SHEEP": 2}),
                                     (3, {"COW": 6, "SHEEP": 4}),
                                     (8, {"COW": 8, "SHEEP": 6})],
                     "wheat_tiles_per_animal": 0.0,
                     "animal_cap": 14,
                     "max_quadrants": 3,
                     "market_maker_fraction": 0.6},
}


# Round 3: refinements around the round-2 champion (cow-strawberry, which is
# now the strategy DEFAULTS — overrides here are deltas from the champion).
CANDIDATES_R3: Dict[str, dict] = {
    "champ": {},
    "champ-rx06": {"glut_response": 0.6},
    "champ-dump": {"sell_floor_fraction": 0.5, "fragile_sell_floor_fraction": 0.55,
                   "liquidation_days": 9},
    "champ-cow10": {"animal_plan": [(0, {"GOOSE": 2}), (2, {"GOOSE": 2, "COW": 4}),
                                    (6, {"GOOSE": 2, "COW": 8}),
                                    (12, {"GOOSE": 2, "COW": 10})]},
    "champ-cow6": {"animal_plan": [(0, {"GOOSE": 2}), (2, {"GOOSE": 2, "COW": 4}),
                                   (6, {"GOOSE": 2, "COW": 6})]},
    "champ-straw22": {"crop_bias": {"STRAWBERRY": 2.2, "WHEAT": 1.1}},
    "champ-sheep": {"animal_plan": [(0, {"GOOSE": 2}), (2, {"GOOSE": 2, "COW": 4}),
                                    (6, {"GOOSE": 2, "COW": 6, "SHEEP": 3})]},
    "champ-nogoose": {"animal_plan": [(0, {"COW": 2}), (2, {"COW": 4}),
                                      (6, {"COW": 8})]},
}

ROSTERS = {"r2": CANDIDATES, "r3": CANDIDATES_R3}


def make_agent(overrides: dict):
    tun = DEFAULTS.replace(**overrides)

    def _agent(obs, config=None):
        try:
            return v2_act(dict(obs), dict(config) if config else {}, tun)
        except Exception:
            import traceback
            traceback.print_exc()
            return {"farmer": ["PASS"], "hands": [], "market": []}
    return _agent


def bradley_terry(names, wins, n_games, iters=200, prior=0.5):
    """Fit BT strengths by minorization-maximization. wins[a][b] = a's wins vs b.

    `prior` adds a phantom half-win so a winless candidate gets a small but
    positive strength. Without it its strength is exactly 0, the geometric-mean
    normalization divides by zero, and the whole fit dies - which is precisely
    what a decisive tournament produces.
    """
    p = {n: 1.0 for n in names}
    for _ in range(iters):
        new = {}
        for a in names:
            w_total = sum(wins[a].values()) + prior
            denom = prior
            for b in names:
                if a == b:
                    continue
                decided = wins[a][b] + wins[b][a]
                if decided:
                    denom += decided / (p[a] + p[b])
            new[a] = (w_total / denom) if denom > 0 else p[a]
        norm = statistics.geometric_mean(new.values())
        p = {n: v / norm for n, v in new.items()}
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--games", type=int, default=4, help="games per pairing")
    ap.add_argument("--steps", type=int, default=720)
    ap.add_argument("--seed", type=int, default=77000)
    ap.add_argument("--only", default=None, help="substring filter on candidate names")
    ap.add_argument("--roster", default="r2", choices=sorted(ROSTERS),
                    help="which candidate roster to run")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    base = ROSTERS[args.roster]
    roster = {n: o for n, o in base.items()
              if not args.only or args.only in n or n in ("default", "champ")}
    if args.list:
        for n, o in roster.items():
            print(f"{n:>16}: {o}")
        return

    names = list(roster)
    agents = {n: make_agent(o) for n, o in roster.items()}
    wins = {a: {b: 0 for b in names} for a in names}
    ties = 0
    margins = {n: [] for n in names}

    pairs = list(itertools.combinations(names, 2))
    total_games = len(pairs) * args.games
    print(f"round-robin: {len(names)} candidates, {len(pairs)} pairings x "
          f"{args.games} games = {total_games} games\n")

    done = 0
    for a, b in pairs:
        for i in range(args.games):
            env = make("kaggriculture",
                       configuration={"episodeSteps": args.steps, "seed": args.seed + i})
            a_seat = i % 2
            env.run([agents[a], agents[b]] if a_seat == 0 else [agents[b], agents[a]])
            r = [s["reward"] for s in env.steps[-1]]
            margin = r[a_seat] - r[1 - a_seat]
            margins[a].append(margin)
            margins[b].append(-margin)
            if margin > 0:
                wins[a][b] += 1
            elif margin < 0:
                wins[b][a] += 1
            else:
                ties += 1
            done += 1
        print(f"  [{done:>3}/{total_games}] {a} vs {b}: "
              f"{wins[a][b]}-{wins[b][a]}")

    strength = bradley_terry(names, wins, args.games)
    ranked = sorted(names, key=lambda n: -strength[n])

    print("\n" + "=" * 70)
    print(f"{'rank':>4} {'candidate':>16} {'BT':>7} {'W':>4} {'L':>4} {'mean margin':>12}")
    print("-" * 70)
    for i, n in enumerate(ranked, 1):
        w = sum(wins[n].values())
        losses = sum(wins[b][n] for b in names)
        print(f"{i:>4} {n:>16} {strength[n]:>7.2f} {w:>4} {losses:>4} "
              f"{statistics.mean(margins[n]):>+12,.0f}")
    if ties:
        print(f"\n(ties excluded from BT: {ties})")

    print("\npair grid (row wins vs column):")
    short = {n: n[:7] for n in names}
    header = "        " + " ".join(f"{short[n]:>7}" for n in ranked)
    print(header)
    for a in ranked:
        cells = " ".join(f"{wins[a][b]:>7}" if a != b else f"{'-':>7}" for b in ranked)
        print(f"{short[a]:>7} {cells}")


if __name__ == "__main__":
    main()
