# Kaggriculture — Rules & Mechanics Reference

Source: https://www.kaggle.com/competitions/kaggriculture/overview (captured 2026-07-31)

Turn-based farming simulation. Two players, separate farms, 30 in-game days
(720 turns, 24 turns/day). **Winner = most coins in the bank at the end.**
Unsold inventory does *not* count.

## Timeline

| Date | Event |
|---|---|
| 2026-07-29 | Start |
| 2026-09-23 | Entry deadline (must accept rules) + team merger deadline |
| 2026-09-30 | Final submission deadline |
| 2026-10-01 → ~10-15 | Games continue; Bradley-Terry tournament → final LB |

Prizes: $5,000 each for places 1–10 ($50,000 total).

## Evaluation

- 5 submissions/day; only the **latest 2** are active and used for final scoring.
- Skill-rating ladder (Elo-like). Only win/loss/tie matters — coin margin does not.
- Validation episode (self-play) runs on upload; failures are marked Error.
- Final leaderboard from a Bradley-Terry tournament over accumulated episodes.

## Configuration defaults

| Param | Default | Meaning |
|---|---|---|
| `episodeSteps` | 720 | total turns (24 × 30) |
| `boardSize` | 10 | each farm is 10×10 = four 5×5 quadrants |
| `startingMoney` | 3000 | |
| `maxMarketOrdersPerTurn` | 10 | extras silently dropped |
| `turnsPerDay` | 24 | |
| `shedCapacity` | 100 | non-seed items; overflow discarded |
| `weedSpawnChance` | 0.005 | per empty tile per end-of-day |
| `townShopUnlockInterval` | 3 | days between shop unlocks |
| `townShopSellInterval` | 4 | turns between shop consumption ticks |
| `townCenterSellInterval` | 24 | turns between town-center consumption |
| `seed` | null | deterministic episodes; stripped from observations |

## Object types

| Type | Yield | Seed cost | Base price | 1st yield | Max yield day | Subsequent | Max yield | Action cost | Max yield/tile/day |
|---|---|---|---|---|---|---|---|---|---|
| Wheat | one-time | 10 | 25 | 2d | 4d | — | 6 | 1 | 1.5 |
| Carrot | one-time | 20 | 35 | 2d | 3d | — | 4 | 1 | 1.333 |
| Tomato | ongoing | 50 | 60 | 8d | — | every day | 4 | 1 | 4 |
| Strawberry | ongoing | 100 | 120 | 10d | — | every other day | 4 | 1 | 2 |
| Melon | one-time | 80 | 250 | 10d | 12d | — | 6 | 1 | 0.5 |
| Goose/Egg | ongoing | 300 | 50 | 4d | — | every day | 4 | 1 + 1 (coop) | 2 |
| Cow/Milk | ongoing | 400 | 160 | 8d | — | every 2 days | 6 | 1 + 1 (pasture) | 1 |
| Sheep/Wool | ongoing | 500 | 200 | 6d | — | every 3 days | 6 | 1 + 1 (pasture) | 0.67 |
| Fertilizer | — | 100 | — | | | | | 1 | |

- Plants must be **watered every day**; 2 consecutive unwatered days → WEED.
- Animals must be **fed wheat every day**; 2 consecutive unfed days → escape (unrecoverable).
- Wheat can be bought at market price via `BUY_PRODUCT`.

## Actions

One action per farmer/hand per turn. Farmers and hands may share a tile.

**Movement:** `NORTH` `SOUTH` `EAST` `WEST` (one cell). Moving onto a `LOCKED` tile is
allowed (since 1.32.3) — only *tile operations* refuse locked ground, so plain Manhattan
pathing is correct.

**Shed** (must be orthogonally adjacent):
- `PICKUP <item> [n]` — move up to n from shed into active unit's inventory.
  Seeds are a separate slot and are never picked up; `PLANT` consumes them directly.
- `DROP` — dump entire inventory into shed. Overflow past `shedCapacity` discarded.

`DROP`, `PICKUP` and `PLACE` resolve **before** the locked-tile guard (since 1.32.5), so
they work from any of the four shed-access tiles even while that quadrant is still
locked. This matters: hands spawn on whichever shed-access tile is least crowded
regardless of lock state, so three of the four spawn points start locked.

**Plants:**
- `PLANT <crop>` — uses a purchased seed. If more units PLANT than you have seeds
  in a turn, **none** are planted.
- `WATER` — once per day; repeats are no-ops.
- `HARVEST` — yields ≥1 unit into inventory; one-time crops are removed from the map.
- `FERTILIZE` — doubles the per-day yield bonus for the next 3 days. Only applies on
  days the plant is *also* watered.

