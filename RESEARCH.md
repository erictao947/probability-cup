# Agent 1 — Research Findings

## 1. Competition format (verified June 11, 2026)

**Sources:** sportspredict.com/probabilitycup, sportspredict.com/probabilitycup/scoring,
press coverage (The Star, House of Strauss). The Jump Trading page returns 403 to
scripts; the play.sportspredict.com app is JS-rendered (verify question wording
manually in browser — see WARNINGS in daily email).

**Verified facts:**
- Questions are **BINARY** with a 0–100% probability slider. Example shown on the
  official page: *"Will Argentina defeat France?"* — NOT a single 3-way submission.
- **1000+ questions across 104 matches**, 39 days. Markets close at kickoff
  ("the last second before matches start"). You can update until then.
- **Scoring:** per question, Brier = (prediction − outcome)², outcome ∈ {0, 1}.
- **Relative scoring:** points = (field-average Brier − your Brier) × 100.
  Cumulative total ranks the leaderboard (not average!).
- **Stage multipliers:** Group 1×, Elimination rounds 2×, Final 3×.

**Strategic implications (carried to Agent 2):**
1. **Answer every question.** Points are cumulative; skipping a question where we
   beat the average forfeits expected points. Expected points per question =
   100 × (avg_field_brier − our_brier) × multiplier.
2. Brier is a **proper scoring rule** — reporting our true probability estimate
   maximizes expected score. No game-theoretic distortion needed for ranking well;
   slight variance-seeking only matters at the very top late in the event.
3. Knockouts are worth 2–3× — accuracy there matters most; weights will be
   re-optimized after the group stage.
4. With 1000+ questions, the law of large numbers favors calibration over luck.
   The crowd average IS the benchmark — beating casual public predictions with
   vig-free market odds is the established way to do that.

**Unverified (must check in browser, flagged in emails):** whether knockout
"Will A defeat B?" means 90 minutes or "advances". The system computes BOTH and
the email prints both with guidance.

## 2. Brier optimization — literature consensus

- Brier is minimized in expectation by the true probability (Brier 1950; proper
  scoring rules, Gneiting & Raftery 2007).
- For soccer, **bookmaker odds with vig removed are the strongest single
  predictor** of match outcomes (Forrest, Goddard & Simmons 2005; Štrumbelj 2014 —
  multiplicative vig removal is a good default). Typical 3-way Brier for markets at
  World Cups ≈ 0.19–0.21 vs ~0.22 for Elo-only and 0.245 for "always 40/25/35".
- **Elo ratings** (eloratings.net World Football Elo) are nearly as good and are
  independent enough to add value in an ensemble (Lasek et al. 2013: Elo variants
  beat FIFA rankings significantly).
- FIFA rankings underperform Elo (pre-2018 formula badly; post-2018 SUM formula is
  itself Elo-like but truncated). Use only as a sanity cross-check.
- Ensembles of market + ratings beat either alone by a small, consistent margin
  (Wunderlich & Memmert 2018). Shrinking extreme probabilities slightly toward the
  market reduces tail risk.
- Never submit 0% or 100%: a single wrong certain answer costs 1.00 × multiplier.
  Clip to [2%, 98%].

## 3. Data sources (all public, no API keys)

| Source | URL | Gives | Reliability |
|---|---|---|---|
| ESPN public JSON | site.api.espn.com/apis/site/v2/sports/soccer/fifa.world/scoreboard?dates=YYYYMMDD-YYYYMMDD | Schedule, kickoff times (UTC), live status, final scores, **DraftKings 3-way moneylines** (odds[].moneyLine, drawOdds.moneyLine), venues | Verified working 2026-06-11. JSON, stable for years. PRIMARY. |
| eloratings.net TSV | eloratings.net/World.tsv + eloratings.net/en.teams.tsv | Current Elo rating per team (col 4), code→name map | Verified working 2026-06-11. Plain TSV. PRIMARY for ratings. |
| Wikipedia | en.wikipedia.org/wiki/2026_FIFA_World_Cup (+ group articles) | Schedule/results fallback, standings | Static HTML, very stable. FALLBACK. |
| Oddschecker | oddschecker.com/football/world-cup | Multi-book odds | Aggressive bot-blocking; treat as best-effort FALLBACK. |
| Manual odds CSV | data/manual_odds.csv | User-entered odds | Last-resort fallback, always works. |

Form: rather than scraping fbref (xG for national teams is sparse and
fbref rate-limits hard), compute form as **30-day Elo delta** from our own daily
Elo snapshots (data/elo_history.json). Zero extra network risk.

## 4. 2026 format implications

- 48 teams, 12 groups of 4 → top 2 + **8 best third-placed** of 12 advance to a
  Round of 32. 104 matches total (72 group, 32 knockout).
- Best-3rd math: 4 points virtually always advances a 3rd-place team (historically
  in 24-team WCs and Euros, 4 pts always advanced; with 8 of 12 advancing it is
  even softer — **3 points with decent GD usually advances**). Expect draws-suit-
  both endgames and dead rubbers → final-round group matches need motivation
  adjustments most models skip. We simulate all 12 groups jointly (Monte Carlo)
  to detect these situations.
- Round of 32 means 2× multiplier applies to 16 extra matches including weaker
  3rd-place sides → more upset potential; don't over-trust favorites there.

## 5. Operational research

- **Email:** Gmail SMTP over SSL port 465 with an App Password
  (Google Account → Security → 2-Step Verification → App passwords). Env vars:
  `PC_GMAIL_ADDRESS`, `PC_GMAIL_APP_PASSWORD`, `PC_RECIPIENT` (optional), `PC_TIMEZONE`.
- **Keep-awake macOS:** `caffeinate -dims` (display, idle, disk, system asserts).
  `pmset -g batt` reports "AC Power"/"Battery Power" for power-source detection.
  Also set System Settings → Battery → Options → "Prevent automatic sleeping on
  power adapter when the display is off".
- **Keep-awake Windows:** `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED |
  ES_DISPLAY_REQUIRED)` via ctypes needs no admin; `powercfg /change
  standby-timeout-ac 0` (+ hibernate-timeout-ac 0) as belt-and-braces (admin).
  AC detection via `GetSystemPowerStatus` ACLineStatus.
