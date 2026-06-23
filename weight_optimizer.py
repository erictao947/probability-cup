"""Weekly weight re-optimization (suggestions only — never self-modifying).

Grid-searches the market weight on settled predictions, recomputing what the
blend WOULD have scored. Suggests a change only when the evidence bar in
STRATEGY.md is met (n >= 20 settled matches, mean Brier improvement >= 0.002).
"""

import csv
import logging

import config
from safety_checks import brier

log = logging.getLogger("optimizer")

MIN_MATCHES = 20
MIN_IMPROVEMENT = 0.002


def _settled_rows() -> list:
    if not config.PREDICTIONS_LOG.exists():
        return []
    with open(config.PREDICTIONS_LOG, newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f)
                if r.get("outcome") and r.get("pm_home") and r.get("pe_home")]


def _blend_brier(rows: list, w_market: float) -> float:
    """Mean binary Brier if we had used w_market (rest split 75/25 elo/form ~ elo)."""
    w_elo = 1.0 - w_market
    scores = []
    for r in rows:
        o = r["outcome"]
        for k in ("home", "draw", "away"):
            pm = float(r[f"pm_{k}"])
            pe = float(r[f"pe_{k}"])
            p = w_market * pm + w_elo * pe
            p = max(config.PROB_FLOOR, min(config.PROB_CEIL, p))
            scores.append(brier(p, 1 if o == k else 0))
    return sum(scores) / len(scores)


def suggest_weights() -> dict:
    """Returns {n, current_brier, best_w_market, best_brier, suggestion}."""
    rows = _settled_rows()
    out = {"n": len(rows), "suggestion": None}
    if len(rows) < MIN_MATCHES:
        out["note"] = (f"only {len(rows)} settled matches with both sources; "
                       f"need {MIN_MATCHES} before re-weighting")
        return out

    current_w = config.WEIGHTS["market"]
    current = _blend_brier(rows, current_w)
    grid = [round(0.30 + 0.05 * i, 2) for i in range(11)]  # 0.30..0.80
    best_w, best = current_w, current
    table = {}
    for w in grid:
        b = _blend_brier(rows, w)
        table[w] = round(b, 4)
        if b < best:
            best_w, best = w, b

    out.update({"current_w_market": current_w,
                "current_brier": round(current, 4),
                "best_w_market": best_w,
                "best_brier": round(best, 4),
                "grid": table})
    if best_w != current_w and (current - best) >= MIN_IMPROVEMENT:
        rest = 1.0 - best_w
        out["suggestion"] = (
            f"Change config.WEIGHTS to market={best_w:.2f}, "
            f"elo={rest * 0.75:.2f}, form={rest * 0.25:.2f} "
            f"(realized Brier {current:.4f} -> {best:.4f} on n={len(rows)})")
    return out


def calibration_advice(report: dict) -> "str | None":
    """Detect systematic over/under-confidence from the calibration table."""
    calib = report.get("calibration") or {}
    over, under = 0, 0
    for d, row in calib.items():
        gap = row["predicted"] - row["actual"]
        if abs(gap) > 0.08:
            if (row["predicted"] > 0.5 and gap > 0) or \
               (row["predicted"] < 0.5 and gap < 0):
                over += 1
            else:
                under += 1
    if over >= 2:
        return ("OVERCONFIDENT: extreme predictions outrunning reality. "
                "Consider shrinkage p' = 0.5 + 0.9*(p - 0.5).")
    if under >= 2:
        return ("UNDERCONFIDENT: outcomes more decisive than predicted. "
                "Consider mild sharpening or raising market weight.")
    return None
