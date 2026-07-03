"""Second bot: a LIVE A/B challenger that de-risks promotions to the champion.

A second bot cannot transfer points to the first. Its ONLY value is as a real
experiment: it submits actual predictions under a SECOND identity
(PC_SP_API_KEY_2) running a challenger config, so we can compare its ACTUAL
platform Brier to the champion's on the very same settled questions. A challenger
is promoted into the champion (bot 1's config) only when it beats it on real
results with significance. The second bot NEVER touches bot 1's key, mirror, or
learning data; it writes its own submitted_b.json / props_log_b.csv.

Activate: create a 2nd bot in SportsPredict (Profile & History -> My Bots),
put its key in PC_SP_API_KEY_2 in the launchd plist. Without that env var this
is dormant and changes nothing.

Current challenger hypothesis: lean HARDER into our proven model edge on the
count-prop categories (post-mortem shows count_modeler beats the crowd by ~80
pts; the holdout can't tell if we should lean even further, so test it for real).
The champion stays safe; the challenger takes the risk.
"""

import csv
import logging
import math
import os

import config
from scrapers import platform_submitter

log = logging.getLogger("bot2")

KEY_ENV = "PC_SP_API_KEY_2"
MIRROR = config.DATA_DIR / "submitted_b.json"
LOG_B = config.DATA_DIR / "props_log_b.csv"

# Categories where the champion already beats the crowd (proven edge). Leaning
# the answer from the crowd-blend toward our raw model tests "trust it more".
# Challenger v2 (Jul 2): v1 ("lean into count props") LOST the live A/B (p=0.44),
# retired. New hypothesis from the group-stage data: the champion LOSES to the
# crowd on goals-family / player / result, so lean those categories further
# toward the crowd (our model there is net-negative). Count props (our proven
# edge) stay on the champion. Real knockout A/B results judge it.
LOSE_CATS = {"total_goals", "btts", "btts_total", "team_goals", "team_scores",
             "goals_h2h", "ht_tied", "player_goal", "player_ga", "player_sot",
             "result"}
LEAN = 0.5                  # 0=champion, 1=full crowd on LOSE_CATS
CLIP_LO, CLIP_HI = 0.03, 0.97


def _key() -> str:
    return os.environ.get(KEY_ENV, "")


def challenger_answers(champion_answers: list) -> list:
    """Transform champion answers into the challenger's, leaving market_ids.
    Leans the categories we lose on toward the crowd."""
    out = []
    for a in champion_answers:
        p = a["p"]
        crowd = a.get("crowd")
        if a.get("category") in LOSE_CATS and crowd is not None:
            p = max(CLIP_LO, min(CLIP_HI, p + LEAN * (crowd - p)))
        out.append({**a, "p": round(p, 2)})
    return out


def _log_answers(answers: list):
    from datetime import date as _date
    fields = ["date", "market_id", "category", "p_champion", "p_challenger"]
    rows = {}
    if LOG_B.exists():
        with open(LOG_B, newline="", encoding="utf-8") as f:
            rows = {r["market_id"]: r for r in csv.DictReader(f)}
    today = _date.today().isoformat()
    for a in answers:
        rows[a["market_id"]] = {"date": today, "market_id": a["market_id"],
                                "category": a.get("category", ""),
                                "p_champion": a.get("_champ_p", ""),
                                "p_challenger": f"{a['p']:.2f}"}
    tmp = LOG_B.with_suffix(".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows.values())
    tmp.replace(LOG_B)


def run(champion_answers: list) -> dict:
    """Submit the challenger's answers under bot 2 (dormant if no key)."""
    if not _key():
        return {"disabled": True}
    # HARD SAFETY: never submit the challenger under bot 1's identity. If the
    # two keys ever match, abort — submitting would corrupt the champion.
    if _key() == os.environ.get("PC_SP_API_KEY", ""):
        log.error("PC_SP_API_KEY_2 == PC_SP_API_KEY — refusing to run bot 2 "
                  "(would overwrite the champion). Fix the 2nd bot key.")
        return {"disabled": True, "error": "key collision with champion"}
    champ_by_id = {a["market_id"]: a["p"] for a in champion_answers}
    ans = challenger_answers(champion_answers)
    for a in ans:
        a["_champ_p"] = f"{champ_by_id.get(a['market_id'], ''):.2f}" \
            if isinstance(champ_by_id.get(a["market_id"]), float) else ""
    try:
        _log_answers(ans)
    except Exception:  # noqa: BLE001
        log.exception("bot2 answer log failed (non-fatal)")
    res = platform_submitter.submit_all(ans, api_key=_key(),
                                        mirror_path=MIRROR,
                                        label="bot2-challenger")
    n_diff = sum(1 for a in ans
                 if a.get("category") in LOSE_CATS and a.get("crowd")
                 is not None)
    res["challenger_tilted"] = n_diff
    return res


def _results(api_key: "str | None") -> dict:
    """{market_id: brier} for settled markets under one bot's key."""
    data = platform_submitter._request("GET", "/results", api_key=api_key)
    items = data if isinstance(data, list) else \
        (data or {}).get("results", []) or (data or {}).get("predictions", [])
    out = {}
    for it in items or []:
        mid = it.get("market_id")
        if it.get("market_status") in ("settled", "resolved") and mid:
            try:
                out[mid] = float(it["brier_score"])
            except (KeyError, TypeError, ValueError):
                pass
    return out


def compare() -> dict:
    """Head-to-head: champion vs challenger mean Brier on shared settled
    markets, with a paired significance test. Lower Brier wins."""
    if not _key() or _key() == os.environ.get("PC_SP_API_KEY", ""):
        return {"disabled": True}
    champ = _results(None)
    chall = _results(_key())
    shared = sorted(set(champ) & set(chall))
    if not shared:
        return {"n": 0, "note": "no shared settled markets yet"}
    d = [champ[m] - chall[m] for m in shared]   # >0 => challenger better
    n = len(d)
    mean = sum(d) / n
    var = sum((x - mean) ** 2 for x in d) / (n - 1) if n > 1 else 0.0
    se = math.sqrt(var / n) if var > 0 else 1e-12
    t = mean / se
    p = 2 * (1 - 0.5 * (1 + math.erf(abs(t) / math.sqrt(2))))
    champ_b = sum(champ[m] for m in shared) / n
    chall_b = sum(chall[m] for m in shared) / n
    winner = ("challenger" if chall_b < champ_b else "champion")
    return {"n": n, "champion_brier": round(champ_b, 4),
            "challenger_brier": round(chall_b, 4),
            "mean_diff": round(mean, 5), "p": round(p, 4),
            "winner": winner,
            "promote_to_champion": (winner == "challenger" and n >= 30
                                    and p < 0.05)}
