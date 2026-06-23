# Architecture and data flow

Forecasts the Jump Trading Probability Cup on SportsPredict (binary questions,
weighted Brier, relative-to-crowd scoring) and auto-submits via the sanctioned
bot API. One live bot, identity `erictao` / `erictao-engine`, key pinned to env
`PC_SP_API_KEY`. Pure-Python high-frequency loop; no LLM calls in the hot path.

## How it runs (live)

- `~/Library/LaunchAgents/com.erictao.pcup.daily.plist` runs `python3 main.py`
  on a schedule (observed every ~30 min, 06:00-22:00 local). Logs to
  `logs/daily.log` and `logs/launchd.log`.
- `com.erictao.pcup.keepawake.plist` runs `keep_awake.py` so the Mac does not
  sleep through a kickoff.
- The launchd job executes the **working-tree files**, so any edit here goes
  live on the next tick. Keep the tree green and submission-safe at every
  commit. The git branch gives revert-ability, not isolation.
- Secrets are env-only (`PC_SP_API_KEY`, `PC_GMAIL_*`). Nothing in the repo.
  Email is disabled (`config.EMAILS_ENABLED = False`); the bot submits silently.

## One run of `main.py` (idempotent, safe to repeat)

1. **Settle results** (`results_scraper` -> `results_tracker.settle_results`):
   pull completed matches (ESPN, Wikipedia fallback), score logged predictions,
   record knockout losers as eliminated.
2. **Ratings** (`elo_scraper.get_ratings`): eloratings.net, cached 6h; daily
   snapshots feed the 30-day form delta. Stale-data banner past 7 days.
3. **Group Monte Carlo** (`prediction_engine.simulate_groups`): during the
   group stage, 10k joint sims under 2026 best-third rules -> P(advance),
   eliminations/qualifications, and final-round motivation detection (dead
   rubber, mutual-draw, needy-team).
4. **Match predictions** (`prediction_engine.predict_match`): the W/D/L model
   (below) for every match in the next `LOOKAHEAD_DAYS`. Validated by
   `safety_checks.validate_prediction`; logged to `predictions_log.csv`.
5. **Match stats refresh** (`matchstats_scraper.update`): real per-team
   corners/cards/fouls/SOT from completed matches, feeds count-stat models.
6. **Platform questions** (`main.build_platform_answers`): the actual contest
   entries. For every open market on every open platform match, classify the
   question text and answer it (`props_engine.classify_and_answer`). Logged to
   `props_log.csv` with model_p and the crowd value.
7. **Auto-submit** (`platform_submitter.submit_all`): POST new / PATCH moved
   predictions through the bot API under the pinned identity. Mirror in
   `data/submitted.json`. No key -> disabled, never crashes.
8. **Settle platform + learn**: settle via `/results` (authoritative, needs the
   key) and lobby polling; then `calibration.fit()` and
   `props_tracker.optimize_blends()` update the learned parameters.
9. **Leaderboard track** (`leaderboard_tracker.track`): rank, score, top-50 gap.
10. **Email** (disabled): daily + Monday weekly digests if re-enabled.

## The forecasting model

**W/D/L (`prediction_engine`)** per STRATEGY.md:
`blend = 0.60*market + 0.30*elo + 0.10*form`, vig removed multiplicatively,
form is an Elo perturbation, market guard caps deviation at 12pp, clip
[0.02,0.98], largest-remainder rounding to sum 100. Knockout advance =
`p_win + p_draw*p_shootout`.

**Props (`props_engine.classify_and_answer`)** — the bulk of contest points:
- Regex classifies each question into a category (result, total_goals, btts,
  team_scores, *_h2h, *_count, pen_or_red, player_*, advance, ...).
- Goals-family: independent Poisson (lam_h, lam_a) grid-fit to the blended
  W/D/L vector; any threshold/half question read off the pmf.
- Count stats: per-team Poisson from real tournament rates (shrunk to league
  avg) or WC base totals split by Elo strength. "More than" H2H resolves ties
  as NO (the crowd's blind spot; our main structural prop edge).
- Player props: ESPN per-game rates dampened to international context, else an
  involvement-share prior.
- Each model prob is blended toward the crowd by a per-category weight
  (`_tuned_crowd_weight`), then run through global calibration. Result/goals
  keep more model weight; pure stat/player props lean on the consensus.

## The learning loop (bounded, evidence-gated)

- **Calibration** (`calibration.py`): one global Platt fit `logit(p') =
  a*logit(p)+b` over all settled (p, outcome) pairs. Identity below n=40,
  shrunk toward identity by n/(n+25). Currently a=0.845, b=-0.118, n=445
  (net-positive: validated to lower aggregate Brier by ~0.0026/question).
- **Per-category blend weights** (`props_tracker.optimize_blends`): grid-search
  the model-vs-crowd weight that minimised realised Brier per category, shrunk
  toward the category prior by n/(n+15), bounded [0.05,0.85]. Writes
  `data/category_tuning.json`. Validated to beat both pure-crowd and pure-model
  out-of-sample, and re-tuning its priors/K overfits, so leave it alone.
- **Weekly weight suggestion** (`weight_optimizer.py`): W/D/L blend re-opt,
  suggestion-only (manual apply), gated n>=20 and improvement >=0.002.

## Scrapers (each owns one external source, all degrade to a fallback)

`elo_scraper` (Elo + form), `schedule_scraper` (ESPN fixtures),
`odds_scraper` (market odds; oddschecker 403s -> cache/manual fallback),
`results_scraper` (completed results), `matchstats_scraper` (per-team stats),
`player_scraper` (ESPN athlete rates), `platform_scraper` (the contest API:
lobby, markets, crowd), `platform_submitter` (the bot submit path),
`base_scraper` (shared cache/retry/session), `team_names` (normalisation).

## State files (`data/`, additive, atomic .tmp/.replace writes)

`props_log.csv` (every question + answer + outcome, the learning substrate),
`predictions_log.csv` (W/D/L), `calibration.json`, `category_tuning.json`,
`tournament_state.json` (eliminations/qualifications), `submitted.json` (mirror
of what the bot has on the platform), `sent_log.json` / `emailed_answers.json`
(email idempotency), `elo_history.json`, `players.json`, `team_stats.json`,
`leaderboard_history.csv`. Treat all as recoverable-but-valuable; migrate
additively, never reset.

## Known live issues (2026-06-23)

- **Crowd API change (~Jun 18)**: the public match-crowd-stats endpoint now
  returns `prediction_average: null` and a `current_value` that sits at the 50
  default until near close. Handled: `crowd_averages` falls back to
  `current_value` once it diverges >=2pp from 50 (see CHANGELOG). Watch whether
  it populates meaningfully near kickoff; if the platform exposes a richer
  crowd endpoint, wire it in.
- **Performance metric is lifetime**: `props_tracker.performance()` averages all
  445 settled rows including the Jun 11-14 cold start, so it shows the legacy
  −80 vs crowd and hides that the system has beaten the crowd since Jun 15. A
  recent-window view is a useful next addition.
