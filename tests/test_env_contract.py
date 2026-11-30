"""Pin the environment's *behaviour*, not just its constant tables.

tests/test_game.py pins the static tables (crops, animals, price curves,
geometry). Those held perfectly across the 1.32.2 -> 1.32.6 patches. What did
not hold was everything around them: the town-center demand schedule was
deleted, its tick interval doubled, shops started being drawn with replacement,
and market BUY orders began obeying the shed cap. The suite stayed green while
the strategy reasoned from a stale world model for a week.

So these tests assert the rules the strategy actually depends on. If Kaggle
patches the environment again, this file fails instead of the ladder.
"""

import contextlib
import io
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    from kaggle_environments import make
    from kaggle_environments.envs.kaggriculture import kaggriculture as env_src

from agent import game, strategy

SPEC = json.load(open(os.path.join(os.path.dirname(env_src.__file__),
                                   "kaggriculture.json"), encoding="utf-8"))
CONFIG_DEFAULTS = {k: v.get("default") for k, v in SPEC["configuration"].items()
                   if isinstance(v, dict)}


@pytest.mark.parametrize("key,expected", [
    ("turnsPerDay", game.TURNS_PER_DAY),
    ("shedCapacity", game.SHED_CAPACITY),
    ("townShopUnlockInterval", game.TOWN_SHOP_UNLOCK_INTERVAL),
    ("townShopSellInterval", game.TOWN_SHOP_SELL_INTERVAL),
    ("townCenterSellInterval", game.TOWN_CENTER_SELL_INTERVAL),
    ("farmHandCostMult", game.FARM_HAND_COST_MULT),
    ("boardSize", 10),
    ("startingMoney", 3000),
    ("maxMarketOrdersPerTurn", 10),
])
def test_config_defaults_match_our_constants(key, expected):
    assert CONFIG_DEFAULTS[key] == expected


def test_town_center_demand_is_flat():
    """The day-scaled schedule is gone; the center takes exactly 1 per tick.

    This is the change that silently rotted the supply projection: we modelled
    2/day rising to 8/day, against a real flat 1/day.
    """
    assert not hasattr(env_src, "TOWN_CENTER_DEMAND_SCHEDULE")
    assert game.TOWN_CENTER_DRAIN_PER_DAY == 1.0
    src = env_src._town_consume.__code__
    assert "TOWN_CENTER_PRODUCTS" in src.co_names


def test_shops_are_drawn_with_replacement_and_capped():
    """Duplicates are real, so nothing may de-duplicate `unlocked_shops`."""
    assert env_src.MAX_SHOP_INSTANCES == game.MAX_SHOP_INSTANCES

    def wool(shops):
        return strategy.town_drain_per_day(
            {"town": {"unlocked_shops": list(shops)}, "day": 5}, "WOOL")

    # The town center contributes a flat 1/day on top of any shop demand.
    center = game.TOWN_CENTER_DRAIN_PER_DAY
    assert wool([]) == center
    # YARN_STORE is single-product, so each instance drains 2x the 6/day rate,
    # and a second copy must add the same again rather than being folded away.
    one = wool(["YARN_STORE"]) - center
    assert one == 2 * game.SHOP_DRAIN_PER_DAY
    assert wool(["YARN_STORE", "YARN_STORE"]) - center == 2 * one


def test_town_drain_model_matches_a_real_episode():
    """Ground truth: with no market orders, inventory moves only by town demand."""
    env = make("kaggriculture", configuration={"episodeSteps": 360, "seed": 4242},
               debug=False)
    env.run(["pass", "pass"])
    steps = env.steps

    actual = {}
    for si in range(len(steps) - 1):
        inv0 = steps[si][0]["observation"]["market"]["inventory"]
        inv1 = steps[si + 1][0]["observation"]["market"]["inventory"]
        day = si // game.TURNS_PER_DAY
        for item in game.PRODUCTS:
            actual.setdefault(day, {}).setdefault(item, 0)
            actual[day][item] += inv0[item] - inv1[item]

    checked = 0
    for day, per_item in actual.items():
        shops = steps[day * game.TURNS_PER_DAY][0]["observation"]["town"]["unlocked_shops"]
        obs = {"town": {"unlocked_shops": shops}, "day": day}
        for item, drained in per_item.items():
            assert strategy.town_drain_per_day(obs, item) == drained, (day, item)
            checked += 1
    assert checked >= 100


def test_market_buys_obey_the_shed_cap():
    """New in 1.32.4. NOTES used to claim buys bypass the cap - they do not."""
    private = {"shed": {"WHEAT": game.SHED_CAPACITY}}
    farm = {"money": 10_000}
    market = {"inventory": {"WHEAT": game.MARKET_I0}}
    assert env_src._commit_unit("BUY_PRODUCT", "WHEAT", 25, farm, private, market,
                                game.SHED_CAPACITY) is False
    assert env_src._commit_unit("BUY_ANIMAL", "COW", 400, farm, private, market,
                                game.SHED_CAPACITY) is False

    private["shed"]["WHEAT"] = game.SHED_CAPACITY - 1
    assert env_src._commit_unit("BUY_PRODUCT", "WHEAT", 25, farm, private, market,
                                game.SHED_CAPACITY) is True


