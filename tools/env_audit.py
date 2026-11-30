"""Differential audit of our game model against the shipped environment.

The competition environment is patched mid-season. `tests/test_game.py` pins the
static tables, but the tables are not where the drift has hurt us: between
1.32.2 and 1.32.6 Kaggle deleted the town-center demand schedule, halved the
town-center tick rate, started drawing shops with replacement, and made market
BUY orders obey the shed cap. None of that touches a constant we pinned, so the
suite stayed green while the strategy reasoned from a stale world model.

This tool checks the *behavioural* model, not just the tables:

    python tools/env_audit.py            # all sections
    python tools/env_audit.py --section town
    python tools/env_audit.py --games 2  # more episodes for the runtime probes

Sections:
  version  installed package vs the env module our agent was written against
  town     our town_drain_per_day() vs ground truth from a no-trade episode
  buys     market BUY orders rejected by the shed cap (new in 1.32.4)
  tiles    LOCKED-tile no-ops for movement and shed ops (relaxed in 1.32.3/5)
"""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    from kaggle_environments import make
    from kaggle_environments.envs.kaggriculture import kaggriculture as env_src

import kaggle_environments  # noqa: E402

from agent import game  # noqa: E402
from agent import strategy  # noqa: E402
from main import agent as our_agent  # noqa: E402

# The environment revision this repo's model was last audited against. Bump it
# only together with a re-read of the source, never to silence the check.
AUDITED_AGAINST = "1.32.6"

FAILURES: list = []


def check(ok, label, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}" + (f"   {detail}" if detail else ""))
    if not ok:
        FAILURES.append(label)
    return ok


# ---------------------------------------------------------------------------


def section_version():
    print("\n== version ==")
    installed = getattr(kaggle_environments, "__version__", None)
    if installed is None:
        try:
            from importlib.metadata import version as _v
            installed = _v("kaggle-environments")
        except Exception:
            installed = "unknown"
    check(installed == AUDITED_AGAINST,
          f"kaggle-environments {installed} == audited {AUDITED_AGAINST}",
          "" if installed == AUDITED_AGAINST else
          "re-read the env source and re-run the audit before trusting any tuning")

    # Constants the env dropped or added are the ones that bit us; a stale
    # mirror in agent/game.py is worse than no mirror at all.
    check(not hasattr(env_src, "TOWN_CENTER_DEMAND_SCHEDULE"),
          "env has no TOWN_CENTER_DEMAND_SCHEDULE (flat town-center demand)",
          "env reintroduced a schedule - our flat model is now wrong"
          if hasattr(env_src, "TOWN_CENTER_DEMAND_SCHEDULE") else "")
    check(getattr(env_src, "MAX_SHOP_INSTANCES", None) == game.MAX_SHOP_INSTANCES,
          f"MAX_SHOP_INSTANCES {getattr(env_src, 'MAX_SHOP_INSTANCES', None)}")

    spec = env_src.json.load(open(os.path.join(os.path.dirname(env_src.__file__),
                                               "kaggriculture.json"), encoding="utf-8"))
    defaults = {k: v.get("default") for k, v in spec["configuration"].items()
                if isinstance(v, dict)}
    expected = {"turnsPerDay": 24, "shedCapacity": 100, "townShopSellInterval": 4,
                "townCenterSellInterval": 24, "townShopUnlockInterval": 3,
                "startingMoney": 3000, "boardSize": 10, "maxMarketOrdersPerTurn": 10,
                "farmHandCostMult": 1}
    for k, want in expected.items():
        check(defaults.get(k) == want, f"config default {k} = {want}",
              f"env says {defaults.get(k)}")


