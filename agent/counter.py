"""Opponent-aware counter-play.

Both farms are public: `obs["farms"][1 - player]["tiles"]` shows every plant and
animal the opponent owns, with planting/placement days and current yields. That
is enough to forecast what they are about to bring to market, product by
product, before it arrives.

The shared market turns that forecast into a weapon. Selling adds to market
inventory and pushes the price down *for both players*, so the question for
each product is not "is this a good price?" but "who is more exposed?":

* If the opponent has far more of a product coming than we do, crashing that
  price costs us a little and costs them a lot. Sell early and cheap - the
  revenue we give up is smaller than the revenue we deny.
* If we are the more exposed side, the same logic runs in reverse: protect the
  price, meter our sales, and let scarcity work for us.

Because only win/loss counts (coin margin is irrelevant to rating), trading a
small loss of our own revenue for a larger loss of theirs is strictly correct.

Everything here degrades safely: a malformed or missing opponent farm yields a
neutral ratio of 1.0, leaving the caller's static behaviour untouched.
"""

from __future__ import annotations

from typing import Dict

from . import game
from .game import ANIMALS, CROPS

# Products worth contesting. Fertilizer is excluded: it is produced at a flat
# rate by every animal and has a gentle glut curve, so denial does little.
CONTESTED = ("STRAWBERRY", "MELON", "MILK", "WOOL", "EGG", "TOMATO", "CARROT", "WHEAT")


def _plant_pending(tile: dict, day: int, horizon: int) -> float:
    """Units this plant will likely deliver within `horizon` days."""
    crop = CROPS.get(tile.get("crop"))
    if crop is None:
        return 0.0
    ready = float(tile.get("yield_units", 0) or 0)
    age = day - int(tile.get("planted_day", day))
    if crop.ongoing:
        # One production per interval while it still has productions left.
        done = 0 if age < crop.first_yield_day else (age - crop.first_yield_day) // crop.interval + 1
        left = max(0, crop.max_yield - done)
        return ready + min(left, horizon // max(1, crop.interval))
    # One-time crop: it delivers its accumulated yield once mature.
    days_to_harvest = max(0, crop.max_yield_day - age)
    if days_to_harvest > horizon:
        return ready
    # Watering through the remaining bonus window adds ~1/day.
    lo, hi = crop.water_bonus_window
    remaining_bonus = max(0, min(hi, age + horizon) - max(lo, age))
    return min(crop.max_yield, ready + remaining_bonus)


def _animal_pending(tile: dict, horizon: int) -> float:
    animal = ANIMALS.get(tile.get("animal"))
    if animal is None:
        return 0.0
    ready = float(tile.get("yield_units", 0) or 0)
    ticks = horizon // max(1, animal.interval)
    # A fed+cared animal banks +1 per day, so a tick is worth ~2 units.
    return ready + ticks * 2.0


def production_forecast(farm: dict, day: int, horizon: int = 6) -> Dict[str, float]:
    """Units per product this farm is likely to bring to market within `horizon`."""
    out: Dict[str, float] = {}
    tiles = farm.get("tiles") or []
    for row in tiles:
        for tile in row:
            if not isinstance(tile, dict):
                continue
            if tile.get("kind") == "PLANT":
                crop = tile.get("crop")
                if crop:
                    out[crop] = out.get(crop, 0.0) + _plant_pending(tile, day, horizon)
            elif tile.get("animal"):
                animal = ANIMALS.get(tile["animal"])
                if animal:
                    out[animal.product] = out.get(animal.product, 0.0) + _animal_pending(tile, horizon)
    return out


def exposure(obs: dict, horizon: int = 6):
    """(ours, theirs) production forecasts, ours including shed stock.

    Their shed is private, so theirs covers field production only. That biases
    the comparison slightly in their favour, which is the safe direction: we
    under-estimate their exposure rather than over-committing to a dump.
    """
    me = obs["farms"][obs["player"]]
    opp = obs["farms"][1 - obs["player"]]
    day = obs.get("day", 0)
    ours = production_forecast(me, day, horizon)
    theirs = production_forecast(opp, day, horizon)
    shed = (obs.get("private") or {}).get("shed") or {}
    for item, n in shed.items():
        if n:
            ours[item] = ours.get(item, 0.0) + float(n)
    return ours, theirs


def floor_multipliers(obs: dict, aggression: float = 0.35, horizon: int = 6,
                      min_mult: float = 0.45, max_mult: float = 1.6) -> Dict[str, float]:
    """Per-product multiplier on our sell-price floor.

    < 1 means "sell into this market sooner and cheaper" - we are the less
    exposed side, so the price damage lands mostly on them. > 1 means "protect
    this price" - we hold more of it than they do.

    `aggression` scales how hard we lean on the imbalance; 0 disables it.
    """
    if aggression <= 0:
        return {}
    try:
        ours, theirs = exposure(obs, horizon)
    except Exception:
        return {}
    mults: Dict[str, float] = {}
    for item in CONTESTED:
        mine = ours.get(item, 0.0)
        yours = theirs.get(item, 0.0)
        total = mine + yours
        if total < 8.0:
            continue  # too thin to matter; leave the static floor alone
        # +1 when they hold all of it, -1 when we do.
        imbalance = (yours - mine) / total
        mult = 1.0 - aggression * imbalance
        mults[item] = max(min_mult, min(max_mult, mult))
    return mults


def crop_pressure(obs: dict, horizon: int = 10) -> Dict[str, float]:
    """Per-crop multiplier for planting decisions.

    A crop the opponent is already flooding will be cheap when ours matures, so
    steer new tiles toward what they are NOT growing. Bounded tightly: ceding a
    staple entirely is a known catastrophic failure mode (abandoning strawberry
    for tomato cost 24k in testing), so this shifts the margin, never the core.
    """
    try:
        _, theirs = exposure(obs, horizon)
    except Exception:
        return {}
    out: Dict[str, float] = {}
    for item in CONTESTED:
        if item not in CROPS:
            continue
        theirs_units = theirs.get(item, 0.0)
        anchor = float(game.MARKET_PARAMS[item]["T"])
        # Their forecast production relative to the price-anchor throughput.
        load = min(1.0, theirs_units / max(1.0, anchor * 0.25))
        out[item] = max(0.75, 1.0 - 0.25 * load)
    return out
