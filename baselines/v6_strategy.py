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
        "final_day_hands", "seed_reserve", "land_reserve", "land_payback_days",
        "max_quadrants",
        "liquidation_days", "sell_floor_fraction", "fragile_sell_floor_fraction",
        "animal_plan", "livestock_mode", "animal_cap", "maintenance_mode",
        "feed_reserve_days", "drop_threshold",
        "fertilizer_reserve", "shed_soft_cap", "wheat_tiles_per_animal",
        "max_crop_tiles",
        "max_sell_orders", "glut_response", "crop_bias",
        "market_maker_fraction", "market_maker_max_units",
        "market_maker_opponent_flow_cap",
        "same_turn_drop_sales",
        "task_travel_penalty",
    )

    def __init__(self, **overrides):
        self.target_hands_by_day = [(0, 4), (2, 8), (5, 12), (10, 14)]  # (from_day, hands)
        self.max_hands = 16
        self.hire_budget_fraction = 0.15  # cap on the share of cash spent on hands
        # The submitted agent accidentally skipped HIRE on the final day.
        # Replays show $1k-$8k of harvestable goods stranded on the board.
        self.final_day_hands = 12
        self.seed_reserve = 200           # cash kept unspent when buying seeds
        self.land_reserve = 600           # cash kept after buying land
        self.land_payback_days = 8        # below this many days left, land cannot pay back
        # Stop at 3 quadrants: the 4th costs 4,000 and its tiles sit furthest
        # from the shed hub - every top-ladder winner buys exactly 2 lands.
        self.max_quadrants = 3
        # Days out to start ramping the sell floor down. Swept 0-14: dumping on
        # the final day only (0) loses by ~3.3k; the optimum is a broad 4-8
        # plateau. NOTE: sweeps of sell-timing knobs vs the mirror all come out
        # positive because identical agents dump on the same turns and crash
        # prices for each other - read those margins as deviation value, not
        # absolute improvement.
        # Sell AGGRESSIVELY. These floors were tuned when the agent was a small
        # crop farm; once the economy became a 14-animal herd plus ~40
        # strawberry tiles, holding for a good price started destroying stock â€”
        # the shed caps at 100 and end-of-day overflow is silently discarded.
        # Round-6 tournament: floors 0.40/0.45 went 33-3 over the old 0.80/0.85.
        # Matches the top-50 census, which shows enormous sales volume (Â§15).
        self.liquidation_days = 10
        self.sell_floor_fraction = 0.40   # hold below this fraction of base price
        self.fragile_sell_floor_fraction = 0.45
        # (from_day, {animal: target_count}) â€” later entries replace earlier.
        # Round-2 tournament champion (54-6, BT 9.70 over 16 economies): geese
        # early for fertilizer income, ramp to an 8-cow dairy herd. Mirrors the
        # top real-ladder farms (Â§11) â€” viable because town shops drain milk
        # for free. The herd cliff is real: ladder farms running 15-28 animals
        # collapse, so don't push past ~10-12 total without tournament proof.
        # Top-ladder meta (replay analysis of the 80-155k winners, NOTES Â§14):
        # cow+sheep from day 0 â€” wool and milk both compound with CARE, and
        # every animal prints ~1 fertilizer/day which funds the early game.
        # Ramped rather than bought all at once: a 6-animal day-0 splurge
        # bankrupted the feed pipeline before the cushion fix; 3+1 keeps
        # ~1,300 liquid until fertilizer income flows.
        self.animal_plan = [(0, {"COW": 3, "SHEEP": 1}),
                            (2, {"COW": 5, "SHEEP": 3}),
                            (5, {"COW": 7, "SHEEP": 5}),
                            (9, {"COW": 8, "SHEEP": 6})]
        self.livestock_mode = "static"     # static | shops
        self.animal_cap = 14
        self.maintenance_mode = "daily"    # daily | sparse
        self.feed_reserve_days = 2        # wheat held back for feeding, in days
        self.drop_threshold = 6           # produce carried before a unit returns to shed
        self.fertilizer_reserve = 3       # fertilizer held back for FERTILIZE tasks
        self.shed_soft_cap = 70           # above this occupancy, sell floors loosen
        # Grow no feed wheat: market wheat costs 25-50 while the tile it would
        # occupy earns 100+ under strawberry/melon. Top-ladder farms buy ~1,000
        # feed wheat per game and farm none.
        self.wheat_tiles_per_animal = 0.0
        self.max_crop_tiles = 100
        self.max_sell_orders = 6
        # Reactive selling: scale sell floors down as (actual glut + pending
        # supply from both farms) grows relative to the resource's anchor T.
        # 0 = static floors (the old behavior). Against a dumping opponent,
        # prices never recover, so waiting for the static floor just means
        # selling later at the same crashed price â€” the fix is to sell earlier.
        self.glut_response = 0.0
        # Per-crop multiplier on pick_crop's rate estimate; missing crops = 1.0.
        # Strawberry bias pairs with the dairy herd: brunch/ice-cream/smoothie
        # shops drain both, so the two product lines prop each other's prices.
        # Melon added from the top-50 census: every top winner runs ~10 melon
        # tiles alongside ~40 strawberry (Â§15).
        self.crop_bias: Dict[str, float] = {"STRAWBERRY": 1.5, "MELON": 1.3,
                                            "WHEAT": 1.1}
        # Optional deterministic carry trade: buy wheat immediately before a
        # known town-consumption tick and sell it on the next turn.
        # Town-tick wheat carry trade. The top-50 census shows this is
        # near-universal up there (Â§15) and it does beat the OLD conservative
        # defaults â€” but it does NOT stack with aggressive selling: round 6 had
        # f40-melon at 33-3 and f40-melon+carry at 18-18. They compete for the
        # 10-orders/turn cap and for cash. Left off until that conflict is
        # resolved (e.g. only trade when the sell queue has spare slots).
        self.market_maker_fraction = 0.0
        self.market_maker_max_units = 160
        self.market_maker_opponent_flow_cap = 3.0
        self.same_turn_drop_sales = True
        # Selected by the holdout league at 4.0; 0 preserves the raw-priority
        # scheduler as a control.
        self.task_travel_penalty = 4.0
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
                        # on strawberry) - worth more than a bonus watering. At
                        # a low priority the carrier is always poached for
                        # WATER/HARVEST and fertilizer never leaves inventory.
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

    A crop at its yield cap gains nothing from further bonus watering -
    pulling it immediately banks the revenue AND frees the tile for the next
    planting cycle days earlier than waiting for the decay deadline.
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


