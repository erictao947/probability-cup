"""Agent orchestrator (shadow layer).

Runs the specialist-agent roster every cron tick ALONGSIDE the live main.py,
in SHADOW: it gathers signals, scores agents, runs the champion-challenger, and
checks coverage, but it does NOT submit. The live bot (main.py) remains the only
thing that posts to the platform, under the unchanged identity, until a
challenger is proven and promoted. This is how the system "constantly iterates"
without risking standing.

main.py calls run_shadow() at the end of its run, wrapped so it can never block
or break submission.

Kickoff-aware intent: agents are cheap and idempotent, so every tick runs the
full set; the offsets that matter (T-75m lineups, T-20m closing) are captured
because the cron fires every ~30-120 min and each agent re-reads live state.
"""

import logging

from agents.base import STATUS_DIR, atomic_write_json, now_iso, read_json
from agents.conditions import ConditionsAgent
from agents.coverage import CoverageAgent
from agents.lineup import LineupAgent
from agents.referee import RefereeAgent
from agents.redteam import RedTeamAgent
import champion_challenger
from agents import postmortem

log = logging.getLogger("orchestrator")

# Signal agents that run each tick. Add new agents here as they are built.
SIGNAL_AGENTS = [ConditionsAgent, LineupAgent, RefereeAgent]


def _matches_ctx() -> dict:
    """Upcoming matches with venue + datetime for the signal agents."""
    try:
        from scrapers import schedule_scraper
        ms = schedule_scraper.upcoming()
    except Exception:  # noqa: BLE001
        log.exception("schedule fetch failed in orchestrator")
        ms = []
    return {"matches": ms}


def run_shadow(answers: "list | None" = None) -> dict:
    """One shadow pass. `answers` (optional) = the live answers main.py just
    built, so the red-team and coverage agents can validate what shipped."""
    health = {"generated_at": now_iso(), "agents": {}, "ok": True}
    ctx = _matches_ctx()

    # 1. signal agents (write signals/*.json, always degrade)
    for cls in SIGNAL_AGENTS:
        ag = cls()
        env = ag.run(ctx)
        health["agents"][ag.name] = {"fallback": env["fallback"],
                                     "reason": env.get("fallback_reason"),
                                     "n": len(env.get("data") or {})}

    # 2. post-mortem: per-agent + per-category realised Brier
    try:
        pm = postmortem.run()
        health["agents"]["postmortem"] = {
            "fallback": False,
            "agents_scored": len(pm.get("agents") or {})}
        health["trust"] = postmortem.agent_trust()
    except Exception as e:  # noqa: BLE001
        health["agents"]["postmortem"] = {"fallback": True, "reason": str(e)[:120]}
        health["ok"] = False

    # 3. champion-challenger shadow scoring (report-only; gated promotion)
    try:
        cc = champion_challenger.run(apply=False)
        health["agents"]["champion_challenger"] = {
            "fallback": False, "champion_brier": cc.get("champion_brier"),
            "promotable": [n for n, t in cc.get("results", {}).items()
                           if t.get("promotable")]}
    except Exception as e:  # noqa: BLE001
        health["agents"]["champion_challenger"] = {"fallback": True,
                                                   "reason": str(e)[:120]}
        health["ok"] = False

    # 3b. edge-research: mine settled props for systematic crowd biases.
    # Report-only: a finding becomes actionable ONLY if its base-rate debias
    # also improves Brier on a temporal holdout (most do not — they overfit).
    try:
        import edge_research
        er = edge_research.mine()
        bt = edge_research.backtest_debias()
        health["agents"]["edge_research"] = {
            "fallback": False,
            "significant_biases": [f["category"] for f in er["significant"]],
            "debias_oos_improvement": bt["oos_improvement"],
            "debias_actionable": bt["oos_improvement"] > 0.002}
    except Exception as e:  # noqa: BLE001
        health["agents"]["edge_research"] = {"fallback": True,
                                             "reason": str(e)[:120]}

    # 4. coverage: nothing closes unanswered
    cov = CoverageAgent().run(ctx)
    health["agents"]["coverage"] = {"fallback": cov["fallback"],
                                    "coverage_pct": (cov.get("data") or {}).get("coverage_pct"),
                                    "missing_n": (cov.get("data") or {}).get("missing_n")}

    # 5. red-team: validate the live answers (fail closed)
    if answers:
        rt = RedTeamAgent().run({"answers": answers})
        blocked = [mid for mid, v in (rt.get("data") or {}).items()
                   if not v.get("ok")]
        health["agents"]["redteam"] = {"fallback": rt["fallback"],
                                       "blocked": blocked, "n": len(answers)}
        if blocked:
            health["ok"] = False

    atomic_write_json(STATUS_DIR / "health.json", health)
    return health


def health() -> dict:
    return read_json(STATUS_DIR / "health.json", default={"ok": None})
