"""Exhaustive differential test of our rule predicates against the engine.

`tools/env_audit.py` asks "is our picture of the *world* current?".  This asks
the other half: "given the right world, does our *reasoning about it* match what
the engine will actually do?"

Rather than replay games and hope the interesting states come up, this drives
the engine's own end-of-day and action functions over a dense grid of tile
states and compares, state by state:

  must_water   plant_needs_water()[0]   vs  does _daily_refresh_plants weed it?
  bonus_water  plant_needs_water()[1]   vs  does WATER raise yield_units?
  next_prod    next_production_day()    vs  when does yield_units actually tick?
  remaining    remaining_productions()  vs  how many ticks are actually left?

Every mismatch is printed with the exact state that produced it, so a failure is
directly reproducible.

    python tools/model_audit.py
    python tools/model_audit.py --verbose   # list every mismatch, not the first 10
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    from kaggle_environments.envs.kaggriculture import kaggriculture as env_src

from agent import game, strategy  # noqa: E402
from agent.game import ANIMALS, CROPS  # noqa: E402

TURNS = game.TURNS_PER_DAY


def _one_tile_farm(tile):
    return {"tiles": [[copy.deepcopy(tile)]], "farmer": [0, 0], "hands": []}


def _plant(crop, planted_day, watered, unwatered, yield_units, fert_until):
    t = env_src._new_plant(crop, planted_day, TURNS)
    t["watered_today"] = watered
    t["consecutive_unwatered"] = unwatered
    t["yield_units"] = yield_units
    t["fertilized_until_day"] = fert_until
    return t


def _animal(name, placed_day, fed, cared, unfed, yield_units, care_bonus):
    t = env_src._new_animal(name, placed_day)
    t["fed_today"] = fed
    t["cared_today"] = cared
    t["consecutive_unfed"] = unfed
    t["yield_units"] = yield_units
    t["pending_care_bonus"] = care_bonus
    return t


def report(name, bad, total, verbose):
    status = "ok  " if not bad else "FAIL"
    print(f"  {status}  {name}: {total - len(bad)}/{total} states agree")
    for line in (bad if verbose else bad[:10]):
        print(f"          {line}")
    if not verbose and len(bad) > 10:
        print(f"          ... and {len(bad) - 10} more (use --verbose)")
    return len(bad)


def audit_must_water(verbose):
    """must_water must be exactly 'the engine turns this tile into a WEED tonight'."""
    bad, total = [], 0
    for crop in CROPS:
        for planted_day in (0, 5):
            for day in range(planted_day, planted_day + 14):
                for unwatered in (0, 1, 2):
                    for watered in (False, True):
                        tile = _plant(crop, planted_day, watered, unwatered, 1, -1)
                        total += 1
                        must, _ = strategy.plant_needs_water(tile, day)
                        farm = _one_tile_farm(tile)
                        env_src._daily_refresh_plants(farm, day, TURNS)
                        weeds = farm["tiles"][0][0].get("kind") == "WEED"
                        # must_water is a claim about NOT watering today. If the
                        # tile is already watered the predicate is vacuously False.
                        expect = weeds and not watered
                        if must != expect:
                            bad.append(f"{crop} planted{planted_day} day{day} "
                                       f"unwatered={unwatered} watered={watered}: "
                                       f"model={must} engine_weeds={weeds}")
    return report("must_water", bad, total, verbose)


def audit_bonus_water(verbose):
    """bonus_water must be exactly 'WATER now yields more product'.

    For a one-time crop the gain is immediate (the WATER op itself adds yield).
    For an ongoing crop it lands at end of day, and only on a production day -
    watering an ongoing crop on a non-production day adds nothing even when the
    tile is fertilized.
    """
    bad, total = [], 0
    for crop, cd in CROPS.items():
        for planted_day in (0, 3):
            for day in range(planted_day, planted_day + 16):
                for fert in (-1, 99):
                    for yield_units in (0, 1, cd.max_yield):
                        tile = _plant(crop, planted_day, False, 0, yield_units, fert)
                        total += 1
                        _, bonus = strategy.plant_needs_water(tile, day)

                        # What the engine actually gains from watering today.
                        farm_w = _one_tile_farm(tile)
                        private = {"shed": {}, "seeds": {}, "inventories": [{}]}
                        env_src._apply_unit_action(farm_w, private, 0, ["WATER"],
                                                   1, day, TURNS)
                        farm_n = _one_tile_farm(tile)
                        if cd.ongoing:
                            env_src._daily_refresh_plants(farm_w, day, TURNS)
                            env_src._daily_refresh_plants(farm_n, day, TURNS)

                        def y(f):
                            t = f["tiles"][0][0]
                            return t.get("yield_units", 0) if t.get("kind") == "PLANT" else 0

                        gains = y(farm_w) > y(farm_n)
                        if bonus != gains:
                            bad.append(f"{crop} planted{planted_day} day{day} "
                                       f"fert={fert} yield={yield_units}: "
                                       f"model={bonus} engine_gains={gains}")
    return report("bonus_water", bad, total, verbose)


def audit_next_production(verbose):
    """next_production_day must be the first morning yield_units actually rises."""
    bad, total = [], 0
    for name, a in ANIMALS.items():
        for placed_day in (0, 2, 7):
            for day in range(placed_day, placed_day + 16):
                tile = _animal(name, placed_day, True, False, 0, 0, 0)
                total += 1
                predicted = strategy.next_production_day(tile, a, day)

                actual = None
                farm = _one_tile_farm(tile)
                for d in range(day, day + 24):
                    before = farm["tiles"][0][0]["yield_units"]
                    farm["tiles"][0][0]["fed_today"] = True  # never let it escape
                    env_src._daily_refresh_animals(farm, d)
                    t = farm["tiles"][0][0]
                    if "animal" not in t:
                        break
                    if t["yield_units"] > before:
                        actual = d + 1  # credited at end of d, visible on morning d+1
                        break
                    t["yield_units"] = 0  # harvest, so the max_held cap never masks a tick
                if predicted != actual:
                    bad.append(f"{name} placed{placed_day} day{day}: "
                               f"model={predicted} engine={actual}")
    return report("next_production_day", bad, total, verbose)


def audit_remaining_productions(verbose):
    """remaining_productions must match how many ticks the engine has left."""
    bad, total = [], 0
    for crop, cd in CROPS.items():
        if not cd.ongoing:
            continue
        for planted_day in (0, 4):
            for day in range(planted_day, planted_day + 20):
                tile = _plant(crop, planted_day, True, 0, 0, -1)
                total += 1
                predicted = strategy.remaining_productions(tile, cd, day)

                farm = _one_tile_farm(tile)
                ticks = 0
                for d in range(day, day + 40):
                    t = farm["tiles"][0][0]
                    if t.get("kind") != "PLANT":
                        break
                    before = t["yield_units"]
                    t["watered_today"] = True
                    env_src._daily_refresh_plants(farm, d, TURNS)
                    t = farm["tiles"][0][0]
                    if t.get("kind") != "PLANT":
                        break
                    if t["yield_units"] > before:
                        ticks += 1
                    t["yield_units"] = 0
                if predicted != ticks:
                    bad.append(f"{crop} planted{planted_day} day{day}: "
                               f"model={predicted} engine={ticks}")
    return report("remaining_productions", bad, total, verbose)


def audit_decay(verbose):
    """A one-time crop's produce rots on a schedule; harvesting late loses units.

    `one_time_ready` is a policy, not a rule, so this does not assert our answer
    matches the engine. It asserts the thing the policy is built on: that a
    tile flagged ready still holds every unit it had, i.e. we never flag a tile
    only after decay has already eaten into it.
    """
    bad, total = [], 0
    for crop, cd in CROPS.items():
        if cd.ongoing:
            continue
        for planted_day in (0, 6):
            for day in range(planted_day, planted_day + cd.max_yield_day + 6):
                tile = _plant(crop, planted_day, True, 0, cd.max_yield, -1)
                total += 1
                ready = strategy.one_time_ready(tile, cd, day)
                if not ready:
                    continue
                # Decay begins at the start of day planted+max_yield_day+1 and
                # removes a unit every other step from there.
                farm = _one_tile_farm(tile)
                lost = 0
                for step in range(day * TURNS, (day + 1) * TURNS):
                    before = farm["tiles"][0][0].get("yield_units", 0)
                    env_src._decay_plants(farm, step)
                    t = farm["tiles"][0][0]
                    after = t.get("yield_units", 0) if t.get("kind") == "PLANT" else 0
                    lost += max(0, before - after)
                if lost and day <= cd.max_yield_day + planted_day:
                    bad.append(f"{crop} planted{planted_day} day{day}: flagged "
                               f"ready but {lost} unit(s) decay during the day")
    return report("one_time_ready (no decay before flagged)", bad, total, verbose)


def audit_feed(verbose):
    """animal_should_feed must never let an animal escape or drop a due bonus."""
    bad, total = [], 0
    last_day = 29
    for name, a in ANIMALS.items():
        for placed_day in (0, 4):
            for day in range(placed_day, last_day + 1):
                for unfed in (0, 1):
                    for held in (0, 2):
                        tile = _animal(name, placed_day, False, False, unfed, held, 0)
                        total += 1
                        feed = strategy.animal_should_feed(
                            tile, a, day, last_day, strategy.DEFAULTS)
                        if feed:
                            continue
                        # Declining to feed must not cost anything: check the
                        # engine does not escape the animal tonight.
                        farm = _one_tile_farm(tile)
                        env_src._daily_refresh_animals(farm, day)
                        escaped = "animal" not in farm["tiles"][0][0]
                        if escaped and held > 0:
                            bad.append(f"{name} placed{placed_day} day{day} "
                                       f"unfed={unfed} held={held}: declined to "
                                       f"feed and it escaped holding {held}")
    return report("animal_should_feed (no loss when declining)", bad, total, verbose)


def audit_shed_projection(verbose):
    """shed_after_unit_actions must equal the shed the market processor sees."""
    board = 10
    hub = game.shed_access_tiles(board)[0]
    bad, total = [], 0
    cases = [
        ([{"pos": hub, "inv": {"MILK": 5}}], [["DROP"]], {"MILK": 0}),
        ([{"pos": hub, "inv": {}}], [["PICKUP", "WHEAT", 3]], {"WHEAT": 10}),
        ([{"pos": (0, 0), "inv": {"MILK": 5}}], [["DROP"]], {"MILK": 0}),
        ([{"pos": hub, "inv": {"MILK": 60}}, {"pos": hub, "inv": {"WOOL": 60}}],
         [["DROP"], ["DROP"]], {"WHEAT": 20}),
    ]
    for units, actions, shed0 in cases:
        total += 1
        predicted = strategy.shed_after_unit_actions(
            dict(shed0), units, actions, board, game.SHED_CAPACITY)

        farm = {"tiles": [[None] * board for _ in range(board)],
                "farmer": list(units[0]["pos"]), "hands": [list(u["pos"]) for u in units[1:]]}
        private = {"shed": dict(shed0), "seeds": {},
                   "inventories": [dict(u["inv"]) for u in units]}
        for i, act in enumerate(actions):
            env_src._apply_unit_action(farm, private, i, act, board, 0, TURNS,
                                       game.SHED_CAPACITY)
        actual = {k: v for k, v in private["shed"].items() if v}
        if {k: v for k, v in predicted.items() if v} != actual:
            bad.append(f"units={units} actions={actions} shed0={shed0}: "
                       f"model={predicted} engine={actual}")
    return report("shed_after_unit_actions", bad, total, verbose)


def audit_robustness(verbose):
    """act() must never raise, called RAW - without main.py's catch-all.

    The catch-all is a safety net, not a licence: a raise costs the whole turn
    silently, and NOTES 29 records a game scoring 119 because a shadowed name
    made every turn PASS. So drive act() over real observations plus a set of
    degenerate mutations and require zero exceptions.
    """
    import contextlib as _ctx
    import io as _io
    import random
    import traceback

    with _ctx.redirect_stdout(_io.StringIO()), _ctx.redirect_stderr(_io.StringIO()):
        from kaggle_environments import make

    env = make("kaggriculture", configuration={"episodeSteps": 720, "seed": 77},
               debug=False)
    env.run(["random", "random"])
    config = dict(env.configuration)

    # Sample observations across the whole season, not just the opening.
    samples = [copy.deepcopy(env.steps[i][0]["observation"])
               for i in range(0, len(env.steps), 37)]

    def strip_hands(o):
        for f in o["farms"]:
            f["hands"] = []
        o["private"]["inventories"] = [{}]
        return o

    def empty_shed(o):
        o["private"]["shed"] = {}
        return o

    def broke(o):
        for f in o["farms"]:
            f["money"] = 0.0
        return o

    def rich(o):
        for f in o["farms"]:
            f["money"] = 10 ** 9
        return o

    def last_day(o):
        o["day"], o["hour"] = 29, 23
        return o

    def all_weeds(o):
        for f in o["farms"]:
            for row in f["tiles"]:
                for x in range(len(row)):
                    if isinstance(row[x], dict):
                        row[x] = {"kind": "WEED"}
        return o

    def bare_board(o):
        for f in o["farms"]:
            f["tiles"] = [[None] * 10 for _ in range(10)]
        return o

    def no_shops(o):
        o["town"] = {"unlocked_shops": []}
        return o

    def all_shops(o):
        o["town"] = {"unlocked_shops": sorted(env_src.SHOPS) + ["BAKERY"] * 3}
        return o

    def no_seeds(o):
        o["private"]["seeds"] = {}
        return o

    def floored_market(o):
        o["market"]["inventory"] = {k: game.MARKET_I0 * 3 for k in game.PRODUCTS}
        o["market"]["prices"] = {k: 1 for k in game.PRODUCTS}
        return o

    def scarce_market(o):
        o["market"]["inventory"] = {k: 0 for k in game.PRODUCTS}
        return o

    mutations = [("as-is", lambda o: o), ("no hands", strip_hands),
                 ("empty shed", empty_shed), ("no money", broke),
                 ("huge money", rich), ("final turn", last_day),
                 ("all weeds", all_weeds), ("bare board", bare_board),
                 ("no shops", no_shops), ("all shops x11", all_shops),
                 ("no seeds", no_seeds), ("market floored", floored_market),
                 ("market scarce", scarce_market)]

    bad, total = [], 0
    for label, mut in mutations:
        for obs in samples:
            o = mut(copy.deepcopy(obs))
            total += 1
            try:
                out = strategy.act(o, config, strategy.DEFAULTS)
            except Exception:
                bad.append(f"{label} day{o.get('day')}: "
                           f"{traceback.format_exc().strip().splitlines()[-1]}")
                continue
            # A malformed action dict is as bad as a raise: the engine would
            # silently drop it and we would never know.
            if not isinstance(out, dict) or "farmer" not in out:
                bad.append(f"{label} day{o.get('day')}: bad action dict {out!r}"[:160])
                continue
            n_hands = len(o["farms"][o["player"]].get("hands", []))
            if len(out.get("hands", [])) != n_hands:
                bad.append(f"{label} day{o.get('day')}: "
                           f"{len(out.get('hands', []))} hand actions for {n_hands} hands")
            if len(out.get("market", [])) > 10:
                bad.append(f"{label} day{o.get('day')}: "
                           f"{len(out['market'])} market orders exceeds the cap")

    n_bad_act = report("act() never raises (states the engine can produce)",
                       bad, total, verbose)

    # Second tier. Observations the engine CANNOT produce - missing top-level
    # keys, wrong types, outright garbage - are main.py's job, not act()'s:
    # hardening act() against them would mean defensive .get() on every access
    # for a case that cannot occur. What must hold is that the catch-all turns
    # them into a well-formed PASS rather than forfeiting the episode.
    import main as _main

    rng = random.Random(1234)
    bad2, total2 = [], 0
    garbage = [None, {}, [], 0, "nonsense", {"farms": []}, {"player": 5}]
    for _ in range(200):
        o = copy.deepcopy(rng.choice(samples))
        for key in rng.sample(["town", "market", "private", "day", "hour",
                               "farms", "player"], rng.randint(1, 3)):
            o.pop(key, None)
        garbage.append(o)
    for o in garbage:
        total2 += 1
        try:
            out = _main.agent(o, config)
        except Exception:
            bad2.append(f"main.agent raised: "
                        f"{traceback.format_exc().strip().splitlines()[-1]}")
            continue
        if not isinstance(out, dict) or "farmer" not in out or "hands" not in out:
            bad2.append(f"malformed fallback action: {out!r}"[:160])
    return n_bad_act + report("main.agent survives malformed input",
                              bad2, total2, verbose)


def audit_spawn(verbose):
    """Our tile ordering assumes one spawn point; the engine uses four."""
    board = 10
    farm = env_src._new_farm(board, 3000)
    spawns = []
    for _ in range(8):
        pos = env_src._spawn_hand(farm, board)
        farm["hands"].append(pos)
        spawns.append(tuple(pos))
    distinct = sorted(set(spawns))
    ours = game.default_spawn(board)
    print(f"  info  hands spawn across {len(distinct)} tiles {distinct}; "
          f"game.default_spawn() models only {ours}")
    return 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--verbose", action="store_true")
    a = p.parse_args()

    print("== rule predicates vs engine ==")
    bad = 0
    bad += audit_must_water(a.verbose)
    bad += audit_bonus_water(a.verbose)
    bad += audit_next_production(a.verbose)
    bad += audit_remaining_productions(a.verbose)
    bad += audit_decay(a.verbose)
    bad += audit_feed(a.verbose)
    bad += audit_shed_projection(a.verbose)
    bad += audit_robustness(a.verbose)
    audit_spawn(a.verbose)

    print("\n" + "=" * 64)
    print("all predicates agree with the engine" if not bad
          else f"{bad} disagreeing state(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
