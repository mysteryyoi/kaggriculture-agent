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

from . import counter, game
from .game import ANIMALS, CROPS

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
        "feed_reserve_days", "feed_carrier_cap", "drop_threshold",
        "fertilizer_reserve", "fertilizer_fetch_batch",
        "shed_soft_cap", "shed_relief_at", "shed_relief_target",
        "route_weight", "route_radius", "route_lookahead",
        "wheat_tiles_per_animal",
        "max_crop_tiles",
        "max_sell_orders", "glut_response", "crop_bias", "crop_plan",
        "adaptive_goose_cap",
        "market_maker_fraction", "market_maker_max_units",
        "market_maker_opponent_flow_cap",
        "market_maker_step_period", "market_maker_hold_on_entry",
        "market_maker_allow_excess", "market_maker_inventory_cap",
        "market_maker_reserve_order",
        "same_turn_drop_sales",
        "task_travel_penalty",
        "counter_aggression", "counter_crop_pressure",
        "max_work_distance", "action_value_cost", "commit_travel",
    )

    def __init__(self, **overrides):
        # Leaner than it was (was 4/8/12/14). A decision-diff against the
        # rank-1 agent (tools/decision_diff.py) showed the real execution gap
        # is IDLENESS, not throughput: they PASS on 5% of unit-decisions, we
        # PASS on 26% - 2,217 wasted unit-turns a game against their 398 -
        # while running MORE workers (8,573 decisions to their 7,375). We were
        # hiring hands we had no work for, and the wages plus the market-order
        # slots were pure loss.
        # Proxy pool, 40 games/config: seed 131313 35-5 (+3,134) -> 40-0
        # (+11,404); held-out 242424 31-9 (+4,022) -> 40-0 (+8,774). Absolute
        # economy also rises ~5k (116,145 -> 121,028 against a fixed opponent).
        self.target_hands_by_day = [(0, 4), (2, 7), (5, 10), (10, 12)]  # (from_day, hands)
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
        # Sell AGGRESSIVELY. Floors of 0.80/0.85 were swept when this agent was
        # a small crop farm holding out for good prices. With a 14-animal herd
        # plus a ~53-tile crop plan, production outruns the shed (capacity 100,
        # end-of-day overflow silently DISCARDED), so "price discipline" means
        # destroying stock every night. Round-6 tournament: 0.40/0.45 went 33-3
        # over 0.80/0.85. It is also why market-dumper opponents are the only
        # thing this lineage reliably loses to - now we are the dumper.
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
        # 8 cows + 6 sheep, ramped. Raiden.B's 12-cow/4-sheep shape was tried
        # and REVERTED: it beat one strong opponent by ~+2k on three seed sets,
        # but against the 10-opponent replay-derived pool it went 15-25 (-1,630)
        # where this build goes 33-7 (+1,393). Copying the single opponent that
        # beats you is specialization, not improvement - measure against the
        # field (tools/proxy_pool.py), not one rival.
        # Front-loaded: 4 cows + 2 sheep on day 0 (2,600 of the 3,000 start).
        # A PASS audit showed day 1 running 116 unit-turns against only 40
        # tasks - 81% idle - so the early bottleneck is an empty board, not
        # labour. The instinct was to spend less on animals and more on seeds;
        # the measurement says the opposite. Animals compound (milk/wool plus
        # ~1 fertilizer/day each from day 1) while a melon seed pays nothing
        # for 10 days, so buying MORE herd earlier beats filling tiles.
        # Proxy pool, 40 games/config: seed 131313 35-5 (+3,134) -> 37-3
        # (+5,003); held-out 242424 31-9 (+4,022) -> 31-9 (+4,785).
        self.animal_plan = [(0, {"COW": 4, "SHEEP": 2}),
                            (2, {"COW": 6, "SHEEP": 3}),
                            (5, {"COW": 7, "SHEEP": 5}),
                            (9, {"COW": 8, "SHEEP": 6})]
        # STATIC, not adaptive. The plan targets 8 cows + 6 sheep - the top-20
        # consensus - but `top50` re-derives composition per game from visible
        # demand and drifts cow-heavy: a real ladder loss (ep 89923707) shows us
        # at 10 cow / 4 sheep against the winner's 8/6, and our executed wool
        # production was 35 units to their 100. Wool is 200 base, so that drift
        # alone is ~13k of a 38k defeat. Cows are not strictly better than
        # sheep; the adaptive scorer just thinks they are.
        self.livestock_mode = "static"     # static | shops | top50
        self.animal_cap = 14
        self.maintenance_mode = "daily"    # daily | sparse
        self.feed_reserve_days = 2        # wheat held back for feeding, in days
        # Max wheat one unit may carry for feeding. A unit executes at most ONE
        # FEED per turn and has to walk between pastures, so the day's feed must
        # be spread over several carriers. 0 = legacy behaviour (unbounded).
        # Max wheat one unit may carry for feeding; 0 = legacy global counting.
        #
        # This was the single largest defect in the agent. The old gate summed
        # carried wheat GLOBALLY, but a unit can only FEED once per turn and
        # must walk between pastures, so one unit's pile is not deliverable
        # feed. Worse, PICKUP tasks sit at the shed tile at priority 95 and
        # assignment scores `priority - 4*distance`, so the unit standing ON
        # the shed (distance 0) wins every re-issued pickup - it hoarded the
        # whole day's ration, the gate saw `carried >= needed` and issued no
        # more pickups, and the entire herd's feed bottlenecked through one
        # walking unit. That is why animals starved mid-game while shed wheat
        # sat at 14-23, and why raising feed_reserve_days lost (NOTES 18):
        # supply was never the constraint, delivery was.
        #
        # Fix counts min(carried, cap) per unit - what can realistically be
        # delivered today - and marks pickups excludes="WHEAT" so a unit
        # already holding wheat cannot take another.
        # Proxy-pool A/B (tools/proxy_pool.py, 40 games/config, two disjoint
        # seed sets): seed 131313  cap0 33-7 (+1,393) -> cap3 39-1 (+12,509);
        #             seed 242424  cap0 35-5 (+3,938) -> cap3 38-2 (+9,880).
        self.feed_carrier_cap = 3
        self.drop_threshold = 6           # produce carried before a unit returns to shed
        self.fertilizer_reserve = 3       # fertilizer held back for FERTILIZE tasks
        # 0 preserves Fable-v5's single unlimited fertilizer pickup.  Positive
        # values create bounded parallel pickup tasks and avoid its >=6-item
        # pickup/drop loop.
        self.fertilizer_fetch_batch = 3
        self.shed_soft_cap = 70           # above this occupancy, sell floors loosen
        # Shed relief: at or above `shed_relief_at` occupancy, dump the cheapest
        # stock at ANY price until occupancy is back to `shed_relief_target`.
        # A price floor assumes the alternative to selling is holding; once the
        # shed is full the real alternative is discarding tomorrow's harvest.
        # Set shed_relief_at to 0 to disable.
        self.shed_relief_at = 70
        self.shed_relief_target = 65
        # Day planning. A task's score gains `route_weight` x the value of the
        # follow-on work sitting within `route_radius` of its tile, capped at
        # `route_lookahead` tasks, so travel is amortised over a cluster instead
        # of charged to a single action. 0 disables (identical to the old
        # per-turn matcher).
        self.route_weight = 0.0
        self.route_radius = 2
        self.route_lookahead = 3
        # Grow no feed wheat: market wheat costs 25-50 while the tile it would
        # occupy earns 100+ under strawberry/melon. Top-ladder farms buy ~1,000
        # feed wheat per game and farm none.
        self.wheat_tiles_per_animal = 0.0
        # 51-tile footprint (34 strawberry / 14 melon / 3 wheat).
        self.max_crop_tiles = 61
        self.max_sell_orders = 6
        # Counter-play (agent/counter.py). Both farms are public, so we can
        # forecast what the opponent will bring to market and lean on products
        # where THEY are the exposed side. Both levers were built and measured
        # against a strong same-code opponent on a held-out seed set
        # (control +4,130):
        #   sell-side  aggression 0.35 -> +4,147 | 0.8 -> +4,137 | 1.5 -> +4,131
        #   crop-side  -> +2,636
        # The sell lever is a NO-OP by construction: floors are already 0.40, so
        # we sell essentially everything every turn - there is no "harder" left.
        # The crop lever actively hurts: the static 34/14 mix is already the
        # tuned counter to this meta, and reacting per-game moves us off it.
        # Kept at 0 pending a real finite-horizon formulation (see NOTES 19).
        self.counter_aggression = 0.0
        self.counter_crop_pressure = False  # steer planting away from their crops
        # Do not occupy tiles further than this (Manhattan) from the nearest
        # shed-access tile. 0 = no limit.
        #
        # Measured collection rate by distance from the hub
        # (tools/collection_audit.py): 0-4 -> 78-100%, 5 -> 77%, 6 -> 44%,
        # 7 -> 0%, 8 -> 0%. Tiles seven steps out are NEVER harvested: a
        # harvest there scores `60 - 4*7 = 32` in assignment and loses to any
        # nearby watering at ~66, every turn, forever. We were planting ~53
        # crop tiles when only ~43 sit inside the serviceable radius, so the
        # overflow grew produce that rotted in place - 178 units and ~26,050
        # coins in one game, about 22% of our score.
        self.max_work_distance = 0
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
        # Optional [(from_day, {crop: live-tile target})] replay-derived crop
        # rotation. None preserves the price-aware Fable-v5 selector.
        # Explicit tile targets beat greedy per-tile crop picking: melon+wheat
        # go in immediately (melon needs 10 days to first yield), strawberry
        # from day 3 once fertilizer income is flowing.
        #
        # 14 melon / 34 strawberry, not the census-median 10/40. In a SHARED
        # market the median is not the optimum: when the field floods 40
        # strawberry tiles the strawberry price collapses (above_target 1.60),
        # so shifting four tiles into the less crowded melon market beats
        # copying the crowd. Swept against a same-code opponent that runs the
        # census 10/40 build: melon 10 -> +2.2k, 12 -> +2.6k, 14 -> +4.4k,
        # 16 -> +3.3k, 24 -> +2.1k.
        # Pushing further (25st/18me, Raiden.B's shape) beats that one opponent
        # by more but loses badly to the wider pool - see animal_plan above.
        # The day-24 carrot stage fills the late-game hole. One-time crops are
        # REMOVED from the board when harvested, so from ~day 24 tiles free up
        # that neither melon nor strawberry can refill (both need 10 days to
        # first yield) - a PASS audit found days 28-29 running 45-51% idle with
        # ~330 unit-turns/day available. Carrot yields in 2 days, so a tile
        # planted on day 27 still pays: seed 20 against ~3 units at ~35.
        # Proxy pool, 40 games/config: seed 131313 37-3 (+5,003) -> 37-3
        # (+5,797); held-out 242424 31-9 (+4,785) -> 38-2 (+5,698).
        # The top-20 consensus footprint, 40 strawberry / 10 melon / 3 wheat.
        # We previously ran 34/14 on the theory that the field floods
        # strawberry so we should shift into melon. That beat ONE opponent by
        # +4.4k and was never confirmed on the ladder; the census is real data
        # and our executed strawberry output was 158 to the winner's 216.
        #
        # The day-24 stage is WHEAT, not carrot: both ladder winners refill
        # late-game tiles with wheat (webmaking ends on 22 wheat tiles,
        # Pelamovic on 24). Wheat matures in 2 days like carrot but costs 10
        # instead of 20, and every unit doubles as animal feed.
        self.crop_plan = [
            (0, {"MELON": 10, "WHEAT": 3}),
            (3, {"STRAWBERRY": 40, "MELON": 10, "WHEAT": 3}),
            (24, {"STRAWBERRY": 40, "MELON": 10, "WHEAT": 24}),
        ]
        # The top-50 adaptive livestock mode normally excludes geese; a small
        # cap permits an egg hedge when bakery/brunch demand makes it valuable.
        self.adaptive_goose_cap = 0
        # Optional deterministic carry trade: buy wheat immediately before a
        # known town-consumption tick and sell it on the next turn.
        # Town-tick wheat carry trade. 98% of the top-20 ladder winners run this
        # and wheat is their single largest sales line (median 855 units sold
        # against 1,089 bought); our losing replays showed us selling 19-22.
        #
        # Our implementation is badly miscalibrated: at max_units=160 it buys
        # ~9,254 wheat/game, churning 10x the ladder's turnover for microscopic
        # margins while eating market-order slots and cash. Capping it near the
        # ladder's rate looked like a big win (+6.3k) - but that was measured
        # only on the seed set used to pick the cap. Controlled A/B on two
        # held-out seed sets reversed it:
        #     seed 424200 (tuning): ON +6,282 | OFF +4,427
        #     seed 606000 (held out): ON +1,319 | OFF +4,130
        #     seed 717000 (held out): ON +2,504 | OFF +4,144
        # OFF is both better and far more consistent, so this stays off.
        #
        # OPEN QUESTION: the top-20 still sell a median 855 wheat/game to our
        # ~20, so they are extracting something here that this per-tick
        # arbitrage does not capture - most likely a long-horizon storage trade
        # (buy feed wheat cheap early, sell the surplus once scarcity lifts the
        # price) rather than single-turn round trips. Worth building properly.
        self.market_maker_fraction = 0.0
        self.market_maker_max_units = 12   # per tick; ~1,000/game, matching the ladder
        self.market_maker_opponent_flow_cap = 3.0
        self.market_maker_step_period = 4
        self.market_maker_hold_on_entry = False
        self.market_maker_allow_excess = False
        self.market_maker_inventory_cap = 160
        self.market_maker_reserve_order = True
        self.same_turn_drop_sales = True
        # Selected by the holdout league at 4.0; 0 preserves the raw-priority
        # scheduler as a control.
        self.task_travel_penalty = 4.0
        # Coins a worker-action is worth elsewhere. When > 0, routine tasks are
        # matched to units by `estimated coin value - move_cost * distance`
        # instead of by the arbitrary priority ladder.
        #
        # Why: the priority numbers have no relation to value, so a harvest of
        # 6 melon (1,500 coins) seven tiles out scores 60 - 4*7 = 32 and loses
        # forever to a nearby watering. Measured collection by hub distance was
        # 78-100% at 0-4 but 44% at 6 and 0% at 7-8, costing ~26,000 coins a
        # game. Refusing to farm those tiles was tried and is worse (they earn
        # something); the fix is to price the trip against the prize.
        self.action_value_cost = 0.0
        # Max remaining distance for which a unit keeps walking to the routine
        # target it was already dispatched to, instead of being re-matched from
        # scratch. 0 = no commitment (the historical behaviour).
        self.commit_travel = 0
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

