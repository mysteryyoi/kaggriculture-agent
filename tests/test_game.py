"""Guard our transcribed constants against the shipped environment.

If Kaggle patches the environment mid-competition, these tests fail loudly
rather than letting the agent quietly reason from stale numbers.
"""

import contextlib
import io
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    from kaggle_environments.envs.kaggriculture import kaggriculture as env_src

from agent import game


def test_crop_table_matches_env():
    assert set(game.CROPS) == set(env_src.CROPS)
    for name, crop in game.CROPS.items():
        ref = env_src.CROPS[name]
        assert crop.seed == ref["seed"]
        assert crop.first_yield_day == ref["first_yield_day"]
        assert crop.max_yield_day == ref["max_yield_day"]
        assert crop.interval == ref["interval"]
        assert crop.max_yield == ref["max_yield"]
        assert crop.ongoing == ref["ongoing"]


def test_animal_table_matches_env():
    assert set(game.ANIMALS) == set(env_src.ANIMALS)
    for name, animal in game.ANIMALS.items():
        ref = env_src.ANIMALS[name]
        assert animal.cost == ref["cost"]
        assert animal.structure == ref["structure"]
        assert animal.first_yield_day == ref["first_yield_day"]
        assert animal.interval == ref["interval"]
        assert animal.max_held == ref["max_held"]
        assert animal.product == ref["product"]


def test_shops_and_land_match_env():
    assert game.SHOPS == env_src.SHOPS
    assert game.LAND_ORDER == env_src.LAND_ORDER
    assert game.LAND_PRICES == env_src.LAND_PRICES
    assert game.PRODUCTS == env_src.PRODUCTS


@pytest.mark.parametrize("item", list(game.MARKET_PARAMS))
def test_price_curve_matches_env(item):
    for delta in (-3000, -1000, -400, -50, 0, 50, 400, 1000, 3000):
        inv = game.MARKET_I0 + delta
        assert game.market_price(item, inv) == env_src.market_price(item, inv), (item, inv)


def test_published_price_checkpoints():
    """The overview table's P(I0-T) / P(I0+T) / P(I0+2T) values."""
    expected = {
        "WHEAT": (45, 20, 19), "CARROT": (42, 10, 1), "TOMATO": (84, 24, 9),
        "STRAWBERRY": (204, 1, 1), "MELON": (300, 1, 1), "EGG": (70, 40, 39),
        "MILK": (256, 1, 1), "WOOL": (240, 1, 1), "FERTILIZER": (140, 60, 20),
    }
    for item, (below, above1, above2) in expected.items():
        T = game.MARKET_PARAMS[item]["T"]
        assert game.market_price(item, game.MARKET_I0 - T) == below, item
        assert game.market_price(item, game.MARKET_I0 + T) == above1, item
        assert game.market_price(item, game.MARKET_I0 + 2 * T) == above2, item


def test_hire_costs_are_fibonacci():
    assert [game.hire_cost(i) for i in range(8)] == [1, 1, 2, 3, 5, 8, 13, 21]
    for n in range(12):
        assert game.hire_cost(n) == env_src._hire_cost(n)
    # A full day of 12 hands costs less than a single wheat harvest is worth.
    assert game.cumulative_hire_cost(12) == 376


def test_board_geometry_matches_env():
    for size in (10,):
        assert game.shed_access_tiles(size) == env_src._shed_access_tiles(size)
        assert game.default_spawn(size) == env_src._default_spawn(size)
        for x in range(size):
            for y in range(size):
                assert game.quadrant_of(x, y, size) == env_src._quadrant_of(x, y, size)


def test_water_bonus_window_matches_env_logic():
    """Env uses window_start = (max_yield_day + 1) // 2 for one-time crops."""
    for name, crop in game.CROPS.items():
        if crop.ongoing:
            assert crop.water_bonus_window is None
            continue
        lo, hi = crop.water_bonus_window
        assert lo == (env_src.CROPS[name]["max_yield_day"] + 1) // 2
        assert hi == env_src.CROPS[name]["max_yield_day"]


def test_step_toward_reaches_target():
    for target in [(0, 0), (9, 9), (4, 4), (0, 9), (7, 2)]:
        pos = (4, 4)
        for _ in range(64):
            move = game.step_toward(pos, target)
            if move is None:
                break
            dx, dy = game.MOVES[move]
            pos = (pos[0] + dx, pos[1] + dy)
        assert pos == target, target


# ---------------------------------------------------------------------------
# Coverage added 2026-08-09. The 1.32.2 -> 1.32.6 drift got through because the
# suite pinned only what it happened to pin; these close the remaining gaps
# between agent/game.py and the environment.
# ---------------------------------------------------------------------------

