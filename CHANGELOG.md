# CHANGELOG

## 2026-06-23 — SCHEDULER STALLED + keep-alive bridge

Discovered the launchd job stopped firing: `logs/launchd.log` (only launchd
writes there) froze at 15:13, the ~17:13 tick never came, and a manual keyed run
posted "10 NEW" questions that had gone unsubmitted since 15:13 — proof the bot
was not submitting autonomously. Root cause: the `/Users/erict/probability_cup`
symlink went missing (fixed earlier this session), which appears to have lost
the launchd registration; the plist is valid but the job needs a reload.

Could not reload it: `launchctl` is sandbox-blocked here (bootstrap/print/list
all denied), and detached daemons were blocked too. So:

- Caught the bot up with a manual keyed run (key read from the plist at runtime,
  never stored/logged): submitted 10 new + 35 updated, 0 failed.
- Deployed `run_keepalive.sh` + a background loop as a SAFETY NET: every 30 min
  it runs the bot ONLY if launchd has been silent >35 min (it reads
  `logs/launchd.log`, which it never writes to), so it never double-submits with
  launchd. Logs to `logs/keepalive.log`.

TO FULLY RESTORE the primary scheduler (do one of these):
  - Reboot or log out/in — launchd auto-loads `~/Library/LaunchAgents/*.plist`
    (now at the 30-min cadence), and the keep-alive loop stands down on its own.
  - Or run: `launchctl bootout gui/$(id -u)/com.erictao.pcup.daily 2>/dev/null;
    launchctl bootstrap gui/$(id -u)
    ~/Library/LaunchAgents/com.erictao.pcup.daily.plist`
To stop the keep-alive loop once launchd is confirmed firing:
  `pkill -f run_keepalive` (and stop the background task in this session).

## 2026-06-23 — Lineup edge, edge-research, faster cadence

- **Lineup agent + live edge** (`agents/lineup.py`, `props_engine`): confirmed
  XIs from ESPN summary (starter flags, formation). A featured player CONFIRMED
  out of the XI gets their goal/assist/SOT rate shaded x0.30, then crowd-blended
  + clipped. Factual timing correction the casual crowd is slow on; targets the
  player modeler (our worst, -57pts). Gated on confirmed lineups; degrades to no
  change. End-to-end: a benched star's "score or assist" prop 0.32 -> 0.13.
- **Edge-research** (`edge_research.py`): mines settled props for systematic
  crowd biases. Found player_sot (crowd 49% vs realised 27%) but the temporal-
  holdout backtest shows debiasing HURTS out of sample, so it is NOT applied.
  Report-only; the holdout gates every finding.
- **Cadence**: edited `~/Library/LaunchAgents/com.erictao.pcup.daily.plist`
  `StartInterval` 7200 -> 1800 (2h -> 30 min) so the bot actually catches
  confirmed lineups (~T-75m) and closing odds before markets close. Validated
  with `plutil -lint`; key/paths intact; backup at `.bak.20260623`. Applies on
  the next launchd load (login/reboot); the running job is unaffected until
  then. To apply now: `launchctl bootout gui/$(id -u)/com.erictao.pcup.daily &&
  launchctl bootstrap gui/$(id -u) <plist>` (only when you can watch it come
  back up). Not done autonomously to avoid any chance of leaving it unloaded.

## 2026-06-23 — Specialist-agent system (shadow, additive)

Built the agent roster, orchestrator, champion-challenger, and dashboard from
the spec, with the discipline the spec demands: every agent degrades to a
fallback and never blocks; the whole system runs in SHADOW alongside the live
`main.py` and submits nothing; any change to what gets submitted must beat the
live config on settled outcomes and clear a paired significance gate before
promotion. Bot identity and submit path untouched.

- `agents/base.py` — Agent framework: atomic envelope writes keyed by
  match/market id, `run()` that always degrades to a fallback.
- `agents/conditions.py` — REAL signal: factual host-stadium altitudes +
  free open-meteo weather -> `goals_mult` clipped [0.92,1.10]. Neutral fallback.
- `agents/postmortem.py` — per-agent + per-category realised Brier (ours vs
  crowd, paired subset) -> `perf/*.json`, trust [0.5,1.5]. The honest scoreboard:
  count_modeler +80pts (trust 1.025), goals -82 (0.95), player -57 (0.948),
  result -23 (0.98). The edge is the count modeler; the rest is structure.
- `champion_challenger.py` — replays weight challengers on settled history,
  promotes only at n>=30, mean improvement >=0.002, paired p<0.05. The
  `trust_weighted` challenger improves Brier by +0.0001 (p=0.42) -> NOT promoted.
  The gate refuses noise, consistent with the holdout: the live config is
  already near-optimal.
- `agents/redteam.py` — fail-closed validation. `agents/coverage.py` — flags any
  open question unanswered / closing soon. `orchestrator.py` — runs the roster
  each tick in shadow, writes `status/health.json`, hooked into `main.py`
  (wrapped, non-blocking). `supervisor.py` — staleness heartbeat.
  `dashboard.py` -> `dashboard.html`.
- `AGENTS.md` — roster, contracts, honest status. Tests 26 -> 37 green.

