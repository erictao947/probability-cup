"""Match schedule (and embedded odds/results) from ESPN's public JSON.

Primary source for everything match-related. One endpoint returns schedule,
kickoff times (UTC), status, scores and DraftKings 3-way moneylines.
Verified working 2026-06-11.
"""

import logging
from datetime import date, datetime, timedelta, timezone

import config
from scrapers import base_scraper
from scrapers.team_names import normalize

log = logging.getLogger("schedule")

KNOCKOUT_HINTS = ("round of 32", "round of 16", "quarter", "semi",
                  "third place", "final")


def _stage_from_event(event: dict) -> str:
    slug = (event.get("season", {}).get("slug") or "").lower()
    name = (event.get("name") or "").lower()
    notes = " ".join(n.get("headline", "") for n in
                     event.get("competitions", [{}])[0].get("notes", [])).lower()
    text = " ".join((slug, name, notes))
    if "final" in text and "semifinal" not in text and "quarterfinal" not in text \
            and "round" not in text and "group" not in text:
        return "final"
    for hint in KNOCKOUT_HINTS:
        if hint in text:
            return "knockout"
    return "group"


def _moneyline_to_decimal(ml) -> "float | None":
    try:
        ml = float(ml)
    except (TypeError, ValueError):
        return None
    if ml > 0:
        return 1.0 + ml / 100.0
    if ml < 0:
        return 1.0 + 100.0 / abs(ml)
    return None


def _ml_from_sides(side: dict) -> "float | None":
    """ESPN nests current prices at moneyline.<side>.close.odds ('-230')."""
    if not isinstance(side, dict):
        return None
    for snap in ("close", "open"):
        odds = (side.get(snap) or {}).get("odds")
        if odds not in (None, "", "OFF"):
            return _moneyline_to_decimal(str(odds).replace("+", ""))
    return None


def _extract_odds(competition: dict, home: str, away: str) -> "dict | None":
    """Return vig-INCLUDED decimal odds {home, draw, away} or None."""
    for o in competition.get("odds", []):
        try:
            ml = o.get("moneyline") or {}
            dh = _ml_from_sides(ml.get("home"))
            da = _ml_from_sides(ml.get("away"))
            dd = _moneyline_to_decimal((o.get("drawOdds") or {}).get("moneyLine"))
            # older ESPN payloads used homeTeamOdds/awayTeamOdds.moneyLine
            if dh is None:
                dh = _moneyline_to_decimal(
                    (o.get("homeTeamOdds") or {}).get("moneyLine"))
            if da is None:
                da = _moneyline_to_decimal(
                    (o.get("awayTeamOdds") or {}).get("moneyLine"))
            if dh and da and dd:
                return {"home": dh, "draw": dd, "away": da,
                        "provider": (o.get("provider") or {}).get("name", "?")}
        except (TypeError, KeyError, AttributeError):
            continue
    return None


def fetch_matches(start: date, end: date) -> list:
    """All World Cup matches in [start, end], newest sources first.

    Returns a list of dicts:
      {id, utc_datetime, home, away, stage, status, home_score, away_score,
       completed, odds(dec incl. vig)|None, venue, group}
    """
    url = (f"{config.ESPN_SCOREBOARD}?dates="
           f"{start.strftime('%Y%m%d')}-{end.strftime('%Y%m%d')}")
    data = base_scraper.fetch_json(url, ttl_hours=1)
    if not data or "events" not in data:
        log.error("ESPN scoreboard unavailable for %s..%s", start, end)
        return []

    matches = []
    for ev in data.get("events", []):
        try:
            comp = ev["competitions"][0]
            home = away = None
            hs = as_ = None
            for c in comp.get("competitors", []):
                tname = normalize(c.get("team", {}).get("displayName", ""))
                score = c.get("score")
                if c.get("homeAway") == "home":
                    home, hs = tname, score
                else:
                    away, as_ = tname, score
            if not home or not away:
                continue
            status = comp.get("status", {}).get("type", {})
            dt = datetime.strptime(ev["date"], "%Y-%m-%dT%H:%MZ") \
                .replace(tzinfo=timezone.utc)
            matches.append({
                "id": str(ev.get("id")),
                "utc_datetime": dt,
                "home": home,
                "away": away,
                "stage": _stage_from_event(ev),
                "status": status.get("state", "pre"),       # pre/in/post
                "completed": bool(status.get("completed")),
                "home_score": int(hs) if hs not in (None, "") else None,
                "away_score": int(as_) if as_ not in (None, "") else None,
                "odds": _extract_odds(comp, home, away),
                "venue": (comp.get("venue") or {}).get("fullName", ""),
                "group": "",   # ESPN doesn't expose group letter here
            })
        except (KeyError, ValueError, IndexError, TypeError) as e:
            log.warning("skipping malformed ESPN event: %s", e)
    return matches


def upcoming(days: int = config.LOOKAHEAD_DAYS) -> list:
    today = date.today()
    return [m for m in fetch_matches(today, today + timedelta(days=days))
            if not m["completed"]]


def yesterday_and_today_completed() -> list:
    today = date.today()
    return [m for m in fetch_matches(today - timedelta(days=2), today)
            if m["completed"]]