**Animals:**
- `PLACE <item> [n]` — on a matching unoccupied structure places one animal
  (GOOSE→coop, SHEEP/COW→pasture; `n` ignored). Adjacent to shed instead moves up to
  n items from inventory into shed.
- `FEED` (wheat, once/day), `HARVEST`, `COLLECT_FERTILIZER` (1/animal/day),
  `CARE` (once/day).

**Terrain:** `BUILD_COOP`, `BUILD_PASTURE`, `DIG` (remove plant/weed/structure).

**Other:** `PASS`.

## Market actions

Up to `maxMarketOrdersPerTurn` (10) per turn, ordered; extras dropped. Processed
one unit at a time, concurrently across both players.

- `BUY_SEED <crop> <n>` — seeds go to a separate slot, so the shed cap does not apply
- `BUY_ANIMAL <animal> <n>` — lands in the shed; **fails while the shed is full**
- `BUY_PRODUCT <WHEAT|FERTILIZER> <n>` — only these two are buyable; also lands in the
  shed and **fails while the shed is full** (since 1.32.4 — buys used to bypass the cap)
- `SELL <item> <n>`
- `HIRE` — a farm hand for the current day
- `BUY_LAND` — unlock a 5×5 quadrant. Costs $1k, $2k, $4k.

### Hiring
Cost = `farmHandCostMult * fib(n)` where n = hires already made today
(fib: 1, 1, 2, 3, 5, 8, 13, 21, …). Resets each day. Hands spawn adjacent to the
shed (NWSE preference), drop inventory and vanish at end of day.

## Yields

**One-time crops (wheat, carrot, melon):** starting at `ceil(max_yield_day / 2)`,
each day the plant is watered during the bonus window adds +1 to total harvestable
yield (+2 if fertilized).

**Ongoing crops (tomato, strawberry):** base 1 per scheduled production; 2 if
fertilized *and* watered that day.

**Decay:** past max lifespan, available yield drops by 1 every other turn until 0,
then the tile becomes a weed. One-time crops hit max lifespan one day after
`max_yield_day`. Ongoing crops start decay one day after cumulative production
count reaches `max_yield`.

**Animal CARE:** at end of day, if fed AND cared → `pending_care_bonus += 1`
(the competition overview said +2; the source and the official README both say
+1). On a scheduled production day, if fed, the whole bank is added to base
yield 1 and resets.

If unfed on the production day, **the base 1 unit is still produced** — only
the banked bonus is forfeited, and the bank resets. An earlier version of this
file claimed no yield at all; that was wrong. Feeding protects the *bonus* and
prevents escape, not the base unit.

## Town demand

A new shop unlocks every `townShopUnlockInterval` (3) days and is permanent. Shops are
drawn **with replacement** from all eight, so the same shop can unlock repeatedly and
each copy consumes independently; only the total is capped, at `MAX_SHOP_INSTANCES` (8).
Never de-duplicate `obs["town"]["unlocked_shops"]`. Each shop *instance* consumes one of
every product it demands every `townShopSellInterval` (4) turns → 6/day. Single-product
shops consume 2×.

The town center consumes one of every product (excl. fertilizer) every
`townCenterSellInterval` (24) turns — a flat 1/day for the whole season.

> Changed in kaggle-environments **1.32.6** (2026-08-07, "Kaggriculture town rebalance").
> Before it, the center ticked every 12 turns and scaled 2× after day 10 and 4× after
> day 20, and shops were drawn without replacement. Late-game town support is now **8×
> smaller** than the old model. Total per-game town demand fell to 21% of the old model
> on melon and 61% on strawberry.

| Shop | Demands |
|---|---|
| Bakery | eggs, wheat |
| Pizza Shop | milk, tomatoes, wheat |
| Brunch Spot | eggs, wheat, strawberries |
| Yarn Store | wool (2×) |
| Ice Cream Shop | strawberries, milk, wheat |
| Pet Cafe | carrots (2×) |
| Smoothie Shop | strawberries, milk |
| Farmers Market | wheat, carrots, tomatoes, strawberries |

## Market price function

Every product (and fertilizer) starts at market inventory `I0 = 10,000`.

```
price(inv) = base + sign · amp · f(|inv − I0|)
  sign = +1 if inv < I0 (scarcity → price up)
  sign = −1 if inv > I0 (glut → price down)
  amp  = target · base / f(T)
  f ∈ { linear, sq, sqrt, log, log10 }    # log uses ln(1+x)
```

