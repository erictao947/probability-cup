"""SportsPredict platform API — the actual questions we must answer.

These endpoints are public (their own client marks them skipAuth); we only
READ. Verified working 2026-06-11:
  GET  /api/lobbies/event/<event_id>           -> lobby list
  POST /api/probability/lobby-matches          {lobbyId} -> upcoming matches
  GET  /api/markets/<match_id>/markets         -> the 10 questions per match
  POST /api/probability/match-crowd-stats      {lobbyId, matchId} ->
        crowd prediction_average per question (the relative-scoring benchmark)
"""

import json
import logging

import config
from scrapers import base_scraper

log = logging.getLogger("platform")

API = "https://api.sportspredict.com/api"
EVENT_ID = "aa5572ec-5930-4d99-b06b-f8966333d172"

_lobby_cache = None


def _post_json(url: str, body: dict, ttl_hours: float = 1.0):
    """POST with the same cache/retry semantics as base_scraper.fetch."""
    key = url + "::" + json.dumps(body, sort_keys=True)
    cached = base_scraper._read_cache(key, ttl_hours)
    if cached is not None:
        try:
            return json.loads(cached)
        except json.JSONDecodeError:
            pass
    import time

    import requests
    for attempt in range(config.MAX_RETRIES):
        try:
            resp = base_scraper._session.post(
                url, json=body, timeout=config.REQUEST_TIMEOUT)
            if resp.status_code in (200, 201):
                base_scraper._write_cache(key, resp.text)
                return resp.json()
            log.warning("POST %s -> %s (attempt %d)", url,
                        resp.status_code, attempt + 1)
            if resp.status_code in (400, 401, 403, 404):
                break
        except requests.RequestException as e:
            log.warning("POST %s failed (attempt %d): %s", url, attempt + 1, e)
        time.sleep(config.BACKOFF_BASE * (2 ** attempt))
    stale = base_scraper._read_cache(key, ttl_hours=24 * 365)
    if stale is not None:
        log.warning("using STALE cache for %s", url)
        try:
            return json.loads(stale)
        except json.JSONDecodeError:
            return None
    return None


def get_lobby_id() -> "str | None":
    global _lobby_cache
    if _lobby_cache:
        return _lobby_cache
    data = base_scraper.fetch_json(f"{API}/lobbies/event/{EVENT_ID}",
                                   ttl_hours=24)
    if isinstance(data, list) and data:
        _lobby_cache = data[0]["id"]
        return _lobby_cache
    log.error("could not resolve platform lobby id")
    return None


def lobby_matches() -> list:
    """Open platform matches: [{id, name, home, away, closing_time, ...}]"""
    lobby = get_lobby_id()
    if not lobby:
        return []
    data = _post_json(f"{API}/probability/lobby-matches", {"lobbyId": lobby})
    if not isinstance(data, list):
        return []
    out = []
    for m in data:
        try:
            out.append({
                "id": m["id"],
                "name": m.get("name", ""),
                "home": (m.get("home_competitors") or [{}])[0].get("name", ""),
                "away": (m.get("away_competitors") or [{}])[0].get("name", ""),
                "opening_time": m.get("opening_time"),
                "closing_time": m.get("closing_time"),
                "season_type": m.get("season_type", ""),
                "markets_count": int(m.get("markets_count") or 0),
            })
        except (KeyError, TypeError, ValueError) as e:
            log.warning("bad platform match record: %s", e)
    return out


def markets_for_match(match_id: str) -> list:
    """The actual questions: [{id, question, status, closing_date}]"""
    data = base_scraper.fetch_json(f"{API}/markets/{match_id}/markets",
                                   ttl_hours=1)
    if not isinstance(data, list):
        return []
    return [{"id": m.get("id"),
             "question": (m.get("question") or "").strip(),
             "status": m.get("status"),
             "closing_date": m.get("closing_date"),
             "raw": m}
            for m in data if isinstance(m, dict) and m.get("question")]


# Crowd-signal extraction. The platform stopped populating
# `prediction_average` on the public match-crowd-stats endpoint around
# 2026-06-18 (now null on open markets). It exposes a live `current_value`
# instead, which sits at the 50 slider default until the crowd moves it
# (typically near close). We prefer prediction_average when present, else
# fall back to current_value ONLY once it has diverged from the 50 default by
# >= CROWD_MIN_SIGNAL_PP. A flat 50 is a placeholder, not a sharp crowd;
# blending toward it would erase our model edge, so we treat it as "no crowd"
# and let the engine degrade to its documented model-only fallback.
CROWD_DEFAULT_VALUE = 50.0
CROWD_MIN_SIGNAL_PP = 2.0


def _crowd_signal(market: dict) -> "float | None":
    """A usable crowd value on a 0-100 scale from one market record, or None."""
    avg = market.get("prediction_average")
    if isinstance(avg, (int, float)):
        return float(avg)
    cur = market.get("current_value")
    if isinstance(cur, (int, float)) and \
            abs(float(cur) - CROWD_DEFAULT_VALUE) >= CROWD_MIN_SIGNAL_PP:
        return float(cur)
    return None


def crowd_averages(match_id: str) -> dict:
    """{market_id: crowd_prediction_average_0_to_1}"""
    lobby = get_lobby_id()
    if not lobby:
        return {}
    data = _post_json(f"{API}/probability/match-crowd-stats",
                      {"lobbyId": lobby, "matchId": match_id})
    out = {}
    if isinstance(data, dict):
        for m in data.get("markets", []):
            mid = m.get("id")
            val = _crowd_signal(m) if isinstance(m, dict) else None
            if mid and val is not None:
                out[mid] = max(0.0, min(1.0, val / 100.0))
    return out


def settled_outcome(market_raw: dict) -> "int | None":
    """Best-effort read of a settled market's outcome (1=YES, 0=NO).

    Field name unverified until the first market settles; we check the
    plausible candidates and otherwise return None (manual settlement).
    """
    for key in ("result", "outcome", "settled_value", "settlement",
                "winning_option", "settled_result"):
        v = market_raw.get(key)
        if v is None:
            continue
        s = str(v).strip().lower()
        if s in ("yes", "true", "1", "y"):
            return 1
        if s in ("no", "false", "0", "n"):
            return 0
    return None
