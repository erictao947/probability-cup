# Agent 4 — Adversarial Review (executed, not just theorized)

All tests in test_mode.py were RUN against live sources on 2026-06-11.
Final status: **19/19 checks pass**, full pipeline dry run produced 7 valid
predictions for the opening matches.

## Bugs found and FIXED during review

1. **ESPN odds extraction returned nothing** — the live payload nests prices
   at `odds[].moneyline.{home,away}.close.odds` (string American odds), not
   `homeTeamOdds.moneyLine`. Fixed in schedule_scraper with close→open
   fallback and the legacy field shape kept as a second fallback.
   After fix: 72/72 group matches have DraftKings 3-way odds.
2. **Oddschecker 403 re-attempted per match** — wasted ~6 requests/run against
   a site that blocks us. Now memoized: first total failure disables the
   source for the rest of the process.
3. **pip3 vs python3 mismatch on this machine** (pip3 → Python 3.9 user
   install, python3 → Homebrew 3.14). Resolved by using a project venv;
   README instructs `.venv/bin/python` everywhere, cron uses absolute paths.

## Scenario verification (offline tests, all passing)

- Brazil vs San Marino → 90/8/2: extreme but capped; the 8% draw floor is
  conservative — accepted, because no WC matchup is this lopsided and market
  weight (0.60) + guard dominate in production.
- Denmark vs Switzerland (even) → draw 27%, sides within 12 pp. ✓
- Argentina vs Saudi-level favorite → 90%, not 98%. The model cannot
  "overreact" to one upset: Elo moves ~20-30 pts per shock, form term is
  clipped at ±60, and markets re-anchor everything.
- Knockout framing: advance probabilities are complementary (±5 pp) and
  always ≥ the 90-min win probability. Email prints BOTH and labels which to
  use depending on the platform's question wording. ← residual manual step:
  verify wording on the platform on day 1 of knockouts (June 28).
- Brier formula matches the platform's published example exactly
  ((1.0−0.75)² = 0.0625).
- Validator catches non-100% sums and eliminated-team fixtures. ✓
- Idempotency: sent_log.json is only marked AFTER a successful SMTP send;
  failed sends retry on next run; --force exists for intentional resends;
  predictions_log upserts by match_id (no duplicate rows on re-runs);
  all state writes are atomic (tmp + rename).

## Adversarial critique of the whole approach

- **"Is the complexity justified?"** The blend is ~60% market anyway, and the
  12 pp market guard means the system can never be much worse than the
  market baseline — downside is bounded by construction, upside comes from
  Elo home-advantage information (e.g. Mexico at Azteca: market 66%, model
  76%) and the group-endgame simulator. The weekly report compares the blend
  to market-only and Elo-only on REAL outcomes; if market-only wins after
  30+ matches, the suggestion engine says so. This is the correct epistemic
  posture, not complexity for its own sake.
- **Biggest risk:** ESPN changing its JSON mid-tournament. Mitigations:
  two odds field-shapes parsed, Wikipedia fallback for results, manual_odds.csv
  escape hatch, stale-cache fallback, and loud email banners on any source
  failure. Second risk: the user forgets to enter numbers on the platform —
  the system cannot submit for them (the platform is login-walled; automating
  submissions may also violate contest terms).
- **What a top-1% forecaster would add:** update predictions minutes before
  each deadline (odds sharpen late). Mitigated: run main.py 3×/day via cron;
  every run refreshes the log and `--force` resends.
- **Head-to-head tiebreaker** in the group sim is approximated by pts/GD/GF
  (FIFA applies overall GD first among tied teams, so this is close but not
  exact in rare 3-way head-to-head ties). Documented limitation; affects only
  motivation detection at the margin, not match probabilities directly.
- **Draw floor 8% / base 30%**: consistent with WC history (~21–30% draws,
  even matches highest). Calibration tracking will catch any systematic miss
  within ~2 weeks of group play.
