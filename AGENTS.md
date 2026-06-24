# Specialist-agent roster

The system is built from specialist agents. Each owns ONE external source or ONE
question category, writes a timestamped envelope keyed by match_id/market_id, and
ALWAYS degrades to a documented fallback (it never blocks). The orchestrator runs
them every cron tick in SHADOW alongside the live `main.py`; nothing an agent
produces is submitted until a challenger beats the live config on settled
outcomes and clears the significance gate. The bot identity and submit path
(`PC_SP_API_KEY`, lobby, `erictao-engine`) are never touched.

Contract: see `agents/base.py`. Envelope =
`{agent, generated_at, fallback, fallback_reason, data:{id:{...}}}`.

## Honest status

The edge does not scale with agent count. Per-agent attribution from real
settled data (`perf/by_agent.json`) shows the truth: the **count modeler** beats
the crowd (+80 pts), while goals / player / result modelers lose to it. So the
live forecasting value sits in one place, and the rest of the roster is the
structure that measures, protects, and compounds it. New signal agents are built
against free public endpoints the plain-Python cron can reach (open-meteo, ESPN);
brightdata is an optional upgrade, not a live dependency (it is not installed).

## Roster

### Signal specialists (own an external source -> `signals/*.json`)

| agent | owns | status |
|---|---|---|
| conditions | venue altitude (factual host-stadium elevations) + open-meteo weather -> `goals_mult` clipped [0.92,1.10] | BUILT, real. Fallback: neutral. |
| lineup | confirmed XI / absences at ~T-75m (ESPN summary starter flags) | BUILT, live. A featured player confirmed OUT shades their prop x0.30. Fallback: no change. |
| referee | assigned official (ESPN gameInfo) + that ref's cards/fouls learned from observed WC matches | BUILT, live. Shrunk n/(n+4), gated >=2 games, bounded [0.7,1.4]; tilts cards/fouls models. Near-neutral now, sharpens by knockouts. Fallback: 1.0. |
| market | multi-book de-vig + line movement | exists in `scrapers/odds_scraper.py`; not yet wrapped as an agent. |
| crowd | platform `prediction_average` / `current_value` + drift | exists in `scrapers/platform_scraper.py` (see CHANGELOG: API changed Jun 18). |
| form | Elo level, 30d delta, motivation | exists in `scrapers/elo_scraper.py` + `prediction_engine.py`. |

### Modeling specialists (own a question category -> the live answer)

| agent | categories | where |
|---|---|---|
| result_modeler | result, advance | `prediction_engine.py` |
| goals_modeler | total_goals, btts, team_*, goals_h2h, ht_*, first_goal, clean_sheet | `props_engine.py` |
| count_modeler | corners/fouls/cards/sot/offsides counts + h2h, pen_or_red | `props_engine.py` |
| player_modeler | player_goal, player_ga, player_sot | `props_engine.py` + `scrapers/player_scraper.py` |

These are scored per-agent by `agents/postmortem.py` (realised Brier vs crowd,
paired subset) which assigns each a trust in [0.5,1.5].

### Decision + oversight specialists

| agent | role | file |
|---|---|---|
| blender | the only thing that emits a submittable probability; per-category weights (validated) + per-agent trust (challenger only) | `props_engine.classify_and_answer` (live); trust via `postmortem.agent_trust` |
| calibration | global Platt fit, gated n>=40, net-positive | `calibration.py` |
| redteam | adversarial fail-closed validation (clips, crowd distance, missing id) -> `decisions/validated.json` | `agents/redteam.py` |
| coverage | every open question answered before close; flags closing-soon gaps -> `status/coverage.json` | `agents/coverage.py` |
| post-mortem | per-agent + per-category realised Brier, trust weights -> `perf/*.json` | `agents/postmortem.py` |
| edge-research | the one LLM-judgment slot: mine settled props for crowd biases | not built (manual for now) |

## Orchestration

- `orchestrator.run_shadow()` — runs signal agents, post-mortem, champion-
  challenger, coverage, red-team each tick; writes `status/health.json`. Called
  from `main.py` (wrapped, non-blocking). SHADOW only.
- `champion_challenger.py` — replays weight challengers on settled history;
  promotes only at n>=30, mean improvement >=0.002, paired p<0.05. Currently no
  challenger passes (the live config is already near-optimal).
- `supervisor.py` — heartbeat; alarms if health is stale > 180 min.
- `dashboard.py` — regenerates `dashboard.html` (rank, recent edge, per-agent
  trust, per-category edge, challenger status, coverage, health).

## Adding a new agent

1. Subclass `agents.base.Agent`, set `name` + `out_dir`, implement
   `collect(ctx)` and `fallback(ctx)`. Never raise; degrade.
2. Add it to `orchestrator.SIGNAL_AGENTS` (writes its signal each tick).
3. Add a champion-challenger config that uses its signal; let it PROVE itself in
   shadow before it touches a live submission.
4. Add an offline test for its logic AND its fallback.
