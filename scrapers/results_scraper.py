"""Completed match results. Primary: ESPN (via schedule_scraper).
Fallback: Wikipedia 2026 World Cup article (static HTML, very stable).
"""

import logging
import re

import config
from scrapers import base_scraper, schedule_scraper
from scrapers.team_names import normalize

log = logging.getLogger("results")


def recent_results() -> list:
    """Completed matches from the last 2 days.

    Each: {home, away, home_score, away_score, stage, utc_datetime, id}
    """
    results = schedule_scraper.yesterday_and_today_completed()
    if results:
        return results
    log.warning("ESPN gave no results; trying Wikipedia fallback")
    return _wikipedia_results()


_SCORE_RE = re.compile(r"^(\d+)\s*[–\-—:]\s*(\d+)")


def _wikipedia_results() -> list:
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return []
    html = base_scraper.fetch(config.WIKI_WC, ttl_hours=3)
    if not html:
        return []
    soup = BeautifulSoup(html, "html.parser")
    out = []
    # Wikipedia football matches use <div class="footballbox">
    for box in soup.select("div.footballbox"):
        try:
            home_el = box.select_one(".fhome")
            away_el = box.select_one(".faway")
            score_el = box.select_one(".fscore")
            if not (home_el and away_el and score_el):
                continue
            m = _SCORE_RE.match(score_el.get_text(strip=True))
            if not m:
                continue  # not played yet
            out.append({
                "id": "",
                "home": normalize(home_el.get_text(strip=True)),
                "away": normalize(away_el.get_text(strip=True)),
                "home_score": int(m.group(1)),
                "away_score": int(m.group(2)),
                "stage": "group",
                "utc_datetime": None,
                "completed": True,
            })
        except (ValueError, AttributeError):
            continue
    return out
