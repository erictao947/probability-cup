# Agent 2 — Strategy Specification

## Critique of Agent 1 (resolved)

1. *"Use fbref xG"* — rejected: sparse for national teams, hostile rate limits.
   Replaced with 30-day Elo delta form term from our own snapshots.
2. *"Market Brier ≈ 0.19"* is for 3-way scoring; this contest is binary questions,
   so absolute Brier numbers differ, but the ORDERING of source quality carries over.
3. Agent 1 under-specified draws and the knockout ambiguity — both specified below.
4. The relative-scoring insight is the most important: our objective is to minimize
   our own Brier (proper scoring rule ⇒ submit honest probabilities), and answer
   everything. No contrarian distortion in the base system.

## Core algorithm

### Step 1 — Elo probabilities
- `d = elo_A − elo_B + H`, where `H = 100` if team is a host (USA, Mexico, Canada)
  playing in its own country, else `0` (all other matches treated as neutral venue).
- Two-way expectation: `p_raw = 1 / (1 + 10^(−d/400))`.
- Draw model (calibrated to ~21–30% World Cup 90-min draw rates, higher for even
  matches): `p_draw = clip(0.30 − 0.40·|2·p_raw − 1|, 0.08, 0.30)`.
- Three-way: `p_home = p_raw − p_draw/2`, `p_away = (1−p_raw) − p_draw/2`,
  clip each to ≥ 0.01, renormalize to sum exactly 1.

### Step 2 — Market probabilities
- American moneyline → decimal: `dec = 1 + ml/100` if ml > 0 else `1 + 100/|ml|`.
- Implied: `q_i = 1/dec_i` for {home, draw, away}.
- **Vig removal, multiplicative method:** `p_i = q_i / Σq_j`.

### Step 3 — Form probabilities
- `f = Δelo_A(30d) − Δelo_B(30d)`, clipped to ±60.
- Form tilts the Elo 3-way vector: recompute Step 1 with `d' = d + 0.5·f`.
  (Form is a *perturbation of Elo*, not an independent estimate.)

### Step 4 — Blend
- `P = w_m·P_market + w_e·P_elo + w_f·P_form`, then renormalize.
- **Initial weights: w_m = 0.60, w_e = 0.30, w_f = 0.10.**
  Justification: markets are the best single source (lit. + they aggregate
  everything incl. injuries/lineups), but a 30–40% ratings ensemble historically
  shaves Brier points and hedges odd market moves on low-liquidity matches.
- If market odds are missing: renormalize remaining weights (Elo 0.75, Form 0.25).
- **Market guard:** if blended P deviates from vig-free market by > 12 percentage
  points on any outcome (and market data exists), pull it back to the 12 pp
  boundary and emit a warning. We never out-argue the market by more than 12 pp.

### Step 5 — Map to binary questions
- "Will A defeat B?" (90 min) → `p_home` (or `p_away`).
- "Draw?" → `p_draw`.
- Knockout "Will A advance?" → `p_adv = p_win + p_draw · p_shootout`,
  with `p_shootout = 1 / (1 + 10^(−d/600))` (penalties compress skill).
- Email always prints the full {win, draw, loss} + advance numbers so any question
  phrasing can be answered from the table.

### Step 6 — Safety transforms (always applied last)
- Clip every submitted probability to **[0.02, 0.98]**.
- Round to whole percent (platform slider granularity).
- Validate every 3-way vector sums to 100 ± 0 after rounding (largest-remainder
  rounding).

## Group endgame engine (the format edge)

Monte Carlo, 10,000 tournament-group simulations, run when any group has ≤ 1
round remaining:
- Sample goals: `λ_home = 2.6·s`, `λ_away = 2.6·(1−s)` with `s = p_raw` (independent
  Poisson). Build points/GD/GF tables, apply FIFA tiebreakers (pts, GD, GF; head-to-head
  approximated by pts/GD/GF — documented limitation).
- Rank all twelve 3rd-place teams; top 8 advance → per-team P(advance).
- **Motivation adjustments for final-round matches** (before blending, on the Elo
  component, each triggers an email warning):
  - Both teams ≥ 99% qualified or ≥ 99% eliminated regardless of result
    (*dead rubber*): draw +6 pp, win probs shrunk 10% toward equality (rotation risk).
  - A draw advances BOTH teams with ≥ 95% probability (*mutual draw incentive*):
    draw +8 pp.
  - One team needs a win, opponent safe: needy team +4 pp taken from draw.
- 4 points ⇒ treat as qualified for advance-related sanity checks (historically safe;
  with 8/12 thirds advancing it is near-certain).

## Feedback loop

