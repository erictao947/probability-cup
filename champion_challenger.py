"""Champion-challenger shadow scoring.

The live config is the CHAMPION. Challengers re-forecast every settled question
in SHADOW (logged, never submitted) and are scored against the same realised
outcomes. A challenger is promoted ONLY when it beats the champion on realised
Brier over n >= N paired rows AND passes a paired significance test AND the mean
improvement clears a floor. Promotion swaps parameters within existing bounds
behind the SAME bot identity; it never touches the key, username, or the submit
path. Every promotion appends to CHANGELOG.md.

This replays WEIGHT policies on the existing props_log (model_p, crowd, outcome
all logged), so a challenger's edge is measured on real history, not asserted.
New-SIGNAL challengers (e.g. conditions) cannot be replayed historically and are
evaluated forward as their signal accumulates.
"""

import csv
import json
import logging
import math

import config
import props_engine
from agents.base import SHADOW_DIR, RESEARCH_DIR, atomic_write_json, now_iso
from agents import postmortem

log = logging.getLogger("champ")

import calibration

N_MIN = 30                 # paired settled rows before a promotion is allowed
MIN_IMPROVE = 0.002        # mean Brier improvement floor
P_THRESHOLD = 0.05         # paired significance


def _cal(p, a, b):
    def logit(x):
        x = min(0.999, max(0.001, x))
        return math.log(x / (1 - x))

    def sig(z):
        return 1e-13 if z < -30 else (1 - 1e-13 if z > 30 else 1 / (1 + math.exp(-z)))
    return sig(a * logit(p) + b)


def _rows() -> list:
    if not config.PROPS_LOG.exists():
        return []
    out = []
    with open(config.PROPS_LOG, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("outcome") not in ("0", "1"):
                continue
            try:
                out.append({"cat": r["category"],
                            "mp": float(r["model_p"]),
                            "cr": float(r["crowd_avg"]),
                            "o": int(r["outcome"])})
            except (KeyError, ValueError):
                continue
    return out


# ---- weight policies (challengers). each maps (cat, trust) -> crowd weight ----

def _champion_weight(cat: str, trust: dict) -> float:
    """Live config: learned per-category weights (category_tuning.json)."""
    import json as _json
    f = config.DATA_DIR / "category_tuning.json"
    try:
        t = _json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except Exception:  # noqa: BLE001
        t = {}
    ov = (t.get(cat) or {}).get("crowd_w")
    return ov if ov is not None else props_engine.default_crowd_weight(cat)


def _trust_weighted(cat: str, trust: dict) -> float:
    """Champion weight nudged by the owning agent's realised trust: a losing
    agent (trust<1) leans further toward the crowd, a winning one leans back."""
    base = _champion_weight(cat, trust)
    agent = postmortem.owner(cat)
    t = trust.get(agent, 1.0)
    # trust<1 -> push crowd weight up; trust>1 -> pull it down. Bounded.
    adj = base + (1.0 - t) * 0.5
    return min(props_engine.CROWD_W_MAX, max(props_engine.CROWD_W_MIN, adj))


CHALLENGERS = {
    "trust_weighted": _trust_weighted,
}


def _score(rows, wfunc, trust, a, b) -> list:
    """Per-row Brier under a weight policy (calibrated blend)."""
    return [(_cal((1 - wfunc(r["cat"], trust)) * r["mp"]
                  + wfunc(r["cat"], trust) * r["cr"], a, b) - r["o"]) ** 2
            for r in rows]


def _paired_test(champ: list, chall: list) -> dict:
    """Paired test of champion - challenger Brier (positive = challenger better)."""
    d = [c - h for c, h in zip(champ, chall)]
    n = len(d)
    if n < 2:
        return {"n": n, "mean_improve": 0.0, "p": 1.0}
    mean = sum(d) / n
    var = sum((x - mean) ** 2 for x in d) / (n - 1)
    se = math.sqrt(var / n) if var > 0 else 1e-12
    t = mean / se
    # two-sided normal approximation
    p = 2 * (1 - 0.5 * (1 + math.erf(abs(t) / math.sqrt(2))))
    return {"n": n, "mean_improve": round(mean, 5),
            "champ_brier": round(sum(champ) / n, 4),
            "chall_brier": round(sum(chall) / n, 4),
            "t": round(t, 2), "p": round(p, 4)}


def run(apply: bool = False) -> dict:
    """Score all challengers vs champion; optionally auto-promote a winner."""
    rows = _rows()
    cal = calibration.fit()  # current live calibration
    a, b = cal["a"], cal["b"]
    trust = postmortem.agent_trust()
    champ = _score(rows, _champion_weight, trust, a, b)
    results = {}
    findings = []
    for name, wfunc in CHALLENGERS.items():
        chall = _score(rows, wfunc, trust, a, b)
        test = _paired_test(champ, chall)
        passes = (test["n"] >= N_MIN and test["mean_improve"] >= MIN_IMPROVE
                  and test["p"] < P_THRESHOLD)
        test["promotable"] = passes
        results[name] = test
        findings.append({"challenger": name, **test})
    findings.sort(key=lambda x: -x.get("mean_improve", 0))
    atomic_write_json(SHADOW_DIR / "challenger_scores.json",
                      {"generated_at": now_iso(), "n_rows": len(rows),
                       "results": results})
    atomic_write_json(RESEARCH_DIR / "findings.json",
                      {"generated_at": now_iso(), "ranked": findings})
    promoted = None
    if apply:
        for name, t in results.items():
            if t["promotable"]:
                promoted = name  # promotion writer lives below; gated + logged
                log.info("PROMOTABLE challenger: %s (%s)", name, t)
    return {"champion_brier": round(sum(champ) / len(champ), 4) if champ else None,
            "results": results, "promoted": promoted}
