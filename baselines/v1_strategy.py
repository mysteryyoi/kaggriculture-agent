"""Baseline Kaggriculture agent.

Design: every turn we build a list of *tasks* (things worth doing on specific
tiles), score them, and greedily assign them to the units we control (the farmer
plus any hired hands), nearest-unit-first. Separately we build a market order
queue. Both are pure functions of the observation â€” the agent keeps no state
across turns, so it is robust to being restarted mid-episode.

The single biggest lever this baseline exploits: farm hands cost
`fib(n)` coins (1, 1, 2, 3, 5, 8, 13, ...) and reset every day, so ~10 hands/day
costs 143 coins total. Action throughput, not money, is the early constraint.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from agent import game
from agent.game import ANIMALS, CROPS

MAX_MARKET_ORDERS = 10  # environment cap, not a tunable


class Tunables:
    """Strategy knobs.

    Passed explicitly rather than read from module globals so that
    `tools/sweep.py` can play two *different* configurations head-to-head in one
    episode. Mutating globals cannot do that - both seats share the module.
    """

    __slots__ = (
        "target_hands_by_day", "max_hands", "hire_budget_fraction",
        "seed_reserve", "land_reserve", "land_payback_days",
        "liquidation_days", "sell_floor_fraction", "fragile_sell_floor_fraction",
    )

    def __init__(self, **overrides):
        self.target_hands_by_day = [(0, 4), (2, 8), (5, 12), (10, 14)]  # (from_day, hands)
        self.max_hands = 16
        self.hire_budget_fraction = 0.15  # cap on the share of cash spent on hands
        self.seed_reserve = 200           # cash kept unspent when buying seeds
        self.land_reserve = 600           # cash kept after buying land
        self.land_payback_days = 8        # below this many days left, land cannot pay back
        # Days out to start ramping the sell floor down. Swept 0-14: dumping on
        # the final day only (0) loses by ~3.3k, the optimum plateau is 4-6.
        self.liquidation_days = 5
        self.sell_floor_fraction = 0.70   # hold below this fraction of base price
        self.fragile_sell_floor_fraction = 0.85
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

# Task priorities (higher runs first).
P_RESCUE_WATER = 100    # plant dies tonight if not watered
P_HARVEST_DECAY = 90    # yield is decaying away right now
P_BONUS_WATER = 70      # watering adds yield units
P_HARVEST = 60
P_FEED = 85
P_PLANT = 50
P_CARE = 30
P_COLLECT_FERT = 25
P_DIG_WEED = 20


class Task:
    __slots__ = ("priority", "pos", "action", "crop")

    def __init__(self, priority: int, pos: Tuple[int, int], action: List, crop: Optional[str] = None):
        self.priority = priority
        self.pos = pos
        self.action = action
        self.crop = crop

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"Task(p={self.priority}, pos={self.pos}, {self.action})"


# ---------------------------------------------------------------------------
# Plant / animal reasoning
# ---------------------------------------------------------------------------

def plant_needs_water(tile: dict, day: int) -> Tuple[bool, bool]:
    """(must_water, bonus_water) for a plant tile today.

    must_water  - it dies at end of day otherwise (consecutive_unwatered >= 1).
                  Note a freshly planted crop starts at 1, so planting day counts.
    bonus_water - watering today increases harvestable yield.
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
        # Fertilizer only pays out on days the plant is also watered.
        bonus = True
    return must, bonus


def plant_is_harvestable(tile: dict, day: int) -> bool:
    if tile.get("yield_units", 0) <= 0:
        return False
    return day - tile["planted_day"] >= CROPS[tile["crop"]].first_yield_day


def plant_is_decaying(tile: dict, step: int) -> bool:
    mls = tile.get("max_lifespan_step", -1)
    return mls >= 0 and step >= mls


def pick_crop(day: int, last_day: int, money: float, market_inv: Dict[str, int]) -> Optional[str]:
    """Which crop to plant on a free tile right now.

    Late in the season a crop that cannot reach its first yield before the last
    day is dead money, so the choice narrows as the season closes out.
    """
    days_left = last_day - day
    candidates = []
    for name, crop in CROPS.items():
        if crop.first_yield_day > days_left:
            continue
        if crop.seed > money:
            continue
        # Value the tile at what we would actually get for the produce today.
        expected_units = crop.max_yield if crop.ongoing else _expected_one_time_yield(crop, days_left)
        if expected_units <= 0:
            continue
        gross = game.sell_revenue(name, market_inv.get(name, game.MARKET_I0), expected_units)
        cycle_days = crop.first_yield_day if not crop.ongoing else crop.first_yield_day + crop.interval * crop.max_yield
        cycle_days = max(1, min(cycle_days, days_left))
        candidates.append(((gross - crop.seed) / cycle_days, name))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][1]


