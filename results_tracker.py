"""Prediction log + Brier accounting per source + baselines.

CSV schema (data/predictions_log.csv), one row per match prediction:
  date_predicted, match_id, stage, home, away, kickoff_utc,
  p_home, p_draw, p_away, p_home_advance, p_away_advance,
  pm_home, pm_draw, pm_away,           (market, vig-free; blank if none)
  pe_home, pe_draw, pe_away,           (elo)
  outcome, home_score, away_score      (filled after the match)

Brier is computed per binary question implied by the 3-way vector
("home wins?", "draw?", "away wins?") to mirror the contest's binary format.
"""

import csv
import logging
from datetime import date

import config
from safety_checks import brier
from scrapers.team_names import same_team

log = logging.getLogger("tracker")

FIELDS = ["date_predicted", "match_id", "stage", "home", "away",
          "kickoff_utc", "p_home", "p_draw", "p_away",
          "p_home_advance", "p_away_advance",
          "pm_home", "pm_draw", "pm_away",
          "pe_home", "pe_draw", "pe_away",
          "outcome", "home_score", "away_score"]


def _read_rows() -> list:
    if not config.PREDICTIONS_LOG.exists():
        return []
    with open(config.PREDICTIONS_LOG, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _write_rows(rows: list):
    tmp = config.PREDICTIONS_LOG.with_suffix(".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    tmp.replace(config.PREDICTIONS_LOG)


def log_prediction(match: dict, pred: dict):
    """Insert or update (idempotent on match_id) today's prediction."""
    rows = _read_rows()
    pm = pred.get("p_market") or {}
    new = {
        "date_predicted": date.today().isoformat(),
        "match_id": match["id"],
        "stage": match["stage"],
        "home": match["home"], "away": match["away"],
        "kickoff_utc": match["utc_datetime"].isoformat()
        if match.get("utc_datetime") else "",
        "p_home": f"{pred['p']['home']:.2f}",
        "p_draw": f"{pred['p']['draw']:.2f}",
        "p_away": f"{pred['p']['away']:.2f}",
        "p_home_advance": f"{pred['p_home_advance']:.2f}",
        "p_away_advance": f"{pred['p_away_advance']:.2f}",
        "pm_home": f"{pm['home']:.3f}" if pm else "",
        "pm_draw": f"{pm['draw']:.3f}" if pm else "",
        "pm_away": f"{pm['away']:.3f}" if pm else "",
        "pe_home": f"{pred['p_elo']['home']:.3f}",
        "pe_draw": f"{pred['p_elo']['draw']:.3f}",
        "pe_away": f"{pred['p_elo']['away']:.3f}",
        "outcome": "", "home_score": "", "away_score": "",
    }
    for i, r in enumerate(rows):
        if r["match_id"] == match["id"] and not r.get("outcome"):
            rows[i].update(new)   # refresh an unsettled prediction
            break
    else:
        rows.append(new)
    _write_rows(rows)


def settle_results(completed_matches: list) -> int:
    """Fill outcomes for any logged predictions now completed. Returns count."""
    rows = _read_rows()
    settled = 0
    for m in completed_matches:
        for r in rows:
            if r.get("outcome"):
                continue
            if (r["match_id"] and r["match_id"] == m.get("id")) or (
                    same_team(r["home"], m["home"])
                    and same_team(r["away"], m["away"])):
                hs, as_ = m["home_score"], m["away_score"]
                if hs is None or as_ is None:
                    continue
                r["home_score"], r["away_score"] = str(hs), str(as_)
                r["outcome"] = ("home" if hs > as_
                                else "away" if as_ > hs else "draw")
                settled += 1
    if settled:
        _write_rows(rows)
    return settled


def _binary_briers(row: dict, prefix: str) -> "list | None":
    """Brier for the three binary questions, for one source prefix."""
    try:
        ph = float(row[f"{prefix}_home"])
        pd = float(row[f"{prefix}_draw"])
        pa = float(row[f"{prefix}_away"])
    except (ValueError, KeyError):
        return None
    o = row["outcome"]
    return [brier(ph, 1 if o == "home" else 0),
            brier(pd, 1 if o == "draw" else 0),
            brier(pa, 1 if o == "away" else 0)]


def performance_report() -> dict:
    """Aggregate Brier by source + baselines + calibration buckets."""
    rows = [r for r in _read_rows() if r.get("outcome")]
    if not rows:
        return {"n": 0}

    sums = {"model": [], "market": [], "elo": [],
            "const_50": [], "base_rates": []}
    calib = {}  # decile -> [n, hits]  over all binary questions

    for r in rows:
        b = _binary_briers(r, "p")
        if b:
            sums["model"].extend(b)
            for p_str, label in ((r["p_home"], "home"),
                                 (r["p_draw"], "draw"),
                                 (r["p_away"], "away")):
                p = float(p_str)
                dec = min(9, int(p * 10))
                n, h = calib.get(dec, (0, 0))
                calib[dec] = (n + 1, h + (1 if r["outcome"] == label else 0))
        bm = _binary_briers(r, "pm")
        if bm:
            sums["market"].extend(bm)
        be = _binary_briers(r, "pe")
        if be:
            sums["elo"].extend(be)
        o = r["outcome"]
        sums["const_50"].extend([brier(0.5, 1 if o == k else 0)
                                 for k in ("home", "draw", "away")])
        sums["base_rates"].extend([brier(0.40, 1 if o == "home" else 0),
                                   brier(0.25, 1 if o == "draw" else 0),
                                   brier(0.35, 1 if o == "away" else 0)])

    report = {"n": len(rows)}
    for k, v in sums.items():
        report[k] = round(sum(v) / len(v), 4) if v else None
    report["calibration"] = {
        d: {"n": n, "predicted": (d + 0.5) / 10, "actual": round(h / n, 2)}
        for d, (n, h) in sorted(calib.items()) if n >= 5}
    return report