def test_market_scalars_match_env():
    assert game.MARKET_I0 == env_src.MARKET_I0
    assert game.PRICE_FLOOR == env_src.PRICE_FLOOR
    assert game.FARM_HAND_COST_MULT == env_src.FARM_HAND_COST_MULT
    for item, params in game.MARKET_PARAMS.items():
        ref = env_src.MARKET_PARAMS[item]
        assert ref["I0"] == game.MARKET_I0, item
        for key in ("base", "T", "below_func", "below_target",
                    "above_func", "above_target"):
            assert params[key] == ref[key], (item, key)


def test_shape_functions_match_env():
    for func in ("linear", "sq", "sqrt", "log", "log10"):
        for x in (-5, 0, 1, 7, 100, 1234.5):
            assert game._shape(func, x) == env_src._shape(func, x), (func, x)


def test_move_vectors_match_env():
    """A flipped y-axis here would send every unit the wrong way."""
    assert game.MOVES == env_src.FARMER_MOVES


def test_product_lists_match_env():
    assert game.PRODUCTS == env_src.PRODUCTS
    assert game.TOWN_CENTER_PRODUCTS == env_src.TOWN_CENTER_PRODUCTS
    assert game.SELLABLE == [p for p in env_src.PRODUCTS if p != "FERTILIZER"]
    assert set(game.CROP_NAMES) == set(env_src.CROPS)
    assert set(game.ANIMAL_NAMES) == set(env_src.ANIMALS)
    # FRAGILE is our own label, but it must mean exactly "a glut crashes it".
    assert set(game.FRAGILE) == {
        item for item, p in env_src.MARKET_PARAMS.items() if p["above_target"] > 1
    }


def test_fertilizer_duration_matches_env():
    """We store a day count; the env stores an inclusive end day."""
    tile = {"kind": "PLANT", "crop": "STRAWBERRY", "fertilized_until_day": -1}
    farm = {"tiles": [[tile]], "farmer": [0, 0], "hands": []}
    private = {"shed": {}, "seeds": {}, "inventories": [{"FERTILIZER": 1}]}
    env_src._apply_unit_action(farm, private, 0, ["FERTILIZE"], 1, 10, 24)
    active_days = farm["tiles"][0][0]["fertilized_until_day"] - 10 + 1
    assert active_days == game.FERTILIZER_DURATION_DAYS


def test_is_shed_adjacent_matches_env():
    for size in (10,):
        for x in range(size):
            for y in range(size):
                assert (game.is_shed_adjacent((x, y), size)
                        == env_src._is_shed_adjacent((x, y), size)), (x, y)


def test_hire_cost_cumulative_matches_env():
    for n in range(16):
        assert (game.cumulative_hire_cost(n)
                == sum(env_src._hire_cost(i) for i in range(n)))


def test_manhattan_matches_step_toward_path_length():
    for a in [(0, 0), (4, 4), (9, 9), (2, 7)]:
        for b in [(0, 0), (5, 5), (9, 0), (3, 8)]:
            pos, steps = a, 0
            while (move := game.step_toward(pos, b)) is not None:
                dx, dy = game.MOVES[move]
                pos = (pos[0] + dx, pos[1] + dy)
                steps += 1
                assert steps <= 64
            assert steps == game.manhattan(a, b), (a, b)


def test_sell_revenue_matches_engine_execution():
    """Our order-sizing math must equal what the engine actually pays out."""
    for item in game.PRODUCTS:
        for start in (game.MARKET_I0 - 300, game.MARKET_I0, game.MARKET_I0 + 500):
            qty = 40
            predicted = game.sell_revenue(item, start, qty)

            farm = {"money": 0.0}
            private = {"shed": {item: qty}}
            market = {"inventory": {item: start}}
            for _ in range(qty):
                price = env_src.market_price(item, market["inventory"][item])
                assert env_src._commit_unit("SELL", item, price, farm, private,
                                            market, 100) is True
            assert predicted == farm["money"], (item, start)


def test_units_above_price_respects_the_floor():
    for item in game.PRODUCTS:
        inv = game.MARKET_I0
        held = 50
        for min_price in (1, 10, 100, 1000):
            n = game.units_above_price(item, inv, held, min_price)
            assert 0 <= n <= held
            # Everything it green-lights must actually clear the floor.
            walk = float(inv)
            for _ in range(n):
                price = game.market_price(item, walk)
                assert price >= min_price, (item, min_price)
                if price > game.PRICE_FLOOR:
                    walk += 1
