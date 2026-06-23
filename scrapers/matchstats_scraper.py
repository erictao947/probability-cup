"""Real per-team match statistics from completed World Cup matches
(ESPN boxscore). Feeds team-specific stat models — far sharper than generic
historical base rates split by Elo.

Aggregates into data/team_stats.json:
  {team: {games, corners_for, corners_against, fouls, cards, sot_for,
          sot_against, offsides}}  (totals; divide by games for per-match)
plus a "_league" entry with tournament-wide per-match averages.

Completed matches never change, so each is parsed once and cached.
"""

import json
import logging
from datetime import date, timedelta

import config
from scrapers import base_scraper
from scrapers.team_names import normalize

log = logging.getLogger("matchstats")

SUMMARY = ("https://site.api.espn.com/apis/site/v2/sports/soccer/"
           "fifa.world/summary?event={eid}")
TEAM_STATS = config.DATA_DIR / "team_stats.json"
PARSED_IDS = config.DATA_DIR / "matchstats_parsed.json"

# ESPN boxscore stat keys -> our names
_KEYS = {"wonCorners": "corners", "foulsCommitted": "fouls",
         "yellowCards": "yellow", "redCards": "red",
         "shotsOnTarget": "sot", "offsides": "offsides",
         "totalShots": "shots"}


def _load(path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass
    return default


def _save(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj), encoding="utf-8")
    tmp.replace(path)


def _parse_summary(eid: str):
    """Return [(team, {stat:val}), (team, {stat:val})] or None."""
    data = base_scraper.fetch_json(SUMMARY.format(eid=eid), ttl_hours=24 * 30)
    if not data or "boxscore" not in data:
        return None
    teams = data["boxscore"].get("teams", [])
    if len(teams) != 2:
        return None
    out = []
    for t in teams:
        name = normalize(t.get("team", {}).get("displayName", ""))
        vals = {}
        for st in t.get("statistics", []):
            k = _KEYS.get(st.get("name"))
            if k is None:
                continue
            try:
                vals[k] = float(st.get("displayValue"))
            except (TypeError, ValueError):
                pass
        if name and vals:
            out.append((name, vals))
    return out if len(out) == 2 else None


def update(days_back: int = 40) -> dict:
    """Scan completed matches, accumulate per-team stats. Idempotent."""
    from scrapers import schedule_scraper
    parsed = set(_load(PARSED_IDS, []))
    stats = _load(TEAM_STATS, {})
    today = date.today()
    matches = schedule_scraper.fetch_matches(today - timedelta(days=days_back),
                                             today)
    new = 0
    for m in matches:
        eid = m.get("id")
        if not eid or eid in parsed or not m.get("completed"):
            continue
        parsed_rows = _parse_summary(eid)
        if not parsed_rows:
            continue
        # accumulate symmetrically (each team's for/against)
        for me, opp in ((0, 1), (1, 0)):
            name, sv = parsed_rows[me]
            _, ov = parsed_rows[opp]
            d = stats.setdefault(name, {"games": 0, "corners_for": 0,
                "corners_against": 0, "fouls": 0, "cards": 0, "sot_for": 0,
                "sot_against": 0, "offsides": 0})
            d["games"] += 1
            d["corners_for"] += sv.get("corners", 0)
            d["corners_against"] += ov.get("corners", 0)
            d["fouls"] += sv.get("fouls", 0)
            d["cards"] += sv.get("yellow", 0) + sv.get("red", 0)
            d["sot_for"] += sv.get("sot", 0)
            d["sot_against"] += ov.get("sot", 0)
            d["offsides"] += sv.get("offsides", 0)
        parsed.add(eid)
        new += 1
    if new:
        # recompute league per-match averages (per team-match)
        tot = {"corners": 0.0, "fouls": 0.0, "cards": 0.0, "sot": 0.0,
               "offsides": 0.0, "games": 0}
        for k, d in stats.items():
            if k == "_league" or not d.get("games"):
                continue
            tot["corners"] += d["corners_for"]
            tot["fouls"] += d["fouls"]
            tot["cards"] += d["cards"]
            tot["sot"] += d["sot_for"]
            tot["offsides"] += d["offsides"]
            tot["games"] += d["games"]
        g = max(1, tot["games"])
        stats["_league"] = {s: round(tot[s] / g, 3)
                            for s in ("corners", "fouls", "cards", "sot",
                                      "offsides")}
        _save(TEAM_STATS, stats)
        _save(PARSED_IDS, sorted(parsed))
        log.info("matchstats: parsed %d new matches; league/team avgs updated",
                 new)
    return stats


def get_team_stats() -> dict:
    return _load(TEAM_STATS, {})