def animal_should_feed(tile: dict, animal, day: int, last_day: int,
                       tun: Tunables) -> bool:
    if tile.get("fed_today"):
        return False
    next_prod = next_production_day(tile, animal, day)
    if next_prod > last_day:
        return False
    if tun.maintenance_mode != "sparse":
        return True
    # Base product and fertilizer are granted even on unfed days. Feed only to
    # prevent escape, or to cash a pending CARE bonus on an imminent production.
    return (tile.get("consecutive_unfed", 0) >= 1
            or (next_prod == day + 1 and tile.get("pending_care_bonus", 0) > 0))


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


def _farm_animal_counts(farm: dict) -> Dict[str, int]:
    counts = {name: 0 for name in ANIMALS}
    for row in farm.get("tiles", []):
        for tile in row:
            if isinstance(tile, dict) and tile.get("animal") in counts:
                counts[tile["animal"]] += 1
    return counts


def _animal_targets(day: int, days_left: int, tun: Tunables,
                    obs: Optional[dict] = None) -> Dict[str, int]:
    plan: Dict[str, int] = {}
    for from_day, targets in tun.animal_plan:
        if day >= from_day:
            plan = targets
    # Drop types that can no longer pay back before the season ends.
    plan = {k: v for k, v in plan.items()
            if days_left >= ANIMAL_MIN_DAYS_LEFT.get(k, 10)}
    if tun.livestock_mode != "shops" or obs is None or day < 3:
        return plan

    rates = {"GOOSE": 2.0, "COW": 1.5, "SHEEP": 4.0 / 3.0}
    no_shop_caps = {"GOOSE": 4, "COW": 4, "SHEEP": 2}
    me_idx = obs["player"]
    own = _farm_animal_counts(obs["farms"][me_idx])
    opp = _farm_animal_counts(obs["farms"][1 - me_idx])
    center_mult = 4 if day >= 20 else (2 if day >= 10 else 1)
    center_drain = 2.0 * center_mult
    horizon = max(1, min(days_left, 6))

    desired: Dict[str, int] = {}
    for name, animal in ANIMALS.items():
        if days_left < ANIMAL_MIN_DAYS_LEFT.get(name, 10):
            desired[name] = own[name]
            continue
        drain = town_drain_per_day(obs, animal.product)
        shop_drain = max(0.0, drain - center_drain)
        # Let the market absorb only a fraction of its characteristic T over
        # the near horizon. Fragile goods otherwise look deceptively limitless.
        buffer_per_day = 0.20 * game.MARKET_PARAMS[animal.product]["T"] / horizon
        support = math.ceil((drain + buffer_per_day) / rates[name]
                            - 0.75 * opp[name])
        if shop_drain <= 0:
            support = min(support, no_shop_caps[name])
        desired[name] = max(own[name], plan.get(name, 0), min(tun.animal_cap, support))

    targets = dict(own)
    # Preserve the small early base encoded in animal_plan before allocating
    # demand-responsive slots.
    for name in ANIMALS:
        while targets[name] < min(desired[name], plan.get(name, 0)):
            if sum(targets.values()) >= tun.animal_cap:
                break
            targets[name] += 1

    while sum(targets.values()) < tun.animal_cap:
        choices = [name for name in ANIMALS if targets[name] < desired[name]]
        if not choices:
            break

        def marginal_value(name: str) -> float:
            animal = ANIMALS[name]
            product = animal.product
            candidate_n = targets[name] + 1
            future_inventory = (obs["market"]["inventory"].get(product, game.MARKET_I0)
                                + ((candidate_n + opp[name]) * rates[name]
                                   - town_drain_per_day(obs, product)) * horizon)
            product_price = game.market_price(product, future_inventory)
            all_animals = sum(targets.values()) + 1 + sum(opp.values())
            fert_inventory = (obs["market"]["inventory"].get("FERTILIZER", game.MARKET_I0)
                              + all_animals * horizon)
            fert_price = game.market_price("FERTILIZER", fert_inventory)
            wheat_price = obs["market"].get("prices", {}).get(
                "WHEAT", game.MARKET_PARAMS["WHEAT"]["base"])
            amortized_cost = animal.cost / max(1, days_left)
            return rates[name] * product_price + fert_price - wheat_price - amortized_cost

        best = max(choices, key=marginal_value)
        targets[best] += 1

    return {name: n for name, n in targets.items() if n > 0}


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
        """Whether a fresh field pickup can still be dropped and sold.

        Kaggle stops after the hour-22 action. Market orders are chosen before
        that turn's unit actions, so a DROP needs one later observation for its
        SELL. `extra_actions=1` accounts for WATER before HARVEST.
        """
        if days_left > 0:
            return True
        travel_out = min((game.manhattan(u["pos"], pos) for u in units), default=99)
        travel_home = game.manhattan(pos, shed_tile)
        # Unit actions run before the market, and build_market_orders projects
        # scheduled DROP actions into the sellable shed.  A pickup can therefore
        # be harvested, returned, dropped, and sold on hour 22 itself.
        market_deadline = 23 if tun.same_turn_drop_sales else 22
        return travel_out + travel_home + 2 + extra_actions <= market_deadline - hour

    # --- Plants ---------------------------------------------------------
    for pos, t in scan.plants:
        crop = CROPS[t["crop"]]
        must, bonus = plant_needs_water(t, day)
        mls = t.get("max_lifespan_step", -1)
        pre_decay = mls >= 0 and 0 < mls - step <= 24
        final_one_time_bonus = (days_left <= 0 and not crop.ongoing and bonus
                                and can_liquidate_from(pos, extra_actions=1))
        deadline_bonus = not crop.ongoing and bonus and pre_decay
        if must and days_left > 0:
            tasks.append(Task(P_RESCUE_WATER, pos, ["WATER"]))
        elif bonus and (days_left > 0 or final_one_time_bonus):
            # One-time crops gain yield immediately when watered, even on the
            # final day. Ongoing crops only produce after scoring, so skip them.
            priority = (P_HARVEST_URGENT + 2
                        if final_one_time_bonus or deadline_bonus else P_BONUS_WATER)
            tasks.append(Task(priority, pos, ["WATER"]))

        if t.get("yield_units", 0) > 0 and day - t["planted_day"] >= crop.first_yield_day:
            if days_left <= 0 and not can_liquidate_from(pos):
                continue
            # Wait one observation for final-day bonus watering to execute;
            # otherwise a second unit can harvest the tile first in the same turn.
            if ((final_one_time_bonus or deadline_bonus)
                    and not t.get("watered_today", False)):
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
        should_feed = animal_should_feed(t, animal, day, last_day, tun)
        if should_feed:
            # An animal already unfed yesterday escapes tonight - rescue feed
            # outranks everything except rescue watering.
            prio = P_RESCUE_WATER - 1 if t.get("consecutive_unfed", 0) >= 1 else P_FEED
            tasks.append(Task(prio, pos, ["FEED"], requires="WHEAT"))
            feed_needed += 1
        if t.get("yield_units", 0) > 0 and can_liquidate_from(pos):
            urgent = t["yield_units"] >= animal.max_held - 1
            tasks.append(Task(P_HARVEST_URGENT if urgent else P_HARVEST, pos, ["HARVEST"]))
        should_care = (tun.maintenance_mode != "sparse"
                       or (should_feed and animal.interval > 1))
        if not t.get("cared_today") and next_prod <= last_day and should_care:
            # CARE banks +1 product per fed+cared day: worth ~50/action for a
            # goose but ~160-200/action for cows/sheep â€” prioritize accordingly.
            care_prio = P_CARE if t["animal"] == "GOOSE" else P_COLLECT_FERT + 3
            tasks.append(Task(care_prio, pos, ["CARE"]))
        if t.get("fertilizer_available") and can_liquidate_from(pos):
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
    # reserve sits unused forever (op forensics: 5 FERTILIZE actions instead
    # of ~25 over the mid-game).
    fert_tasks = sum(1 for t in tasks if t.action and t.action[0] == "FERTILIZE")
    carried_fert = sum(u["inv"].get("FERTILIZER", 0) for u in units)
    shed_fert = shed.get("FERTILIZER", 0)
    fert_fetch = min(fert_tasks - carried_fert, shed_fert)
    if fert_fetch > 0:
        tasks.append(Task(P_FETCH_FERT, shed_tile,
                          ["PICKUP", "FERTILIZER", fert_fetch]))

    # --- Animal placement / structures ---------------------------------
    targets = _animal_targets(day, days_left, tun, obs)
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
    if days_left > 0:
        for pos in scan.weeds:
            tasks.append(Task(P_DIG_WEED, pos, ["DIG"]))

    # --- Planting -------------------------------------------------------
    # The environment drops ALL of a crop's PLANT requests if they exceed the
    # seeds held, so never over-issue. Skip late-day planting: a plant that
    # can't be watered before nightfall dies the same evening.
    if hour <= 20 and days_left > 0:
        plant_slots = max(0, tun.max_crop_tiles - len(scan.plants))
        for crop_name, count in private.get("seeds", {}).items():
            crop = CROPS.get(crop_name)
            if crop is None or crop.first_yield_day > days_left:
                continue
            for _ in range(min(count, plant_slots)):
                if not empties_by_dist or plant_slots <= 0:
                    break
                pos = empties_by_dist.pop(0)
                tasks.append(Task(P_PLANT, pos, ["PLANT", crop_name]))
                plant_slots -= 1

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

