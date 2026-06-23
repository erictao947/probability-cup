"""Post-mortem specialist.

Owns: settling + scoring. From the settled props_log it computes realised Brier
PER question category AND per contributing modeler-agent, ours vs the crowd,
and writes perf/by_agent.json and perf/by_category.json. The blender reads the
per-agent trust to weight each modeler by its proven edge (shrunk by n/(n+K)).

This is honest attribution from real outcomes: each settled question is owned by
exactly one modeler-agent (the one whose category it is), so an agent's realised
Brier is the mean Brier of the questions it answered. An agent that loses to the
crowd over enough questions earns a trust below 1; one that beats it earns above.
"""

import csv
import logging

import config
from agents.base import PERF_DIR, atomic_write_json, now_iso

log = logging.getLogger("agent.postmortem")

# Which modeler-agent owns which question category.
CATEGORY_OWNER = {
    "result": "result_modeler", "advance": "result_modeler",
    "total_goals": "goals_modeler", "btts": "goals_modeler",
    "btts_total": "goals_modeler", "team_goals": "goals_modeler",
    "team_scores": "goals_modeler", "goals_h2h": "goals_modeler",
    "clean_sheet": "goals_modeler", "ht_tied": "goals_modeler",
    "ht_lead": "goals_modeler", "first_goal": "goals_modeler",
    "corners_count": "count_modeler", "corners_h2h": "count_modeler",
    "fouls_count": "count_modeler", "fouls_h2h": "count_modeler",
    "cards_count": "count_modeler", "cards_h2h": "count_modeler",
    "sot_count": "count_modeler", "sot_h2h": "count_modeler",
    "offsides_count": "count_modeler", "offsides_h2h": "count_modeler",
    "pen_or_red": "count_modeler", "penalty": "count_modeler",
    "red_card": "count_modeler",
    "player_goal": "player_modeler", "player_ga": "player_modeler",
    "player_sot": "player_modeler",
    "combo": "blender", "unclassified": "blender",
}

SHRINK_K = 20.0   # trust shrinks toward 1.0 (neutral) by n/(n+K)


def owner(category: str) -> str:
    return CATEGORY_OWNER.get(category, "count_modeler")


def _settled_rows() -> list:
    if not config.PROPS_LOG.exists():
        return []
    with open(config.PROPS_LOG, newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r.get("outcome") in ("0", "1")]


def _agg(rows: list) -> dict:
    """Brier stats for a row set.

    The ours-vs-crowd comparison (and trust) is computed ONLY over the paired
    subset where BOTH briers exist, so the means are apples-to-apples. The
    overall ours mean (all settled rows) is reported separately as
    `brier_ours_all` for context.
    """
    ours_all = [float(r["brier_ours"]) for r in rows if r.get("brier_ours")]
    paired = [r for r in rows
              if r.get("brier_ours") and r.get("brier_crowd")]
    po = [float(r["brier_ours"]) for r in paired]
    pc = [float(r["brier_crowd"]) for r in paired]
    edge = sum(c - o for o, c in zip(po, pc))
    return {
        "n": len(rows),
        "n_vs_crowd": len(paired),
        "brier_ours": round(sum(po) / len(po), 4) if po else None,
        "brier_crowd": round(sum(pc) / len(pc), 4) if pc else None,
        "brier_ours_all": round(sum(ours_all) / len(ours_all), 4)
        if ours_all else None,
        "edge_total_pts": round(edge * 100, 1),
    }


def _trust(stats: dict) -> float:
    """Per-agent trust multiplier from realised edge, shrunk by evidence.

    1.0 = neutral. >1 means the agent beats the crowd (give its model more
    weight); <1 means it loses (lean toward the crowd). Bounded [0.5, 1.5].
    """
    n = stats.get("n_vs_crowd") or 0
    bo, bc = stats.get("brier_ours"), stats.get("brier_crowd")
    if not n or bo is None or bc is None:
        return 1.0
    # raw signal: relative Brier advantage vs crowd, scaled
    raw = 1.0 + (bc - bo) / max(bc, 1e-6)
    shrink = n / (n + SHRINK_K)
    trust = 1.0 + shrink * (raw - 1.0)
    return round(min(1.5, max(0.5, trust)), 3)


def run() -> dict:
    """Compute and persist per-agent and per-category attribution."""
    rows = _settled_rows()
    by_cat, by_agent = {}, {}
    for r in rows:
        by_cat.setdefault(r["category"], []).append(r)
        by_agent.setdefault(owner(r["category"]), []).append(r)

    cat_out = {c: _agg(rs) for c, rs in sorted(by_cat.items())}
    agent_out = {}
    for a, rs in sorted(by_agent.items()):
        stats = _agg(rs)
        stats["trust"] = _trust(stats)
        stats["categories"] = sorted({r["category"] for r in rs})
        agent_out[a] = stats

    atomic_write_json(PERF_DIR / "by_category.json",
                      {"generated_at": now_iso(), "categories": cat_out})
    atomic_write_json(PERF_DIR / "by_agent.json",
                      {"generated_at": now_iso(), "agents": agent_out})
    return {"agents": agent_out, "categories": cat_out}


def agent_trust() -> dict:
    """{agent: trust} read back for the blender (defaults to neutral)."""
    from agents.base import read_json
    data = read_json(PERF_DIR / "by_agent.json", default={})
    return {a: s.get("trust", 1.0)
            for a, s in (data.get("agents") or {}).items()}
