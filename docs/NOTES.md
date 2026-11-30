# Findings: environment source vs. the overview page

The competition overview and the shipped environment
(`kaggle_environments/envs/kaggriculture/kaggriculture.py`, v1.32.2) disagree in
several places. **The source wins.** `tests/test_game.py` pins our constants to
it so a mid-competition patch fails loudly.

## Corrections to the published description

| Topic | Overview says | Source actually does |
|---|---|---|
| Land purchase | "buy neighboring quadrants" | Fixed order `NE → SW → SE` (`LAND_ORDER`). You do **not** choose which. |
| Smoothie Shop | strawberries, milk | `["STRAWBERRY", "MILK"]` — matches; the earlier scrape misread it |
| `CARE` bonus | `pending_care_bonus += 2` | `+= 1` per fed+cared day (`_daily_refresh_animals`) |
| Fertilizer availability | "collecting consumes that day's stock" | `fertilizer_available = True` set **unconditionally** for every surviving animal at end of day — no CARE or feeding required |
| Fertilizer sellability | not stated | `FERTILIZER` is in `PRODUCTS`, so `SELL FERTILIZER n` works at base $100 |
| New plant watering | not mentioned | `_new_plant` sets `consecutive_unwatered = 1`. **A crop must be watered on the day it is planted or it becomes a weed that same evening.** |
| One-time crop start yield | not mentioned | `yield_units` starts at **1**, so wheat/carrot/melon are worth 1 unit even with zero bonus watering |
| Ongoing `max_yield_day` | "NA" | Tomato 8, strawberry 10 (equal to `first_yield_day`) |
| `DIG` on animals | "remove a goose coop / pasture" | Refuses if an animal is placed — you cannot dig out an occupied structure |
| Water bonus window | "half of max_yield_day rounded up" | `(max_yield_day + 1) // 2` — same thing, but pinned exactly |
| Fertilizer duration | "next 3 days" | `fertilized_until_day = day + 2`, i.e. day, day+1, day+2 |

## Mechanics worth exploiting

### 1. Labor is nearly free — this is the biggest lever

`farmHandCostMult = 1` and hire #n costs `fib(n)` (1, 1, 2, 3, 5, 8, 13, 21, …),
resetting every day. Cumulative cost for a full day:

| Hands | Cost |
|---|---|
| 4 | 7 |
| 8 | 54 |
| 12 | 376 |
| 15 | 1,596 |
| 20 | 17,710 |

Twelve hands for a day costs less than four wheat harvests are worth. Each hand
gets an action every turn, so 12 hands = 312 actions/day vs. the farmer's 24.
**Action throughput, not cash, is the binding constraint early.** Past ~15 hands
the fib curve bites hard, so that is roughly the practical ceiling.

### 2. Watering can be skipped on non-bonus days

A plant only dies after **two consecutive** unwatered days, and watering only adds
yield inside `[(max_yield_day+1)//2, max_yield_day]`. So for wheat (window 2–4):

```
day 0  PLANT + WATER   (mandatory: new plants start at consecutive_unwatered=1)
day 1  skip            (consecutive_unwatered -> 1, safe)
day 2  WATER  (+1)
day 3  WATER  (+1)
day 4  WATER  (+1), HARVEST -> 4 units
```

6 actions for 4 wheat. Carrot (window 2–3) is 5 actions for 3 carrots on a 3-day
cycle. `plant_needs_water()` in `agent/strategy.py` encodes this.

### 3. The market is shared and it is the real opponent

Both players sell into one inventory pool. Our agent scores ~41k against
`starter`/`random` but only ~17–20k in self-play — **the entire difference is
price collapse from two agents dumping produce.** Ladder opponents will be
competent, so tune against self-play, never against `starter`.

Premium goods (`above_target > 1`: strawberry, melon, milk, wool) fall to the $1
floor on modest gluts:

- Melon: `amp = 3.6·250/300² = 0.01`, so `price = 250 − 0.01·excess²`. Selling 150
  melons drops the price from $250 to $25. ~50 units still fetches ~$225.
- Wheat and egg are the opposite — `above_func = log`, so they barely move under a
  glut ($25 → $19 at 2T). They are the reliable dumping ground.

Corollary: **wheat and eggs absorb volume; melon/strawberry/milk/wool need
metered, timed sales.** `game.units_above_price()` sizes orders against this.

### 4. Town demand is free price support

> **Superseded in part by §35** — the town-center half of this was rebalanced
> away on 2026-08-07. Corrected numbers below; the shop half is unchanged.

Shops drain market inventory for nothing, pushing prices *up*. A shop unlocks
every 3 days (random, permanent, **drawn with replacement** so duplicates are
normal and capped at 8 instances), each instance consuming 1 of every product it
demands every 4 turns = 6/day; single-product shops (Yarn Store, Pet Cafe)
consume 2×. The town center takes 1 of everything every **24** turns — a flat
1/day, no day-based escalation. Watch `obs["town"]["unlocked_shops"]` and lean
production toward whatever is being drained — that is where prices hold up.

### 5. Geometry

The shed sits at the board centre. Only **one** shed-access tile, `(4, 4)`, is in
the starting NW quadrant, and that is where the farmer and every hired hand
spawns each morning. The far corner `(0, 0)` is 8 moves away — a third of a
hand's daily action budget. Plant near `(4, 4)` first; the current agent sorts
free tiles by distance from spawn.

### 6. Free money detail

`BUY_PRODUCT` is quoted at *post-buy* inventory and `SELL` at *pre-sell*, so a
buy/sell round trip nets exactly zero. No arbitrage there. Also, selling at the
$1 floor does **not** add to market supply, so the floor stays responsive.

### 7. Spread the end-of-season liquidation over ~5 days

Unsold stock scores zero, so everything must be sold by the final turn — but
dumping it all at once craters the price, badly. Sweeping `liquidation_days`
(days before the end at which the sell-price floor starts ramping toward $1),
head-to-head against a 3-day ramp, 8 games each:

| `liquidation_days` | W-L-T | mean margin |
|---|---|---|
| 0 (dump on last day only) | 0-8-0 | −3,301 |
| 1 | 0-8-0 | −2,804 |
| 2 | 0-8-0 | −3,116 |
| 3 (was default) | 4-3-1 | +106 |
| 4 | 8-0-0 | +3,372 |
| 5 | 8-0-0 | **+3,706** |
| 6 | 8-0-0 | +3,293 |
| 8 | 8-0-0 | +2,577 |
| 10 | 8-0-0 | +1,935 |
| 14 | 7-1-0 | +1,329 |

Optimum plateaus at 4–6; default is now 5. The 3-vs-3 row is default-vs-default,
so **±few hundred coins is the noise floor** — ignore differences that small.

### 8. Animals: a few geese, not a herd

A cared-for goose yields 2 eggs/day (CARE banks +1 on every fed+cared day, paid
on the next production) plus 1 free fertilizer/day (unconditional), against a
300 one-off cost and 1 wheat/day feed. Eggs (`log` glut curve) and fertilizer
(`linear` 0.4) both absorb volume gracefully — the perfect animal products.

But the sweep results are emphatic that scale kills it:

| animal_plan (vs then-default) | margin |
|---|---|
| none | −8.3k to −10.4k |
| 1→2 geese | +1.3k vs 2→4 |
| **2→4 geese (current default)** | — |
| 3→6 geese | −1.6k vs 2→4 |
| 4→8 geese | −11.4k |
| 6 geese from day 0 | −13.6k (early cash strangulation) |
| goose-heavy or +cows plans | −15k to −20k |

Each marginal animal costs ~4 actions/day (feed, care, collect, harvest) plus
feed logistics, and pushes egg/fertilizer supply toward the price cliff. The
optimum is shallow between 1→2 and 2→4; 2→4 is kept as the robust middle.

**The failure mode that cost the most during development:** buying
animals/seeds/land while cash-poor, then being unable to afford emergency feed
wheat — animals escape (300+ coins each) and get re-bought in a churn loop. Two
fixes: SELL orders go *first* in the market queue (the queue is processed in
order, so proceeds fund same-turn buys), and a `feed_cushion` of
`n_animals × 30 × feed_reserve_days` coins that discretionary buys may never
invade.

### 9. Mirror-sweep caveat

Sweeping *sell-timing* knobs (liquidation window, sell floors) against the
default produces positive margins for nearly every deviation. That is not
because every value is better: identical agents dump on the same turns and
crash prices for each other, so any desync wins. Read those margins as
deviation value; only knobs that also win decisively (e.g. sell floor 0.8 at
88%) are worth adopting.

### 10. Gauntlet baseline (v2, 2026-07-31)

`tools/gauntlet.py` fixes the mirror pathology in §9 by scoring against a pool of
structurally different economies. Baseline for the submitted v2, 4 games each:

| opponent | W-L | mean margin |
|---|---|---|
| `starter` | 4-0 | +56,508 |
| v1-crop-only | 4-0 | +12,324 |
| v2-no-animals | 4-0 | +8,461 |
| v2-goose-heavy | 4-0 | +12,108 |
| v2-with-cows | 4-0 | +9,513 |
| v2-lean-labor | 4-0 | +19,820 |
| v2-hoarder | 3-1 | +1,368 |
| **v2-dumper** | **2-2** | **+565** |
| **TOTAL** | **29-3 (91%)** | **+15,083** |