def assign(tasks: List[Task], units: List[dict], me: dict, board_size: int,
           tun: Tunables, day: int, hour: int, last_day: int) -> List[List]:
    """Greedily give each unit the best (priority, then nearest) eligible task.

    Units overloaded with produce are first routed back to the shed to DROP so
    goods become sellable mid-day instead of waiting for the end-of-day dump
    (which discards anything over shed capacity).
    """
    actions: List[Optional[List]] = [None] * len(units)
    shed_tile = _accessible_shed_tile(me, board_size)

    for i, u in enumerate(units):
        produce = sum(n for item, n in u["inv"].items()
                      if item not in ("WHEAT",) and item not in ANIMALS)
        # The automatic end-of-day drop happens after the last opportunity to
        # sell. Route even tiny loads home during the final evening.
        final_day = day >= last_day
        distance_home = game.manhattan(u["pos"], shed_tile)
        must_return = (final_day and produce > 0
                       and (hour >= 18 or distance_home >= max(0, 21 - hour)))
        if produce >= tun.drop_threshold or must_return:
            if game.is_shed_adjacent(u["pos"], board_size):
                actions[i] = ["DROP"]
            else:
                actions[i] = [game.step_toward(u["pos"], shed_tile) or "PASS"]

    if tun.task_travel_penalty <= 0:
        # Preserve the submitted policy exactly as the zero-penalty control.
        for task in sorted(tasks, key=lambda t: -t.priority):
            best_i, best_d = None, None
            for i, u in enumerate(units):
                if actions[i] is not None:
                    continue
                if task.requires and u["inv"].get(task.requires, 0) <= 0:
                    continue
                d = game.manhattan(u["pos"], task.pos)
                if best_d is None or d < best_d:
                    best_i, best_d = i, d
            if best_i is None:
                continue
            move = game.step_toward(units[best_i]["pos"], task.pos)
            actions[best_i] = task.action if move is None else [move]
    else:
        # Globally pair tasks with units by value net of travel.  Rescue work is
        # a strict tier: no convenient routine action can displace expiring
        # harvest, rescue feed, or rescue water.
        remaining = list(enumerate(tasks))
        for rescue_tier in (True, False):
            while any(action is None for action in actions):
                best = None
                for task_index, task in remaining:
                    is_rescue = task.priority >= P_HARVEST_URGENT
                    if is_rescue != rescue_tier:
                        continue
                    for unit_index, unit in enumerate(units):
                        if actions[unit_index] is not None:
                            continue
                        if (task.requires
                                and unit["inv"].get(task.requires, 0) <= 0):
                            continue
                        distance = game.manhattan(unit["pos"], task.pos)
                        effective = (task.priority
                                     - tun.task_travel_penalty * distance)
                        key = (effective, task.priority, -distance,
                               -task_index, -unit_index)
                        if best is None or key > best[0]:
                            best = (key, task_index, task, unit_index)
                if best is None:
                    break
                _, task_index, task, unit_index = best
                move = game.step_toward(units[unit_index]["pos"], task.pos)
                actions[unit_index] = task.action if move is None else [move]
                remaining = [(idx, item) for idx, item in remaining
                             if idx != task_index]

    return [a if a is not None else ["PASS"] for a in actions]


