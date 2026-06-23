"""Venue / conditions specialist.

Owns: altitude, temperature, humidity, kickoff-local context per match.
Writes: signals/conditions.json keyed by match_id.
Fallback: sea-level / neutral, goals_mult = 1.0 (documented, never blocks).

Altitudes are factual (host-city stadium elevations). Weather comes from the
free open-meteo forecast API (no key, reachable by the plain-Python cron).
The effect on play is deliberately small and evidence-bounded: thin air at
altitude lifts scoring and tires legs; extreme heat/humidity suppress tempo.
goals_mult is clipped to [0.92, 1.10] so a bad weather read can never swing a
prediction hard. Downstream (goals modeller) may scale lambda by goals_mult;
that wiring is shadow-tested before it touches live submission.
"""

import logging

from scrapers import base_scraper
from scrapers.team_names import normalize

from agents.base import SIGNALS_DIR, Agent

log = logging.getLogger("agent.conditions")

# Factual 2026 host-stadium elevations (metres) and coordinates.
# Altitude is the signal that actually moves play (Mexico City, Denver,
# Guadalajara). Coastal/low venues are neutral.
VENUES = {
    "mexico city": {"alt": 2240, "lat": 19.30, "lon": -99.15},
    "guadalajara": {"alt": 1566, "lat": 20.68, "lon": -103.46},
    "monterrey": {"alt": 540, "lat": 25.67, "lon": -100.24},
    "denver": {"alt": 1609, "lat": 39.74, "lon": -105.02},
    "atlanta": {"alt": 320, "lat": 33.76, "lon": -84.40},
    "dallas": {"alt": 150, "lat": 32.75, "lon": -97.09},
    "arlington": {"alt": 150, "lat": 32.75, "lon": -97.09},
    "houston": {"alt": 30, "lat": 29.68, "lon": -95.41},
    "kansas city": {"alt": 270, "lat": 39.05, "lon": -94.48},
    "los angeles": {"alt": 30, "lat": 33.95, "lon": -118.34},
    "inglewood": {"alt": 30, "lat": 33.95, "lon": -118.34},
    "santa clara": {"alt": 8, "lat": 37.40, "lon": -121.97},
    "san francisco": {"alt": 8, "lat": 37.40, "lon": -121.97},
    "seattle": {"alt": 50, "lat": 47.59, "lon": -122.33},
    "foxborough": {"alt": 90, "lat": 42.09, "lon": -71.26},
    "boston": {"alt": 90, "lat": 42.09, "lon": -71.26},
    "philadelphia": {"alt": 12, "lat": 39.90, "lon": -75.17},
    "miami": {"alt": 2, "lat": 25.96, "lon": -80.24},
    "miami gardens": {"alt": 2, "lat": 25.96, "lon": -80.24},
    "east rutherford": {"alt": 5, "lat": 40.81, "lon": -74.07},
    "new york": {"alt": 5, "lat": 40.81, "lon": -74.07},
    "new jersey": {"alt": 5, "lat": 40.81, "lon": -74.07},
    "toronto": {"alt": 76, "lat": 43.63, "lon": -79.42},
    "vancouver": {"alt": 4, "lat": 49.28, "lon": -123.11},
}

ALT_REF_M = 1200.0       # altitude below this is neutral
ALT_GOALS_PER_KM = 0.04  # +4% goals per km above the reference (bounded)
GOALS_MULT_LO, GOALS_MULT_HI = 0.92, 1.10


def _venue_key(venue: str) -> "str | None":
    v = (venue or "").lower()
    for key in VENUES:
        if key in v:
            return key
    return None


def _altitude_mult(alt_m: float) -> float:
    if alt_m <= ALT_REF_M:
        return 1.0
    return 1.0 + ALT_GOALS_PER_KM * (alt_m - ALT_REF_M) / 1000.0


def _weather(lat: float, lon: float, day: str) -> "dict | None":
    """open-meteo daily forecast for the match date (free, no key)."""
    url = ("https://api.open-meteo.com/v1/forecast"
           f"?latitude={lat}&longitude={lon}"
           "&daily=temperature_2m_max,relative_humidity_2m_max"
           f"&start_date={day}&end_date={day}&timezone=UTC")
    data = base_scraper.fetch_json(url, ttl_hours=6)
    if not isinstance(data, dict):
        return None
    d = data.get("daily") or {}
    try:
        return {"temp_c": d["temperature_2m_max"][0],
                "humidity": (d.get("relative_humidity_2m_max") or [None])[0]}
    except (KeyError, IndexError, TypeError):
        return None


def _heat_mult(temp_c: "float | None", humidity: "float | None") -> float:
    """Extreme heat/humidity suppress tempo and scoring (bounded)."""
    if temp_c is None:
        return 1.0
    if temp_c >= 32:
        return 0.96
    if temp_c >= 28:
        return 0.98
    return 1.0


class ConditionsAgent(Agent):
    name = "conditions"
    out_dir = SIGNALS_DIR

    def collect(self, ctx: dict) -> dict:
        out = {}
        for m in ctx.get("matches", []):
            mid = m.get("id") or normalize(m.get("home", "")) + "_" + \
                normalize(m.get("away", ""))
            venue = m.get("venue", "") or ""
            key = _venue_key(venue)
            entry = {"venue": venue, "altitude_m": 0, "temp_c": None,
                     "humidity": None, "goals_mult": 1.0, "confirmed": False}
            if key:
                v = VENUES[key]
                entry["altitude_m"] = v["alt"]
                amult = _altitude_mult(v["alt"])
                day = (m.get("utc_datetime") or "")[:10] or None
                hmult = 1.0
                if day:
                    w = _weather(v["lat"], v["lon"], day)
                    if w:
                        entry["temp_c"] = w["temp_c"]
                        entry["humidity"] = w["humidity"]
                        hmult = _heat_mult(w["temp_c"], w["humidity"])
                entry["goals_mult"] = round(
                    min(GOALS_MULT_HI, max(GOALS_MULT_LO, amult * hmult)), 4)
                entry["confirmed"] = True
            out[mid] = entry
        return out

    def fallback(self, ctx: dict) -> dict:
        # neutral: every match gets a sea-level, no-adjustment entry
        out = {}
        for m in ctx.get("matches", []):
            mid = m.get("id") or normalize(m.get("home", "")) + "_" + \
                normalize(m.get("away", ""))
            out[mid] = {"venue": m.get("venue", ""), "altitude_m": 0,
                        "temp_c": None, "humidity": None, "goals_mult": 1.0,
                        "confirmed": False}
        return out