def _expected_one_time_yield(crop, days_left: int) -> int:
    lo, hi = crop.water_bonus_window
    waterable = max(0, min(hi, days_left) - lo + 1)
    return min(crop.max_yield, 1 + waterable)


# ---------------------------------------------------------------------------
# Task generation
# ---------------------------------------------------------------------------

def build_tasks(obs: dict, board_size: int, seeds_available: Dict[str, int],
                wheat_carried: int) -> List[Task]:
    me = obs["farms"][obs["player"]]
    day = obs["day"]
    step = day * 24 + obs["hour"]
    tiles = me["tiles"]
    tasks: List[Task] = []

    plantable: List[Tuple[int, Tuple[int, int]]] = []

    for y, row in enumerate(tiles):
        for x, tile in enumerate(row):
            pos = (x, y)
            if tile == "LOCKED":
                continue
            if tile is None:
                dist = game.manhattan(pos, game.default_spawn(board_size))
                plantable.append((dist, pos))
                continue
            if not isinstance(tile, dict):
                continue
            kind = tile.get("kind")

            if kind == "WEED":
                tasks.append(Task(P_DIG_WEED, pos, ["DIG"]))
                continue

            if kind == "PLANT":
                must, bonus = plant_needs_water(tile, day)
                if must:
                    tasks.append(Task(P_RESCUE_WATER, pos, ["WATER"]))
                elif bonus:
                    tasks.append(Task(P_BONUS_WATER, pos, ["WATER"]))
                if plant_is_harvestable(tile, day):
                    priority = P_HARVEST_DECAY if plant_is_decaying(tile, step) else P_HARVEST
                    # Let one-time crops finish their bonus window before pulling them.
                    crop = CROPS[tile["crop"]]
                    if not crop.ongoing and day - tile["planted_day"] < crop.max_yield_day:
                        priority = P_HARVEST - 40
                    tasks.append(Task(priority, pos, ["HARVEST"], tile["crop"]))
                continue

            if "animal" in tile:
                animal = ANIMALS[tile["animal"]]
                if not tile.get("fed_today") and wheat_carried > 0:
                    tasks.append(Task(P_FEED, pos, ["FEED"]))
                if tile.get("yield_units", 0) > 0:
                    tasks.append(Task(P_HARVEST, pos, ["HARVEST"], animal.product))
                if not tile.get("cared_today"):
                    tasks.append(Task(P_CARE, pos, ["CARE"]))
                if tile.get("fertilizer_available"):
                    tasks.append(Task(P_COLLECT_FERT, pos, ["COLLECT_FERTILIZER"]))
                continue

            # Empty coop / pasture: nothing to do until we own the animal.

    # Planting: cap at seeds actually held. The environment drops *all* PLANT
    # requests for a crop if the turn's requests exceed the seed count, so we
    # must never over-issue.
    plantable.sort()
    for crop_name, count in seeds_available.items():
        for _ in range(count):
            if not plantable:
                break
            _, pos = plantable.pop(0)
            tasks.append(Task(P_PLANT, pos, ["PLANT", crop_name], crop_name))

    return tasks


# ---------------------------------------------------------------------------
# Assignment
# ---------------------------------------------------------------------------

def assign(tasks: List[Task], unit_positions: List[Tuple[int, int]],
           board_size: int) -> List[List]:
    """Greedily give each unit the best (priority, then nearest) unclaimed task."""
    actions: List[Optional[List]] = [None] * len(unit_positions)
    taken_tiles = set()
    tasks = sorted(tasks, key=lambda t: -t.priority)

    for task in tasks:
        if task.pos in taken_tiles:
            continue
        best_unit, best_dist = None, None
        for i, pos in enumerate(unit_positions):
            if actions[i] is not None:
                continue
            d = game.manhattan(pos, task.pos)
            if best_dist is None or d < best_dist:
                best_unit, best_dist = i, d
        if best_unit is None:
            break
        pos = unit_positions[best_unit]
        move = game.step_toward(pos, task.pos)
        actions[best_unit] = task.action if move is None else [move]
        taken_tiles.add(task.pos)

    return [a if a is not None else ["PASS"] for a in actions]