# ---------------------------------------------------------------------------
# Market
# ---------------------------------------------------------------------------

def town_tick_demand(obs: dict, item: str, step: int) -> int:
    """Exact units the town removes *after* this turn's market processing."""
    demand = 0
    if step % 4 == 0:
        for shop in obs.get("town", {}).get("unlocked_shops", []):
            products = game.SHOPS.get(shop, [])
            if item in products:
                demand += 2 if len(products) == 1 else 1
    if step % 12 == 0 and item != "FERTILIZER":
        day = obs.get("day", 0)
        demand += 4 if day >= 20 else (2 if day >= 10 else 1)
    return demand


def optimal_town_carry(item: str, inventory: int, demand: int, budget: float,
                       max_units: int, min_exit_price: int) -> Tuple[int, float]:
    """Best one-turn BUY->town drain->SELL position under the exact curve."""
    if demand <= 0 or budget <= 0 or max_units <= 0:
        return 0, 0.0
    # After unwinding q units, the last (lowest-priced) sale is quoted at
    # inventory-demand-1, independent of q. If it misses our normal sell floor,
    # the stateless agent may fail to close the position next turn.
    if game.market_price(item, inventory - demand - 1) < min_exit_price:
        return 0, 0.0
    cost = profit = 0.0
    best_q, best_profit = 0, 0.0
    for j in range(1, max_units + 1):
        buy_price = game.market_price(item, inventory - j)
        cost += buy_price
        if cost > budget:
            break
        sell_price = game.market_price(item, inventory - demand - j)
        profit += sell_price - buy_price
        if profit > best_profit:
            best_q, best_profit = j, profit
    return best_q, best_profit