**The dumper matchup is the real weakness and the most actionable finding so
far.** An opponent that sells everything at a 0.35 floor with a 12-day
liquidation ramp is a coin-flip against us. The reason is structural: our price
discipline assumes prices recover if we wait, but against a permanent dumper
they never do — inventory stays high, and holding just means selling later at
the same crashed price while forfeiting the early sales. Our sell policy is
*static* (fixed fractions of base) when it should be *reactive* (a function of
observed market inventory trend and the opponent's visible production).

Note the pool is a fixed benchmark — don't reorder or edit entries casually or
these numbers stop being comparable.

### 11. Ladder intelligence (submission 55146892, first 15 episodes, 2026-07-31)

Record 7W-8L, rating 600 → 652. `tools/replay_stats.py replays` reproduces this.

**The meta is dairy herds.** Six of eight losses were to cow/sheep farms
(4-10 cows, sometimes + sheep): Seok Jeongeum's 10-cow/no-crop farm (55-85k),
Subin An's 8-sheep+9-cow (62k), Addison Howard's 9-cow+31-strawberry (**105k**).
Their money curves are flat to day ~15 then gain 40k+ in the last 10 days.

**Why herds work when my sweeps said they don't:** town demand. Three shops
drain milk 6/day each plus the town center — 12-20 milk/day consumed for free
once shops unlock, absorbing an entire herd's output so the price never
crashes. My sweeps punished herds because `projected_supply` ignored town
consumption AND my logistics starved the animals. The model is fixed
(`town_drain_per_day`), the sweep conclusion is retracted.

**The herd cliff is real though:** a 28-animal farm (Numari) collapsed to 27k
and a 15-animal+37-strawberry farm to 28k — both lost to us. Past ~12 animals
the feed/action/glut costs win. Target herd: ~8-12 total.

**We also beat monoculturists:** a 36-melon farm crashed its own market (23k).
Our own wheat monoculture (51 tiles in one loss!) was the same disease — caused
by the pre-fix projection making everything else look glutted.

**Own-farm leak:** 24-63 weeds per real game — far worse than local runs.
Hands saturate on plant care and never reach P_DIG_WEED. Herd economies
sidestep this (pastures occupy tiles permanently).

### 12. Tournament results (rounds 2-3, 2026-08-01)

Round 2 — 16 economies, 480 games, full logs in `tournament_r2.txt`:
**cow-strawberry won 54-6 (BT 9.70)**, more than double the #2 (rx-cow-herd,
BT 4.41). The previously-submitted config ranked 11/16. Champion = 2 geese →
8-cow dairy + strawberry-biased planting; promoted to strategy DEFAULTS and
submitted (55149540).

Round 3 — 8 refinements around the champion, 112 games, `tournament_r3.txt`:
the champion held (BT 3.09, 21-7). Every axis move — 6 cows, 10 cows,
strawberry 2.2x, +sheep — lost outright, so it sits on a real local optimum.
One exception: **champ-nogoose** (pure 8-cow dairy, no geese) went 20-8 with
the best mean margin (+6,154) and beat the champion 3-1 head-to-head; BT still
ranks it #2 because it dropped games to the reactive/dumper variants. Submitted
as the second active slot (v3b) via the `variant.py` mechanism so both live
submissions are strong and structurally different.

`main.py` now honors an optional bundle-root `variant.py` with
`OVERRIDES = {...}` applied to DEFAULTS — this is how alternate configs ship
without touching strategy source. `tools/bundle.py` includes it when present.

### 13. The GPT duel campaign (2026-08-02) — v4 hybrid

The user had GPT-5 build a rival agent in `gpt/` (a fork of our v3 codebase,
evolved through a 534-episode league search). Its winner, **travel-4**, beat
our champion **12-0 with a −48k mean margin**. The full catch-up arc, measured
by `tools/duel_gpt.py` (12 games, shared seeds):

| Step | Mean margin |
|---|---|
| Baseline champion | −48,134 |
| + travel-penalty scheduler, final-day hiring, capped-harvest, DROP→SELL | −20,760 |
| + time-budgeted final-day route-home | −20,318 |
| + fertilizer fetch pipeline, feed hardening | −13,252 |
| + P_FERTILIZE priority 45→72, pre-decay harvest window | −11,290 (first win) |
| **hybrid: their base + our grafts** | **+8,459 (12-0)** |