# --- Task commitment ------------------------------------------------------
# The agent is otherwise stateless per turn, deliberately. This is the single
# exception, and it exists because re-solving the assignment from scratch every
# turn makes units change their mind constantly: measured 69% of dispatches
# switch target, with a MEDIAN uninterrupted run of ONE turn. A tile seven steps
# out needs seven turns of walking, so nobody ever arrives - which is exactly
# why collection is 0% at that distance even though we have idle units 84% of
# the time.
#
# Keyed by (player, unit index) and wiped whenever the day or the acting player
# changes, so an entry cannot survive into a new day or leak between the two
# seats that tools/duel.py runs inside a single process. A commitment is only
# honoured when a live task still matches it, so it can never desync from the
# observation - the worst case is that it is silently dropped.
_COMMITMENTS: Dict[Tuple[int, int], Tuple[int, int]] = {}
_COMMIT_EPOCH: Tuple[int, int] = (-1, -1)


def _reset_commitments(player: int, day: int) -> None:
    global _COMMIT_EPOCH
    if _COMMIT_EPOCH != (player, day):
        _COMMITMENTS.clear()
        _COMMIT_EPOCH = (player, day)


class Task:
    __slots__ = ("priority", "pos", "action", "requires", "excludes", "value")

    def __init__(self, priority: int, pos: Tuple[int, int], action: List,
                 requires: Optional[str] = None,
                 value: float = 0.0,
                 excludes: Optional[str] = None):
        self.priority = priority
        self.pos = pos
        self.action = action
        self.requires = requires
        # `excludes` is the inverse of `requires`: a unit already holding this
        # item may NOT take the task. Used to stop one unit hoarding every
        # feed-wheat pickup (it stands on the shed tile, so distance 0 makes it
        # win the next PICKUP task every single turn).
        self.excludes = excludes
        # Estimated coins this action realises. Only consulted when
        # `action_value_cost > 0`; otherwise the priority ladder decides.
        self.value = value

    def __repr__(self):  # pragma: no cover - debugging aid
        return (f"Task(p={self.priority}, pos={self.pos}, {self.action}, "
                f"req={self.requires}, val={self.value:.0f})")


