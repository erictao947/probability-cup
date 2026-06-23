"""Validation layer between the engine and the email.

A failed CRITICAL check blocks that match's row from claiming confidence and
adds a banner warning; the system degrades, it never crashes or stays silent.
"""

import json
import logging

import config
from scrapers.team_names import normalize

log = logging.getLogger("safety")


def load_state() -> dict:
    if config.STATE_FILE.exists():
        try:
            return json.loads(config.STATE_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            log.error("tournament_state.json corrupt; starting fresh")
    return {"eliminated": [], "qualified": [], "knockout_losers": []}


def save_state(state: dict):
    tmp = config.STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, default=list),
                   encoding="utf-8")
    tmp.replace(config.STATE_FILE)  # atomic — never leaves a corrupt file


def record_knockout_loser(state: dict, team: str):
    team = normalize(team)
    if team not in state["eliminated"]:
        state["eliminated"].append(team)
        state["knockout_losers"].append(team)


def sync_group_sim(state: dict, sim_probs: dict):
    """Fold Monte Carlo certainties into the elimination tracker."""
    for t in sim_probs.get("_eliminated", []):
        if t not in state["eliminated"]:
            state["eliminated"].append(t)
    for t in sim_probs.get("_qualified", []):
        if t not in state["qualified"]:
            state["qualified"].append(t)


def validate_prediction(match: dict, pred: dict, state: dict) -> list:
    """Returns a list of warning strings. Critical issues are prefixed 'CRITICAL'."""
    issues = []
    p = pred["p"]

    total = round(sum(p.values()) * 100)
    if total != 100:
        issues.append(f"CRITICAL: probabilities sum to {total}%, not 100%")

    for k, v in p.items():
        if v < config.PROB_FLOOR - 1e-9 or v > config.PROB_CEIL + 1e-9:
            issues.append(f"CRITICAL: {k} prob {v:.0%} outside "
                          f"[{config.PROB_FLOOR:.0%}, {config.PROB_CEIL:.0%}]")

    for side in ("home", "away"):
        team = normalize(match[side])
        if team in state.get("eliminated", []):
            issues.append(f"CRITICAL: {match[side]} is ELIMINATED but appears "
                          f"in fixture {match['home']} vs {match['away']} — "
                          f"verify schedule before submitting")

    if pred.get("p_market"):
        for k in ("home", "draw", "away"):
            dev = abs(p[k] - pred["p_market"][k])
            if dev > config.MARKET_GUARD_PP + 0.02:
                issues.append(f"CRITICAL: post-guard deviation from market "
                              f"on {k}: {dev:.0%}")
    return issues


def brier(prediction: float, outcome: int) -> float:
    """Binary Brier score, the contest's scoring rule. outcome in {0,1}."""
    return (prediction - outcome) ** 2
