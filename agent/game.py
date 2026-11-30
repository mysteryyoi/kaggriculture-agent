"""Static game data for Kaggriculture.

Every constant here was verified against the shipped environment source
(`kaggle_environments/envs/kaggriculture/kaggriculture.py`), not just the
competition overview page — the two disagree in several places. Differences are
called out in comments and in docs/NOTES.md.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional

CROP_NAMES = ["WHEAT", "CARROT", "TOMATO", "STRAWBERRY", "MELON"]
ANIMAL_NAMES = ["GOOSE", "COW", "SHEEP"]
PRODUCTS = ["WHEAT", "CARROT", "TOMATO", "STRAWBERRY", "MELON", "EGG", "MILK", "WOOL", "FERTILIZER"]
SELLABLE = [p for p in PRODUCTS if p != "FERTILIZER"]

MARKET_I0 = 10_000
PRICE_FLOOR = 1


class Crop:
    def __init__(self, name, seed, first_yield_day, max_yield_day, interval, max_yield, ongoing):
        self.name = name
        self.seed = seed
        self.first_yield_day = first_yield_day
        self.max_yield_day = max_yield_day
        self.interval = interval
        self.max_yield = max_yield
        self.ongoing = ongoing

    @property
    def water_bonus_window(self):
        """(start, end) crop ages where watering adds yield. One-time crops only."""
        if self.ongoing:
            return None
        return ((self.max_yield_day + 1) // 2, self.max_yield_day)


CROPS: Dict[str, Crop] = {
    "WHEAT":      Crop("WHEAT",       10, 2,  4, 0, 6, False),
    "CARROT":     Crop("CARROT",      20, 2,  3, 0, 4, False),
    "TOMATO":     Crop("TOMATO",      50, 8,  8, 1, 4, True),
    "STRAWBERRY": Crop("STRAWBERRY", 100, 10, 10, 2, 4, True),
    "MELON":      Crop("MELON",       80, 10, 12, 0, 6, False),
}


class Animal:
    def __init__(self, name, cost, structure, first_yield_day, interval, max_held, product):
        self.name = name
        self.cost = cost
        self.structure = structure
        self.first_yield_day = first_yield_day
        self.interval = interval
        self.max_held = max_held
        self.product = product


ANIMALS: Dict[str, Animal] = {
    "GOOSE": Animal("GOOSE", 300, "COOP",    4, 1, 4, "EGG"),
    "COW":   Animal("COW",   400, "PASTURE", 8, 2, 6, "MILK"),
    "SHEEP": Animal("SHEEP", 500, "PASTURE", 6, 3, 6, "WOOL"),
}

# NW is always unlocked; the rest unlock in this fixed order (you do NOT choose).
LAND_ORDER = ["NE", "SW", "SE"]
LAND_PRICES = [1000, 2000, 4000]

FARM_HAND_COST_MULT = 1
FERTILIZER_DURATION_DAYS = 3  # active for day, day+1, day+2

SHOPS: Dict[str, List[str]] = {
    "BAKERY":         ["EGG", "WHEAT"],
    "PIZZA_SHOP":     ["MILK", "TOMATO", "WHEAT"],
    "BRUNCH_SPOT":    ["EGG", "WHEAT", "STRAWBERRY"],
    "YARN_STORE":     ["WOOL"],           # single-product shops consume 2x
    "ICE_CREAM_SHOP": ["STRAWBERRY", "MILK", "WHEAT"],
    "PET_CAFE":       ["CARROT"],         # single-product shops consume 2x
    "SMOOTHIE_SHOP":  ["STRAWBERRY", "MILK"],
    "FARMERS_MARKET": ["WHEAT", "CARROT", "TOMATO", "STRAWBERRY"],
}

TOWN_CENTER_PRODUCTS = [p for p in PRODUCTS if p != "FERTILIZER"]

# Town consumption. These mirror the environment's config defaults; the audit in
# tools/env_audit.py pins them against kaggriculture.json.
TURNS_PER_DAY = 24
SHED_CAPACITY = 100
TOWN_SHOP_UNLOCK_INTERVAL = 3
TOWN_SHOP_SELL_INTERVAL = 4      # every unlocked shop instance ticks this often
TOWN_CENTER_SELL_INTERVAL = 24   # was 12 before the 1.32.6 rebalance

# Shops are drawn WITH REPLACEMENT and capped at this many instances, so the
# same shop can unlock several times and each copy consumes independently.
# Never de-duplicate obs["town"]["unlocked_shops"].
MAX_SHOP_INSTANCES = 8

# One shop instance removes this many units/day of each product it demands
# (single-product shops consume 2x, applied by the caller).
SHOP_DRAIN_PER_DAY = TURNS_PER_DAY // TOWN_SHOP_SELL_INTERVAL          # 6
# The town center removes this many units/day of every non-fertilizer product,
# flat for the whole season. Until 1.32.6 it ticked twice as often and scaled
# x2 after day 10 and x4 after day 20 (a TOWN_CENTER_DEMAND_SCHEDULE the
# environment has since deleted). Modelling that schedule overstated whole-game
# town demand by up to 4.7x on melon - see docs/NOTES.md.
TOWN_CENTER_DRAIN_PER_DAY = TURNS_PER_DAY / TOWN_CENTER_SELL_INTERVAL  # 1.0

MOVES = {"NORTH": (0, -1), "SOUTH": (0, 1), "EAST": (1, 0), "WEST": (-1, 0)}

# ---------------------------------------------------------------------------
# Market pricing (mirrors kaggriculture.market_price exactly)
# ---------------------------------------------------------------------------

MARKET_PARAMS = {
    "WHEAT":      {"base":  25, "T": 400, "below_func": "sqrt",   "below_target": 0.80, "above_func": "log",    "above_target": 0.20},
    "CARROT":     {"base":  35, "T": 450, "below_func": "log",    "below_target": 0.20, "above_func": "sqrt",   "above_target": 0.70},
    "TOMATO":     {"base":  60, "T": 200, "below_func": "linear", "below_target": 0.40, "above_func": "sqrt",   "above_target": 0.60},
    "STRAWBERRY": {"base": 120, "T": 100, "below_func": "sqrt",   "below_target": 0.70, "above_func": "linear", "above_target": 1.60},
    "MELON":      {"base": 250, "T": 300, "below_func": "log",    "below_target": 0.20, "above_func": "sq",     "above_target": 3.60},
    "EGG":        {"base":  50, "T": 332, "below_func": "linear", "below_target": 0.40, "above_func": "log",    "above_target": 0.20},
    "MILK":       {"base": 160, "T": 122, "below_func": "sqrt",   "below_target": 0.60, "above_func": "linear", "above_target": 1.60},
    "WOOL":       {"base": 200, "T": 105, "below_func": "log",    "below_target": 0.20, "above_func": "sq",     "above_target": 3.20},
    "FERTILIZER": {"base": 100, "T": 200, "below_func": "linear", "below_target": 0.40, "above_func": "linear", "above_target": 0.40},
}

# Above_target > 1: a modest glut drives these straight to the $1 floor.
FRAGILE = ["STRAWBERRY", "MELON", "MILK", "WOOL"]


def _shape(func: str, x: float) -> float:
    x = max(0.0, x)
    if func == "linear":
        return x
    if func == "sq":
        return x * x
    if func == "sqrt":
        return math.sqrt(x)
    if func == "log":
        return math.log(1.0 + x)
    if func == "log10":
        return math.log10(1.0 + x)
    return x


def market_price(item: str, inventory: float) -> int:
    p = MARKET_PARAMS[item]
    base, T = p["base"], p["T"]
    if inventory < MARKET_I0:
        f = p["below_func"]
        amp = p["below_target"] * base / _shape(f, T)
        price = base + amp * _shape(f, MARKET_I0 - inventory)
    else:
        f = p["above_func"]
        amp = p["above_target"] * base / _shape(f, T)
        price = base - amp * _shape(f, inventory - MARKET_I0)
    return max(PRICE_FLOOR, int(round(price)))


def sell_revenue(item: str, inventory: float, qty: int) -> float:
    """Total proceeds from selling `qty` units, walking the price down as we go.

    Ignores the opponent's concurrent orders, which is fine for deciding our own
    order size but will overestimate slightly in a contested market.
    """
    if item not in MARKET_PARAMS:
        return 0.0
    total, inv = 0.0, float(inventory)
    for _ in range(qty):
        price = market_price(item, inv)
        total += price
        if price > PRICE_FLOOR:  # floor sales do not add to market supply
            inv += 1
    return total


def units_above_price(item: str, inventory: float, held: int, min_price: int) -> int:
    """How many of `held` we can sell before the marginal price drops below min_price."""
    if item not in MARKET_PARAMS or held <= 0:
        return 0
    inv, sold = float(inventory), 0
    while sold < held:
        price = market_price(item, inv)
        if price < min_price:
            break
        sold += 1
        if price > PRICE_FLOOR:
            inv += 1
    return sold


# ---------------------------------------------------------------------------
# Board geometry
# ---------------------------------------------------------------------------

def quadrant_of(x: int, y: int, board_size: int) -> str:
    half = board_size // 2
    return ("N" if y < half else "S") + ("W" if x < half else "E")


def shed_access_tiles(board_size: int):
    """The four inner-corner tiles around the central shed, NWSE order."""
    half = board_size // 2
    return [(half - 1, half - 1), (half, half - 1), (half - 1, half), (half, half)]


def is_shed_adjacent(pos, board_size: int) -> bool:
    return tuple(pos) in set(shed_access_tiles(board_size))


def default_spawn(board_size: int):
    for tx, ty in shed_access_tiles(board_size):
        if quadrant_of(tx, ty, board_size) == "NW":
            return (tx, ty)
    return (0, 0)


def hire_cost(n_already_today: int, mult: int = FARM_HAND_COST_MULT) -> int:
    """fib-indexed so hire #0 costs 1, #1 costs 1, #2 costs 2, #3 costs 3, #4 costs 5..."""
    a, b = 1, 1
    for _ in range(n_already_today):
        a, b = b, a + b
    return mult * a


def cumulative_hire_cost(n: int, mult: int = FARM_HAND_COST_MULT) -> int:
    return sum(hire_cost(i, mult) for i in range(n))


def step_toward(pos, target) -> Optional[str]:
    """A single move op that reduces Manhattan distance, or None if already there."""
    (x, y), (tx, ty) = pos, target
    if x == tx and y == ty:
        return None
    # Move on the longer axis first; keeps paths away from the board edge.
    if abs(tx - x) >= abs(ty - y) and tx != x:
        return "EAST" if tx > x else "WEST"
    if ty != y:
        return "SOUTH" if ty > y else "NORTH"
    return "EAST" if tx > x else "WEST"


def manhattan(a, b) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])