def section_town(seeds):
    """Ground truth: a PASS-only episode moves market inventory by town demand alone."""
    print("\n== town demand ==")
    worst = 0.0
    for seed in seeds:
        env = make("kaggriculture", configuration={"episodeSteps": 720, "seed": seed},
                   debug=False)
        env.run(["pass", "pass"])
        steps = env.steps

        actual = defaultdict(lambda: defaultdict(int))
        shops_by_day = {}
        for si in range(len(steps) - 1):
            inv0 = steps[si][0]["observation"]["market"]["inventory"]
            inv1 = steps[si + 1][0]["observation"]["market"]["inventory"]
            for it in game.PRODUCTS:
                actual[si // 24][it] += inv0[it] - inv1[it]
        for si in range(0, len(steps), 24):
            shops_by_day[si // 24] = list(
                steps[si][0]["observation"]["town"]["unlocked_shops"])

        bad = 0
        cells = 0
        for day, per_item in actual.items():
            obs = {"town": {"unlocked_shops": shops_by_day.get(day, [])}, "day": day}
            for it in game.PRODUCTS:
                cells += 1
                if abs(per_item[it] - strategy.town_drain_per_day(obs, it)) > 1e-6:
                    bad += 1
        check(bad == 0, f"seed {seed}: town_drain_per_day matches all {cells} day x item cells",
              f"{bad} mismatched")

        # Duplicate shops must each consume; a set() anywhere would hide this.
        final = shops_by_day[max(shops_by_day)]
        dupes = len(final) - len(set(final))
        print(f"        shops: {len(final)} instances, {len(set(final))} distinct"
              f"{f', {dupes} duplicated' if dupes else ''}")

        for it in game.PRODUCTS:
            a = sum(actual[d][it] for d in actual)
            m = sum(strategy.town_drain_per_day(
                {"town": {"unlocked_shops": shops_by_day.get(d, [])}, "day": d}, it)
                for d in sorted(shops_by_day) if d < 30)
            if a:
                worst = max(worst, abs(m - a) / a)
    check(worst < 0.01, f"whole-game drain error under 1% (worst {worst:.0%})")


def section_buys(games, seed0):
    """1.32.4 made BUY_PRODUCT / BUY_ANIMAL fail when the shed is full."""
    print("\n== market buys vs shed cap ==")
    stats = defaultdict(int)
    real_commit = env_src._commit_unit

    def spy(op, item, price, farm, private, market, shed_capacity=100):
        occupancy = sum(private["shed"].values())
        ok = real_commit(op, item, price, farm, private, market, shed_capacity)
        if op in ("BUY_PRODUCT", "BUY_ANIMAL"):
            stats[f"{op}:attempt"] += 1
            if ok:
                stats[f"{op}:ok"] += 1
            elif occupancy >= shed_capacity:
                stats[f"{op}:blocked_by_shed"] += 1
            elif farm["money"] < price:
                stats[f"{op}:blocked_by_money"] += 1
            else:
                stats[f"{op}:blocked_other"] += 1
        return ok

    env_src._commit_unit = spy
    try:
        for i in range(games):
            env = make("kaggriculture",
                       configuration={"episodeSteps": 720, "seed": seed0 + i},
                       debug=False)
            env.run([our_agent, our_agent])
    finally:
        env_src._commit_unit = real_commit

    for op in ("BUY_PRODUCT", "BUY_ANIMAL"):
        att = stats[f"{op}:attempt"]
        if not att:
            continue
        shed = stats[f"{op}:blocked_by_shed"]
        print(f"  {op}: {att} unit attempts over {games} game(s) x2 seats -> "
              f"{stats[f'{op}:ok']} filled, {shed} blocked by shed cap, "
              f"{stats[f'{op}:blocked_by_money']} by money")
        # Sells are queued ahead of buys, so they free shed room before the buy
        # runs and the cap almost never bites. Measured at 0.2% of BUY_PRODUCT
        # units; 1% is a regression, not the baseline.
        check(shed / att < 0.01, f"{op} rarely blocked by a full shed",
              f"{shed} units lost ({shed / att:.1%} of attempts)")


def section_tiles(games, seed0):
    """Movement onto LOCKED is legal since 1.32.3; shed ops from locked
    shed-access tiles since 1.32.5. Both used to be silent no-ops."""
    print("\n== locked tiles ==")
    stats = defaultdict(int)
    real_apply = env_src._apply_unit_action

    def spy(farm, private, idx, action, board_size, day, turns_per_day,
            shed_capacity=100):
        pos = env_src._farmer_position(farm, idx)
        if isinstance(action, list) and action and pos is not None:
            tile = farm["tiles"][pos[1]][pos[0]]
            op = action[0]
            if tile == "LOCKED":
                stats["on_locked"] += 1
                if op in ("DROP", "PICKUP", "PLACE"):
                    stats["shed_op_from_locked"] += 1
                elif op in env_src.FARMER_MOVES:
                    stats["move_from_locked"] += 1
            if op in env_src.FARMER_MOVES:
                dx, dy = env_src.FARMER_MOVES[op]
                nx, ny = pos[0] + dx, pos[1] + dy
                if 0 <= nx < board_size and 0 <= ny < board_size:
                    stats["moves"] += 1
                    if farm["tiles"][ny][nx] == "LOCKED":
                        stats["moves_into_locked"] += 1
        return real_apply(farm, private, idx, action, board_size, day,
                          turns_per_day, shed_capacity)

    env_src._apply_unit_action = spy
    try:
        for i in range(games):
            env = make("kaggriculture",
                       configuration={"episodeSteps": 720, "seed": seed0 + i},
                       debug=False)
            env.run([our_agent, our_agent])
    finally:
        env_src._apply_unit_action = real_apply

    moves = stats["moves"] or 1
    print(f"  moves {stats['moves']}, into locked tiles {stats['moves_into_locked']} "
          f"({stats['moves_into_locked'] / moves:.1%}) - legal since 1.32.3")
    print(f"  unit-turns standing on a locked tile: {stats['on_locked']} "
          f"(shed ops from there: {stats['shed_op_from_locked']}) - legal since 1.32.5")


def section_noops(games, seed0):
    """Actions the engine silently ignores.

    Every op in this environment fails as a no-op, never an error, so a wrong
    belief about the rules shows up only as a wasted unit-turn. Counting them
    is the cheapest whole-agent check that our model matches the engine.
    """
    print("\n== silently ignored unit actions ==")
    import copy as _copy

    attempted = defaultdict(int)
    noop = defaultdict(int)
    real_apply = env_src._apply_unit_action

    def spy(farm, private, idx, action, board_size, day, turns_per_day,
            shed_capacity=100):
        op = action[0] if isinstance(action, list) and action else None
        pos = env_src._farmer_position(farm, idx)
        if op in (None, "PASS") or pos is None:
            return real_apply(farm, private, idx, action, board_size, day,
                              turns_per_day, shed_capacity)
        inv = env_src._farmer_inventory(private, idx)
        before = (_copy.deepcopy(farm["tiles"]), _copy.deepcopy(inv),
                  _copy.deepcopy(private["shed"]), _copy.deepcopy(private["seeds"]),
                  list(pos))
        out = real_apply(farm, private, idx, action, board_size, day,
                         turns_per_day, shed_capacity)
        after = (farm["tiles"], env_src._farmer_inventory(private, idx),
                 private["shed"], private["seeds"],
                 list(env_src._farmer_position(farm, idx) or pos))
        attempted[op] += 1
        if before == after:
            noop[op] += 1
        return out

    env_src._apply_unit_action = spy
    try:
        for i in range(games):
            env = make("kaggriculture",
                       configuration={"episodeSteps": 720, "seed": seed0 + i},
                       debug=False)
            env.run([our_agent, our_agent])
    finally:
        env_src._apply_unit_action = real_apply

    total_att = sum(attempted.values())
    total_noop = sum(noop.values())
    for op in sorted(attempted, key=lambda o: -noop[o]):
        att, bad = attempted[op], noop[op]
        flag = "  <-- " if bad and bad / att > 0.02 else ""
        print(f"  {op:<20} {att:>7} attempted  {bad:>7} ignored "
              f"({bad / att:>5.1%}){flag}")
    print(f"  {'TOTAL':<20} {total_att:>7} attempted  {total_noop:>7} ignored "
          f"({total_noop / max(1, total_att):.1%})")
    check(total_noop / max(1, total_att) < 0.02,
          "under 2% of non-PASS unit actions are silently ignored",
          f"{total_noop / max(1, total_att):.1%}")


def section_market(games, seed0):
    """Requested vs executed market volume, and pressure on the 10-order cap.

    Order quantities we *ask* for are not what we get: the engine truncates the
    queue at maxMarketOrdersPerTurn and commits each order unit by unit, aborting
    that order at the first unit it cannot fill. Reading requested quantities as
    executed is exactly the mistake that produced the wrong wheat conclusion in
    NOTES 18, so measure the gap rather than assuming it away.
    """
    print("\n== market orders: requested vs executed ==")
    requested = defaultdict(int)
    executed = defaultdict(int)
    turns = dropped_orders = capped_turns = 0
    real_commit = env_src._commit_unit

    def spy(op, item, price, farm, private, market, shed_capacity=100):
        ok = real_commit(op, item, price, farm, private, market, shed_capacity)
        if ok:
            executed[op] += 1
        return ok

    real_process = env_src._process_market

    def spy_process(state, env):
        nonlocal turns, dropped_orders, capped_turns
        cap = max(1, int(env_src.get(env.configuration, "maxMarketOrdersPerTurn", 10)))
        for s in state:
            action = s.action if isinstance(s.action, dict) else {}
            q = action.get("market") or []
            if not isinstance(q, list):
                continue
            turns += 1
            if len(q) >= cap:
                capped_turns += 1
            if len(q) > cap:
                dropped_orders += len(q) - cap
            for o in q[:cap]:
                st = env_src._parse_order(o)
                if st:
                    requested[st["type"]] += st.get("remaining", 1)
        return real_process(state, env)

    env_src._commit_unit = spy
    env_src._process_market = spy_process
    try:
        for i in range(games):
            env = make("kaggriculture",
                       configuration={"episodeSteps": 720, "seed": seed0 + i},
                       debug=False)
            env.run([our_agent, our_agent])
    finally:
        env_src._commit_unit = real_commit
        env_src._process_market = real_process

    for op in sorted(set(requested) | set(executed)):
        req, ex = requested[op], executed[op]
        if op in ("HIRE", "BUY_LAND"):
            continue  # atomic; no per-unit accounting
        rate = ex / req if req else 1.0
        print(f"  {op:<14} requested {req:>7}  executed {ex:>7}  fill {rate:>6.1%}")
    print(f"  order-queue turns {turns}, at the {10}-order cap on {capped_turns} "
          f"({capped_turns / max(1, turns):.1%}), orders dropped past the cap: "
          f"{dropped_orders}")
    check(dropped_orders == 0, "no market order is dropped past the per-turn cap",
          f"{dropped_orders} dropped")
    sell_rate = executed["SELL"] / max(1, requested["SELL"])
    check(sell_rate > 0.95, "SELL orders fill above 95%", f"{sell_rate:.1%}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--section", default="all",
                   choices=["all", "version", "town", "buys", "tiles", "noops",
                            "market"])
    p.add_argument("--games", type=int, default=1)
    p.add_argument("--seed", type=int, default=4242)
    a = p.parse_args()

    if a.section in ("all", "version"):
        section_version()
    if a.section in ("all", "town"):
        section_town([a.seed, a.seed + 1000])
    if a.section in ("all", "buys"):
        section_buys(a.games, a.seed)
    if a.section in ("all", "tiles"):
        section_tiles(a.games, a.seed)
    if a.section in ("all", "noops"):
        section_noops(a.games, a.seed)
    if a.section in ("all", "market"):
        section_market(a.games, a.seed)

    print("\n" + "=" * 64)
    if FAILURES:
        print(f"{len(FAILURES)} check(s) FAILED:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