Verified: 9-1 (+9,716) on disjoint seeds; 8-0 (+14,420) vs our pre-hybrid v3;
128,259 bundle smoke vs starter (their report's own smoke: 119,883).

**What actually closed the gap, in order of measured value:**
1. `task_travel_penalty` (score = priority − 4×distance, strict rescue tier).
   Their audit was right: ~70% of our unit slots were movement.
2. Final-day discipline: hire on day 29 (fib cost ≈ 376 vs ~19k recovered),
   time-budgeted route-home (`hour ≥ 18 or dist ≥ 21−hour`), only harvest what
   can still reach the market (`can_liquidate_from`).
3. The fertilizer pipeline (ours, they lack it): FERTILIZE requires a
   *carrying* unit; without a shed fetch task the reserve is dead stock
   (5 FERTILIZE ops vs 25+ mid-game). Priority must sit above BONUS_WATER or
   the carrier gets poached every turn.
4. Capped-crop early harvest (ours): a one-time crop at max_yield gains
   nothing from waiting — pull it and free the tile days earlier.

**Negative results worth remembering:**
- Complementary economy vs their dairy build: **−61k catastrophe**. Ceding a
  product line hands the opponent an uncrushed market. In a shared market,
  mirroring the leader's mix is defensively mandatory.
- glut_response reactive selling vs them: no effect (−11.8k ≈ baseline).
- Fetch batching / 2-way feed split "optimizations": −5k. Parallel feeding
  beats pickup-trip minimization.
- travel penalty is flat 2-4 and degrades ≥8 (−33k at 14).

Forensic tools that found the leaks: `tools/duel_gpt.py --set k=v`,
scratchpad `forensic.py` / `opdiff.py` (per-day op counts + sells diff).
Baselines frozen: `baselines/v3_strategy_prehybrid.py`, `gpt/` untouched.

### 14. The top-ladder meta (loss/"top wins" replay analysis, 2026-08-02) — v5

The user pulled 12 replays of top-leaderboard wins (radiant-allomancer #4,
venks, Ali, 80-155k scores) plus one of our losses (Omkar Kadam 155k beat our
v4's 115k). `tools/replay_deep.py` extracts the pattern; it is unanimous:

1. **Cow + sheep bought on day 0** in every single winning game, ramping to
   ~8 cows + 4-10 sheep. Geese optional/late. Each animal's daily fertilizer
   (~100 coins) funds the early game before milk/wool arrive.
2. **No feed farming**: ~900-1,150 wheat BOUGHT per game, ~0-5 wheat tiles.
   Market wheat costs 25-50; the tile it frees earns 100+ under strawberry.
3. **Wheat carry trade**: most winners sell ~830 bought wheat around town
   ticks; two games show 21k-29k unit round-trips. (Our `market_maker` knob
   implements this but LOST locally at 0.6 — left off, revisit.)
4. **Exactly 2 land buys** (3 quadrants). The 4,000-coin 4th quadrant is the
   furthest from the hub and never pays back its travel.

**Naive transplant failed first** (default beat it 10-2): a 6-animal day-0
splurge bankrupted the feed pipeline — the feed cushion counted only PLACED
animals, so it lagged the purchases; three animals starved by day 4. Fixes:
cushion counts owned (placed+shed+carried) animals; whole-day feed bought at
hour 0 instead of hand-to-mouth deficit buys; ramp 3+1 → 5+3 (d2) → 7+5 (d5)
→ 8+6 (d9). After the fixes the meta config beat the old default 8-0.

**v5 results:** 10-0 vs GPT travel-4 (+19,956, economy 113.9k), 8-0 vs v4
defaults, 148,345 bundle smoke vs starter. Submitted 2026-08-02.

### 15. Scraped ladder meta — 95 top-50 wins (2026-08-02)

`tools/scrape_ladder.py` walks the ladder's episode graph and mines replays;
`tools/ladder_report.py` aggregates them. **This replaced guesswork with a
census.**

How the scrape works: `list_submission_episodes(sub_id)` works on *any*
submission (not just ours), and every episode's `agents` carry both players'
`team_id`/`submission_id`. So the ladder is a graph — BFS from our own
submissions reaches everyone. 70 API calls → 397 teams, 3,028 episodes,
50/50 top-50 coverage. Replays are ~28 MB, so `mine` downloads, extracts a
compact fingerprint, and deletes the raw (2.4 GB → 1.7 MB of summaries).

**Top-50 winners (95 games, median 156k coins) — the meta is startlingly
uniform:**

| Dimension | Top-50 consensus | Our v5 |
|---|---|---|
| Cows at d16 | **8** (100% of winners) | 8 ✓ |
| Sheep at d16 | **6** (100%) | 6 ✓ |
| Geese | **~0%** (3% in top-15) | 0 ✓ |
| Total herd | **14** (p90 15) | 14 ✓ |
| Cow+sheep first bought | **day 0** (100%) | day 0 ✓ |
| Land buys | **2** (3 quadrants, 96%) | 2 ✓ |
| Hires/game | **298** | ~300 ✓ |
| Strawberry tiles d16 | **40** | biased 1.5 ✓ |
| Melon tiles d16 | **10** (100% of winners) | no bias ✗ |
| Wheat tiles d16 | **3** | 0 ✗ |
| Wheat bought | **1,089/game** | feed only |
| **Wheat SOLD** | **839/game — the #1 commodity** | **~0 ✗** |

v5 already matches the herd/land/labor core — that part of §14 was right.

**The one big miss: the wheat carry trade is universal, not a quirk.**
93-100% of top-50 winners resell ≥50% of the wheat they buy (median ratio
0.74), and wheat is their single largest sales line by volume — median 839
units vs strawberry's 292. venks (#2) round-trips 34,260 units in one game.
Town ticks drain wheat on a fixed schedule, so buying just before a tick and
selling after is a deterministic edge; our `market_maker_fraction` knob
implements exactly this but is off (0.0) because a single 0.6 test lost. That
test was too thin to justify ignoring a universal top-50 behaviour — round 5
sweeps it properly.

Secondary gaps: they run ~10 melon tiles (we bias melon at 1.0) and keep ~3
wheat tiles as a feed hedge (we grow zero).

Their median money curve: d9 836 → d12 8,475 → d15 22,135 → d21 65,839 →
d27 130,517. The inflection is day 9-12, when the day-0 herd starts paying.

### 16. Sell floors were tuned for the wrong economy — v6

Round 5 (546 games) was meant to test the carry trade. It did — all `mm`
variants beat the then-default (60-64% vs 56%), so §15's retraction stands, the
trade is genuinely positive. But an old control candidate stole the result:
**`dumper` (floors 0.40/0.45) went 75-3, 96%.**

Round 6 swept floors properly (546 games):

| candidate | W-L | BT | mean margin |
|---|---|---|---|
| **r6-f40-melon** (0.40/0.45 + melon bias) | **33-3** | **5.54** | **+5,469** |
| r6-floor55 | 20-16 | 1.26 | +219 |
| r6-floor30 | 19-17 | 1.13 | +536 |
| r6-floor40 | 19-17 | 1.13 | +519 |
| r6-f40-melon-mm (+ carry trade) | 18-18 | 1.01 | +624 |
| r6-f40-mm90 | 11-25 | 0.46 | −1,590 |
| default (v5, floors 0.80/0.85) | 6-30 | 0.24 | −5,777 |

**The lesson: knobs tuned for one economy silently rot when the economy
changes.** The 0.80/0.85 floors were swept back when v2 was a small crop farm
holding out for good prices. Once the build became a 14-animal herd plus ~40
strawberry tiles, production outran the shed (capacity 100, **end-of-day
overflow discarded**), so "price discipline" meant destroying stock nightly.
The top-50 census (§15) was already screaming this — they sell 839 wheat + 292
strawberry + 236 fertilizer + 230 milk per game.

**The carry trade does not stack with aggressive selling**: f40-melon 33-3 vs
f40-melon+carry 18-18. Both compete for the 10-orders/turn cap and for cash.
`market_maker_fraction` stays 0.0 until that conflict is handled (only trade
when the sell queue has spare slots).

**v6 = floors 0.40/0.45, liquidation_days 10, melon bias 1.3.** Verified:
6-2 vs v5 (+7,006), 7-1 vs GPT travel-4 (+11,392), gauntlet 23-1 (96%,
+59,480), bundle smoke **159,650** — at the top-50 median of 156k.

Tooling added: `tools/rescore_log.py` re-ranks a completed tournament from its
log (round 5's games all finished but the Bradley-Terry fit crashed on a
winless candidate — now smoothed with a phantom half-win).

### 17. GPT round 2 — counter-meta crop mix (v7, 2026-08-03)

GPT rebuilt on the scraped corpus (their `docs/TOP50_EXPERIMENT_REPORT.md`):
`v6-adaptive-crop53` — 1,200 local episodes, sealed 128-game final, 112-16.
Its config: travel penalty 4, fertilizer batch 3, adaptive `livestock_mode`
"top50", and a fixed 53-tile plan (40 strawberry / 10 melon / 3 wheat).

Our v6 went **5-7 (−1,393)** against it. Their base had absorbed every graft we
made in §13 and added `crop_plan`, `fertilizer_fetch_batch`, `adaptive_goose_cap`
and the adaptive herd, so we adopted it wholesale again.

**The one thing they never swept: sell floors.** Their defaults are still
0.80/0.85 — the exact flaw §16 proved is worth 33-3. Their report's own sealed
final shows the symptom without diagnosing it: adaptive-crop53's only losing
matchup is the market dumper (7-9, −1,707), and their trade finalist went 1-15
there. Grafting our 0.40/0.45 floors onto their base took us to **9-3**.

**But the floors saturated (~+1.5k flat from 0.20 to 0.55): two copies of the
same code converge and margins collapse into noise.** The decisive edge came
from a dimension nobody had swept — the crop mix *as a response to the field*:

| our melon / strawberry | vs their 10/40 |
|---|---|
| 10 / 40 (copy the census) | +2,153 |
| 12 / 36 | +2,593 |
| **14 / 34** | **+4,427** |
| 16 / 32 | +3,285 |
| 24 / 24 | +2,098 |
| tomato-heavy (26 tomato) | **−24,107** |

**In a shared market the census median is not the optimum.** When the whole
field plants 40 strawberry tiles, strawberry (above_target 1.60) collapses;
moving four tiles into the less crowded melon market is worth more than
copying the crowd. But differentiation is a scalpel, not a hammer — abandoning
strawberry for tomato lost 24k, the same lesson as §13's −61k complementary
economy. Shift the margin, never cede the core.

Also re-confirmed dead ends: labor-max (16-18 hands) **−19,003**; glut_response
and animal_cap 17 both neutral.

**v7 = their base + our floors + 14/34 mix.** 14-0 on unseen seeds vs
adaptive-crop53 (+4,305), gauntlet 21-3, bundle smoke 148,590. Ties v6
head-to-head (−572, inside noise) but v6 goes 5-7 vs the meta build where v7
goes 14-0 — and the §15 census says the ladder *is* meta builds.

### 18. Ladder reality check — rank 233, and what the gap actually is (2026-08-03)

**The numbers.** 607 teams. Top = 2,750 (batuhan kalem). Prize zone (top 10)
≈ 2,525. Us = **1,044, rank 233**. Our live record: v7 12W-8L (60%), v6
14W-9L (61%), median winning margin +13-15k.

**It is NOT a time-on-ladder problem.** `tools/ladder_status.py` and the crawl
index show we have played *more* games than most of the top 20:

| | episodes | rating |
|---|---|---|
| us | 176 | 1,044 |
| top-20 median | 123 | 2,392-2,750 |

**The meta did NOT move either** (a hypothesis I floated and then disproved).
Re-scraped the *current* top 20 (91 winning games): 8 cows + 6 sheep day 0,
40 strawberry / 10 melon / 3 wheat, 3 quadrants, ~298 hires, 1,089 wheat
bought — statistically identical to the Aug-2 census in §15. Same strategy,
2.5x the rating.

**So the gap is execution.** Forensics on our three worst losses
(`loss/v7/`, all ~20-30k behind) found one signature repeated exactly:

| | us | jannchie / dorachinya / Seok |
|---|---|---|
| wheat bought | 332-350 | 827-1,121 |
| **wheat sold** | **19-22** | **607-922** |
| sheep d16 → d29 | 5→4, 4→**2** | 6→6, 7→7 |

Two symptoms, and we under-buy wheat for both: the herd starves (we lose
sheep mid-game; they never do) and we forgo wheat as a sales line entirely.

**The fix attempt failed, instructively.** Enabling the inherited carry trade
made things worse until an audit showed it buys **9,254 wheat/game** — 10x the
ladder's ~1,000. Capping `market_maker_max_units` 160 → 12 turned it into an
apparent +6.3k win... **on the seed set used to pick the cap.** Controlled A/B
on two held-out seed sets reversed it (§ comment in `strategy.py`): OFF is
+4.1k consistently, ON is +1.3k/+2.5k and high-variance. Reverted.

**Lesson: tuning and validation seeds must be disjoint.** Sweeping a knob and
then reporting the winning value's margin *from the same seeds* measures
overfit, not skill. Every future sweep picks on one seed set and confirms on
another before promotion.

**Live open questions, in value order:**
1. Why do the top 20 sell 855 wheat/game? Per-tick arbitrage is not it. Most
   likely a long-horizon storage trade (buy feed cheap early, sell surplus
   once town drain lifts the price). Worth building and A/B'ing properly.
2. Why do our sheep die when theirs don't? Feed provisioning is under-sized;
   `feed_reserve_days=4` alone lost, so the fix is scheduling, not volume.
3. Our local instruments (self-play, GPT duels) have been saturating around
   +4k while the ladder says rank 233 — they are measuring the wrong thing.
   Need an opponent pool built from *actual top-20 behaviour*, not our lineage.

### 19. Counter-play: built, measured, does not work (yet)

Hypothesis: both farms are public, so forecast what the opponent will bring to
market and weaponize the shared price curve against them. `agent/counter.py`
implements the forecast (per-product pending production from their tiles) plus
two levers. Measured against a strong same-code opponent, held-out seed 606000,
control **+4,130**:

| lever | setting | margin |
|---|---|---|
| sell-side floor multiplier | aggression 0.35 | +4,147 |
| " | 0.8 | +4,137 |
| " | 1.5 | +4,131 |
| crop-plan re-weighting | on | **+2,636** |

**The sell lever is a no-op by construction.** Margins move by ~17 coins across
a 4x change in aggression because our floors are already 0.40 - we sell
essentially everything every turn, so "sell harder against their exposure" has
no room to act. Any counter-play that expresses itself as *selling more* is
already saturated.

**The crop lever actively hurts.** The static 34 strawberry / 14 melon mix is
already the tuned counter to this meta (§17); re-deriving it per-game from the
opponent's visible tiles moves us *off* that optimum and costs ~1.5k.

Kept in the tree at 0 aggression: the forecast machinery is correct and reusable,
and the negative result is worth keeping measured rather than re-litigating.

**Where counter-play could still pay** - the untested formulation is GPT's, in
`gpt/agent_clean/market_game.py`: a finite-horizon dynamic program over the
lockstep sell transition with an `opponent_revenue_weight` term. That optimizes
*when* to sell against forecast opponent flow, rather than nudging a static
floor, and it can choose to WITHHOLD - the one direction our saturated seller
cannot express. Their `belief.py` is also genuinely strong: market inventory is
shared and town drain deterministic, so differencing consecutive observations
and subtracting our own known effect recovers the opponent's executed flows
exactly, no guessing.

### 20. Data source upgrade: official episode index

`kaggle/kaggriculture-episodes-index` (dataset) is a manifest of per-day episode
dumps: `kaggriculture-episodes-YYYY-MM-DD`, ~800-930 episodes/day, ~21 GB each.
Bulk download is impractical, **but individual episodes are addressable**:

```bash
kaggle datasets files kaggle/kaggriculture-episodes-2026-08-02          # 27 MB each
kaggle datasets download kaggle/kaggriculture-episodes-2026-08-02 -f 89533495.json
```

That is strictly better than `tools/scrape_ladder.py`'s BFS: official, complete
per day, no 429 rate-limit dance, and no need to walk the episode graph to
discover ids. The manifest also records the field's rating drift:

| date | episodes | top avg | median avg |
|---|---|---|---|
| 2026-07-30 | 864 | 1,152 | 670 |
| 2026-07-31 | 928 | 1,427 | 1,175 |
| 2026-08-01 | 829 | 1,581 | 1,348 |
| 2026-08-02 | 793 | 2,627 | 2,319 |

Median rating tripled in three days while the *build* stayed constant (§18) -
consistent with system-wide rating inflation as episodes accumulate, not with
the field discovering a better strategy.

### 21. The feed bottleneck — one unit was hoarding the herd's whole ration

**The single largest defect found so far.** Forensics on our three worst ladder
losses traced mid-game animal starvation to a scheduling bug, not a supply one.

The old feed gate summed carried wheat **globally**:

```python
carried_wheat = sum(u["inv"].get("WHEAT", 0) for u in units)
fetch = min(feed_needed - carried_wheat, shed_wheat)
```

Two facts make that wrong. A unit can only `FEED` once per turn and must walk
between pastures, so one unit's pile is not deliverable feed. And `PICKUP` tasks
all sit on the shed tile at priority 95, while `assign()` scores
`priority - 4*distance` - so the unit standing **on** the shed at distance 0
wins every re-issued pickup. It hoarded the day's whole ration, the gate saw
`carried >= needed` and stopped issuing pickups, and the entire herd's feed
bottlenecked through one walking unit. Measured on seed 9000: 14 wheat picked
up per day, 1-2 carriers, 8 FEED delivered, 6 animals unfed every other day.

This also explains §18's failed `feed_reserve_days=4` experiment (-2,842):
**supply was never the constraint, delivery was.** Shed wheat sat at 14-23 the
whole time animals were starving, and `BUY_PRODUCT` bypassed the 100-item shed
cap, so extra wheat only caused end-of-day produce to be discarded.

> **No longer true (§35):** since kaggle-environments 1.32.4 a market buy fails
> outright while the shed is full, rather than overfilling it. Measured impact
> on us is small (0.2% of BUY_PRODUCT units) because sells are queued first,
> but the reasoning above no longer holds.

Fix (`feed_carrier_cap`, default 3): count `min(carried, cap)` per unit - what
can realistically be delivered today - and tag pickups `excludes="WHEAT"` so a
unit already holding wheat cannot take another. `Task.excludes` is the new
inverse of `requires`; without it, capping the count alone fails because the
hoarder still wins every pickup.

**Measuring this correctly is subtle.** `tools/proxy_pool.py` builds its
opponents from `DEFAULTS`, so promoting the fix to default gives it to the
opponents too. The first A/B (via `--set`, opponents left on cap 0) read
39-1/+12,509 - inflated, because it credited us for the opponents still
starving their own animals.

The honest measurement holds the pool fixed (cap 3 for everyone) and varies
only our side. 40 games per config, two disjoint seed sets:

| seed | us cap 0 | us cap 3 |
|---|---|---|
| 131313 | 18-22 (45%), -3,958 | **35-5 (88%), +3,134** |
| 242424 | 5-35 (12%), -3,248 | **31-9 (78%), +4,022** |

A +7,092 / +7,270 swing against identical opponents. Note how badly the
unfixed agent does once the field is competent: 5-35. This bug alone was
costing us most of our losses.

### 22. The wheat trade does not exist — closing §18's open question #1

§18 claimed we under-buy wheat vs the top-20 (their ~1,089 bought / 855 sold
against our ~340 / 20). **That was a measurement artifact and the conclusion is
retracted.** Replay forensics that re-simulate the engine's per-unit lockstep
(99.6% of turns reproduce recorded market inventory exactly):

* §18 compared their **executed** volume against our **requested** volume.
* It compared **gross churn** instead of **net consumption**.

On net consumption we are level with them and *cheaper per unit*:

| episode | winner net / cost-per-unit | us net / cost-per-unit |
|---|---|---|
| 89630660 | 296u @ 46.23 | 231u @ 45.35 |
| 89638537 | 213u @ 45.40 | 224u @ 44.21 |
| 89647488 | 199u @ 45.07 | 211u @ 43.00 |

Their 4-5x gross volume buys them nothing. It is a per-turn feed controller
oscillating around a small target, and the "sell" leg is a same-turn wash: on
174 of Seok's 208 wheat-sell turns a BUY and SELL of wheat occur in the *same
turn at the same price*. Measured P&L of that wash: **jannchie 484 units -> +4
coins**; Seok 185 units -> +3.

It is zero **by construction**: `kaggriculture.py` quotes `BUY_PRODUCT` at
`market_price(inv - 1)` and `SELL` at `market_price(inv)`, with the source
comment *"Quote at post-buy inventory so a buy/sell round-trip against an
unchanged market nets zero."* There was never anything to capture - which is
why every carry-trade experiment we ran measurably lost.

Ladder census (146 summaries, 292 seats) agrees: within the top half,
corr(churn volume, reward) = **-0.072**. Wheat churn is a shared habit of
competent agents, not a driver of score.

Bounded check on the storage alternative: buying 100 wheat on day 1 and selling
day 29 grosses +2,395 with own price impact included - but our cash curve
(d0 213, d1 3, d3 1, d6 263, d12 2,428) cannot fund the position until ~day 16,
by which point it is worth +584 to +1,159, at or below the noise floor, while
occupying half the shed for 12 days. Not worth it.

**One forensic recommendation was wrong and was NOT taken.** The same analysis
found our wheat BUY fill rate is 71% (248/350) against their 98-100%, ~102
units bouncing on days 1-3, and proposed clamping the order to `cash // price`
because "the engine aborts the whole order at the first unaffordable unit".

That is a misreading. The engine commits **unit by unit** and only aborts *that
order* once a unit fails, so an over-sized order partial-fills. Verified
empirically (scratchpad `clamp_test.py`): with 200 coins and wheat at ~25,
ordering 8 and ordering 80 both acquire **exactly 7 units**.

Worse than a no-op, it measured as a **real regression** on the proxy pool:

| build | seed 131313 | seed 242424 |
|---|---|---|
| feed fix alone | 39-1 (+12,509) | 38-2 (+9,880) |
| feed fix + clamp | 35-5 (+3,134) | 31-9 (+4,022) |

The mechanism: SELL orders are queued *ahead* of this buy, so our cash at
execution time is higher than the `money` we can see when building the queue.
The clamp sized the order from an estimate (`money + 0.9 * expected proceeds`)
and, whenever that estimate ran low, capped the fill below what we could
actually have afforded. Over-ordering is free because the engine partial-fills;
under-ordering is not. Reverted.

The 71% fill rate is real but it is a **cash** problem (we are at 1-3 coins on
days 1-3 after the day-0 herd purchase), not an order-sizing one. If it is worth
attacking, the lever is reserving cash early, not resizing the order.

Also unexplained and larger than anything in the market: we waste **2,363-2,579
PASS unit-turns per game against their 785-1,381**. That is the next thing to
investigate.

### 23. Where the wasted actions go — an empty board, not bad scheduling

§22 flagged that we burn 2,363-2,579 PASS unit-turns per game against the
top-20's 785-1,381. Instrumenting our own task pipeline (scratchpad
`pass_audit.py`, which recomputes `build_tasks`/`assign` per turn and classifies
every PASS) settles it:

| | |
|---|---|
| unit-turns | 8,642 |
| PASS | 2,564 (30%) |
| **starved (no task existed)** | **2,146 (84% of PASSes)** |
| assignment failed (tasks unclaimed) | 418 |

So it is **not** a scheduling defect. The idleness is concentrated at both ends
of the game and vanishes in the middle:

| day | unit-turns | PASS | tasks |
|---|---|---|---|
| 1 | 116 | 94 (81%) | 40 |
| 6 | 251 | 192 (76%) | 106 |
| 7 | 273 | 198 (73%) | 112 |
| 20-22 | ~338 | 0-1 (0%) | 1,783-1,935 |
| 28 | 338 | 152 (45%) | 452 |
| 29 | 280 | 143 (51%) | 140 |

Early on the board is simply empty - 3,000 starting coins cannot buy both the
herd and a full seed tray, so there is nothing for hired hands to do.

**The obvious fix was wrong.** The instinct is to spend less on animals and more
on seeds so tiles come online sooner. Measured, the opposite wins: a *heavier*
day-0 herd (4 cows + 2 sheep, 2,600 of the 3,000) beat both the incumbent
3+1 and a lighter 2+1. Animals compound immediately - milk/wool plus ~1
fertilizer per animal per day from day 1 - while a melon seed pays nothing for
10 days.

| config | seed 131313 | seed 242424 (held out) |
|---|---|---|
| 2 cow + 1 sheep | 35-5 (+3,512) | - |
| 3 cow + 1 sheep (was default) | 35-5 (+3,134) | 31-9 (+4,022) |
| **4 cow + 2 sheep** | **37-3 (+5,003)** | **31-9 (+4,785)** |

Modest (+1,869 / +763, the second inside noise) but positive on both seeds and
never worse, so promoted.

**The late-game half of the same hole was worth more.** One-time crops are
REMOVED from the board when harvested, so from ~day 24 tiles free up that
neither melon nor strawberry can refill - both need 10 days to first yield, and
the season ends. Carrot yields in 2 days, so a tile planted as late as day 27
still pays (seed 20 against ~3 units at ~35). Adding a day-24 stage
`{..., "CARROT": 18}` with `max_crop_tiles` 51 -> 61:

| config | seed 131313 | seed 242424 (held out) |
|---|---|---|
| v10 | 37-3 (+5,003) | 31-9 (+4,785) |
| **v11 (+ carrot filler)** | **37-3 (+5,797)** | **38-2 (+5,698)** |

Seven extra wins on the held-out set. Shipped as v11.

A re-audit confirms the mechanism rather than just the score: days 25-28 PASS
counts fell from 83/63/42/152 to **53/32/0/55**.

**The same trick applied EARLY is a disaster - do not retry it.** After the
late fix, the remaining idleness is one window, days 3-9 (~900 starved
unit-turns, 41-112 tasks/day) - strawberry is in the ground but nothing yields
until day 13. Adding `CARROT: 10` to the day-3 stage to fill it scored
**2-38 (-5,313)**, the worst result measured in this project.

Cause: on day 3 we are at 1-3 coins, and 200 coins of carrot seed starves the
day-3 herd ramp (which needs ~1,300 for 2 cows + 1 sheep). It is the same
lesson as the day-0 allocation sweep - animals compound from day 1, seeds do
not - and it means **the days 3-9 idleness is not waste to be reclaimed but the
correct shadow price of putting every early coin into the herd.** Idle
unit-turns are nearly free (a hand costs fib(n), single digits); early capital
is not.

### 24. The local instruments do not predict ladder rating — read this first

**Every local benchmark in this repo has been shown to be non-predictive.**
On 2026-08-04, v11 scored 38-2 (95%) against `tools/proxy_pool.py` and
18W-22L (**45%**) on the actual ladder, with a **negative** median coin margin
(-2,927). v10: 92% local, 41% real.

Why each instrument fails:

| instrument | blind spot |
|---|---|
| `proxy_pool.py` | opponents run OUR code with THEIR economic shape - measures shape only, and our shape was already right |
| `duel_gpt.py` | one opponent; optimizing against it is specialization (§17 tail) |
| self-play / `duel.py` | a mirror |

The decisive evidence: v7 966, v9 915, v10 956, v11 944. Four builds spanning
every change made that day, all within ~50 rating points. **Nothing shipped
that day moved the ladder**, despite local margins of +5,000 to +12,000.

### 25. Where the real gap is: executed production

`tools/cashflow.py` differences authoritative state between observations to get
**executed** flows (never trust recorded order quantities - that error produced
§18's wrong wheat conclusion). Whole-game, ep 89923707 (86,778 vs 124,715):

| item | winner | us |
|---|---|---|
| Fertilizer | 212 | 211 |
| Milk | 180 | 177 |
| Strawberry | 216 | **158** |
| **Wool** | **100** | **35** |

Fertilizer and milk are level. Wool is a third of theirs - at 200 base that is
~13k of a 38k defeat - and strawberry another ~7k.

Two mechanisms, both visible in the census:

1. **Livestock drift.** They ran 8 cow / 6 sheep; we ran **10 cow / 4 sheep**,
   even though our `animal_plan` targets 8/6. `livestock_mode="top50"`
   re-derives composition per game and leans cow-heavy. Set to `static`.
2. **Crop footprint.** They ran 40 strawberry / 10 melon; we ran 34/14, a
   deviation justified only by a +4.4k result against a single opponent.

Also: we bank 1,208 in the first ten days against their 12,119, and hold **2
coins on day 3** where they hold 803 - they simply spend less early.

And a detail worth copying: both winners refill late-game tiles with **wheat**
(ending on 22 and 24 wheat tiles), not carrot. Same 2-day maturity, half the
seed cost, and every unit doubles as animal feed.

### 26. v12 "census" — a deliberate ladder experiment

Reverts every locally-tuned deviation to the top-20 consensus: static 8 cow /
6 sheep, 40 strawberry / 10 melon / 3 wheat, wheat late-filler. Keeps only
`feed_carrier_cap` (a mechanistic bug fix, not a tuning choice).

**It loses the local duel to v11, 1-5 (-2,816), and was shipped anyway.** That
is the point: the local duel is the instrument that called v11 a 95% agent.
Submitting v12 makes it and v11 the two active submissions, so they play the
same opponents in the same window - the clean ladder A/B this project has never
had. Falsifiable prediction: if v12 out-rates v11, our local-tuned deviations
were the problem; if not, the gap is execution and we look elsewhere.

### 27. Official README audit (readme/README.md, 2026-08-05)

Checked the competition's own README against our implementation. **It confirms
every correction we made from source** — CARE banks +1 (not the overview's +2),
`fertilizer_available` is set for every surviving animal regardless of feeding
or care, a fresh planting starts at `consecutive_unwatered = 1` with no grace
period, and DIG no-ops on an occupied structure. Constants are all pinned by
`tests/test_game.py` and unchanged.

**One doc error of ours, now fixed.** `docs/RULES.md` claimed that an animal
unfed on its production day yields nothing. Wrong: the README and the source
agree that **the base 1 unit is still produced** — only the banked CARE bonus
is forfeited. Our *code* was already right (see the comment in
`animal_should_feed`); only the prose was wrong.

**One theoretical bug, measured at ZERO.** `animal_should_feed` returned False
as soon as `next_prod > last_day`, abandoning animals in the closing days, and
escape (2 unfed days) takes any unharvested `yield_units` with it. Gated it on
`yield_units <= 0` as well — then measured the exposure across three seeds:

| seed | animals d26 -> d29 | unharvested value on d26-29 |
|---|---|---|
| 606000 | 14 -> 14 | 0 |
| 131313 | 14 -> 14 | 0 |
| 242424 | 14 -> 14 | 0 |

Nothing ever escapes and no product is ever left on an animal at end of day —
the harvest logic already clears them daily. The fix is harmless and stays as
a guard, but its value is **0**. Kept here as a reminder that "found a bug by
reading the spec" is a hypothesis, not a result, until it is measured.

**Locked tiles: flagged by the README, not actually our problem.** Hands spawn
on shed-access tiles regardless of whether that quadrant is bought
(`_spawn_hand` ignores lock state), and our `step_toward` is pure Manhattan
with no notion of locked tiles. Measured: only **96 of 4,032 moves (2.4%)** are
silently blocked. Not worth pathfinding work.

### 28. Tile economics and market absorption (derived, useful)

Value per tile per day, at base price, watering optimally:

| crop | units | days occupied | units/tile/day | base | **value/tile/day** |
|---|---|---|---|---|---|
| **Melon** | 6 | 12 | 0.50 | 250 | **125.0** |
| Carrot | 3 | 3 | 1.00 | 35 | 35.0 |
| Strawberry | 4 | 16 | 0.25 | 120 | 30.0 |
| Wheat | 4 | 4 | 1.00 | 25 | 25.0 |
| Tomato | 4 | 11 | 0.36 | 60 | 21.8 |

Melon is worth **4x** anything else per tile-day — and the only reason the whole
board is not melon is that its market is tiny:

| product | price halves at | floors ($1) at |
|---|---|---|
| Strawberry | +31 | **+62** |
| Wool | +42 | +59 |
| Milk | +38 | +76 |
| Melon | +112 | +158 |
| Tomato | +135 | +529 |
| Carrot | +230 | +842 |
| Wheat / Egg | never | never |

(units above `I0`, our sales only, ignoring town drain)

This explains the census build exactly: melon capped near 10 tiles because ~60
units is most of its absorption, and the premium products (strawberry, wool,
milk) only stay solvent because town shops drain them continuously — strawberry
would floor after **62 units** sold otherwise, and we sell 158.

Note carrot (35.0/tile-day) beats strawberry (30.0) on raw tile value and
absorbs 13x the volume. The reason the top-20 still run strawberry is *action*
efficiency: strawberry returns ~37 coins per worker action against carrot's ~26,
and mid-game actions — not tiles — are the binding constraint.

### 29. The real gap: we bank about half of what we produce

`scratchpad/leak.py` compares product PRODUCED on tiles (summing every increase
in `yield_units`) against product BANKED in the shed, in the same run:

| item | produced | banked | lost | turns sitting at cap |
|---|---|---|---|---|
| MILK | 216 | 111 | **-49%** | 80 |
| WOOL | 140 | 60 | **-57%** | 36 |
| MELON | 80 | 24 | **-70%** | 159 |
| STRAWBERRY | 257 | 168 | -35% | 111 |

**We are not out-produced - we are out-collected.** Production matches the top
agents; roughly half of it never reaches the shed. Product sits on tiles at
`max_yield`/`max_held`, where every further production is silently dropped by
`min(cap, ...)`, and one-time crops then decay into weeds with the produce still
on them.

**Raising harvest priority does NOT fix it.** Tried: escalate harvest above
WATER/FERTILIZE when a tile is loaded or at cap. Result — the totals barely
move, they only *reallocate*:

| | before | after |
|---|---|---|
| strawberry banked | 168 | 224 |
| milk banked | 111 | 87 |
| wool banked | 60 | 41 |
| **total** | **363** | **364** |

and it cost 2.4k against a fixed opponent (16-0 +13,192 -> 15-1 +10,778).
Reverted.

Two implementation traps hit while testing this, both worth remembering:
* Setting the escalated priority to 88 put harvests **at** `RESCUE_TIER`, where
  assignment ignores travel cost. Units stampeded across the board to harvest,
  watering starved, and plants died outright - production collapsed to near
  zero.
* Naming a local `units = t["yield_units"]` inside `build_tasks` **shadowed the
  `units` parameter** (the worker list), so `act()` raised every turn and the
  catch-all silently PASSed the whole game. Score 119. A silent catch-all plus
  a shadowed name is a nasty combination; the symptom looked like a strategy
  failure, not a crash.

So the constraint is neither priority nor total action budget (harvests need
only ~270 actions of a ~7,000 budget, and 84% of our PASSes are genuine task
starvation). The most likely remaining explanation is **travel**: a harvest 5
tiles away scores `60 - 4*5 = 40` and loses to a nearby watering at `70 - 4 = 66`
every single turn, so remote tiles are never serviced while near ones are
over-serviced. That points at spatial layout - planting/placing so that
high-value tiles sit near the shed hub - rather than at the priority table.

### 30. Collection loss is real and distance-driven — three fixes tried, all failed

`tools/collection_audit.py` buckets produced/harvested/rotted by Manhattan
distance from the shed hub. The hypothesis in 29 is confirmed:

| hub distance | produced | collected | rate |
|---|---|---|---|
| 0-4 | 597 | 535 | 78-100% |
| 5 | 74 | 57 | 77% |
| 6 | 48 | 21 | **44%** |
| 7 | 18 | 0 | **0%** |
| 8 | 3 | 0 | **0%** |

Tiles seven steps out are never harvested at all: a harvest there scores
`60 - 4*7 = 32` and loses to any nearby watering at ~66, every turn forever.
Total loss **178 units / ~26,050 coins** in one game, ~22% of our score.

**All three repairs made things worse.** Control: 16-0, +13,192 vs a fixed
opponent.

| attempt | result |
|---|---|
| raise harvest priority when a tile is loaded/at cap (29) | 15-1, +10,778 — only reallocates between crops, total banked unchanged |
| `max_work_distance = 6` (refuse distant tiles) | 15-1, +7,115 |
| `max_work_distance = 5` | **5-11, -2,353** |
| value-based scoring, `action_value_cost = 5` | **1-15, -8,467** |
| " = 15 | 3-13, -8,285 |
| " = 40 | 5-11, -2,696 |

Both knobs ship at 0 (inert); the priority ladder is unchanged.

**Why refusing distant tiles fails:** a tile collected at 44% still beats an
empty one. The far land is positive-value even when badly serviced.

**Why value scoring fails — the more interesting result.** Scoring a pair as
`coins realised - action_cost * distance` is *myopic*. Watering realises one
unit today, but keeping the plant alive is worth its entire remaining future;
CARE banks a single unit but compounds across every later production. Priced
that way, upkeep always loses to a big harvest, the farm degrades, and total
output falls. The "arbitrary" priority ladder is really an encoding of option
value that a one-step coin estimate throws away.

**Trap for future edits:** while testing this I changed the free-tile ordering
from spawn distance to nearest-shed-access distance. It looks strictly more
principled and it silently cost 6.7k (16-0 +13,192 -> 15-1 +6,496) because
units *start the day at spawn*, so spawn distance is what actually predicts
reachability. Always re-run the control after touching tile ordering.

### 31. Task commitment — the "thrashing" was not a bug

Instrumenting the dispatcher showed **69% of dispatches switch target, with a
median uninterrupted run of ONE turn**. A tile seven steps out needs seven turns
of walking, so the obvious reading was: units never arrive because the
assignment reshuffles under them.

Implemented commitment (`commit_travel`): a unit keeps walking to the routine
target it was dispatched to, re-matched only when no live task matches, the
required item is missing, or it arrives. Scoped by `(player, unit index)` and
wiped on day/player change so it cannot desync or leak between the two seats
`tools/duel.py` runs in one process. Inert at 0 - verified byte-identical to the
control.

| commit_travel | result |
|---|---|
| 0 (control) | **16-0, +13,192** |
| 3 | 10-6, +1,038 |
| 6 | 8-8, -1,458 |
| 12 | 8-8, -887 |

**The switching is adaptive, not pathological.** When a unit is en route and
better work appears nearby, taking it *is* correct; the farm state changes every
turn (waterings reset, harvests ripen, animals produce). Committing throws that
away, and it costs ~12k. The measurement was real; the interpretation was wrong.

### 32. Where the collection work stands — four failures, one correction

| approach | result vs 16-0 / +13,192 |
|---|---|
| harvest priority escalation (29) | 15-1, +10,778 |
| refuse distant tiles, radius 6 / 5 (30) | 15-1 +7,115 / **5-11 -2,353** |
| value-based scoring (30) | **1-15 -8,467** at best cost |
| task commitment (31) | 10-6, +1,038 at best |

Everything ships at 0/off; the agent is behaviourally identical to v13.

**A correction to 30's story.** The distance narrative was too clean. Re-reading
the audit, losses are *spread*, not concentrated far out: distance 2 loses 34
units, distance 6 loses 36, distance 5 loses 22, distance 0 loses 20 - while
distance 7-8 together only ever produce 21. So "unreachable tiles" cannot be
most of the 178-unit gap, and the radius experiment was additionally confounded:
`empties_by_dist` feeds BUILD tasks as well as PLANT, so capping it also starved
animal housing.

Honest read: the scheduler is at a local optimum that none of the obvious levers
beat. The remaining 17% collection gap is either (a) genuinely not worth the
actions it would cost - the scheduler is already making that trade correctly, or
(b) reachable only by a different class of algorithm (multi-step lookahead over
the whole day, rather than a per-turn greedy match). (b) is a research project,
not a tuning pass, and every cheap proxy for it has now failed.

### 33. Decision-diff against the rank-1 agent — and the trap inside it

`tools/decision_diff.py` feeds a top agent's own observations to our `act()` and
compares the action we would pick against the one they played. Against
`somewhere after` (rating 3081, ep 89932472): **66.4% agreement over 7,375
unit-decisions**.

**Read the market half of that output as garbage.** It reported us issuing 1,550
HIRE orders to their 306 - but in our OWN games we issue 355 HIRE orders, every
one of which succeeds, and we hit the 10-order cap on only 4% of turns. The diff
feeds *their* observation, where their `hires_today` differs from what our policy
would have produced, so our agent kept re-requesting hires it had "already" made.
This is the single-step counterfactual biting exactly as the tool's docstring
warns. Any per-turn quantity that depends on our own past actions is unusable
here; only same-state comparisons mean anything.

**The usable finding, confirmed against our own games as a control:**

| | rank-1 agent | us (own games) |
|---|---|---|
| MOVE | 56% | 48% |
| **PASS (idle)** | **5%** | **26%** |
| productive | 39% | 27% |
| unit-decisions/game | 7,375 | **8,573** |
| PLANT actions | 131 | 91 |
| WATER actions | 851 | 652 |

We idle **5x more** than the best agent on the board - 2,217 wasted unit-turns to
their 398 - while fielding *more* workers. Per-asset care is fine (our own games
do 308 fertilizer collections to their 318, CARE 298 to 308); we simply hire
hands we have no work for.

### 34. v14: hire fewer hands

`target_hands_by_day` 4/8/12/14 -> **4/7/10/12**.

| instrument | control | v14 |
|---|---|---|
| proxy pool, seed 131313 | 35-5 (+3,134) | **40-0 (+11,404)** |
| proxy pool, held-out 242424 | 31-9 (+4,022) | **40-0 (+8,774)** |
| absolute economy vs fixed opponent | 116,145 | **121,028** |
| margin vs that one opponent | +13,192 | +9,462 |

Note the instruments disagree in an informative way: our economy rises ~5k, but
the *margin* against a single opponent falls because we suppress prices less and
they benefit too. Against the 10-opponent field the change is unambiguous
(40-0 twice). The pool is the broader instrument and the one that previously
caught opponent-overfitting, so it wins the call - but the disagreement is a
reminder that in a shared market "produce more" and "beat this specific rival"
are not the same objective.

### 35. The local simulation was not the real simulation (2026-08-09)

**We spent a week tuning against a different game.** The venv was pinned to
kaggle-environments **1.32.2** (installed 2026-07-31). Kaggle shipped four
patches to `kaggriculture.py` after that, and live episodes today run
**1.32.6** — confirmed by `module_version` in freshly pulled replays
(`ladder/fresh/`), not inferred:

| release | date | change |
|---|---|---|
| 1.32.3 | 08-03 | farmers/hands may **move onto LOCKED tiles** |
| 1.32.4 | 08-04 | market **BUY orders obey `shedCapacity`** |
| 1.32.5 | 08-06 | **shed ops work from locked shed-access tiles** |
| 1.32.6 | 08-07 | **town rebalance** |

`tests/test_game.py` stayed green through all of it, because every static table
it pins — crops, animals, price curves, hire costs, geometry, shop demand lists
— is genuinely unchanged. The drift was entirely in behaviour the suite never
asserted. **A constant-pinning suite cannot detect a rules change that adds or
deletes a rule.**

**The town rebalance is the big one.** `TOWN_CENTER_DEMAND_SCHEDULE` was
deleted, `townCenterSellInterval` went 12 → 24, and shops are now drawn **with
replacement** (capped at `MAX_SHOP_INSTANCES = 8`, so duplicates are normal —
never de-duplicate `unlocked_shops`). The town center now takes a flat 1/day
instead of 2/day rising to 8/day.

Ground truth from a PASS-only episode, where the only thing moving market
inventory is the town (`tools/env_audit.py --section town`):
**every one of 270 day x product cells was wrong.** Whole-game overestimate:

| | melon | egg | strawberry | milk | wheat |
|---|---|---|---|---|---|
| model / actual | **4.67x** | 1.92x | 1.63x | 1.45x | 1.25x |

The distortion was worst on exactly the fragile, steep-glut products, so every
crowded market looked like it would clear.

**But fixing it changed almost nothing — and that is the real finding.**
Head-to-head against an otherwise byte-identical build carrying the stale model
(`baselines/v14_stale_town_strategy.py`), 12 games on seed 606000:
**4W-2L-6T, mean margin +147** — inside the noise floor, with *six exact ties*.

Tracing every call site over a full game (both seats) explains why:

| function | calls/game | reachable from |
|---|---|---|
| `town_tick_demand` | 1,438 | `build_market_orders` — **result discarded**, gated on `market_maker_fraction > 0` (0.0) |
| `town_drain_per_day` | **78** | crop seed choice only |
| `projected_supply` | 78 | via `projected_sell_revenue` |

Everything else that consumes the market projection is switched off by
`DEFAULTS`: `livestock_mode="static"` bypasses both demand-responsive herd
sizers, `crop_plan` bypasses `pick_crop`'s ROI mode, `glut_response=0.0`,
`counter_aggression=0.0`, `market_maker_fraction=0.0`.

**So the agent is open-loop.** Its herd, its crop mix, its sell floors and its
labor curve are fixed constants; the elaborate shared-market model that the
notes above treat as the core of the strategy influences 78 seed purchases a
game and nothing else. That is the honest answer to "we do the same thing as
the top agents and still lose": we do not react to the market at all, and the
one place we do was reading a table that had been deleted upstream.

**Corollary that invalidates prior negative results.** `glut_response`,
`livestock_mode="shops"`, the counter-play levers (§19) and the adaptive herd
were all measured as neutral-or-negative *while being fed town demand that was
1.5-4.7x too high*. Those measurements are not evidence about the levers; they
are evidence about the levers plus a broken input. Re-run before believing any
of them.

**The other three patches, measured rather than assumed:**

* **Shed cap on buys** — real but immaterial: 2 of 1,274 BUY_PRODUCT units
  blocked (0.2%), 0 of 56 BUY_ANIMAL. Sells are queued ahead of buys and free
  the room first. **§21's claim that "`BUY_PRODUCT` bypasses the 100-item shed
  cap" is now false** and has been corrected in `docs/RULES.md`.
* **LOCKED movement** — 2.1% of our moves (323 of 15,293) now pass through
  locked tiles that used to silently block. Our pathing is pure Manhattan, so
  this is a free correctness gain with no code change. §27's "96 of 4,032 moves
  blocked, not worth pathfinding work" is now moot.
* **Shed ops from locked tiles** — we perform **zero**, because
  `_accessible_shed_tile()` still picks the first shed-access tile in an
  *unlocked* quadrant. That restriction is obsolete. Untested opportunity:
  hands spawn spread across all four shed-access tiles (`_spawn_hand` picks the
  least crowded, ignoring locks) and spend 1,373 unit-turns/game standing on
  locked ones. Spreading PICKUP tasks across all four is also the natural fix
  for the single-tile pickup contention that caused the §21 feed bottleneck.
  **Measure it; do not assume it wins** — §30-32 are a graveyard of plausible
  scheduling improvements.

**Process fix, so this cannot recur silently.** `tools/env_audit.py` checks the
*behaviour* (town drain against a no-trade episode, shed-cap rejections,
locked-tile no-ops, config defaults, package version vs `AUDITED_AGAINST`), and
`tests/test_env_contract.py` pins the same rules in the suite. `tools/scrape_ladder.py mine`
grew a `--since` flag, because a census that spans a balance patch is averaging
two different games.

Run before trusting any tuning result:

```bash
.venv/Scripts/python -m pip install --upgrade "kaggle-environments"
.venv/Scripts/python tools/env_audit.py
```

### 36. Post-rebalance ladder census — the build held, the economy shrank

Re-crawled the ladder on 2026-08-09 (2,122 teams, 36,725 episodes, 49/50 top-50
coverage) and mined 43 top-20 wins that finished **after** the 08-07 town
rebalance. `tools/scrape_ladder.py mine --since` and
`tools/ladder_report.py --since` both gained a date filter, because a census
that spans a balance patch averages two different games.

Us: rank **1,297 of 3,341**, rating 911.5 (top = 3,217). The field tripled in
size since §18's 607 teams.

| | pre-patch (174 wins) | **post-patch (32 wins)** | our v14 |
|---|---|---|---|
| winner coins, median | 162,203 | **100,836** | 84,504* |
| cows at d16 | 8 | **8** | 8 |
| sheep at d16 | 6 | **6** | 6 |
| geese | 2% | **0%** | 0 |
| total herd | 14 | **14** | 14 |
| cow+sheep first bought | day 0 | **day 0** | day 0 |
| land buys | 2 | **2** (31/32) | 2 |
| strawberry tiles d16 | 40 | **42** | 40 |
| melon tiles d16 | 10 | **12** | 10 |
| wheat tiles d16 | 3 | **7** | 2 |
| hires/game | 298 | **263** | 312 |
| wheat bought | ~1,089 | **375** | 418 |
| wheat sold | 853 | **305** | 23 |

\* self-play, so both seats suppress each other's prices; not directly
comparable to a census taken across varied opponents.

**The build did not move.** 8 cows + 6 sheep bought on day 0, three quadrants,
no geese — identical to the Aug-2 census in §15 and the Aug-3 re-scrape in §18.
Our economic shape already matches it on every one of those axes.

**The economy did move, hard: median winning score fell 38%** (162k → 101k),
and the money curve inverted in character — d12 rose (8,475 → 11,295) while d27
collapsed (130,517 → 88,202). That is exactly the signature of deleting the
late-game town-center escalation: the old 4x-after-day-20 multiplier was
propping up the last third of the game, and it is gone.

Two behavioural shifts follow from it, and both point the same way — the late
game is now worth less, so winners moved value earlier and stopped churning:

* **wheat tiles 3 → 7**: growing feed now beats buying it more often.
* **wheat bought 1,089 → 375, sold 853 → 305**: the churn §22 proved was a
  same-turn wash worth ~+4 coins has shrunk by two thirds. Our 23 sold remains
  the largest single divergence from the census, and remains the one §22
  established is worth nothing. Do not re-litigate it a third time.

**What this makes urgent.** Our sell floors (0.40/0.45) and
`liquidation_days=10` were swept in §16 under the *old* demand regime, and §16's
own headline lesson was that knobs tuned for one economy silently rot when the
economy changes. The economy just changed by 38%. Those are the first knobs to
re-sweep — on the new environment, picking on one seed set and confirming on a
disjoint one (§18).

### 37. Auditing our own model, not just the environment's version

§35 asked "is our picture of the world current?". This asks the other half:
"given the right world, does our *reasoning* about it match the engine?"
`tools/model_audit.py` drives the engine's own end-of-day and action functions
over a dense grid of tile states and compares our predicates state by state.

| predicate | states | verdict |
|---|---|---|
| `must_water` | 840 | **exact** |
| `next_production_day` | 144 | **exact** |
| `remaining_productions` | 80 | **exact** |
| `bonus_water` | 960 | **wrong in 160** |

**The bug: we watered ongoing crops for a bonus that mostly did not exist.**
`plant_needs_water` returned `bonus=True` for *any* fertilized day of an
ongoing crop. The engine only ticks an ongoing crop's yield on a production day
(`(day+1) - planted - first_yield_day ≡ 0 mod interval`), grants the base unit
whether or not the tile was watered, and doubles it only when
`was_watered and fertilized`. So watering a fertilized strawberry on a
non-production day pays exactly nothing — and strawberry's `interval=2` makes
half its days non-production. Watering at `yield_units >= max_yield - 1` is also
dead, because `min(cap, y+2) == min(cap, y+1)` there.

Measured with `tools/duel.py` against a control that differs only in this
predicate (`baselines/v14_stale_water_strategy.py`), 16 games per seed set:

| seed set | W-L | mean margin |
|---|---|---|
| 131313 | 12-4 | **+2,728** |
| 242424 (held out) | 10-6 | **−135** |
| combined | **22-10 (69%)** | +1,297 |

Read this honestly: the *win rate* reproduces on both sets (binomial p≈0.03
against a coin), the *margin* does not. It is a small real gain, not a +2.7k
one. Mechanism confirmed on a fixed seed — WATER actions fall 585 → 507 (−13%)
with FERTILIZE up 63 → 71 and harvests unchanged, i.e. the freed actions go
somewhere useful rather than the waterings having been load-bearing.

**Two whole-agent checks came back clean**, which is worth recording because
both are failure modes this repo has already been bitten by:

* **Swallowed exceptions: 0** over 2,876 `act()` invocations. §29 lost an entire
  game to a shadowed name silently caught by `main.py`'s catch-all; this is now
  a standing check.
* **Silently ignored unit actions: 2 of 11,870** (`env_audit.py --section
  noops`). Every op in this environment fails as a no-op rather than an error,
  so a wrong belief about the rules shows up only as a wasted unit-turn. Our
  action generation is essentially exact.

**Two known inaccuracies left in deliberately, both flagged not fixed:**

1. `projected_supply` credits every plant tile with the crop's full
   `max_yield`, ignoring how much it has already produced. Measured over a
   game: **20% of the units it counts are phantom** (1,560 of 7,764). We
   already have the exact function (`remaining_productions`) and do not use it
   here. Low blast radius — the projection only reaches 78 seed-choice calls a
   game (§35) — but it biases those toward believing a crop is glutted.
2. `game.default_spawn()` models one spawn tile, `(4, 4)`. The engine spawns
   hands on the **least crowded of all four** shed-access tiles regardless of
   lock state. Our free-tile ordering sorts by distance from spawn, and §30
   records that "improving" that ordering silently cost 6.7k — so do not touch
   it without re-running the control.

Both are measurable; neither was changed on the strength of looking wrong.

### 38. Full verification pass — what was broken, what only looked broken

A sweep to get the repo to a state where every claim is checked by something
that runs. `tools/verify.py` is now the single gate and runs four stages:
upstream version, tests, `env_audit`, `model_audit`.

**Actually broken, now fixed:**

| | |
|---|---|
| `plant_needs_water` bonus for ongoing crops | wrong in 160/960 engine states (§37) |
| town model | wrong in 270/270 day x product cells (§35) |
| stale town schedule inlined in `_animal_targets` | dead code path, would have misfired if re-enabled |
| `remaining_productions` | **ZeroDivisionError** on any one-time crop (`interval == 0`) |
| `litellm 1.94.1` | violated kaggle-environments' pin; `pip check` was red |
| bare `pytest tests` | failed with PermissionError before running a test |

The `remaining_productions` crash is the one worth dwelling on. Every current
caller short-circuits on `crop.ongoing` first, so it was unreachable — but it
takes a `crop` argument and silently assumes ongoing, and a raise inside `act()`
is swallowed by `main.py`'s catch-all into a whole-turn PASS. That is precisely
how §29 scored 119. It is now total.

The pytest failure was the same class of problem in the tooling: the default
temp root (`<system temp>/pytest-of-<user>`) is unreadable on this machine, so
the suite failed before collecting, and `verify.py` reported a red suite that
was actually green. Fixed with a repo-level `conftest.py` pointing pytest at
`.pytest_tmp/`.

**Verified sound, no change needed:**

* installed `kaggle_environments` is **byte-identical to the official 1.32.6
  wheel** — 479 files, 0 differing, 0 missing.
* `act()` never raises across 260 engine-reachable states (no hands, no money,
  bare board, all weeds, floored market, final turn, 11 shop instances, …);
  `main.agent` survives 207 malformed inputs the engine cannot even produce.
* **2 of 11,870** unit actions are silently ignored by the engine.
* SELL / BUY_SEED / BUY_ANIMAL fill at **100%**; 0 orders dropped past the
  10-order cap (hit on 3.5% of turns). `BUY_PRODUCT` fills at 73.9% by design —
  §22 established over-ordering is free and clamping is a regression.
* `must_water`, `next_production_day`, `remaining_productions`,
  `one_time_ready`, `animal_should_feed`, `shed_after_unit_actions`: exact.
* `sell_revenue` matches engine payout unit-for-unit across all 9 products at
  three inventory levels.

**Both known inaccuracies were measured and both stay as they are.** This is
the part worth remembering, because both looked like obvious bugs:

| candidate | seed 131313 | seed 242424 |
|---|---|---|
| `v14_exact_supply` — count only reachable production, not lifetime `max_yield` | 7-6-3, **−77** | 2-6-8, **−918** |
| `v14_multispawn` — order tiles by all four real spawn tiles, not just (4, 4) | 5-11, **−4,407** | 9-7, **−149** |

Neither promoted. The supply projection's 20% "phantom" units and the
single-tile spawn model are **tuned approximations that beat their own corrected
versions** — the multispawn result independently reproduces §30's 6.7k loss on
the new environment. Accuracy of a heuristic's inputs is not the same thing as
quality of its output, and this repo has now paid for that lesson four times
(§29, §30, §31, here).

Both candidates are kept in `baselines/` with docstrings saying so, next to
`v14_presession_strategy` and `v14_stale_water_strategy`, so the next session
re-reads the measurement instead of re-running the idea.

**Build record (v15, 2026-08-09).** `submission.tar.gz`, 33 KiB, 6 entries
(`main.py` + `agent/`), no `variant.py` so `DEFAULTS` applies. Bundle smoke vs
`starter`: 123,862 best of two, 88,144 mean. Self-play 2-2 as expected of a
mirror.

**Do not compare that smoke to the 148k-159k in §16/§17.** Those predate the
town rebalance, which cut the median *winning* ladder score from 162k to 101k
(§36). Absolute scores are no longer comparable across the 08-07 boundary -
only head-to-head margins within one ruleset are.

**A trap found while writing the wiring test, worth keeping.** The test compares
the extracted bundle's action stream against the repo agent's. At 240 steps it
passes even when the bundle is deliberately sabotaged - nothing has fertilized
an ongoing crop by day 10, so the watering fix cannot express itself and the
streams are byte-identical. It only has teeth over a full 720-step season,
verified by mutation. A green test proves nothing until you have watched it go
red for the right reason.

### 39. The shed jam — why we score 1,816 (2026-08-10)

**Found by reading a losing ladder replay, not a local benchmark.** v15 was
27W-29L with a median of 66k, but the tail is what matters: three games under
30k, one at **1,816 against 47,059** — below starting money.

Episode 91406516, our seat. No timeout, no error, status ACTIVE to step 718:
the agent ran fine and produced nothing.

| day | 12 | 16 | 20 | 24 | 28 |
|---|---|---|---|---|---|
| our money | 2,122 | 5,611 | 5,708 | 6,949 | 2,101 |
| our shed | 26 | 42 | **100** | **100** | **100** |
| opponent money | 10,617 | 14,353 | 14,997 | 25,760 | 43,056 |

The shed pinned at 100 from day 20 to the end. Contents at day 28:
**56 milk, 29 wool, 15 wheat.** Whole-game sales: 92 milk, 67 wool, and
**17 strawberry** — off 40-52 strawberry tiles.

**The mechanism.** Milk fell under our sell floor around day 16 (price 66 vs
floor 72) and wool at day 18 (43 vs 90). Both then crashed to $3 and $1 and
never recovered. Our floor is a static fraction of *base* price, so we simply
stopped selling them and held. The shed filled with dead stock, and because
end-of-day overflow is **discarded**, every subsequent harvest was destroyed on
arrival — including strawberry, which climbed to **$292** precisely because
nobody was selling into it. We starved ourselves out of the only line that was
still worth anything.

`pressure` (floor x0.4 above 90% occupancy) cannot fix this: it *scales* a
floor, and no scaling of a floor clears a price of 1. At day 20, occupancy 100,
the milk floor still computed to 23 against a price of 3.

**The fix — `shed_relief_at` / `shed_relief_target`.** A price floor encodes
"this unit is worth more held than sold", which is only true while there is
somewhere to hold it. Once the shed is near the cap the real alternative to
selling is *discarding tomorrow's harvest*. So at or above `shed_relief_at`
occupancy, dump the cheapest stock at any price until occupancy is back to
`shed_relief_target`. Relief orders are guaranteed a slot in the queue -
ranking by revenue would drop them at the `max_sell_orders` cut, since they
raise almost no cash by construction, and the shed would stay jammed.

Measured with `tools/sweep.py` (candidate vs default, 16 games), relief OFF
against the shipped default:

| threshold | seed 131313 | seed 242424 (held out) |
|---|---|---|
| relief at 85, OFF costs | −4,660 | −8,079 |
| **relief at 70, OFF costs** | **−7,340** | **−12,351** |
| default-vs-default control | +162 | −414 |

70 beat 85 on both sets (+2,694 tuning, +1,312 held out) and is now the
default. The control rows confirm the noise floor is a few hundred coins, so
these are an order of magnitude clear of it.

**Why every local instrument missed this for weeks.** In self-play the fix is
nearly invisible: shed-jam days go 12 → 10 across three games and rewards move
+9.5k/−0.04k/−0.2k. Both seats get the fix, both stop hoarding, the market
clears symmetrically and the margin cancels. Only head-to-head against a
*fixed* opponent shows the +7k/+12k. That is the same blind spot as §24 and
§34, and it is now three separate findings deep: **a symmetric benchmark cannot
price a fix to a self-inflicted wound.**

The deeper lesson is that this was visible in the local runs all along - seed
4242 ended with 45 wool held at a price of 1. Nobody had ever plotted shed
occupancy. The instrument existed; the metric did not.

### 40. Official docs re-checked against 1.32.6 (2026-08-10)

Third full pass over the shipped `README.md` and `AGENTS.md`. **No
discrepancies.** Every rule we model is confirmed verbatim, including the four
that changed under us in §35:

* shed capped at 100, "any further items added are **discarded** — there is no
  overflow holding area, so stockpiling on farmer/hand inventories does not
  bypass the cap" (README "Shed")
* town center: 1 of each non-fertilizer product every 24 turns, "flat for the
  whole season — it does not ramp"
* shops "drawn uniformly at random **with replacement** … capped at 8 instances"
* "Locked tiles are passable … The exception is the shed actions `PICKUP`,
  `DROP`, and `PLACE`-into-shed, which work from any shed-access tile even
  while that tile is locked"

One clarification worth recording, because it reads like a contradiction:
README line 117 says watering ongoing plants does **not** raise yield, while
line 125 says "if the plant is fertilized AND watered that day, yield is
doubled to 2". Both are true — watering *alone* does nothing for an ongoing
crop; watering only pays as the enabling half of the fertilizer bonus. That is
exactly the predicate §37 corrected, and the source agrees with line 125.

### 41. The production gap is wheat — and copying it loses five ways

`tools/exec_diff.py` is new and is the first tool here that compares
*execution* rather than build shape. Replays record each seat's own `private`
block, so banked volume and shed occupancy are recoverable for **both** players.
Seven top-10 wins, all post-rebalance, against our two worst losses:

| | banked/produced | mean shed | jam-days | PASS |
|---|---|---|---|---|
| top-10 winners (n=9) | 149% | 51.7 | **1.6** | 13% |
| us (v15) | 66% | 53.7 | **11.5** | 24% |

(banked exceeds produced because bought wheat also lands in the shed; the
metric is contaminated identically for everyone, so the comparison holds.)

The jam-day column is §39, already fixed. The interesting half is production:

| produced | STRAW | MELON | **WHEAT** | MILK | WOOL | total |
|---|---|---|---|---|---|---|
| THUNDER THUNDER (#1) | 278 | 95 | **392** | 242 | 132 | 1,139 |
| Jince (#8) | 303 | 85 | **395** | 221 | 132 | 1,136 |
| Valmorlee (#4) | 303 | 85 | **397** | 221 | 132 | 1,138 |
| us | 237 | 80 | **22** | 214 | 147 | 700 |

**Milk and wool are level - our wool is better.** The entire ~440-unit gap is
wheat. They grow their herd's feed (14 animals x ~25 days ≈ 350 wheat); we grow
22 and buy ~418 at market.

**Every direct transplant loses.** `tools/sweep.py`, 16 games, vs the shipped
default:

| candidate | W-L | margin |
|---|---|---|
| wheat 3 → 10 (into spare capacity) | 0-16 | −5,471 |
| wheat 3 → 16 | 0-16 | −10,800 |
| wheat 3 → 22, strawberry 40 → 36 | 0-16 | −15,017 |
| strawberry 40 → 48 (spare capacity) | 5-11 | −2,874 |
| melon 10 → 12, strawberry 44, wheat 5 | 6-10 | −1,394 |

Monotonic in the wrong direction, and *shrinking* the footprint is not better
either - the 40/10/3 plan sits on a real local optimum for this agent. This is
the fourth time a census-derived transplant has lost (§14 naive meta, §17
tomato, §19 crop re-weighting), and the pattern is now unmistakable.

**The honest reading.** Our *build* matches the top 10 on every census axis, and
our animal husbandry matches their output unit for unit. What we cannot match is
the crop footprint their scheduler can actually service. They idle 13-16% of
unit-turns while running ~1,140 units of production; we idle 23-24% while
running 700. More tiles do not help when the bottleneck is the dispatcher's
ability to keep tiles watered, harvested and fertilised - adding wheat just
starves strawberry of actions and loses on both.

That points where §32 already pointed: the remaining gap is **the per-turn
greedy matcher**, not the tunables. Every cheap proxy for a better scheduler has
now failed (priority escalation, distance limits, value scoring, task
commitment, footprint changes). What has not been tried is planning a whole
day - assigning each unit a *route* rather than a next step - which is a
research project, not a sweep.

### 42. The day planner — built, swept, negative

§41 concluded the remaining gap is the dispatcher, so this is the attempt.

`route_bonus()` prices the *destination* rather than the task: a task's score
gains `route_weight x` the value of follow-on work within `route_radius` of its
tile, capped at `route_lookahead` tasks. A unit five tiles out then flows toward
dense work instead of always losing to a watering next door, and because the
plan is recomputed every turn the agent stays stateless - avoiding the failure
of `commit_travel`, which froze units onto stale targets and cost 12k (§31).

Verified inert at `route_weight = 0`: byte-identical action stream and identical
reward on seed 4242. Swept against the shipped default, 16 games:

| route_weight | W-L | margin |
|---|---|---|
| 0.05 | 8-8 | +636 |
| 0.15 | 3-13 | −4,574 |
| 0.40 | 0-16 | **−17,743** |

Monotonically worse. Ships at 0.

**Why it fails, and it is the same reason every scheduler change fails here.**
Our board is close to uniformly dense - 40 strawberry tiles all needing the same
watering on the same schedule - so a cluster bonus mostly adds noise, and where
it does bite it pulls units *away* from sparse regions. Those isolated plants
then miss a watering and weed out. The greedy matcher's apparent myopia is
partly what keeps the whole farm alive.

**A second hypothesis, also killed.** §34 cut `target_hands_by_day` from
4/8/12/14 to 4/7/10/12 and measured 40-0 on the proxy pool - but that was
measured while the shed was jamming (§39), and if production is being discarded
then extra hands are worthless *by construction*. Retested with relief on:

| target_hands_by_day | W-L | margin |
|---|---|---|
| 4/8/12/14 (pre-§34) | 1-15 | −6,244 |
| 4/8/12/16 | 0-16 | −23,854 |
| 5/9/13/15 | 1-15 | −12,299 |

§34 stands on its own; the jam was not what made fewer hands look good.

**Session scoreboard, for calibration.** Eleven changes measured: two won
(shed relief +7.3k/+12.4k, watering predicate 22-10) and nine lost - exact
supply projection, multispawn ordering, five crop-footprint variants, the route
planner, and more hands. The agent sits on a genuine local optimum for every
lever reachable by tuning. The 440-unit production gap in §41 is real and is
**not** reachable from here; closing it needs the dispatcher replaced by
something that plans routes over a whole day with capacity and deadline
constraints, which is a rewrite with its own risk, not a knob.

## Open questions / next steps

- [x] Animals implemented (geese; cows swept and rejected — see §8).
- [x] Fertilizer: collected daily, sold above a small reserve, and used to
      FERTILIZE ongoing crops in their production phase.
- [x] Shed pressure: sell floors loosen at 70/90 occupancy; units DROP produce
      at the shed mid-day instead of waiting for the lossy end-of-day dump.
- [x] `pick_crop` now projects supply from *both* farms (they're public) plus
      our shed before valuing a crop, which throttles monoculture gluts.
- [ ] **Reactive sell policy — highest-value open item.** See §10: we go 2-2
      against a pure dumper because our floors are static fractions of base
      price. They should adapt to observed market inventory (is it trending up,
      i.e. is someone dumping?) and to the opponent's visible tile production.
      Against a dumper the right response is to sell *earlier*, not to hold.
- [ ] Opponent modelling more broadly: their shed is private, but their tiles
      are public, so upcoming harvests are deducible.
- [ ] Care-day scheduling for cows/sheep (feed on production eves only) was
      analysed but daily feeding won on milk-vs-wheat value; revisit if wheat
      gets expensive.
- [ ] Hand pathing is greedy Manhattan; no congestion handling. Fine at 14
      hands, may matter at 16+.
- [ ] Late-game: stop planting crops whose harvest lands after the final day -
      partially handled by pick_crop's days_left check; PLANT tasks still fire
      for leftover seeds.