Floored at $1, rounded to nearest dollar. Sell price is quoted at *pre*-sell
inventory, buy price at *post*-buy inventory (so buy-then-sell nets exactly zero).
Selling at the $1 floor does not add to market inventory.

| Resource | Base | T | Below f | Below tgt | Above f | Above tgt | P(I0−T) | P(I0+T) | P(I0+2T) |
|---|---|---|---|---|---|---|---|---|---|
| Wheat | 25 | 400 | sqrt | 0.80 | log | 0.20 | $45 | $20 | $19 |
| Carrot | 35 | 450 | log | 0.20 | sqrt | 0.70 | $42 | $10 | $1 |
| Tomato | 60 | 200 | linear | 0.40 | sqrt | 0.60 | $84 | $24 | $9 |
| Strawberry | 120 | 100 | sqrt | 0.70 | linear | 1.60 | $204 | $1 | $1 |
| Melon | 250 | 300 | log | 0.20 | sq | 3.60 | $300 | $1 | $1 |
| Egg | 50 | 332 | linear | 0.40 | log | 0.20 | $70 | $40 | $39 |
| Milk | 160 | 122 | sqrt | 0.60 | linear | 1.60 | $256 | $1 | $1 |
| Wool | 200 | 105 | log | 0.20 | sq | 3.20 | $240 | $1 | $1 |
| Fertilizer | 100 | 200 | linear | 0.40 | linear | 0.40 | $140 | $60 | $20 |

**Strategic reading:** wheat panics on scarcity but absorbs gluts; carrot is the
opposite. Melon barely reacts to scarcity but crashes hard on overproduction; wool
mirrors melon at smaller scale. Premium resources (base > $100: strawberry, melon,
milk, wool) have `above_target > 1` — modest gluts drive them straight to the $1
floor, so **bundling and timing sales matters most for these**.

## Turn processing order

1. Action validation
2. Player actions (simultaneous)
3. Market actions (queue, in order, per player)
4. Town buy actions
5. Update observations
6. Day refresh (if turn boundary): plant/animal condition, reset watered/fed
7. Market refresh
8. Income update
9. Farm update (clear harvested plants, used/sold items, add new plants/animals)

## Observation format

```python
{
  "player": int,           # 0 or 1
  "day":    int,           # 0-indexed
  "hour":   int,           # 0-indexed turn within day
  "farms":  [farm, farm],  # public, indexed by player id
  "market": {"inventory": {...}, "prices": {...}},
  "town":   {"unlocked_shops": ["BAKERY", ...]},
  "private": {
    "shed":        {"WHEAT": int, "GOOSE": int, "FERTILIZER": int, ...},
    "seeds":       {"WHEAT": int, ...},
    "inventories": [farmer_inv, hand_inv, ...],   # [0] is the main farmer
  },
}
```

`farm`:
```python
{
  "money": float,
  "tiles": [[tile, ...], ...],       # tiles[y][x]
  "farmer": [x, y],
  "hands": [[x, y], ...],
  "unlocked_quadrants": ["NW", ...],  # subset of NW/NE/SW/SE
  "hires_today": int,
}
```

`tile` is one of `None` (empty), `"LOCKED"`, a plant dict, `{"kind": "WEED"}`, or
an animal-structure dict:

```python
# plant
{"kind": "PLANT", "crop": "WHEAT"|"CARROT"|"TOMATO"|"STRAWBERRY"|"MELON",
 "planted_day": int, "watered_today": bool, "consecutive_unwatered": int,
 "yield_units": int, "max_lifespan_step": int,   # -1 for ongoing crops
 "fertilized_until_day": int}                    # -1 if none

# animal structure
{"kind": "COOP"|"PASTURE", "animal": "GOOSE"|"COW"|"SHEEP"|None,
 "placed_day": int, "yield_units": int, "fed_today": bool,
 "consecutive_unfed": int, "cared_today": bool,
 "fertilizer_available": bool, "pending_care_bonus": int}
```

## Action response format

```python
{"farmer": ["PLANT", "WHEAT"], "hands": [["WATER"], ...], "market": [["SELL","WHEAT",3]]}
```

## Submission

- `main.py` at the root with an agent function. Multi-file → `tar.gz` with
  `main.py` at root. Files land in `/kaggle_simulations/agent/`.
- Limits: 100 MiB, 5 submissions/day, latest 2 active.
- Resources: 8 GiB disk, 6.5 GiB RAM, 1.6 vCPU.
- Built-in opponents by name: `"pass"`, `"random"`, `"starter"`.