# ---------------------------------------------------------------------------
# Plant / animal reasoning
# ---------------------------------------------------------------------------

def _price(obs: dict, item: str) -> float:
    """Live market price for a product, falling back to its base."""
    try:
        return float(obs["market"]["prices"].get(item)
                     or game.MARKET_PARAMS[item]["base"])
    except Exception:
        return float(game.MARKET_PARAMS.get(item, {}).get("base", 1))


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
    held = tile.get("yield_units", 0)
    bonus = False
    if not crop.ongoing:
        lo, hi = crop.water_bonus_window
        bonus = lo <= age <= hi and held < crop.max_yield
    elif tile.get("fertilized_until_day", -1) >= day:
        # An ongoing crop produces at end of day only on a production day, and
        # it produces the base unit whether or not it was watered - watering
        # buys the *doubling*, and only while fertilized. So watering a
        # fertilized strawberry on a non-production day (half its days, since
        # interval=2) yields exactly nothing. We used to flag every fertilized
        # day as a bonus and spent worker actions on it; tools/model_audit.py
        # caught it against the engine.
        since = (day + 1) - tile["planted_day"] - crop.first_yield_day
        producing = (since >= 0 and since % crop.interval == 0
                     and since // crop.interval + 1 <= crop.max_yield)
        # min(max_yield, held+2) beats min(max_yield, held+1) only below the cap.
        bonus = producing and held < crop.max_yield - 1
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
    if next_prod > last_day and tile.get("yield_units", 0) <= 0:
        # No production left AND nothing on the tile - safe to abandon.
        # But an animal that still holds unharvested product must keep being
        # fed: escape replaces the tile with an empty structure and the
        # yield_units go with it, so starving a cow sitting on 3 milk throws
        # away ~480 coins on the last two days.
        return False
    if tun.maintenance_mode != "sparse":
        return True
    # Base product and fertilizer are granted even on unfed days. Feed only to
    # prevent escape, or to cash a pending CARE bonus on an imminent production.
    return (tile.get("consecutive_unfed", 0) >= 1
            or (next_prod == day + 1 and tile.get("pending_care_bonus", 0) > 0))


def remaining_productions(tile: dict, crop, day: int) -> int:
    """How many more times this crop will tick its yield.

    One-time crops have `interval == 0` and produce once, at harvest. Every
    current caller checks `crop.ongoing` first, so the guard below is
    defensive - but it is worth having: a ZeroDivisionError here would be
    swallowed by main.py's catch-all and PASS the entire turn, which is the
    silent way this project has already lost a game (docs/NOTES.md 29).
    """
    if crop.interval <= 0:
        return 1 if tile.get("yield_units", 0) > 0 else 0
    age = day - tile["planted_day"]
    done = 0 if age < crop.first_yield_day else (age - crop.first_yield_day) // crop.interval + 1
    return max(0, crop.max_yield - done)


# ---------------------------------------------------------------------------
# Supply projection â€” both farms are public, so count everything in flight
# ---------------------------------------------------------------------------

def town_drain_per_day(obs: dict, item: str) -> float:
    """Units/day of `item` the town consumes for free â€” this props up prices.

    Each unlocked shop *instance* takes 1 of every product it demands per
    townShopSellInterval (4 turns) => 6/day; single-product shops take 2x.
    Shops are drawn with replacement, so `unlocked_shops` can list the same
    shop twice and each copy consumes independently - iterate the list, never
    a set of it.

    The town center takes 1 of every non-fertilizer product per
    townCenterSellInterval (24 turns) => 1/day, flat for the whole season.
    Before the 1.32.6 rebalance it ticked every 12 turns and scaled x2 after
    day 10 and x4 after day 20; that schedule is gone. Keeping it overstated
    late-game demand 8-fold and whole-game demand by 4.7x on melon and 1.6x on
    strawberry, which made every glutted market look like it would clear.
    """
    drain = 0.0
    for shop in obs.get("town", {}).get("unlocked_shops", []):
        demanded = game.SHOPS.get(shop, [])
        if item in demanded:
            drain += game.SHOP_DRAIN_PER_DAY * (2 if len(demanded) == 1 else 1)
    if item != "FERTILIZER":
        drain += game.TOWN_CENTER_DRAIN_PER_DAY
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


def crop_targets(day: int, tun: Tunables,
                 obs: Optional[dict] = None) -> Optional[Dict[str, int]]:
    """Return the active live-tile crop targets, or None for legacy ROI mode.

    With `counter_crop_pressure` the fixed plan is re-weighted against what the
    opponent is visibly growing: tiles shift out of crops they are flooding and
    into the ones they are neglecting, holding the total footprint constant.
    Bounded deliberately - ceding a staple outright is a known catastrophic
    failure (swapping strawberry for tomato cost 24k), so this moves the margin
    only.
    """
    if not tun.crop_plan:
        return None
    active: Dict[str, int] = {}
    for from_day, targets in tun.crop_plan:
        if day >= int(from_day):
            active = {
                name: max(0, int(count))
                for name, count in targets.items()
                if name in CROPS
            }
    if not (tun.counter_crop_pressure and obs and active):
        return active

    try:
        pressure = counter.crop_pressure(obs)
    except Exception:
        return active
    if not pressure:
        return active

    total = sum(active.values())
    weighted = {n: c * pressure.get(n, 1.0) for n, c in active.items()}
    mass = sum(weighted.values())
    if mass <= 0:
        return active
    scaled = {n: int(round(v * total / mass)) for n, v in weighted.items()}
    # Never abandon a crop the plan wanted; keep at least half its tiles.
    for name, count in active.items():
        scaled[name] = max(scaled.get(name, 0), count // 2)
    return scaled


def _planned_crop_choice(obs: dict, scan: "Scan", day: int, last_day: int,
                         money: float, tun: Tunables) -> Optional[str]:
    """Buy toward a replay-derived mix without overstocking unused seeds."""
    targets = crop_targets(day, tun, obs)
    if targets is None:
        return None
    days_left = last_day - day
    live = {name: 0 for name in CROPS}
    for _, tile in scan.plants:
        live[tile["crop"]] += 1
    seeds = obs["private"].get("seeds", {})
    candidates = []
    for name, target in targets.items():
        crop = CROPS[name]
        deficit = target - live.get(name, 0) - int(seeds.get(name, 0))
        if deficit <= 0 or crop.first_yield_day > days_left or crop.seed > money:
            continue
        units = (min(crop.max_yield,
                     (days_left - crop.first_yield_day) // crop.interval + 1)
                 if crop.ongoing else _expected_one_time_yield(crop, days_left))
        gross = projected_sell_revenue(obs, name, max(1, units), days_left)
        # Fill the most underweight line first; economic value breaks ties so
        # day-0 melon is established before the small wheat hedge.
        candidates.append((deficit / max(1, target), gross - crop.seed,
                           deficit, name))
    return max(candidates)[-1] if candidates else None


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


def _owned_animal_counts(obs: dict) -> Dict[str, int]:
    """Placed plus purchased animals, avoiding adaptive over-buying in transit."""
    counts = _farm_animal_counts(obs["farms"][obs["player"]])
    private = obs.get("private", {})
    for name in ANIMALS:
        counts[name] += int(private.get("shed", {}).get(name, 0))
        counts[name] += sum(int(inv.get(name, 0))
                            for inv in private.get("inventories", []))
    return counts


def _top50_animal_targets(plan: Dict[str, int], day: int, days_left: int,
                          tun: Tunables, obs: dict) -> Dict[str, int]:
    """Allocate a scheduled herd size to the best supported product lines.

    The replay corpus says herd *size* is stable but composition is not: the
    same rank-one submission finished comparable wins at 12C/1S/1G and 9C/5S.
    Preserve only a small 3C/1S base, then route marginal slots using actual
    town drain, both visible herds, market inventory, feed, and payback time.
    """
    target_total = min(tun.animal_cap, sum(plan.values()))
    own = _owned_animal_counts(obs)
    opp = _farm_animal_counts(obs["farms"][1 - obs["player"]])
    targets = dict(own)
    if sum(targets.values()) >= target_total:
        return {name: n for name, n in targets.items() if n > 0}

    # The first schedule entry is a bankruptcy-safe diversified base.  Later
    # entries define only total herd size; their composition is deliberately
    # allowed to react to the match.
    initial = tun.animal_plan[0][1] if tun.animal_plan else {}
    for name in ("COW", "SHEEP"):
        minimum = int(initial.get(name, 0))
        while (targets[name] < minimum
               and sum(targets.values()) < target_total
               and days_left >= ANIMAL_MIN_DAYS_LEFT[name]):
            targets[name] += 1

    rates = {"GOOSE": 2.0, "COW": 1.5, "SHEEP": 4.0 / 3.0}
    horizon = max(1, min(days_left, 6))
    allowed = ["COW", "SHEEP"]
    if tun.adaptive_goose_cap > 0:
        allowed.append("GOOSE")

    def marginal_value(name: str) -> float:
        animal = ANIMALS[name]
        product = animal.product
        candidate_n = targets[name] + 1
        future_inventory = (
            obs["market"]["inventory"].get(product, game.MARKET_I0)
            + ((candidate_n + opp[name]) * rates[name]
               - town_drain_per_day(obs, product)) * horizon
        )
        product_price = game.market_price(product, future_inventory)
        all_animals = sum(targets.values()) + 1 + sum(opp.values())
        fert_inventory = (
            obs["market"]["inventory"].get("FERTILIZER", game.MARKET_I0)
            + all_animals * horizon
        )
        fert_price = game.market_price("FERTILIZER", fert_inventory)
        wheat_price = obs["market"].get("prices", {}).get(
            "WHEAT", game.MARKET_PARAMS["WHEAT"]["base"])
        amortized_cost = animal.cost / max(1, days_left)
        return (rates[name] * product_price + fert_price
                - wheat_price - amortized_cost)

    while sum(targets.values()) < target_total:
        choices = [name for name in allowed
                   if days_left >= ANIMAL_MIN_DAYS_LEFT[name]
                   and (name != "GOOSE"
                        or targets[name] < tun.adaptive_goose_cap)]
        if not choices:
            break
        best = max(choices, key=lambda name: (marginal_value(name), name))
        targets[best] += 1

    return {name: n for name, n in targets.items() if n > 0}


def _animal_targets(day: int, days_left: int, tun: Tunables,
                    obs: Optional[dict] = None) -> Dict[str, int]:
    plan: Dict[str, int] = {}
    for from_day, targets in tun.animal_plan:
        if day >= from_day:
            plan = targets
    # Drop types that can no longer pay back before the season ends.
    plan = {k: v for k, v in plan.items()
            if days_left >= ANIMAL_MIN_DAYS_LEFT.get(k, 10)}
    if tun.livestock_mode == "top50" and obs is not None:
        return _top50_animal_targets(plan, day, days_left, tun, obs)
    if tun.livestock_mode != "shops" or obs is None or day < 3:
        return plan

    rates = {"GOOSE": 2.0, "COW": 1.5, "SHEEP": 4.0 / 3.0}
    no_shop_caps = {"GOOSE": 4, "COW": 4, "SHEEP": 2}
    me_idx = obs["player"]
    own = _farm_animal_counts(obs["farms"][me_idx])
    opp = _farm_animal_counts(obs["farms"][1 - me_idx])
    # Flat since the 1.32.6 town rebalance; this used to be 2/day scaling to
    # 8/day by day 20. Subtracted off `drain` to recover the shop-only share.
    center_drain = game.TOWN_CENTER_DRAIN_PER_DAY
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
            # Rescue: losing this plant forfeits everything standing on it plus
            # every future yield it had left.
            tasks.append(Task(P_RESCUE_WATER, pos, ["WATER"],
                              value=max(1, t.get("yield_units", 0))
                              * _price(obs, t["crop"])))
        elif bonus and (days_left > 0 or final_one_time_bonus):
            # One-time crops gain yield immediately when watered, even on the
            # final day. Ongoing crops only produce after scoring, so skip them.
            priority = (P_HARVEST_URGENT + 2
                        if final_one_time_bonus or deadline_bonus else P_BONUS_WATER)
            # Worth exactly the unit it adds - doubled while fertilized.
            gain = 2 if t.get("fertilized_until_day", -1) >= day else 1
            tasks.append(Task(priority, pos, ["WATER"],
                              value=gain * _price(obs, t["crop"])))

        if t.get("yield_units", 0) > 0 and day - t["planted_day"] >= crop.first_yield_day:
            if days_left <= 0 and not can_liquidate_from(pos):
                continue
            # Wait one observation for final-day bonus watering to execute;
            # otherwise a second unit can harvest the tile first in the same turn.
            if ((final_one_time_bonus or deadline_bonus)
                    and not t.get("watered_today", False)):
                continue
            # NOTE: raising harvest priority here was tried and REVERTED - see
            # NOTES 29. It does not increase what we bank, it only reallocates
            # (strawberry 168->224 while milk 111->87, wool 60->41, total
            # unchanged at ~364) and cost 2.4k against a fixed opponent.
            decaying = mls >= 0 and step >= mls
            if days_left <= 0 or decaying or pre_decay:
                priority = P_HARVEST_URGENT
            elif not crop.ongoing and not one_time_ready(t, crop, day):
                priority = P_HARVEST_WAIT
            else:
                priority = P_HARVEST
            tasks.append(Task(priority, pos, ["HARVEST"],
                              value=t.get("yield_units", 0) * _price(obs, t["crop"])))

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
            # Same leak on the animal side: a cow at max_held silently drops
            # every subsequent production. Escalate well before the cap, not at
            # max_held-1 - measured 80 turns sitting at cap and half the milk
            # never banked.
            urgent = t["yield_units"] >= animal.max_held - 1
            tasks.append(Task(P_HARVEST_URGENT if urgent else P_HARVEST, pos,
                              ["HARVEST"],
                              value=t["yield_units"] * _price(obs, animal.product)))
        should_care = (tun.maintenance_mode != "sparse"
                       or (should_feed and animal.interval > 1))
        if not t.get("cared_today") and next_prod <= last_day and should_care:
            # CARE banks +1 product per fed+cared day: worth ~50/action for a
            # goose but ~160-200/action for cows/sheep â€” prioritize accordingly.
            care_prio = P_CARE if t["animal"] == "GOOSE" else P_COLLECT_FERT + 3
            # CARE banks +1 unit paid out on the next scheduled production.
            tasks.append(Task(care_prio, pos, ["CARE"],
                              value=_price(obs, animal.product)))
        if t.get("fertilizer_available") and can_liquidate_from(pos):
            tasks.append(Task(P_COLLECT_FERT, pos, ["COLLECT_FERTILIZER"],
                              value=_price(obs, "FERTILIZER")))

    # --- Feed logistics -------------------------------------------------
    carried_wheat = sum(u["inv"].get("WHEAT", 0) for u in units)
    shed_wheat = shed.get("WHEAT", 0)
    cap = tun.feed_carrier_cap
    if cap > 0:
        # Wheat in one unit's hands is NOT the same as wheat delivered: a unit
        # can FEED once per turn and must walk to the next pasture in between,
        # so only ~min(carried, cap) of it will ever reach an animal today.
        # Counting it globally (legacy branch below) zeroed the fetch as soon as
        # a single unit held the day's whole ration - measured on seed 9000:
        # 14 wheat picked up per day, 1-2 carriers, 8 FEED actions delivered,
        # 6 animals left unfed every other day.
        deliverable = sum(min(u["inv"].get("WHEAT", 0), cap) for u in units)
        fetch = min(feed_needed - deliverable, shed_wheat)
        free_units = sum(1 for u in units if u["inv"].get("WHEAT", 0) <= 0)
        remaining = fetch
        while remaining > 0 and free_units > 0:
            n = min(cap, remaining)
            tasks.append(Task(P_FETCH_FEED, shed_tile, ["PICKUP", "WHEAT", n],
                              excludes="WHEAT"))
            remaining -= n
            free_units -= 1
    else:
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
        if tun.fertilizer_fetch_batch > 0:
            remaining = fert_fetch
            while remaining > 0:
                batch = min(remaining, tun.fertilizer_fetch_batch)
                tasks.append(Task(P_FETCH_FERT, shed_tile,
                                  ["PICKUP", "FERTILIZER", batch]))
                remaining -= batch
        else:
            tasks.append(Task(P_FETCH_FERT, shed_tile,
                              ["PICKUP", "FERTILIZER", fert_fetch]))

    # --- Animal placement / structures ---------------------------------
    targets = _animal_targets(day, days_left, tun, obs)
    build_positions: List[Tuple[int, int]] = []
    # Order free tiles by distance from the spawn corner. NB: switching this to
    # "distance to the nearest shed-access tile" looks more principled and is
    # measurably WORSE (16-0 +13,192 -> 15-1 +6,496 against a fixed opponent) -
    # units start the day at spawn, so spawn distance is the one that matches
    # how they actually reach the tile.
    empties_by_dist = sorted(scan.empties, key=lambda p: game.manhattan(p, spawn))
    if tun.max_work_distance > 0:
        empties_by_dist = [p for p in empties_by_dist
                           if game.manhattan(p, spawn) <= tun.max_work_distance]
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
        # Build housing only for animals we actually HAVE, plus what we could
        # buy right now. Building toward the full target instead was a real
        # cost: a ladder loss (ep 89923707) shows us on day 8 with 5 animals,
        # 9 plants and **5 EMPTY coops/pastures**, against the winner's 7
        # animals, 27 plants and zero empties. Each speculative structure burns
        # a build action and squats a tile that could be growing something,
        # while the animal it was meant to house is unaffordable.
        owned = in_shed + carried
        deficit = max(0, targets.get(name, 0) - _count_animals(scan, name) - owned)
        cash = float(me.get("money", 0) or 0)
        affordable = int(cash // ANIMALS[name].cost) if deficit > 0 else 0
        # One slot of lookahead so a purchase is never left homeless for a turn.
        pending = owned + min(deficit, affordable, 1)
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
        active_crop_targets = crop_targets(day, tun, obs)
        live_crops = {name: 0 for name in CROPS}
        for _, tile in scan.plants:
            live_crops[tile["crop"]] += 1
        for crop_name, count in private.get("seeds", {}).items():
            crop = CROPS.get(crop_name)
            if crop is None or crop.first_yield_day > days_left:
                continue
            allowed = count
            if active_crop_targets is not None:
                allowed = min(
                    allowed,
                    max(0, active_crop_targets.get(crop_name, 0)
                        - live_crops.get(crop_name, 0)),
                )
            for _ in range(min(allowed, plant_slots)):
                if not empties_by_dist or plant_slots <= 0:
                    break
                pos = empties_by_dist.pop(0)
                tasks.append(Task(P_PLANT, pos, ["PLANT", crop_name]))
                plant_slots -= 1
                live_crops[crop_name] += 1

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

def route_bonus(tasks: List[Task], tun: Tunables, turns_left: int) -> Dict[tuple, float]:
    """Follow-on work reachable from each task tile - a one-shot day plan.

    The per-turn matcher scores a task in isolation, so a unit five tiles out
    always loses to a watering next door, no matter how much work is waiting
    where it was headed. Real routing amortises a trip over everything done at
    the far end; committing to a target does not (that was tried and cost 12k,
    docs/NOTES.md 31, because the farm changes under the unit).

    So instead of committing, price the *destination*: a task's score gains the
    value of the next few tasks reachable from its tile without further travel.
    Units then flow toward dense work naturally and re-decide every turn, which
    keeps the agent stateless.

    Returns {position: bonus}; empty when disabled.
    """
    if tun.route_weight <= 0 or not tasks:
        return {}
    by_pos: Dict[tuple, List[float]] = {}
    for t in tasks:
        by_pos.setdefault(t.pos, []).append(t.priority)

    cap = max(0, min(tun.route_lookahead, turns_left))
    if cap <= 0:
        return {}

    positions = list(by_pos)
    bonus: Dict[tuple, float] = {}
    for p in positions:
        nearby: List[float] = []
        for q in positions:
            d = game.manhattan(p, q)
            if d > tun.route_radius:
                continue
            step = tun.task_travel_penalty * d
            nearby.extend(pri - step for pri in by_pos[q])
        nearby.sort(reverse=True)
        # The best entry is the task being scored; the bonus is what comes after.
        bonus[p] = sum(v for v in nearby[1:1 + cap] if v > 0)
    return bonus


def assign(tasks: List[Task], units: List[dict], me: dict, board_size: int,
           tun: Tunables, day: int, hour: int, last_day: int,
           player: int = 0) -> List[List]:
    """Greedily give each unit the best (priority, then nearest) eligible task.

    Units overloaded with produce are first routed back to the shed to DROP so
    goods become sellable mid-day instead of waiting for the end-of-day dump
    (which discards anything over shed capacity).
    """
    actions: List[Optional[List]] = [None] * len(units)
    if tun.commit_travel > 0:
        _reset_commitments(player, day)
    shed_tile = _accessible_shed_tile(me, board_size)
    fertilizer_is_mission_stock = (
        tun.fertilizer_fetch_batch > 0
        and any(task.requires == "FERTILIZER" for task in tasks)
    )

    for i, u in enumerate(units):
        produce = sum(n for item, n in u["inv"].items()
                      if item not in ("WHEAT",)
                      and item not in ANIMALS
                      and not (fertilizer_is_mission_stock
                               and item == "FERTILIZER"))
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
                if task.excludes and u["inv"].get(task.excludes, 0) > 0:
                    continue
                d = game.manhattan(u["pos"], task.pos)
                if best_d is None or d < best_d:
                    best_i, best_d = i, d
            if best_i is None:
                continue
            move = game.step_toward(units[best_i]["pos"], task.pos)
            actions[best_i] = task.action if move is None else [move]
    else:
        # Honour standing commitments first: a unit already walking to a tile
        # keeps going rather than being re-optimised onto whatever is nearest
        # this turn. Only routine work is committed - rescue tasks must stay
        # free to grab whoever is closest - and a commitment is dropped the
        # moment no live task matches it.
        committed_tasks = set()
        if tun.commit_travel > 0:
            for i, u in enumerate(units):
                if actions[i] is not None:
                    continue
                target = _COMMITMENTS.get((player, i))
                if target is None:
                    continue
                match = next((idx for idx, t in enumerate(tasks)
                              if t.pos == target
                              and t.priority < P_HARVEST_URGENT
                              and (not t.requires or u["inv"].get(t.requires, 0) > 0)
                              and (not t.excludes or u["inv"].get(t.excludes, 0) <= 0)),
                             None)
                if match is None:
                    _COMMITMENTS.pop((player, i), None)
                    continue
                task = tasks[match]
                dist = game.manhattan(u["pos"], task.pos)
                if dist > tun.commit_travel:
                    _COMMITMENTS.pop((player, i), None)
                    continue
                move = game.step_toward(u["pos"], task.pos)
                actions[i] = task.action if move is None else [move]
                committed_tasks.add(match)
                if move is None:
                    _COMMITMENTS.pop((player, i), None)

        # Globally pair tasks with units by value net of travel.  Rescue work is
        # a strict tier: no convenient routine action can displace expiring
        # harvest, rescue feed, or rescue water.
        remaining = [(idx, t) for idx, t in enumerate(tasks)
                     if idx not in committed_tasks]
        # One day plan per turn, shared by every unit/task pair below.
        plan = route_bonus(tasks, tun, max(0, game.TURNS_PER_DAY - hour))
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
                        if (task.excludes
                                and unit["inv"].get(task.excludes, 0) > 0):
                            continue
                        distance = game.manhattan(unit["pos"], task.pos)
                        if tun.action_value_cost > 0 and task.value > 0:
                            # Price the trip against the prize, in coins: a
                            # 1,500-coin melon harvest can justify a seven-tile
                            # walk, a 25-coin wheat watering cannot. The
                            # priority ladder cannot express that - its numbers
                            # have no relation to value, which is why tiles 7+
                            # steps from the hub were harvested 0% of the time.
                            effective = (task.value
                                         - tun.action_value_cost * distance)
                        else:
                            effective = (task.priority
                                         - tun.task_travel_penalty * distance)
                            if tun.action_value_cost > 0:
                                # Keep valueless tasks (PLANT, DIG, BUILD,
                                # PICKUP) on a comparable scale.
                                effective *= tun.action_value_cost
                            # Amortise the walk over the work waiting at the
                            # far end, so a cluster can outbid a lone task
                            # next door.
                            if plan:
                                effective += (tun.route_weight
                                              * plan.get(task.pos, 0.0))
                        key = (effective, task.priority, -distance,
                               -task_index, -unit_index)
                        if best is None or key > best[0]:
                            best = (key, task_index, task, unit_index)
                if best is None:
                    break
                _, task_index, task, unit_index = best
                move = game.step_toward(units[unit_index]["pos"], task.pos)
                actions[unit_index] = task.action if move is None else [move]
                # Remember a routine target the unit has started walking to, so
                # next turn it continues instead of being re-optimised onto
                # whatever happens to be nearest.
                if tun.commit_travel > 0 and not rescue_tier:
                    if move is None:
                        _COMMITMENTS.pop((player, unit_index), None)
                    else:
                        _COMMITMENTS[(player, unit_index)] = task.pos
                remaining = [(idx, item) for idx, item in remaining
                             if idx != task_index]

    return [a if a is not None else ["PASS"] for a in actions]


# ---------------------------------------------------------------------------
# Market
# ---------------------------------------------------------------------------

def town_tick_demand(obs: dict, item: str, step: int) -> int:
    """Exact units the town removes *after* this turn's market processing."""
    demand = 0
    if step % game.TOWN_SHOP_SELL_INTERVAL == 0:
        for shop in obs.get("town", {}).get("unlocked_shops", []):
            products = game.SHOPS.get(shop, [])
            if item in products:
                demand += 2 if len(products) == 1 else 1
    if step % game.TOWN_CENTER_SELL_INTERVAL == 0 and item != "FERTILIZER":
        demand += 1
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
    step = day * 24 + hour
    maker_period = max(1, int(tun.market_maker_step_period))
    maker_demand = town_tick_demand(obs, "WHEAT", step)
    maker_entry = (
        days_left > 0
        and tun.market_maker_fraction > 0
        and step % maker_period == 0
        and maker_demand > 0
    )
    core_order_cap = (MAX_MARKET_ORDERS - 1
                      if maker_entry and tun.market_maker_reserve_order
                      else MAX_MARKET_ORDERS)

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
    counter_mults = (counter.floor_multipliers(obs, tun.counter_aggression)
                     if tun.counter_aggression > 0 else {})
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
        if (item == "WHEAT" and maker_entry and tun.market_maker_hold_on_entry
                and occupancy <= 90):
            # Entry is immediately followed by deterministic town demand.
            # Selling the reserve/excess now and buying it back later reverses
            # the profitable side of the carry and caused the legacy maker to
            # defeat its own trade.
            continue
        base = game.MARKET_PARAMS[item]["base"]
        frac = (tun.fragile_sell_floor_fraction if item in game.FRAGILE
                else tun.sell_floor_fraction)
        frac *= (1.0 - urgency) * pressure
        # Counter-play: lean on products where the opponent is the more exposed
        # side. Crashing those costs us little and costs them a lot, and only
        # win/loss counts - so trading our small loss for their larger one wins.
        if counter_mults:
            frac *= counter_mults.get(item, 1.0)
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

    # --- Shed relief -------------------------------------------------------
    # A price floor says "this unit is worth more held than sold". That is only
    # true while there is somewhere to hold it. The shed caps at 100 and
    # end-of-day overflow is DISCARDED, so once it is full a slot occupied by
    # stock that cannot clear its floor costs us whatever the tiles would have
    # banked into it instead.
    #
    # That is exactly how we lose games. Ladder replay 91406516: milk and wool
    # crashed under our floor around day 16, we held 56 milk + 29 wool at $3 and
    # $1 for the rest of the season, the shed sat pinned at 100 for twelve days,
    # and every strawberry harvest was discarded on arrival - while strawberry
    # itself climbed to $292 precisely because nobody was selling into it. Final
    # score 1,816 against 47,059.
    #
    # `pressure` alone cannot fix this: it scales the floor, and no scaling of a
    # floor clears a price of 1. So when the shed is near the cap, dump the
    # cheapest stock at any price until there is room to bank tomorrow's work.
    relief: Dict[str, int] = {}
    if (tun.shed_relief_at > 0 and days_left > 0
            and occupancy >= tun.shed_relief_at):
        planned = {item: qty for _, item, qty in sales}
        need = occupancy - tun.shed_relief_target - sum(planned.values())
        if need > 0:
            # Cheapest first: that stock is the least useful thing in the shed,
            # so its slot is the cheapest to reclaim.
            spare = []
            for item in game.PRODUCTS:
                free = (sellable_shed.get(item, 0) - reserves.get(item, 0)
                        - planned.get(item, 0))
                if free > 0:
                    spare.append((game.market_price(
                        item, market_inv.get(item, game.MARKET_I0)), item, free))
            for _price, item, free in sorted(spare):
                if need <= 0:
                    break
                take = min(free, need)
                relief[item] = relief.get(item, 0) + take
                need -= take

    if relief:
        merged = {item: qty for _, item, qty in sales}
        for item, extra in relief.items():
            merged[item] = merged.get(item, 0) + extra
        sales = [(game.sell_revenue(item, market_inv.get(item, game.MARKET_I0), qty),
                  item, qty) for item, qty in merged.items()]

    sales.sort(reverse=True)
    # Relief orders raise almost no cash by construction, so ranking by revenue
    # would drop them at the max_sell_orders cut and the shed would stay jammed.
    # Guarantee them a slot; fill the rest with the most valuable sales.
    chosen = [s for s in sales if s[1] in relief][:tun.max_sell_orders]
    for s in sales:
        if len(chosen) >= tun.max_sell_orders:
            break
        if s[1] not in relief:
            chosen.append(s)

    sale_proceeds = 0.0
    for revenue, item, qty in chosen:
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
            while have < target and len(orders) < core_order_cap:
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
    # NOTE: do NOT "fix" this by clamping the quantity to what we can afford.
    # An over-sized BUY_PRODUCT is not wasted: the engine commits unit by unit
    # and only aborts THAT order at the first unaffordable unit, so it
    # partial-fills. Verified empirically - with 200 coins and wheat at ~25,
    # ordering 8 and ordering 80 both acquire exactly 7 units. A clamp changes
    # nothing except adding a code path. The gap between requested and executed
    # wheat is a cash problem, not an order-sizing problem.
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
        while have < target and len(orders) < core_order_cap:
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
        if cash >= cost + tun.land_reserve + feed_cushion and len(orders) < core_order_cap:
            orders.append(["BUY_LAND"])
            cash -= cost

    # 5. Animals, per the plan - but never at the cost of the feed cushion.
    targets = _animal_targets(day, days_left, tun, obs)
    for name, target in targets.items():
        if len(orders) >= core_order_cap:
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
    if free_tiles > 0 and len(orders) < core_order_cap:
        wheat_target = math.ceil(
            (n_animals + sum(targets.values())) / 2
            * feed_rate * tun.wheat_tiles_per_animal)
        wheat_deficit = max(0, wheat_target - scan.wheat_plants)
        crop = (_planned_crop_choice(obs, scan, day, last_day,
                                     cash - reserve, tun)
                if tun.crop_plan else
                pick_crop(obs, day, last_day, cash - reserve,
                          wheat_deficit, tun))
        if crop is not None:
            have = private.get("seeds", {}).get(crop, 0)
            if tun.crop_plan:
                live = sum(1 for _, tile in scan.plants
                           if tile.get("crop") == crop)
                target = (crop_targets(day, tun, obs) or {}).get(crop, 0)
                want = max(0, min(free_tiles, 12, target - live - have))
            else:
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
    wheat_on_hand = sellable_shed.get("WHEAT", 0)
    reserve_wheat = reserves.get("WHEAT", 0)
    maker_has_room = (tun.market_maker_allow_excess
                      or wheat_on_hand <= reserve_wheat)
    if maker_entry and len(orders) < MAX_MARKET_ORDERS and maker_has_room:
        demand = maker_demand
        opponent = obs["farms"][1 - obs["player"]]
        opponent_flow = visible_harvestable_wheat(opponent)
        if demand > 0 and opponent_flow <= demand * tun.market_maker_opponent_flow_cap:
            pending_wheat = sum(
                int(order[2]) for order in orders
                if order[:2] == ["BUY_PRODUCT", "WHEAT"]
            )
            pending_cost = pending_wheat * obs["market"].get(
                "prices", {}).get("WHEAT", game.MARKET_PARAMS["WHEAT"]["base"])
            trade_budget = max(0.0, cash - reserve - pending_cost) * tun.market_maker_fraction
            exit_floor = max(1, int(game.MARKET_PARAMS["WHEAT"]["base"]
                                    * tun.sell_floor_fraction))
            excess = max(0, wheat_on_hand - reserve_wheat)
            inventory_room = max(0, tun.market_maker_inventory_cap - excess)
            max_units = min(tun.market_maker_max_units, inventory_room)
            qty, expected_profit = optimal_town_carry(
                "WHEAT", market_inv.get("WHEAT", game.MARKET_I0), demand,
                trade_budget, max_units, exit_floor)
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
                          obs.get("day", 0), obs.get("hour", 0), last_day,
                          player=obs.get("player", 0))
    market = build_market_orders(
        obs, scan, units, board_size, last_day, tun, unit_actions,
        int(config.get("shedCapacity", 100) or 100))

    return {
        "farmer": unit_actions[0] if unit_actions else ["PASS"],
        "hands": unit_actions[1:],
        "market": market,
    }





