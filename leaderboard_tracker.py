"""Autonomous leaderboard tracking — the system always knows where it stands
and how far it is from the top-50 target.

Reads the official leaderboard (POST /api/probability/leaderboard, paginated
by `skip`) with the bot bearer key, finds every entry owned by us, logs rank
+ cutoffs + gap-to-target to data/leaderboard_history.csv each run.
"""

import csv
import json
import logging
import os
import urllib.request
from datetime import datetime, timezone

import config

log = logging.getLogger("leaderboard")

API = "https://api.sportspredict.com/api/probability/leaderboard"
EVENT = "aa5572ec-5930-4d99-b06b-f8966333d172"
LOBBY = "8df8038c-fd2c-4a5f-be4e-0e11d5966c05"
HISTORY = config.DATA_DIR / "leaderboard_history.csv"
TARGET_RANK = 50            # the goal
OUR_NAME_SUBSTR = "erictao"


def _post(skip: int) -> list:
    key = os.environ.get("PC_SP_API_KEY", "")
    body = json.dumps({"eventId": EVENT, "lobbyId": LOBBY,
                       "limit": 100, "skip": skip, "type": "all"}).encode()
    req = urllib.request.Request(
        API, data=body,
        headers={"Authorization": f"Bearer {key}",
                 "Content-Type": "application/json",
                 "User-Agent": config.USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=config.REQUEST_TIMEOUT) as r:
            return json.load(r).get("items", [])
    except Exception as e:  # noqa: BLE001 — tracking never blocks the run
        log.warning("leaderboard fetch skip=%d failed: %s", skip, e)
        return []


def snapshot() -> "dict | None":
    """Pull the full board; return standing summary or None on failure."""
    rows, skip = [], 0
    while skip < 4000:
        chunk = _post(skip)
        if not chunk:
            break
        rows += chunk
        skip += 100
    if not rows:
        return None
    by_rank = {x.get("rank"): x for x in rows}
    cutoffs = {r: round(by_rank[r]["score"], 2)
               for r in (10, 25, 50, 100, 150, 200) if r in by_rank}
    ours = sorted(
        ({"name": x.get("full_name"), "rank": x.get("rank"),
          "score": round(x.get("score", 0), 2)}
         for x in rows if OUR_NAME_SUBSTR in (x.get("full_name") or "").lower()),
        key=lambda x: x["rank"])
    best = ours[0] if ours else None
    target_score = cutoffs.get(TARGET_RANK)
    gap = (round(target_score - best["score"], 2)
           if best and target_score is not None else None)
    return {"field_size": len(rows), "cutoffs": cutoffs,
            "ours": ours, "best": best, "gap_to_top50": gap,
            "leader": round(rows[0]["score"], 2) if rows else None}


def track() -> "dict | None":
    """Snapshot + append to history CSV. Returns the summary."""
    s = snapshot()
    if not s:
        log.warning("leaderboard unavailable this run")
        return None
    best = s["best"] or {}
    new = HISTORY.exists()
    try:
        with open(HISTORY, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if not new:
                w.writerow(["ts", "field_size", "best_rank", "best_score",
                            "all_our_entries", "cut50", "cut100", "cut200",
                            "gap_to_top50"])
            w.writerow([
                datetime.now(timezone.utc).isoformat(), s["field_size"],
                best.get("rank"), best.get("score"),
                ";".join(f"{o['name']}#{o['rank']}={o['score']}"
                         for o in s["ours"]),
                s["cutoffs"].get(50), s["cutoffs"].get(100),
                s["cutoffs"].get(200), s["gap_to_top50"]])
    except OSError as e:
        log.warning("could not write leaderboard history: %s", e)
    if best:
        log.info("LEADERBOARD: best entry '%s' rank %s (%.2f pts); "
                 "top50=%.2f gap=%s; field=%d",
                 best.get("name"), best.get("rank"), best.get("score", 0),
                 s["cutoffs"].get(50, 0), s["gap_to_top50"], s["field_size"])
    return s