- Log per question: date, match, question, p_submitted, p_market, p_elo, p_form,
  outcome, Brier per source.
- **Weekly weight re-optimization:** grid search w_m ∈ {0.30…0.80 step 0.05}
  (w_e = remainder×0.75, w_f = remainder×0.25) minimizing realized Brier on all
  logged questions. Suggest change only if n ≥ 20 questions AND improvement
  ≥ 0.002 mean Brier. Suggestions go in the weekly email; applied by editing
  `WEIGHTS` in config.py (deliberately manual — no silent self-modification).
- **Calibration check:** bucket predictions by decile; report predicted vs realized
  frequency. Flag systematic over/under-confidence (|gap| > 8 pp in ≥ 2 buckets)
  with a shrinkage suggestion: `p' = 0.5 + k·(p − 0.5)`, k = 0.9.
- After group stage (72 matches): mandatory re-optimization Claude check-in —
  knockout questions are worth 2×.

## Safety checks

1. **Elimination tracker:** teams eliminated (group math or knockout loss) get
   advance-probability 0 in tournament-level questions; any nonzero model output
   for an eliminated team is a hard error that blocks the email.
2. Probability vectors sum to exactly 100 after rounding.
3. Market-deviation guard (12 pp, above).
4. Stale-data guard: if Elo data > 7 days old or schedule fetch failed today,
   email carries a prominent ⚠ banner and predictions lean on cached market data.

## Baseline comparison (Agent 4 must verify in review)

The tracker logs Brier for: blended model, market-only, Elo-only, and constant
benchmarks (p = 0.5 and p = base rates 40/25/35 mapped to the question). If after
≥ 30 questions market-only beats the blend, the weekly email must say so and
suggest w_m → 0.75.

## Addendum (June 11) — Full question coverage via platform API

Due diligence on the live platform found a PUBLIC read-only API
(api.sportspredict.com/api, marked skipAuth in their own client bundle):
lobby matches, all 10 questions per match (exact text), and crucially
`prediction_average` — the live crowd mean per question, i.e. the exact
benchmark our relative score is computed against.

The 10 questions per match are mostly STAT PROPS, not match results
(observed: fouls H2H, 2H corners H2H, 2H shots-on-target H2H, penalty-or-red,
offsides count, cards H2H, match winner, total goals, team-scores-in-2H,
player goal+assist). Strategy per category:

- **Match result / draw / advance**: existing blended model.
- **Goals-derived** (totals, team scores, BTTS, halves): fit independent
  Poisson (λ_home, λ_away) to the blended W/D/L by grid search; 2H goal share
  0.56. Derive any threshold/half question from the pmf.
- **Count-stat props**: per-team Poisson with WC base totals — corners 9.5,
  fouls 25, cards 3.8, shots on target 8.5, offsides 3.2 per match; halves
  ~54% second half. Team split tilted by Elo strength share s: attacking
  stats (corners/SOT/offsides) follow s, discipline stats (fouls/cards)
  follow the underdog. "More than" questions resolve ties as NO — the crowd
  systematically ignores tie probability on low-count stats (observed crowd
  65% where the tie-aware model says ~55%). This is the main props edge.
- **Penalty-or-red**: base rate from post-VAR World Cups (2018: 29 pens+4
  reds, 2022: 23+4 in 64) → P ≈ 0.38, mildly tilted by fouls expectation.
- **Player goal+assist**: weakest category for us (no player data scraped) —
  model = 1−exp(−0.40·λ_team) blended 50/50 with the crowd average, clipped.
- **Unclassifiable**: crowd average shrunk 20% toward 50%, flagged in email
  for manual judgment. Near-crowd answers have ~zero expected point loss.
- Props clipped to [3%, 97%]; relative scoring still rewards honest
  probabilities, so no contrarianism beyond what the models justify.

### Player props upgrade + rolling question watch (June 11, later)
- **Player data**: ESPN public athlete API (search → bio/citizenship → season
  stats). P(score)=1−exp(−g_per_game × matchup factor), factor = team goal λ /
  1.45 club baseline, clipped [0.4, 2.0]; same construction for goal+assist
  and SOT (baseline 4.25 team SOT). Crowd blend reduced to 35% when real data
  is found (50% on the prior-only fallback). data/players.json caches
  profiles 30 days. Validated: all 9 currently-featured players resolved
  (e.g. Xhaka 0.16 SOT/gm over 32 starts → 31% vs crowd 51%).
- **Rolling watch**: cron now runs every 2 h (06–22). sent_log tracks emailed
  market ids; if open questions appear that were never emailed, a supplemental
  "N NEW questions" email goes out automatically the same day.
