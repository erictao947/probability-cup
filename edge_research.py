"""Edge-research specialist.

Mines the settled props_log for SYSTEMATIC crowd biases beyond the known
tie-aware-count edge: per question category, is the crowd's average probability
systematically above or below the realised YES rate? Where it is (and the gap is
significant), answering against the crowd's bias earns points. The known edge
(low-count "more than" questions: crowd ignores tie probability, so it is too
high on YES) should show up here, and any new one is a candidate.

Writes research/findings.json (ranked). Findings are HYPOTHESES; they only ever
change live behaviour through champion_challenger's significance-gated promotion,
never directly. This is the quantitative core of the one LLM-judgment agent;
the LLM read (naming WHY a bias exists) is layered on top by a human/weekly pass.
"""

import csv
import logging
import math

import config
from agents.base import RESEARCH_DIR, atomic_write_json, now_iso

log = logging.getLogger("edge_research")

MIN_N = 15            # settled rows with crowd before a category is judged
MIN_GAP = 0.04        # |mean_crowd - realised| worth flagging
P_THRESHOLD = 0.05


def _rows() -> list:
    if not config.PROPS_LOG.exists():
        return []
    out = []
    with open(config.PROPS_LOG, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("outcome") not in ("0", "1") or not r.get("crowd_avg"):
                continue
            try:
                out.append((r["category"], float(r["crowd_avg"]),
                            int(r["outcome"])))
            except ValueError:
                continue
    return out


def _binom_p(k: int, n: int, p: float) -> float:
    """Two-sided normal-approx p-value for k YES of n at crowd mean p."""
    if n == 0:
        return 1.0
    mu, sd = n * p, math.sqrt(max(n * p * (1 - p), 1e-9))
    z = (k - mu) / sd
    return 2 * (1 - 0.5 * (1 + math.erf(abs(z) / math.sqrt(2))))


def mine() -> dict:
    rows = _rows()
    by_cat = {}
    for cat, cr, o in rows:
        by_cat.setdefault(cat, []).append((cr, o))
    findings = []
    for cat, lst in by_cat.items():
        n = len(lst)
        if n < MIN_N:
            continue
        mean_crowd = sum(c for c, _ in lst) / n
        realised = sum(o for _, o in lst) / n
        gap = mean_crowd - realised        # >0: crowd too high on YES
        k = sum(o for _, o in lst)
        p = _binom_p(k, n, mean_crowd)
        exploitable = abs(gap) * n * 100    # rough points on the table
        rec = None
        if abs(gap) >= MIN_GAP and p < P_THRESHOLD:
            direction = "below" if gap > 0 else "above"
            rec = (f"crowd is {abs(gap):.0%} too "
                   f"{'high' if gap > 0 else 'low'} on YES here; answer "
                   f"{direction} the crowd on {cat}")
        findings.append({
            "category": cat, "n": n,
            "mean_crowd": round(mean_crowd, 3),
            "realised_yes": round(realised, 3),
            "gap": round(gap, 3), "p": round(p, 4),
            "exploitable_pts": round(exploitable, 1),
            "significant": rec is not None,
            "recommendation": rec,
        })
    findings.sort(key=lambda f: -abs(f["gap"]) * (1 if f["significant"] else 0.2))
    out = {"generated_at": now_iso(), "n_rows": len(rows),
           "findings": findings,
           "significant": [f for f in findings if f["significant"]]}
    atomic_write_json(RESEARCH_DIR / "crowd_bias.json", out)
    for f in out["significant"]:
        log.info("EDGE: %s", f["recommendation"])
    return out


def backtest_debias(k: float = 0.5) -> dict:
    """Honest temporal holdout of a base-rate debias.

    Learn each category's realised YES rate on the first 60% of settled rows by
    date; on the held-out last 40%, pull the answer toward that learned base
    rate by `k * shrink` and compare Brier to the un-debiased answer. Only
    categories with a significant in-train bias are debiased. This is the test
    that decides whether the edge-research finding is real or in-sample noise.
    """
    rows = []
    with open(config.PROPS_LOG, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("outcome") not in ("0", "1") or not r.get("crowd_avg") \
                    or not r.get("p_submitted"):
                continue
            try:
                rows.append((r["date"], r["category"],
                             float(r["p_submitted"]), float(r["crowd_avg"]),
                             int(r["outcome"])))
            except ValueError:
                continue
    rows.sort(key=lambda x: x[0])
    split = int(len(rows) * 0.6)
    train, test = rows[:split], rows[split:]
    # learn base rate + bias significance per category on train
    tr = {}
    for _, cat, ps, cr, o in train:
        tr.setdefault(cat, []).append((cr, o))
    base, biased = {}, set()
    for cat, lst in tr.items():
        n = len(lst)
        rate = sum(o for _, o in lst) / n
        mean_crowd = sum(c for c, _ in lst) / n
        base[cat] = (rate, n)
        if n >= MIN_N and abs(mean_crowd - rate) >= MIN_GAP and \
                _binom_p(sum(o for _, o in lst), n, mean_crowd) < P_THRESHOLD:
            biased.add(cat)
    b_champ = b_chall = 0.0
    nt = 0
    for _, cat, ps, cr, o in test:
        champ = ps
        chall = ps
        if cat in biased and cat in base:
            rate, n = base[cat]
            shrink = n / (n + 20.0)
            chall = (1 - k * shrink) * ps + k * shrink * rate
        b_champ += (champ - o) ** 2
        b_chall += (chall - o) ** 2
        nt += 1
    return {"n_test": nt, "biased_categories": sorted(biased),
            "champ_brier": round(b_champ / nt, 4) if nt else None,
            "debias_brier": round(b_chall / nt, 4) if nt else None,
            "oos_improvement": round((b_champ - b_chall) / nt, 5) if nt else 0}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    res = mine()
    print(f"{len(res['findings'])} categories judged, "
          f"{len(res['significant'])} with a significant crowd bias\n")
    print(f"{'category':18}{'n':>4}{'crowd':>8}{'realised':>10}{'gap':>8}{'p':>8}  rec")
    for f in res["findings"]:
        print(f"{f['category']:18}{f['n']:>4}{f['mean_crowd']:>8}"
              f"{f['realised_yes']:>10}{f['gap']:>+8.3f}{f['p']:>8}"
              f"  {'*' if f['significant'] else ''}{f.get('recommendation') or ''}")