# ---------------------------------------------------------------------------
# Market
# ---------------------------------------------------------------------------

def build_market_orders(obs: dict, board_size: int, planned_plants: int,
                        last_day: int, tun: Tunables = DEFAULTS) -> List[List]:
    me = obs["farms"][obs["player"]]
    private = obs["private"]
    day, hour = obs["day"], obs["hour"]
    money = me["money"]
    shed = private["shed"]
    seeds = private["seeds"]
    market_inv = obs["market"]["inventory"]
    orders: List[List] = []

    # Ramp the sell floor down over the closing days. Unsold stock scores
    # nothing, but dumping it all in the final turn craters the price - spreading
    # the liquidation over several days recovers far more of its value.
    days_left = last_day - day
    liquidating = days_left <= tun.liquidation_days
    urgency = 0.0 if not liquidating else 1.0 - (days_left / (tun.liquidation_days + 1))

    # 1. Sell produce, price-aware. Never dump so much that we crater the price.
    sales = []
    for item in game.SELLABLE:
        held = shed.get(item, 0)
        if held <= 0:
            continue
        base = game.MARKET_PARAMS[item]["base"]
        frac = (tun.fragile_sell_floor_fraction if item in game.FRAGILE
                else tun.sell_floor_fraction)
        frac *= (1.0 - urgency)
        floor = max(1, int(base * frac))
        qty = game.units_above_price(item, market_inv.get(item, game.MARKET_I0), held, floor)
        if days_left <= 0:
            qty = held  # last day: anything left over is worth zero
        if qty > 0:
            sales.append((game.sell_revenue(item, market_inv.get(item, game.MARKET_I0), qty), item, qty))
    sales.sort(reverse=True)
    for _, item, qty in sales:
        orders.append(["SELL", item, qty])

    if days_left <= 0:
        return orders[:MAX_MARKET_ORDERS]

    # 2. Hire hands at the start of the day - cheap, and throughput is king.
    if hour == 0:
        target = _target_hands(day, tun)
        budget = money * tun.hire_budget_fraction
        already = me.get("hires_today", 0)
        spent = 0
        while already < target and len(orders) < MAX_MARKET_ORDERS:
            cost = game.hire_cost(already)
            if spent + cost > budget:
                break
            orders.append(["HIRE"])
            spent += cost
            already += 1

    # 3. Buy land once we can afford it without starving operations. Land bought
    # too late never pays back the tiles it unlocks.
    extra_owned = len(me.get("unlocked_quadrants", ["NW"])) - 1
    if extra_owned < len(game.LAND_PRICES) and days_left >= tun.land_payback_days:
        cost = game.LAND_PRICES[extra_owned]
        if money >= cost + tun.land_reserve and len(orders) < MAX_MARKET_ORDERS:
            orders.append(["BUY_LAND"])

    # 4. Top up seeds so idle tiles never wait on stock.
    if planned_plants > 0 and len(orders) < MAX_MARKET_ORDERS:
        crop = pick_crop(day, last_day, money - tun.seed_reserve, market_inv)
        if crop is not None:
            have = seeds.get(crop, 0)
            want = max(0, min(planned_plants, 12) - have)
            affordable = int(max(0, money - tun.seed_reserve) // CROPS[crop].seed)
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
    inventories = private.get("inventories", [{}])
    unit_positions = [tuple(me["farmer"])] + [tuple(p) for p in me.get("hands", [])]

    wheat_carried = sum(inv.get("WHEAT", 0) for inv in inventories)
    free_tiles = sum(
        1 for row in me["tiles"] for t in row if t is None
    )

    tasks = build_tasks(obs, board_size, dict(private.get("seeds", {})), wheat_carried)
    unit_actions = assign(tasks, unit_positions, board_size)
    market = build_market_orders(obs, board_size, free_tiles, last_day, tun)

    return {
        "farmer": unit_actions[0] if unit_actions else ["PASS"],
        "hands": unit_actions[1:],
        "market": market,
    }

