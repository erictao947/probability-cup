"""Betting odds with a three-tier fallback chain.

1. ESPN embedded DraftKings 3-way moneylines (comes free with the schedule).
2. Oddschecker World Cup page (best effort — they bot-block aggressively).
3. data/manual_odds.csv — user-maintained last resort:
       home,away,dec_home,dec_draw,dec_away
       Mexico,South Africa,1.45,4.4,7.5

All functions return DECIMAL odds including vig; the prediction engine
removes vig. Returns None when nothing is available — the engine then
falls back to Elo-only weighting.
"""

import csv
import logging

import config
from scrapers import base_scraper
from scrapers.team_names import normalize, same_team

log = logging.getLogger("odds")

_oddschecker_dead = False  # set after first total failure; reset per process


def get_odds(match: dict) -> "dict | None":
    """Best available {home, draw, away, provider} decimal odds for a match."""
    # Tier 1: already embedded by ESPN
    if match.get("odds"):
        return match["odds"]
    # Tier 2: oddschecker (fragile, never fatal)
    oc = _oddschecker(match["home"], match["away"])
    if oc:
        return oc
    # Tier 3: manual CSV
    return _manual_csv(match["home"], match["away"])


def _oddschecker(home: str, away: str) -> "dict | None":
    global _oddschecker_dead
    if _oddschecker_dead:
        return None
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return None
    html = base_scraper.fetch(config.ODDSCHECKER_WC, ttl_hours=3)
    if not html:
        _oddschecker_dead = True  # don't hammer a blocking site this run
        return None
    try:
        soup = BeautifulSoup(html, "html.parser")
        # Oddschecker markup shifts often; look for accessible odds buttons
        # near both team names. Best-effort only.
        text_rows = soup.find_all(["tr", "div"],
                                  attrs={"data-mercury-market": True})
        for row in text_rows:
            t = row.get_text(" ", strip=True)
            if home.lower() in t.lower() and away.lower() in t.lower():
                decs = []
                for btn in row.find_all(attrs={"data-odig": True}):
                    try:
                        decs.append(float(btn["data-odig"]))
                    except (ValueError, KeyError):
                        pass
                if len(decs) >= 3:
                    return {"home": decs[0], "draw": decs[1],
                            "away": decs[2], "provider": "oddschecker"}
    except Exception as e:  # noqa: BLE001 - scraping must never crash the run
        log.warning("oddschecker parse failed: %s", e)
    return None


def _manual_csv(home: str, away: str) -> "dict | None":
    if not config.MANUAL_ODDS.exists():
        return None
    try:
        with open(config.MANUAL_ODDS, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if same_team(row.get("home", ""), home) and \
                        same_team(row.get("away", ""), away):
                    return {"home": float(row["dec_home"]),
                            "draw": float(row["dec_draw"]),
                            "away": float(row["dec_away"]),
                            "provider": "manual"}
    except (OSError, ValueError, KeyError) as e:
        log.warning("manual_odds.csv unreadable: %s", e)
    return None


def remove_vig(dec: dict) -> dict:
    """Decimal odds -> fair probabilities, multiplicative vig removal."""
    q = {k: 1.0 / dec[k] for k in ("home", "draw", "away")}
    s = sum(q.values())
    return {k: v / s for k, v in q.items()}
