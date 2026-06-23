"""Log every platform question + our answer + the crowd average; settle
later and compute realized Brier vs the crowd (= estimated points earned,
since contest points = (crowd Brier - our Brier) x 100 x stage multiplier).

CSV: data/props_log.csv
  date, market_id, match, question, category, p_submitted, crowd_avg,
  status, outcome, brier_ours, brier_crowd
"""

import csv
import json
import logging
from datetime import date

import config
from safety_checks import brier
from scrapers import platform_scraper

log = logging.getLogger("props_tracker")

FIELDS = ["date", "market_id", "match", "question", "category",
          "p_submitted", "model_p", "crowd_avg", "status", "outcome",
          "brier_ours", "brier_crowd"]


def _read() -> list:
    if not config.PROPS_LOG.exists():
        return []
    with open(config.PROPS_LOG, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _write(rows: list):
    tmp = config.PROPS_LOG.with_suffix(".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    tmp.replace(config.PROPS_LOG)


def log_answers(match_name: str, answers: list):
    """answers: [{market_id, question, category, p, crowd}] — upsert."""
    rows = _read()
    by_id = {r["market_id"]: r for r in rows}
    for a in answers:
        rec = {
            "date": date.today().isoformat(),
            "market_id": a["market_id"],
            "match": match_name,
            "question": a["question"],
            "category": a["category"],
            "p_submitted": f"{a['p']:.2f}",
            "model_p": f"{a['model_p']:.2f}" if a.get("model_p") is not None else "",
            "crowd_avg": f"{a['crowd']:.2f}" if a.get("crowd") is not None else "",
            "status": "open", "outcome": "",
            "brier_ours": "", "brier_crowd": "",
        }
        if a["market_id"] in by_id and not by_id[a["market_id"]].get("outcome"):
            by_id[a["market_id"]].update(rec)
        elif a["market_id"] not in by_id:
            rows.append(rec)
            by_id[a["market_id"]] = rec
    _write(rows)


def settle_from_results_api() -> int:
    """Settle via the official bot API /results endpoint (authoritative —
    includes our realized Brier per question, works even after matches
    drop out of the lobby).

    Outcome is recovered from (submitted p, brier): brier == (1-p)^2 -> YES,
    brier == p^2 -> NO. Ambiguous only at exactly p=0.50 (skipped).
    """
    from scrapers import platform_submitter
    data = platform_submitter._request("GET", "/results")
    items = data if isinstance(data, list) else \
        (data or {}).get("results", []) or (data or {}).get("predictions", [])
    if not items:
        return 0
    rows = _read()
    by_id = {r["market_id"]: r for r in rows}
    settled = 0
    for it in items:
        mid = it.get("market_id")
        r = by_id.get(mid)
        if r is None or r.get("outcome") != "":
            continue
        if it.get("market_status") not in ("settled", "resolved"):
            continue
        try:
            p = float(it["probability_submitted"]) / 100.0
            b = float(it["brier_score"])
        except (KeyError, TypeError, ValueError):
            continue
        if abs(p - 0.5) < 1e-9:
            continue  # outcome unrecoverable; rare
        outcome = 1 if abs((1 - p) ** 2 - b) < abs(p ** 2 - b) else 0
        r["outcome"] = str(outcome)
        r["status"] = "settled"
        r["brier_ours"] = f"{brier(float(r['p_submitted']), outcome):.4f}"
        if r["crowd_avg"]:
            r["brier_crowd"] = f"{brier(float(r['crowd_avg']), outcome):.4f}"
        settled += 1
    if settled:
        _write(rows)
    return settled


def settle_from_platform(match_ids: list) -> int:
    """Poll the platform for settled markets and fill outcomes."""
    rows = _read()
    by_id = {r["market_id"]: r for r in rows}
    settled = 0
    for mid in match_ids:
        for mk in platform_scraper.markets_for_match(mid):
            r = by_id.get(mk["id"])
            if r is None or r.get("outcome") != "":
                continue
            if mk.get("status") not in ("settled", "closed", "resolved"):
                continue
            outcome = platform_scraper.settled_outcome(mk.get("raw", {}))
            if outcome is None:
                r["status"] = mk.get("status", "")
                continue
            r["outcome"] = str(outcome)
            r["status"] = "settled"
            r["brier_ours"] = f"{brier(float(r['p_submitted']), outcome):.4f}"
            if r["crowd_avg"]:
                r["brier_crowd"] = f"{brier(float(r['crowd_avg']), outcome):.4f}"
            settled += 1
    if settled:
        _write(rows)
    return settled


def _window_stats(rows: list) -> dict:
    """Aggregate ours/crowd Brier + estimated points over a set of rows."""
    ours = [float(r["brier_ours"]) for r in rows if r["brier_ours"]]
    crowd = [float(r["brier_crowd"]) for r in rows if r["brier_crowd"]]
    est_points = sum(
        (float(r["brier_crowd"]) - float(r["brier_ours"])) * 100
        for r in rows if r["brier_ours"] and r["brier_crowd"])
    return {
        "n": len(rows),
        "ours": round(sum(ours) / len(ours), 4) if ours else None,
        "crowd": round(sum(crowd) / len(crowd), 4) if crowd else None,
        "est_points_vs_crowd": round(est_points, 1),
    }


RECENT_WINDOW_DAYS = 7


def performance() -> dict:
    """Mean Brier ours vs crowd on settled questions + estimated points.

    Lifetime aggregate (back-compat keys) PLUS a `recent` window: the lifetime
    figure is dominated by the Jun 11-14 cold start and hides current form, so
    the recent slice is what tells you whether the system is winning today.
    """
    rows = [r for r in _read() if r.get("outcome") in ("0", "1")]
    if not rows:
        return {"n": 0}
    by_cat = {}
    for r in rows:
        if r["brier_ours"]:
            by_cat.setdefault(r["category"], []).append(
                float(r["brier_ours"]))
    out = _window_stats(rows)
    out["by_category"] = {k: round(sum(v) / len(v), 4)
                          for k, v in sorted(by_cat.items())}
    # recent window: last RECENT_WINDOW_DAYS distinct dates present in the log
    dates = sorted({r["date"] for r in rows})
    if dates:
        cutoff = dates[-RECENT_WINDOW_DAYS:][0]
        out["recent"] = _window_stats([r for r in rows if r["date"] >= cutoff])
        out["recent"]["since"] = cutoff
    return out


# ----------------------------------------------------------- auto-learning

TUNING_FILE = config.DATA_DIR / "category_tuning.json"
MIN_N_TUNE = 5          # settled rows (with model_p) before tuning a category
SHRINK_K = 15.0         # pull the learned weight toward its prior by n/(n+K)


def load_tuning() -> dict:
    if TUNING_FILE.exists():
        try:
            return json.loads(TUNING_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _best_weight(model_ps, crowds, outcomes) -> "tuple[float, float, float]":
    """Grid-search the blend weight w in [0,1] that minimises realised Brier
    of (1-w)*model + w*consensus. Returns (best_w, brier_at_best, brier_at_0).
    """
    best_w, best_b = 0.0, 9.9
    b0 = None
    for i in range(0, 101, 5):
        w = i / 100.0
        s = 0.0
        for mp, c, o in zip(model_ps, crowds, outcomes):
            p = (1 - w) * mp + w * c
            s += (p - o) ** 2
        b = s / len(outcomes)
        if w == 0.0:
            b0 = b
        if b < best_b:
            best_b, best_w = b, w
    return best_w, best_b, b0


def optimize_blends() -> list:
    """Learn each category's model-vs-consensus blend weight by directly
    minimising realised Brier on settled rows that have a logged model_p.

    The empirically optimal weight is shrunk toward the category prior by
    n/(n+K) so small samples can't whipsaw a genuine edge. Bounded to
    [CROWD_W_MIN, CROWD_W_MAX]. Writes data/category_tuning.json.
    """
    import json as _json

    import props_engine
    by_cat = {}
    for r in _read():
        if r.get("outcome") not in ("0", "1"):
            continue
        if not r.get("model_p") or not r.get("crowd_avg"):
            continue
        try:
            mp, c, o = (float(r["model_p"]), float(r["crowd_avg"]),
                        int(r["outcome"]))
        except ValueError:
            continue
        by_cat.setdefault(r["category"], ([], [], [])) [0].append(mp)
        by_cat[r["category"]][1].append(c)
        by_cat[r["category"]][2].append(o)

    tuning = load_tuning()
    changes = []
    for cat, (mps, crowds, outs) in by_cat.items():
        n = len(outs)
        prior = props_engine.default_crowd_weight(cat)
        if n < MIN_N_TUNE:
            tuning[cat] = {"crowd_w": round(prior, 2), "n": n,
                           "note": "prior (insufficient n)"}
            continue
        best_w, bb, b0 = _best_weight(mps, crowds, outs)
        shrink = n / (n + SHRINK_K)
        learned = prior + shrink * (best_w - prior)
        learned = round(min(props_engine.CROWD_W_MAX,
                            max(props_engine.CROWD_W_MIN, learned)), 2)
        old = (tuning.get(cat) or {}).get("crowd_w", prior)
        tuning[cat] = {"crowd_w": learned, "n": n,
                       "raw_opt_w": best_w,
                       "brier_at_opt": round(bb, 4),
                       "brier_model_only": round(b0, 4)}
        if abs(learned - old) >= 0.03:
            changes.append(f"{cat}: consensus-weight {old:.2f}->{learned:.2f} "
                           f"(opt {best_w:.2f}, n={n})")
    tmp = TUNING_FILE.with_suffix(".tmp")
    tmp.write_text(_json.dumps(tuning, indent=1), encoding="utf-8")
    tmp.replace(TUNING_FILE)
    for c in changes:
        log.info("LEARNED %s", c)
    return changes


# back-compat alias (main may call either name)
auto_tune = optimize_blends