def visible_harvestable_wheat(farm: dict) -> int:
    total = 0
    for row in farm.get("tiles", []):
        for tile in row:
            if (isinstance(tile, dict) and tile.get("kind") == "PLANT"
                    and tile.get("crop") == "WHEAT"):
                total += max(0, int(tile.get("yield_units", 0)))
    return total


def shed_after_unit_actions(shed: dict, units: List[dict],
                            unit_actions: Optional[List[List]], board_size: int,
                            shed_capacity: int = 100) -> Dict[str, int]:
    """Project the shed state seen by this turn's market processor.

    Kaggriculture applies the farmer action and then every hand action before
    processing market orders.  In particular, an adjacent DROP can be sold in
    the very same turn.  Simulate only the actions that directly change the
    shed (PICKUP and DROP), in exact unit order and with the official capacity
    rule, so sale quantities neither strand new drops nor oversell pickups.
    """
    projected = dict(shed)
    if not unit_actions:
        return projected
    for unit, action in zip(units, unit_actions):
        if not isinstance(action, list) or not action:
            continue
        op = action[0]
        if not game.is_shed_adjacent(unit["pos"], board_size):
            continue
        if op == "PICKUP" and len(action) >= 2:
            item = action[1]
            try:
                requested = int(action[2]) if len(action) >= 3 else 1
            except (TypeError, ValueError):
                continue
            take = min(max(0, requested), max(0, projected.get(item, 0)))
            if take > 0:
                projected[item] = projected.get(item, 0) - take
        elif op == "DROP":
            # Dict insertion order matches the environment's inventory loop;
            # this matters only when the shed fills part-way through a drop.
            for item, count in unit.get("inv", {}).items():
                try:
                    count = int(count)
                except (TypeError, ValueError):
                    continue
                if count <= 0:
                    continue
                room = max(0, shed_capacity - sum(projected.values()))
                take = min(count, room)
                if take > 0:
                    projected[item] = projected.get(item, 0) + take
    return projected