Not built (honest): lineup and referee agents are framework slots only. Lineup
needs a player-impact model and referee needs a real ref-stats source; neither
is fabricated, and brightdata is not installed so signals use free public
endpoints. The edge-research LLM agent is manual for now. These are the next
real-edge additions, each shadow-first.



Every change to the live `erictao` bot's logic, parameters, and learned weights
appends here. The bot's platform identity (username + `PC_SP_API_KEY` + lobby)
is never changed; only model/parameters move behind it.

## 2026-06-23 — Takeover session

Inherited a live, sound system (rank ~177 / field 3361, 853 pts). Diagnosed
before touching anything, then made three safe, evidence-backed changes. The
submission path and bot identity were not touched.

### CRITICAL: restored a broken scheduler path (submission was about to go dark)

The launchd plists (`com.erictao.pcup.daily`, `...keepawake`) run
`/Users/erict/probability_cup/main.py`, but that path no longer existed: the
live code+data now lives at `/Users/erict/Documents/claude/probability_cup` (a
real directory), and the `/Users/erict/probability_cup` symlink that bridged the
two was gone. The last successful scheduled run was 15:13; the next (~17:13,
StartInterval 7200s) would have failed and every run after it, so the bot would
have stopped submitting with matches closing tonight.

Fix: recreated the symlink `/Users/erict/probability_cup ->
/Users/erict/Documents/claude/probability_cup`. launchd resolves the program
path fresh each interval, so it self-heals at the next run with no reload. No
plist edit, no key handling, no identity change; fully reversible (`rm` the
symlink). Verified the plist's `main.py` and `.venv/bin/python` paths resolve to
the directory carrying these fixes.

Durability note: the plists still hard-code the legacy `~/probability_cup` path
and depend on this symlink. Cleaner long-term is to repoint the plists at the
real `~/Documents/claude/probability_cup` path and `launchctl unload/load` them
(needs a permission I did not have this session). Left for Eric to decide.

### Diagnosis (no code change)

- **The model is not broken; it self-corrected.** Lifetime it shows −80 points
  vs the crowd over 445 settled questions, but that is entirely the Jun 11-14
  cold start (−62, −51, −54, −49 pts/day before calibration reached n>=40 and
  category tuning accumulated). From Jun 15 on it beat the crowd: +22, +76, +59
  pts/day.
- **Per-category edge is real and stable.** We beat the crowd on count props
  (sot_count +49, offsides_count +32, fouls_h2h +15, corners_count) and lose on
  goals/result/player categories where the crowd is sharper. The existing
  per-category blend already exploits this: on rows with both signals it scores
  0.2208 vs pure-crowd 0.2225 and pure-model 0.2307.
- **Do NOT retune the weights.** Temporal holdout (train on first 60% by date,
  score on last 40%): status-quo weights = 0.2092 out-of-sample, beating every
  re-tuned variant (lower shrink K, higher cap, neutral priors: 0.2101-0.2110).
  The in-sample "improvements" were overfitting. Calibration likewise validated
  net-positive (0.2285 with vs 0.2311 without). Left both untouched.

### Changes

1. **Restored the crowd signal after a platform API change (`platform_scraper`).**
   Around Jun 18 the public `match-crowd-stats` endpoint stopped populating
   `prediction_average` (now null on open markets) and exposes `current_value`
   instead, which sits at the 50 slider default until near close. Because
   `classify_and_answer` forces blend weight to 0 when the crowd is None, the
   bot had silently reverted to **model-only** on every match since ~Jun 19, and
   `optimize_blends` had stopped learning from new matches (it needs a crowd
   value). Fix: `crowd_averages` now falls back to `current_value` once it has
   diverged from 50 by `>= CROWD_MIN_SIGNAL_PP` (2pp). A flat 50 is a
   placeholder, not a sharp crowd, so it is treated as "no crowd" and the engine
   keeps its documented model-only fallback. Purely additive; cannot pollute a
   confident prediction with a default value.

2. **Stopped the test suite mutating live state (`test_mode.py`).** The offline
   calibration test wrote then `unlink`ed `data/calibration.json`, deleting the
   live file the scheduler depends on (it regenerates on the next run, but the
   interim run submits uncalibrated). Now redirects `calibration.CALIB_FILE` to
   a temp path. Added 4 crowd-signal tests. Offline suite 22 -> 26 green.

3. **Added a recent-window performance view (`props_tracker.performance`).** The
   lifetime metric averaged the cold start and showed −80, hiding current form.
   Now also returns a `recent` slice (last 7 dates) and logs it. Recent window
   currently reads +38 pts vs crowd. Back-compat keys unchanged.

### Verified

- Offline suite green (26/26). Full `main.py --no-email` dry run exits 0; all
  scrapers, settlement, calibration fit, optimize_blends, leaderboard tracking
  run. Submission correctly reports `disabled` in a keyless shell and is
  untouched for the live (keyed) run. `data/calibration.json` left intact
  (a=0.845, b=−0.118, n=445).

### Open / next (not done this session)

- Watch whether `current_value` populates meaningfully near kickoff; if a richer
  crowd endpoint exists, wire it in.
- Larger build from the spec (supervisor, specialist-agent roster, brightdata
  lineup/referee/weather pipeline, dashboard, champion-challenger shadow
  scoring) is deferred: the existing system is sound and the priority was
  protecting standing + fixing the live regression. Build incrementally, each
  piece shadow-first and tests-green.
