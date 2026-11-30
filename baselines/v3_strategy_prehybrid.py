"""Kaggriculture agent.

Design: every turn we build a list of *tasks* (things worth doing on specific
tiles), score them, and greedily assign them to the units we control (the farmer
plus any hired hands), highest-priority-first, nearest-eligible-unit-first.
Separately we build a market order queue. Both are pure functions of the
observation â€” the agent keeps no state across turns, so it cannot desync from
the environment.

The three big levers this agent exploits, in order of importance:

1. Labor is nearly free. Hands cost fib(n) coins (1, 1, 2, 3, 5, 8, ...) and
   reset daily, so 12 hands cost 376/day and provide 288 actions vs the
   farmer's 24. Action throughput, not cash, is the binding constraint.
2. Animals compound. A cared-for goose yields 2 eggs/day (CARE banks +1 on
   every fed+cared day) plus 1 fertilizer/day (COLLECT_FERTILIZER is
   unconditional), i.e. ~150-200/day at base prices against a 300 one-off cost
   and 1 wheat/day feed. Eggs and fertilizer both degrade gracefully on glut.
3. The market punishes dumping. Premium goods crash to the $1 floor; supply
   projection (both farms are public!) throttles what we plant, and metered
   selling protects what we harvest.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

from agent import game
from agent.game import ANIMALS, CROPS

MAX_MARKET_ORDERS = 10  # environment cap, not a tunable


class Tunables:
    """Strategy knobs.

    Passed explicitly rather than read from module globals so that
    `tools/sweep.py` can play two *different* configurations head-to-head in
    one episode. Mutating globals cannot do that â€” both seats share the module.
    """

    __slots__ = (
        "target_hands_by_day", "max_hands", "hire_budget_fraction",
        "seed_reserve", "land_reserve", "land_payback_days",
        "liquidation_days", "sell_floor_fraction", "fragile_sell_floor_fraction",
        "animal_plan", "feed_reserve_days", "drop_threshold",
        "fertilizer_reserve", "shed_soft_cap", "wheat_tiles_per_animal",
        "max_sell_orders", "glut_response", "crop_bias", "task_travel_penalty",
    )

    def __init__(self, **overrides):
        self.target_hands_by_day = [(0, 4), (2, 8), (5, 12), (10, 14)]  # (from_day, hands)
        self.max_hands = 16
        self.hire_budget_fraction = 0.15  # cap on the share of cash spent on hands
        self.seed_reserve = 200           # cash kept unspent when buying seeds
        self.land_reserve = 600           # cash kept after buying land
        self.land_payback_days = 8        # below this many days left, land cannot pay back
        # Days out to start ramping the sell floor down. Swept 0-14: dumping on
        # the final day only (0) loses by ~3.3k; the optimum is a broad 4-8
        # plateau. NOTE: sweeps of sell-timing knobs vs the mirror all come out
        # positive because identical agents dump on the same turns and crash
        # prices for each other - read those margins as deviation value, not
        # absolute improvement.
        self.liquidation_days = 6
        self.sell_floor_fraction = 0.80   # hold below this fraction of base price
        self.fragile_sell_floor_fraction = 0.85
        # (from_day, {animal: target_count}) â€” later entries replace earlier.
        # Round-2 tournament champion (54-6, BT 9.70 over 16 economies): geese
        # early for fertilizer income, ramp to an 8-cow dairy herd. Mirrors the
        # top real-ladder farms (Â§11) â€” viable because town shops drain milk
        # for free. The herd cliff is real: ladder farms running 15-28 animals
        # collapse, so don't push past ~10-12 total without tournament proof.
        self.animal_plan = [(0, {"GOOSE": 2}), (2, {"GOOSE": 2, "COW": 4}),
                            (6, {"GOOSE": 2, "COW": 8})]
        self.feed_reserve_days = 2        # wheat held back for feeding, in days
        self.drop_threshold = 6           # produce carried before a unit returns to shed
        self.fertilizer_reserve = 3       # fertilizer held back for FERTILIZE tasks
        self.shed_soft_cap = 70           # above this occupancy, sell floors loosen
        self.wheat_tiles_per_animal = 1.2  # wheat plants kept per placed/planned animal
        self.max_sell_orders = 6
        # Assignment scores a (task, unit) pair as priority - penalty * distance.
        # Without this, raw priority sends units marching across the board past
        # nearby work: a replay audit measured ~70% of our unit actions were
        # movement (~3 moves per work action). Rescue-tier tasks are exempt.
        self.task_travel_penalty = 4.0
        # Reactive selling: scale sell floors down as (actual glut + pending
        # supply from both farms) grows relative to the resource's anchor T.
        # 0 = static floors (the old behavior). Against a dumping opponent,
        # prices never recover, so waiting for the static floor just means
        # selling later at the same crashed price â€” the fix is to sell earlier.
        self.glut_response = 0.0
        # Per-crop multiplier on pick_crop's rate estimate; missing crops = 1.0.
        # Strawberry bias pairs with the dairy herd: brunch/ice-cream/smoothie
        # shops drain both, so the two product lines prop each other's prices.
        self.crop_bias: Dict[str, float] = {"STRAWBERRY": 1.5, "WHEAT": 1.1}
        for key, value in overrides.items():
            if key not in self.__slots__:
                raise KeyError(f"unknown tunable: {key}")
            setattr(self, key, value)

    def replace(self, **overrides) -> "Tunables":
        current = {k: getattr(self, k) for k in self.__slots__}
        current.update(overrides)
        return Tunables(**current)

    def __repr__(self):  # pragma: no cover - debugging aid
        return "Tunables(" + ", ".join(f"{k}={getattr(self, k)!r}" for k in self.__slots__) + ")"


DEFAULTS = Tunables()

# Don't buy an animal without at least this many days left for it to pay back
# (first_yield_day lead time + a couple of producing days). A cow placed with 9
# days left still delivers ~3 cared productions â‰ˆ 6+ milk â‰ˆ 900 coins vs a 400
# cost, so these are deliberately aggressive.
ANIMAL_MIN_DAYS_LEFT = {"GOOSE": 6, "COW": 9, "SHEEP": 9}

# Task priorities (higher runs first).
P_RESCUE_WATER = 100    # plant dies tonight if not watered
P_FETCH_FEED = 95       # nobody is carrying the wheat the animals need
P_FEED = 90             # requires WHEAT in the acting unit's inventory
P_HARVEST_URGENT = 88   # yield is decaying / animal is at its holding cap
P_PLACE_ANIMAL = 80     # requires the animal in inventory
P_FETCH_ANIMAL = 78
P_BUILD = 75
P_FETCH_FERT = 73       # stocked fertilizer is dead value until carried
P_FERTILIZE = 72        # +1 whole production per fertilized+watered tick (~120
                        # on strawberry) - worth more than a bonus watering.
                        # At its old priority (45) the carrier always got
                        # poached for WATER/HARVEST and fertilizer never left
                        # its inventory: 5 FERTILIZE actions vs a stronger
                        # agent's 19 over days 12-24.
P_BONUS_WATER = 70      # watering adds yield units today
P_COLLECT_FERT = 65     # a free ~100-coin item per action
P_HARVEST = 60
P_CARE = 55             # +1 product on the next production for one action
P_PLANT = 50
P_HARVEST_WAIT = 25     # one-time crop still inside its bonus window
P_DIG_WEED = 20


class Task:
    __slots__ = ("priority", "pos", "action", "requires")

    def __init__(self, priority: int, pos: Tuple[int, int], action: List,
                 requires: Optional[str] = None):
        self.priority = priority
        self.pos = pos
        self.action = action
        self.requires = requires

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"Task(p={self.priority}, pos={self.pos}, {self.action}, req={self.requires})"


# ---------------------------------------------------------------------------
# Plant / animal reasoning
# ---------------------------------------------------------------------------

def plant_needs_water(tile: dict, day: int) -> Tuple[bool, bool]:
    """(must_water, bonus_water) for a plant tile today.

    must_water  - it dies at end of day otherwise. A freshly planted crop
                  starts at consecutive_unwatered=1, so planting day counts.
    bonus_water - watering today increases harvestable yield: one-time crops
                  inside their bonus window, ongoing crops while fertilized
                  (the fertilizer bonus only pays on watered days).
    """
    if tile.get("watered_today"):
        return False, False
    must = tile.get("consecutive_unwatered", 0) >= 1
    crop = CROPS[tile["crop"]]
    age = day - tile["planted_day"]
    bonus = False
    if not crop.ongoing:
        lo, hi = crop.water_bonus_window
        bonus = lo <= age <= hi and tile.get("yield_units", 0) < crop.max_yield
    elif tile.get("fertilized_until_day", -1) >= day:
        bonus = True
    return must, bonus


def one_time_ready(tile: dict, crop, day: int) -> bool:
    """Harvest a one-time crop once nothing more can be gained by waiting.

    That means: it hit its yield cap (further bonus watering is a no-op â€” a
    replay audit caught full-yield crops expiring while we kept watering), OR
    its bonus window is spent, OR today's bonus water is already applied.
    """
    if tile.get("yield_units", 0) >= crop.max_yield:
        return True
    age = day - tile["planted_day"]
    if age > crop.max_yield_day:
        return True
    return age == crop.max_yield_day and tile.get("watered_today", False)


def next_production_day(tile: dict, animal, day: int) -> int:
    """First future morning on which this animal's yield ticks.

    Production credited at the end of day D lands on morning D+1 where
    (D+1 - placed - first_yield_day) % interval == 0. Feeding today matters
    exactly when a production is still due on a morning <= last_day.
    """
    first = tile["placed_day"] + animal.first_yield_day
    m = max(first, day + 1)
    rem = (m - first) % animal.interval
    return m + (animal.interval - rem if rem else 0)


def remaining_productions(tile: dict, crop, day: int) -> int:
    age = day - tile["planted_day"]
    done = 0 if age < crop.first_yield_day else (age - crop.first_yield_day) // crop.interval + 1
    return max(0, crop.max_yield - done)


# ---------------------------------------------------------------------------
# Supply projection â€” both farms are public, so count everything in flight
# ---------------------------------------------------------------------------

def town_drain_per_day(obs: dict, item: str) -> float:
    """Units/day of `item` the town consumes for free â€” this props up prices.

    Each unlocked shop takes 1 of every demanded product per townShopSellInterval
    (4 turns) => 6/day; single-product shops take 2x. The town center takes 1 of
    everything per 12 turns (2/day), doubled after day 10, x4 after day 20.
    """
    drain = 0.0
    for shop in obs.get("town", {}).get("unlocked_shops", []):
        demanded = game.SHOPS.get(shop, [])
        if item in demanded:
            drain += 6.0 * (2 if len(demanded) == 1 else 1)
    if item != "FERTILIZER":
        day = obs.get("day", 0)
        mult = 4 if day >= 20 else (2 if day >= 10 else 1)
        drain += 2.0 * mult
    return drain


def projected_supply(obs: dict, item: str, days_left: int) -> int:
    """NET units of `item` likely to hit the market soon: both farms' pending
    production plus our shed, minus what the town will eat over the horizon.

    The town subtraction is what makes large dairy herds viable: three unlocked
    milk shops drain 18 milk/day for free, absorbing an entire herd's output â€”
    the real-ladder replays show 9-10 cow farms scoring 55-105k on exactly this.
    """
    total = obs["private"]["shed"].get(item, 0)
    horizon = min(days_left, 6)
    for farm in obs["farms"]:
        for row in farm["tiles"]:
            for t in row:
                if not isinstance(t, dict):
                    continue
                if t.get("kind") == "PLANT" and t.get("crop") == item:
                    total += CROPS[item].max_yield
                elif "animal" in t:
                    a = ANIMALS[t["animal"]]
                    if a.product == item:
                        # Cared-for animals roughly double base output.
                        total += (horizon // a.interval) * 2
                    if item == "FERTILIZER":
                        total += horizon
    total -= int(town_drain_per_day(obs, item) * horizon)
    return max(0, total)


def projected_sell_revenue(obs: dict, item: str, qty: int, days_left: int) -> float:
    inv = obs["market"]["inventory"].get(item, game.MARKET_I0)
    pending = min(projected_supply(obs, item, days_left), 2 * game.MARKET_PARAMS[item]["T"])
    return game.sell_revenue(item, inv + pending, qty)


def pick_crop(obs: dict, day: int, last_day: int, money: float,
              wheat_deficit_tiles: int, tun: Tunables = None) -> Optional[str]:
    """Which crop to plant on a free tile right now.

    Values each candidate at the price it will actually fetch given everything
    already growing on BOTH farms â€” this is what stops us from monoculturing
    melon until the price collapses. Wheat is forced while the animal feed
    pipeline is short.
    """
    if wheat_deficit_tiles > 0 and CROPS["WHEAT"].seed <= money:
        return "WHEAT"
    days_left = last_day - day
    best_rate, best = 0.0, None
    for name, crop in CROPS.items():
        if crop.first_yield_day > days_left or crop.seed > money:
            continue
        if crop.ongoing:
            prods = min(crop.max_yield, (days_left - crop.first_yield_day) // crop.interval + 1)
            units = prods
            cycle = crop.first_yield_day + crop.interval * max(0, prods - 1)
        else:
            units = _expected_one_time_yield(crop, days_left)
            cycle = min(crop.max_yield_day, days_left)
        if units <= 0:
            continue
        gross = projected_sell_revenue(obs, name, units, days_left)
        rate = (gross - crop.seed) / max(1, cycle)
        if tun is not None:
            rate *= tun.crop_bias.get(name, 1.0)
        if rate > best_rate:
            best_rate, best = rate, name
    return best


def _expected_one_time_yield(crop, days_left: int) -> int:
    lo, hi = crop.water_bonus_window
    waterable = max(0, min(hi, days_left) - lo + 1)
    return min(crop.max_yield, 1 + waterable)


# ---------------------------------------------------------------------------
# Board scan
# ---------------------------------------------------------------------------

class Scan:
    __slots__ = ("plants", "animals", "free_structs", "empties", "weeds",
                 "wheat_plants", "fert_targets")

    def __init__(self):
        self.plants: List[Tuple[Tuple[int, int], dict]] = []
        self.animals: List[Tuple[Tuple[int, int], dict]] = []
        self.free_structs: List[Tuple[Tuple[int, int], str]] = []
        self.empties: List[Tuple[int, int]] = []
        self.weeds: List[Tuple[int, int]] = []
        self.wheat_plants = 0
        self.fert_targets = 0


def scan_farm(me: dict) -> Scan:
    s = Scan()
    for y, row in enumerate(me["tiles"]):
        for x, t in enumerate(row):
            pos = (x, y)
            if t is None:
                s.empties.append(pos)
            elif isinstance(t, dict):
                kind = t.get("kind")
                if kind == "PLANT":
                    s.plants.append((pos, t))
                    if t.get("crop") == "WHEAT":
                        s.wheat_plants += 1
                    if CROPS[t["crop"]].ongoing:
                        s.fert_targets += 1
                elif kind == "WEED":
                    s.weeds.append(pos)
                elif kind in ("COOP", "PASTURE"):
                    if "animal" in t:
                        s.animals.append((pos, t))
                    else:
                        s.free_structs.append((pos, kind))
    return s


def _animal_targets(day: int, days_left: int, tun: Tunables) -> Dict[str, int]:
    plan: Dict[str, int] = {}
    for from_day, targets in tun.animal_plan:
        if day >= from_day:
            plan = targets
    # Drop types that can no longer pay back before the season ends.
    return {k: v for k, v in plan.items() if days_left >= ANIMAL_MIN_DAYS_LEFT.get(k, 10)}


# ---------------------------------------------------------------------------
# Task generation
# ---------------------------------------------------------------------------

def build_tasks(obs: dict, scan: Scan, units: List[dict], board_size: int,
                last_day: int, tun: Tunables) -> List[Task]:
    me = obs["farms"][obs["player"]]
    private = obs["private"]
    shed = private["shed"]
    day, hour = obs["day"], obs["hour"]
    step = day * 24 + hour
    days_left = last_day - day
    spawn = game.default_spawn(board_size)
    shed_tile = _accessible_shed_tile(me, board_size)
    tasks: List[Task] = []

    def can_liquidate_from(pos: Tuple[int, int], extra_actions: int = 0) -> bool:
        """On the final day, is there still time to fetch this and sell it?

        The last applied action is hour 22's; goods must be harvested, walked
        home, dropped, and sold before then. Work that cannot reach the market
        is not worth an action.
        """
        if days_left > 0:
            return True
        travel_out = min((game.manhattan(u["pos"], pos) for u in units), default=99)
        travel_home = game.manhattan(pos, shed_tile)
        return travel_out + travel_home + 2 + extra_actions <= 23 - hour

    # --- Plants ---------------------------------------------------------
    for pos, t in scan.plants:
        crop = CROPS[t["crop"]]
        must, bonus = plant_needs_water(t, day)
        mls = t.get("max_lifespan_step", -1)
        # Harvest the day BEFORE decay starts, not once it is already eating
        # yield (decay removes a unit every other turn once it begins).
        pre_decay = mls >= 0 and 0 < mls - step <= 24
        # One-time crops gain yield from watering immediately, so a final-day
        # watering still pays if the crop can then be harvested and sold.
        final_bonus_water = (days_left <= 0 and not crop.ongoing and bonus
                             and can_liquidate_from(pos, extra_actions=1))
        if must and days_left > 0:
            tasks.append(Task(P_RESCUE_WATER, pos, ["WATER"]))
        elif bonus and (days_left > 0 or final_bonus_water):
            priority = (P_HARVEST_URGENT + 2
                        if final_bonus_water or (not crop.ongoing and pre_decay)
                        else P_BONUS_WATER)
            tasks.append(Task(priority, pos, ["WATER"]))

        if t.get("yield_units", 0) > 0 and day - t["planted_day"] >= crop.first_yield_day:
            if days_left <= 0 and not can_liquidate_from(pos):
                continue
            # Give a just-queued final bonus watering one observation to land
            # before another unit pulls the crop out from under it.
            if final_bonus_water and not t.get("watered_today", False):
                continue
            decaying = mls >= 0 and step >= mls
            if days_left <= 0 or decaying or pre_decay:
                priority = P_HARVEST_URGENT
            elif not crop.ongoing and not one_time_ready(t, crop, day):
                priority = P_HARVEST_WAIT
            else:
                priority = P_HARVEST
            tasks.append(Task(priority, pos, ["HARVEST"]))

        # Fertilize ongoing crops in their production phase: each fertilized +
        # watered production yields 2 instead of 1.
        if (crop.ongoing and t.get("fertilized_until_day", -1) < day
                and day - t["planted_day"] >= crop.first_yield_day - 1
                and remaining_productions(t, crop, day) >= 2 and days_left >= 2):
            tasks.append(Task(P_FERTILIZE, pos, ["FERTILIZE"], requires="FERTILIZER"))

    # --- Animals --------------------------------------------------------
    feed_needed = 0
    for pos, t in scan.animals:
        animal = ANIMALS[t["animal"]]
        next_prod = next_production_day(t, animal, day)
        if not t.get("fed_today") and next_prod <= last_day:
            # An animal already unfed yesterday escapes tonight - rescue feed
            # outranks everything except rescue watering. An animal producing
            # TOMORROW must also be fed today or the whole production (base +
            # banked care bonus: 3 milk on a cared cow) is forfeited.
            if t.get("consecutive_unfed", 0) >= 1:
                prio = P_RESCUE_WATER - 1
            elif next_prod == day + 1 and animal.interval > 1:
                prio = P_FEED + 2
            else:
                prio = P_FEED
            tasks.append(Task(prio, pos, ["FEED"], requires="WHEAT"))
            feed_needed += 1
        if t.get("yield_units", 0) > 0 and can_liquidate_from(pos):
            urgent = t["yield_units"] >= animal.max_held - 1
            tasks.append(Task(P_HARVEST_URGENT if urgent else P_HARVEST, pos, ["HARVEST"]))
        if not t.get("cared_today") and next_prod <= last_day:
            # CARE banks +1 product per fed+cared day: worth ~50/action for a
            # goose but ~160-200/action for cows/sheep â€” prioritize accordingly.
            care_prio = P_CARE if t["animal"] == "GOOSE" else P_COLLECT_FERT + 3
            tasks.append(Task(care_prio, pos, ["CARE"]))
        if t.get("fertilizer_available"):
            tasks.append(Task(P_COLLECT_FERT, pos, ["COLLECT_FERTILIZER"]))

    # --- Feed logistics -------------------------------------------------
    carried_wheat = sum(u["inv"].get("WHEAT", 0) for u in units)
    shed_wheat = shed.get("WHEAT", 0)
    fetch = min(feed_needed - carried_wheat, shed_wheat)
    if fetch > 0:
        # Split large fetches so feeding parallelizes; with a full herd a
        # single feeder cannot cover every animal before nightfall.
        if fetch >= 8:
            parts = [math.ceil(fetch / 3)] * 2 + [fetch - 2 * math.ceil(fetch / 3)]
        elif fetch >= 4:
            parts = [math.ceil(fetch / 2), fetch // 2]
        else:
            parts = [fetch]
        for n in parts:
            if n > 0:
                tasks.append(Task(P_FETCH_FEED, shed_tile, ["PICKUP", "WHEAT", n]))

    # --- Fertilizer logistics -------------------------------------------
    # FERTILIZE tasks require a unit CARRYING fertilizer, but collectors drop
    # theirs at the shed with everything else - without a fetch task the shed
    # reserve sits unused forever. A forensic op-count against a stronger agent
    # showed 5 FERTILIZE actions to their 23 over days 12-24 for exactly this
    # reason: each missed fertilized production is a lost double yield.
    fert_tasks = sum(1 for t in tasks if t.action and t.action[0] == "FERTILIZE")
    carried_fert = sum(u["inv"].get("FERTILIZER", 0) for u in units)
    shed_fert = shed.get("FERTILIZER", 0)
    fert_fetch = min(fert_tasks - carried_fert, shed_fert)
    if fert_fetch > 0:
        tasks.append(Task(P_FETCH_FERT, shed_tile,
                          ["PICKUP", "FERTILIZER", fert_fetch]))

    # --- Animal placement / structures ---------------------------------
    targets = _animal_targets(day, days_left, tun)
    build_positions: List[Tuple[int, int]] = []
    empties_by_dist = sorted(scan.empties, key=lambda p: game.manhattan(p, spawn))
    free_by_kind: Dict[str, List[Tuple[int, int]]] = {"COOP": [], "PASTURE": []}
    for pos, kind in scan.free_structs:
        free_by_kind[kind].append(pos)

    for name in ("GOOSE", "COW", "SHEEP"):
        animal = ANIMALS[name]
        in_shed = shed.get(name, 0)
        carried = sum(u["inv"].get(name, 0) for u in units)
        structs = free_by_kind[animal.structure]
        # Place what we're holding / can pick up.
        placeable = min(in_shed + carried, len(structs))
        for i in range(placeable):
            tasks.append(Task(P_PLACE_ANIMAL, structs[i], ["PLACE", name], requires=name))
        if in_shed > 0 and carried < min(in_shed, len(structs)):
            tasks.append(Task(P_FETCH_ANIMAL, shed_tile, ["PICKUP", name, 1]))
        # Build structures for animals waiting in the shed (or being bought).
        pending = in_shed + carried + max(0, targets.get(name, 0) - _count_animals(scan, name) - in_shed - carried)
        need_structs = pending - len(structs)
        while need_structs > 0 and empties_by_dist and len(build_positions) < 2:
            pos = empties_by_dist.pop(0)
            build_positions.append(pos)
            op = "BUILD_COOP" if animal.structure == "COOP" else "BUILD_PASTURE"
            tasks.append(Task(P_BUILD, pos, [op]))
            need_structs -= 1

    # --- Weeds ----------------------------------------------------------
    for pos in scan.weeds:
        tasks.append(Task(P_DIG_WEED, pos, ["DIG"]))

    # --- Planting -------------------------------------------------------
    # The environment drops ALL of a crop's PLANT requests if they exceed the
    # seeds held, so never over-issue. Skip late-day planting: a plant that
    # can't be watered before nightfall dies the same evening.
    if hour <= 20 and days_left > 0:
        for crop_name, count in private.get("seeds", {}).items():
            # Leftover seeds whose crop cannot reach first yield before the
            # season ends are dead money - never occupy a tile with them.
            if CROPS[crop_name].first_yield_day > days_left:
                continue
            for _ in range(count):
                if not empties_by_dist:
                    break
                pos = empties_by_dist.pop(0)
                tasks.append(Task(P_PLANT, pos, ["PLANT", crop_name]))

    return tasks


def _count_animals(scan: Scan, name: str) -> int:
    return sum(1 for _, t in scan.animals if t["animal"] == name)


def _accessible_shed_tile(me: dict, board_size: int) -> Tuple[int, int]:
    unlocked = set(me.get("unlocked_quadrants", ["NW"]))
    for t in game.shed_access_tiles(board_size):
        if game.quadrant_of(t[0], t[1], board_size) in unlocked:
            return t
    return game.default_spawn(board_size)


# ---------------------------------------------------------------------------
# Assignment
# ---------------------------------------------------------------------------

# Tasks at or above this priority are matched purely by priority-then-distance;
# travel cost can delay routine work, but never a rescue.
RESCUE_TIER = 88


def assign(tasks: List[Task], units: List[dict], me: dict, board_size: int,
           tun: Tunables, last_day_carry_home: bool = False,
           hour: int = 0) -> List[List]:
    """Pair tasks with units, charging travel against task value.

    Two passes:
    1. Rescue tier (dying plants, starving animals, expiring harvests) â€”
       strict priority order, nearest eligible unit; distance never displaces
       these.
    2. Everything else â€” global greedy over (task, unit) pairs scored
       priority - task_travel_penalty * distance, so a unit takes good work
       nearby instead of marching across the board for slightly better work.

    Units overloaded with produce are first routed back to the shed to DROP so
    goods become sellable mid-day instead of waiting for the end-of-day dump
    (which discards anything over shed capacity). On the final day every unit
    carrying anything routes home â€” stranded inventory scores zero.
    """
    actions: List[Optional[List]] = [None] * len(units)
    shed_tile = _accessible_shed_tile(me, board_size)

    for i, u in enumerate(units):
        produce = sum(n for item, n in u["inv"].items()
                      if item not in ("WHEAT",) and item not in ANIMALS)
        # On the final day, return exactly when the remaining hour budget
        # requires it (last effective sell is ~hour 22) - keep working until
        # then. Routing home all day would forfeit the whole last day's
        # harvesting; never routing home strands the inventory.
        dist_home = game.manhattan(u["pos"], shed_tile)
        must_return = (last_day_carry_home and produce > 0
                       and (hour >= 18 or dist_home >= max(0, 21 - hour)))
        if produce >= tun.drop_threshold or must_return:
            if game.is_shed_adjacent(u["pos"], board_size):
                actions[i] = ["DROP"]
            else:
                actions[i] = [game.step_toward(u["pos"], shed_tile) or "PASS"]

    def eligible(task, i):
        return not task.requires or units[i]["inv"].get(task.requires, 0) > 0

    def dispatch(i, task):
        move = game.step_toward(units[i]["pos"], task.pos)
        actions[i] = task.action if move is None else [move]

    rescue = [t for t in tasks if t.priority >= RESCUE_TIER]
    routine = [t for t in tasks if t.priority < RESCUE_TIER]

    for task in sorted(rescue, key=lambda t: -t.priority):
        best_i, best_d = None, None
        for i in range(len(units)):
            if actions[i] is None and eligible(task, i):
                d = game.manhattan(units[i]["pos"], task.pos)
                if best_d is None or d < best_d:
                    best_i, best_d = i, d
        if best_i is not None:
            dispatch(best_i, task)

    pairs = []
    for t_idx, task in enumerate(routine):
        for i in range(len(units)):
            if actions[i] is None and eligible(task, i):
                d = game.manhattan(units[i]["pos"], task.pos)
                score = task.priority - tun.task_travel_penalty * d
                pairs.append((score, -d, t_idx, i))
    pairs.sort(reverse=True)
    task_taken = [False] * len(routine)
    for score, _, t_idx, i in pairs:
        if actions[i] is not None or task_taken[t_idx]:
            continue
        task_taken[t_idx] = True
        dispatch(i, routine[t_idx])

    return [a if a is not None else ["PASS"] for a in actions]


# ---------------------------------------------------------------------------
# Market
# ---------------------------------------------------------------------------

def build_market_orders(obs: dict, scan: Scan, units: List[dict], board_size: int,
                        last_day: int, tun: Tunables,
                        planned_drops: Optional[Dict[str, int]] = None) -> List[List]:
    me = obs["farms"][obs["player"]]
    private = obs["private"]
    day, hour = obs["day"], obs["hour"]
    days_left = last_day - day
    money = me["money"]
    market_inv = obs["market"]["inventory"]
    orders: List[List] = []

    # Unit actions resolve before market orders within a turn, so anything a
    # unit is about to DROP at the shed is legally sellable in this same turn's
    # market phase. Selling it now instead of next turn shaves a full turn of
    # latency off every drop cycle.
    shed = dict(private["shed"])
    for item, n in (planned_drops or {}).items():
        shed[item] = shed.get(item, 0) + n

    n_animals = len(scan.animals)
    # Cash that discretionary spending may never invade: enough to buy every
    # animal a day or two of market wheat even if our own crop fails. Starved
    # animals escape - a 300-500 coin write-off each, which is exactly what
    # early versions of this agent kept doing while broke.
    feed_cushion = int(n_animals * 30 * tun.feed_reserve_days)
    reserve = tun.seed_reserve + feed_cushion

    # 1. Sell, price-aware. Sells go FIRST in the queue: the market processes
    # orders in list order, so sale proceeds fund the buys later in this same
    # turn. Wheat keeps a feed reserve, fertilizer keeps a fertilizing reserve;
    # floors ramp down near season end and loosen when the shed is filling up
    # (end-of-day overflow is discarded).
    liquidating = days_left <= tun.liquidation_days
    urgency = 0.0 if not liquidating else 1.0 - (days_left / (tun.liquidation_days + 1))
    occupancy = sum(shed.values())
    pressure = 1.0
    if occupancy > 90:
        pressure = 0.4
    elif occupancy > tun.shed_soft_cap:
        pressure = 0.7

    reserves = {
        "WHEAT": 0 if days_left <= 0 else math.ceil(n_animals * tun.feed_reserve_days),
        "FERTILIZER": tun.fertilizer_reserve if (scan.fert_targets or days_left > 2) and days_left > 0 else 0,
    }

    sales = []
    for item in game.PRODUCTS:
        held = shed.get(item, 0) - reserves.get(item, 0)
        if held <= 0:
            continue
        base = game.MARKET_PARAMS[item]["base"]
        frac = (tun.fragile_sell_floor_fraction if item in game.FRAGILE
                else tun.sell_floor_fraction)
        frac *= (1.0 - urgency) * pressure
        if tun.glut_response > 0:
            # Actual oversupply plus what both farms are about to harvest,
            # relative to the anchor throughput T that moves this price.
            params = game.MARKET_PARAMS[item]
            actual = max(0.0, market_inv.get(item, game.MARKET_I0) - game.MARKET_I0)
            pending = projected_supply(obs, item, days_left)
            glut = (actual + pending) / params["T"]
            frac *= max(0.25, 1.0 - tun.glut_response * glut)
        floor = max(1, int(base * frac))
        qty = game.units_above_price(item, market_inv.get(item, game.MARKET_I0), held, floor)
        if days_left <= 0:
            qty = held  # last day: unsold stock scores nothing
        if qty > 0:
            revenue = game.sell_revenue(item, market_inv.get(item, game.MARKET_I0), qty)
            sales.append((revenue, item, qty))
    sales.sort(reverse=True)
    sale_proceeds = 0.0
    for revenue, item, qty in sales[:tun.max_sell_orders]:
        orders.append(["SELL", item, qty])
        sale_proceeds += revenue

    # Cash available for the buys queued after the sells (proceeds arrive
    # before the buy orders are processed).
    cash = money + sale_proceeds * 0.9  # slight haircut: opponent sells too

    # 2. Hire hands â€” EVEN ON THE FINAL DAY. A replay audit caught the old
    # version returning before this block on day 29: it ran the last day with
    # zero hands and stranded thousands of coins of harvestable value. 12 hands
    # cost 376 and cleared ~19k in the audited game.
    if hour <= 20:
        target = _target_hands(day, tun)
        have = len(me.get("hands", []))
        already = me.get("hires_today", 0)
        budget = cash * tun.hire_budget_fraction
        spent = 0
        while have < target and len(orders) < MAX_MARKET_ORDERS:
            cost = game.hire_cost(already)
            if spent + cost > budget:
                break
            orders.append(["HIRE"])
            spent += cost
            already += 1
            have += 1
        cash -= spent

    if days_left <= 0:
        return orders[:MAX_MARKET_ORDERS]

    # 3. Emergency feed: animals escape after two unfed days; never let the
    # wheat pipeline run dry.
    total_wheat = shed.get("WHEAT", 0) + sum(u["inv"].get("WHEAT", 0) for u in units)
    unfed = sum(1 for _, t in scan.animals if not t.get("fed_today"))
    if unfed > total_wheat:
        orders.append(["BUY_PRODUCT", "WHEAT", unfed - total_wheat + 1])

    # 4. Land, before it can no longer pay back.
    extra_owned = len(me.get("unlocked_quadrants", ["NW"])) - 1
    if extra_owned < len(game.LAND_PRICES) and days_left >= tun.land_payback_days:
        cost = game.LAND_PRICES[extra_owned]
        if cash >= cost + tun.land_reserve + feed_cushion and len(orders) < MAX_MARKET_ORDERS:
            orders.append(["BUY_LAND"])
            cash -= cost

    # 5. Animals, per the plan - but never at the cost of the feed cushion.
    targets = _animal_targets(day, days_left, tun)
    for name, target in targets.items():
        if len(orders) >= MAX_MARKET_ORDERS:
            break
        have = _count_animals(scan, name) + shed.get(name, 0) + sum(
            u["inv"].get(name, 0) for u in units)
        deficit = target - have
        if deficit <= 0:
            continue
        cost = ANIMALS[name].cost
        affordable = int(max(0.0, cash - reserve) // cost)
        n = min(deficit, affordable, 2)
        if n > 0:
            orders.append(["BUY_ANIMAL", name, n])
            cash -= n * cost

    # 6. Seeds, so idle tiles never wait on stock.
    free_tiles = len(scan.empties)
    if free_tiles > 0 and len(orders) < MAX_MARKET_ORDERS:
        wheat_target = math.ceil(
            (n_animals + sum(targets.values())) / 2 * tun.wheat_tiles_per_animal)
        wheat_deficit = max(0, wheat_target - scan.wheat_plants)
        crop = pick_crop(obs, day, last_day, cash - reserve, wheat_deficit, tun)
        if crop is not None:
            have = private.get("seeds", {}).get(crop, 0)
            want = max(0, min(free_tiles, 12) - have)
            affordable = int(max(0.0, cash - reserve) // CROPS[crop].seed)
            n = min(want, affordable)
            if n > 0:
                orders.append(["BUY_SEED", crop, n])

    return orders[:MAX_MARKET_ORDERS]


def _target_hands(day: int, tun: Tunables = DEFAULTS) -> int:
    target = 1
    for from_day, n in tun.target_hands_by_day:
        if day >= from_day:
            target = n
    return min(target, tun.max_hands)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def act(obs: dict, config: Optional[dict] = None, tun: Tunables = DEFAULTS) -> dict:
    config = config or {}
    board_size = int(config.get("boardSize", 10) or 10)
    # Derive the season length rather than assuming 30 days - local benchmarks
    # and any reconfigured episode would otherwise never trigger liquidation.
    turns_per_day = max(1, int(config.get("turnsPerDay", 24) or 24))
    episode_steps = int(config.get("episodeSteps", 720) or 720)
    last_day = max(0, (episode_steps // turns_per_day) - 1)

    me = obs["farms"][obs["player"]]
    private = obs["private"]
    inventories = list(private.get("inventories", [{}]))
    positions = [tuple(me["farmer"])] + [tuple(p) for p in me.get("hands", [])]
    units = []
    for i, pos in enumerate(positions):
        inv = inventories[i] if i < len(inventories) else {}
        units.append({"pos": pos, "inv": inv})

    day = obs["day"]
    days_left = last_day - day

    scan = scan_farm(me)
    tasks = build_tasks(obs, scan, units, board_size, last_day, tun)
    unit_actions = assign(tasks, units, me, board_size, tun,
                          last_day_carry_home=days_left <= 0, hour=obs["hour"])

    # Goods DROPped this turn are sellable this same turn (units act before
    # the market phase) - let the seller see them.
    planned_drops: Dict[str, int] = {}
    for action, u in zip(unit_actions, units):
        if action == ["DROP"]:
            for item, n in u["inv"].items():
                planned_drops[item] = planned_drops.get(item, 0) + n

    market = build_market_orders(obs, scan, units, board_size, last_day, tun,
                                 planned_drops)

    return {
        "farmer": unit_actions[0] if unit_actions else ["PASS"],
        "hands": unit_actions[1:],
        "market": market,
    }