def build_market_orders(obs: dict, scan: Scan, units: List[dict], board_size: int,
                        last_day: int, tun: Tunables,
                        unit_actions: Optional[List[List]] = None,
                        shed_capacity: int = 100) -> List[List]:
    me = obs["farms"][obs["player"]]
    private = obs["private"]
    day, hour = obs["day"], obs["hour"]
    days_left = last_day - day
    money = me["money"]
    shed = private["shed"]
    sellable_shed = (shed_after_unit_actions(
        shed, units, unit_actions, board_size, shed_capacity)
        if tun.same_turn_drop_sales else dict(shed))
    market_inv = obs["market"]["inventory"]
    orders: List[List] = []

    n_animals = len(scan.animals)
    feed_rate = 0.55 if tun.maintenance_mode == "sparse" else 1.0
    # Cash that discretionary spending may never invade: enough to buy every
    # animal a day or two of market wheat even if our own crop fails. Starved
    # animals escape - a 300-500 coin write-off each, which is exactly what
    # early versions of this agent kept doing while broke.
    #
    # Count animals we OWN (placed + waiting in the shed/inventory), not just
    # placed ones: during an opening herd rush the cushion otherwise lags the
    # purchases and the guard fails exactly when it matters - a day-0 buy of 6
    # animals with a zero cushion bankrupted the feed pipeline and starved
    # three of them by day 4.
    owned_animals = n_animals + sum(
        shed.get(a, 0) for a in ANIMALS) + sum(
        u["inv"].get(a, 0) for a in ANIMALS for u in units)
    feed_cushion = int(owned_animals * feed_rate * 30 * tun.feed_reserve_days)
    reserve = tun.seed_reserve + feed_cushion

    # 1. Sell, price-aware. Sells go FIRST in the queue: the market processes
    # orders in list order, so sale proceeds fund the buys later in this same
    # turn. Wheat keeps a feed reserve, fertilizer keeps a fertilizing reserve;
    # floors ramp down near season end and loosen when the shed is filling up
    # (end-of-day overflow is discarded).
    liquidating = days_left <= tun.liquidation_days
    urgency = 0.0 if not liquidating else 1.0 - (days_left / (tun.liquidation_days + 1))
    occupancy = sum(sellable_shed.values())
    pressure = 1.0
    if occupancy > 90:
        pressure = 0.4
    elif occupancy > tun.shed_soft_cap:
        pressure = 0.7

    reserves = {
        "WHEAT": (0 if days_left <= 0
                  else math.ceil(n_animals * feed_rate * tun.feed_reserve_days)),
        "FERTILIZER": tun.fertilizer_reserve if (scan.fert_targets or days_left > 2) and days_left > 0 else 0,
    }

    sales = []
    for item in game.PRODUCTS:
        held = sellable_shed.get(item, 0) - reserves.get(item, 0)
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

    # Final-day liquidation still needs labor. The old submission returned
    # above this point and therefore hired nobody on day 29, stranding valuable
    # crops and animal products on the board.
    if days_left <= 0:
        if hour <= 20:
            target = min(tun.final_day_hands, tun.max_hands)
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
        return orders[:MAX_MARKET_ORDERS]

    # 2. Feed supply: animals escape after two unfed days; never let the wheat
    # pipeline run dry. At the start of the day buy the WHOLE day's feed in one
    # order - hand-to-mouth deficit buying leaves mid-day feeds waiting on the
    # next market tick and skips productions on unfed production days.
    total_wheat = shed.get("WHEAT", 0) + sum(u["inv"].get("WHEAT", 0) for u in units)
    feeds_due = sum(1 for _, t in scan.animals
                    if animal_should_feed(t, ANIMALS[t["animal"]], day, last_day, tun))
    want_wheat = feeds_due if hour > 2 else feeds_due + math.ceil(
        n_animals * feed_rate * max(0, tun.feed_reserve_days - 1))
    if want_wheat > total_wheat:
        orders.append(["BUY_PRODUCT", "WHEAT", want_wheat - total_wheat + 1])

    # 3. Hire hands â€” cheap, and throughput is king. Spread over early hours
    # when the 10-order cap bites at hour 0.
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

    # 4. Land, before it can no longer pay back.
    extra_owned = len(me.get("unlocked_quadrants", ["NW"])) - 1
    if (len(me.get("unlocked_quadrants", ["NW"])) < tun.max_quadrants
            and extra_owned < len(game.LAND_PRICES)
            and days_left >= tun.land_payback_days):
        cost = game.LAND_PRICES[extra_owned]
        if cash >= cost + tun.land_reserve + feed_cushion and len(orders) < MAX_MARKET_ORDERS:
            orders.append(["BUY_LAND"])
            cash -= cost

    # 5. Animals, per the plan - but never at the cost of the feed cushion.
    targets = _animal_targets(day, days_left, tun, obs)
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
    free_tiles = min(len(scan.empties), max(0, tun.max_crop_tiles - len(scan.plants)))
    if free_tiles > 0 and len(orders) < MAX_MARKET_ORDERS:
        wheat_target = math.ceil(
            (n_animals + sum(targets.values())) / 2
            * feed_rate * tun.wheat_tiles_per_animal)
        wheat_deficit = max(0, wheat_target - scan.wheat_plants)
        crop = pick_crop(obs, day, last_day, cash - reserve, wheat_deficit, tun)
        if crop is not None:
            have = private.get("seeds", {}).get(crop, 0)
            want = max(0, min(free_tiles, 12) - have)
            affordable = int(max(0.0, cash - reserve) // CROPS[crop].seed)
            n = min(want, affordable)
            if n > 0:
                orders.append(["BUY_SEED", crop, n])
                cash -= n * CROPS[crop].seed

    # 7. Optional town-timed carry trade. The town consumes after market
    # processing, so wheat bought on a known demand tick can be unwound next
    # turn at a deterministically better inventory point. Keep it last so core
    # farm operations win queue slots and cash priority.
    if (tun.market_maker_fraction > 0 and len(orders) < MAX_MARKET_ORDERS
            and shed.get("WHEAT", 0) <= reserves.get("WHEAT", 0)):
        step = day * 24 + hour
        demand = town_tick_demand(obs, "WHEAT", step)
        opponent = obs["farms"][1 - obs["player"]]
        opponent_flow = visible_harvestable_wheat(opponent)
        if demand > 0 and opponent_flow <= demand * tun.market_maker_opponent_flow_cap:
            trade_budget = max(0.0, cash - reserve) * tun.market_maker_fraction
            exit_floor = max(1, int(game.MARKET_PARAMS["WHEAT"]["base"]
                                    * tun.sell_floor_fraction))
            qty, expected_profit = optimal_town_carry(
                "WHEAT", market_inv.get("WHEAT", game.MARKET_I0), demand,
                trade_budget, tun.market_maker_max_units, exit_floor)
            if qty > 0 and expected_profit > 0:
                orders.append(["BUY_PRODUCT", "WHEAT", qty])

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

    scan = scan_farm(me)
    tasks = build_tasks(obs, scan, units, board_size, last_day, tun)
    unit_actions = assign(tasks, units, me, board_size, tun,
                          obs.get("day", 0), obs.get("hour", 0), last_day)
    market = build_market_orders(
        obs, scan, units, board_size, last_day, tun, unit_actions,
        int(config.get("shedCapacity", 100) or 100))

    return {
        "farmer": unit_actions[0] if unit_actions else ["PASS"],
        "hands": unit_actions[1:],
        "market": market,
    }

