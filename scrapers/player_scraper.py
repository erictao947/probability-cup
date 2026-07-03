"""Player stats for player-prop questions, via ESPN's public athlete API.

lookup("Son Heung-Min") -> {citizenship, position, g_pg, a_pg, sog_pg, games}
or None. Results cached in data/players.json (refreshed monthly — these are
priors, not live data).

Endpoints (public, verified 2026-06-11):
  search:  site.web.api.espn.com/apis/search/v2?query=<name>&limit=10
  bio:     site.web.api.espn.com/apis/common/v3/sports/soccer/athletes/<id>
  stats:   .../athletes/<id>/stats   (labels: STRT FC FA YC RC G A SHOT SOG OF)
"""

import json
import logging
import re
import time

import config
from scrapers import base_scraper

log = logging.getLogger("players")

PLAYERS_DB = config.DATA_DIR / "players.json"
SEARCH = "https://site.web.api.espn.com/apis/search/v2?query={q}&limit=10"
ATHLETE = ("https://site.web.api.espn.com/apis/common/v3/sports/"
           "soccer/athletes/{id}")
REFRESH_DAYS = 30


def _db() -> dict:
    if PLAYERS_DB.exists():
        try:
            return json.loads(PLAYERS_DB.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _save(db: dict):
    tmp = PLAYERS_DB.with_suffix(".tmp")
    tmp.write_text(json.dumps(db, indent=1), encoding="utf-8")
    tmp.replace(PLAYERS_DB)


def _norm_key(name: str) -> str:
    import unicodedata
    s = "".join(c for c in unicodedata.normalize("NFD", name)
                if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z ]", "", s.lower()).strip()


def _search_id(name: str) -> "str | None":
    from urllib.parse import quote
    data = base_scraper.fetch_json(SEARCH.format(q=quote(name)),
                                   ttl_hours=24 * 7)
    if not data:
        return None
    for r in data.get("results", []):
        if r.get("type") != "player":
            continue
        for c in r.get("contents", []):
            uid = c.get("uid", "")
            m = re.search(r"a:(\d+)", uid)
            if m and c.get("defaultLeagueSlug", "").startswith("soccer") \
                    or m:
                return m.group(1)
    return None


def _fetch_profile(pid: str) -> "dict | None":
    bio = base_scraper.fetch_json(ATHLETE.format(id=pid), ttl_hours=24 * 7)
    stats = base_scraper.fetch_json(ATHLETE.format(id=pid) + "/stats",
                                    ttl_hours=24 * 7)
    if not bio:
        return None
    a = bio.get("athlete", bio)
    out = {"id": pid,
           "name": a.get("displayName", ""),
           "citizenship": a.get("citizenship", ""),
           "position": (a.get("position") or {}).get("name", ""),
           "g_pg": None, "a_pg": None, "sog_pg": None, "games": 0,
           "fetched": time.time()}
    if stats:
        best = None
        for cat in stats.get("categories", []):
            labels = cat.get("labels") or cat.get("names") or []
            for entry in cat.get("statistics", []):
                vals = entry.get("stats", [])
                row = dict(zip(labels, vals))
                try:
                    starts = int(float(row.get("STRT", 0)))
                    g = int(float(row.get("G", 0)))
                    asst = int(float(row.get("A", 0)))
                    sog = int(float(row.get("SOG", 0)))
                except (TypeError, ValueError):
                    continue
                if starts < 4:
                    continue
                score = g + sog  # most informative season segment
                if best is None or score > best[0]:
                    best = (score, starts, g, asst, sog)
        if best:
            _, starts, g, asst, sog = best
            out["games"] = starts
            out["g_pg"] = round(g / starts, 3)
            out["a_pg"] = round(asst / starts, 3)
            out["sog_pg"] = round(sog / starts, 3)
    return out


def lookup(name: str) -> "dict | None":
    """Cached player profile with per-game rates; None if not found."""
    if not name or len(name) < 4:
        return None
    key = _norm_key(name)
    db = _db()
    rec = db.get(key)
    if rec and time.time() - rec.get("fetched", 0) < REFRESH_DAYS * 86400:
        return rec if rec.get("id") else None
    try:
        pid = _search_id(name)
        if not pid:
            db[key] = {"id": None, "fetched": time.time()}
            _save(db)
            return None
        prof = _fetch_profile(pid)
        if prof:
            db[key] = prof
            _save(db)
            return prof
        else:
            # Profile 404 or unavailable — cache the miss so we don't retry for 30 days
            db[key] = {"id": None, "fetched": time.time()}
            _save(db)
    except Exception as e:  # noqa: BLE001 — props must never crash the run
        log.warning("player lookup failed for %r: %s", name, e)
    return rec if rec and rec.get("id") else None