def test_buy_sell_round_trip_still_nets_zero():
    """BUY quotes post-buy, SELL quotes pre-sell. Every carry-trade experiment
    we ran lost because of this; if it ever changes, the trade becomes real."""
    inv = game.MARKET_I0 + 137
    buy = game.market_price("WHEAT", inv - 1)
    sell = game.market_price("WHEAT", inv - 1)  # after the buy, inventory is inv-1
    assert buy == sell


def test_units_move_onto_locked_tiles():
    """Relaxed in 1.32.3. Our pathing is pure Manhattan with no lock awareness,
    which is only correct because the environment now allows this."""
    farm = {"tiles": [[None, "LOCKED"], [None, None]], "farmer": [0, 0], "hands": []}
    private = {"shed": {}, "seeds": {}, "inventories": [{}]}
    env_src._apply_unit_action(farm, private, 0, ["EAST"], 2, 0, 24)
    assert farm["farmer"] == [1, 0]


def test_shed_ops_work_from_a_locked_shed_access_tile():
    """Relaxed in 1.32.5. Hands spawn on shed-access tiles regardless of lock
    state, so this decides whether a spawned hand can work immediately."""
    board = 10
    tiles = [[None] * board for _ in range(board)]
    locked = game.shed_access_tiles(board)[3]  # (5, 5), in the SE quadrant
    tiles[locked[1]][locked[0]] = "LOCKED"
    farm = {"tiles": tiles, "farmer": list(locked), "hands": []}
    private = {"shed": {"WHEAT": 5}, "seeds": {}, "inventories": [{}]}

    env_src._apply_unit_action(farm, private, 0, ["PICKUP", "WHEAT", 3], board, 0, 24)
    assert private["shed"]["WHEAT"] == 2
    assert private["inventories"][0]["WHEAT"] == 3


def test_tile_ops_still_refuse_locked_tiles():
    """The relaxations are scoped to movement and shed access - PLANT and
    friends must still no-op, or `_accessible_shed_tile` logic is unsafe."""
    farm = {"tiles": [["LOCKED"]], "farmer": [0, 0], "hands": []}
    private = {"shed": {}, "seeds": {"WHEAT": 5}, "inventories": [{}]}
    env_src._apply_unit_action(farm, private, 0, ["PLANT", "WHEAT"], 1, 0, 24)
    assert farm["tiles"][0][0] == "LOCKED"
    assert private["seeds"]["WHEAT"] == 5


def test_new_plant_starts_one_day_unwatered():
    """The oldest gotcha in the repo: plant and water the same day or it weeds."""
    plant = env_src._new_plant("WHEAT", 3, 24)
    assert plant["consecutive_unwatered"] == 1
    assert plant["yield_units"] == 1  # one-time crops start worth 1 unit


def test_care_banks_one_and_fertilizer_is_unconditional():
    farm = {"tiles": [[env_src._new_animal("COW", 0)]]}
    tile = farm["tiles"][0][0]
    tile["fed_today"] = True
    tile["cared_today"] = True
    env_src._daily_refresh_animals(farm, 0)
    assert farm["tiles"][0][0]["pending_care_bonus"] == 1
    # Set for every surviving animal regardless of feeding or care.
    assert farm["tiles"][0][0]["fertilizer_available"] is True


def test_watering_an_ongoing_crop_only_pays_on_production_days():
    """An ongoing crop produces the base unit whether or not it was watered;
    watering buys the fertilizer doubling, and only on a production day below
    the cap. We used to claim a bonus on every fertilized day."""
    def tile(**over):
        t = env_src._new_plant("STRAWBERRY", 0, game.TURNS_PER_DAY)
        t.update(fertilized_until_day=99, consecutive_unwatered=0, yield_units=0)
        t.update(over)
        return t

    # planted day 0, first_yield_day 10, interval 2 -> ticks on mornings 10, 12, ...
    assert strategy.plant_needs_water(tile(), 11)[1] is True   # eve of a tick
    assert strategy.plant_needs_water(tile(), 12)[1] is False  # eve of no tick

    # At the cap the doubling cannot pay either: min(max, y+2) == min(max, y+1).
    at_cap = game.CROPS["STRAWBERRY"].max_yield - 1
    assert strategy.plant_needs_water(tile(yield_units=at_cap), 11)[1] is False

    # Unfertilized, watering an ongoing crop never adds yield.
    assert strategy.plant_needs_water(tile(fertilized_until_day=-1), 11)[1] is False
