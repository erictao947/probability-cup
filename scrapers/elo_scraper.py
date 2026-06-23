"""Elo ratings from eloratings.net TSV backend, with Wikipedia fallback.

Also maintains a daily snapshot history (data/elo_history.json) so the
prediction engine can compute 30-day form without extra scraping.

World.tsv format (verified 2026-06-11): tab-separated, no header. Columns:
    0 rank_local, 1 rank, 2 team_code, 3 current_rating, ...
en.teams.tsv: code<TAB>name[<TAB>alt names...]
"""

import json
import logging
from datetime import date, timedelta

import config
from scrapers import base_scraper
from scrapers.team_names import normalize

log = logging.getLogger("elo")


def _parse_teams_tsv(text: str) -> dict:
    """code -> primary English name."""
    codes = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0].strip():
            codes[parts[0].strip()] = parts[1].strip()
    return codes


def _parse_world_tsv(text: str, codes: dict) -> dict:
    """canonical team name -> rating (int)."""
    ratings = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) < 4:
            continue
        code = parts[2].strip()
        try:
            rating = int(parts[3])
        except ValueError:
            continue
        name = codes.get(code)
        if name:
            ratings[normalize(name)] = rating
    return ratings


def _fallback_wikipedia() -> dict:
    """Parse the 'World Football Elo Ratings' table from Wikipedia."""
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return {}
    html = base_scraper.fetch(
        "https://en.wikipedia.org/wiki/World_Football_Elo_Ratings",
        ttl_hours=24)
    if not html:
        return {}
    soup = BeautifulSoup(html, "html.parser")
    ratings = {}
    for table in soup.select("table.wikitable"):
        for row in table.select("tr"):
            cells = [c.get_text(strip=True) for c in row.select("td")]
            # heuristic: a row with a team link and a 3-4 digit number
            name, rating = None, None
            for c in cells:
                if c.replace(",", "").isdigit() and 1000 <= int(c.replace(",", "")) <= 2400:
                    rating = int(c.replace(",", ""))
            links = row.select("td a[title]")
            if links:
                name = links[0].get_text(strip=True)
            if name and rating:
                ratings[normalize(name)] = rating
        if len(ratings) >= 50:
            break
    return ratings


def get_ratings() -> dict:
    """Return {canonical_team_name: elo_rating}. {} only if every source fails."""
    teams_txt = base_scraper.fetch(config.ELO_TEAMS_TSV, ttl_hours=24 * 7)
    world_txt = base_scraper.fetch(config.ELO_RATINGS_TSV)
    if teams_txt and world_txt:
        ratings = _parse_world_tsv(world_txt, _parse_teams_tsv(teams_txt))
        if len(ratings) >= 100:
            _snapshot(ratings)
            return ratings
        log.warning("eloratings.net parse produced only %d teams", len(ratings))
    log.warning("falling back to Wikipedia Elo table")
    ratings = _fallback_wikipedia()
    if ratings:
        _snapshot(ratings)
        return ratings
    # final fallback: most recent snapshot from history
    hist = _load_history()
    if hist:
        last_day = max(hist)
        log.error("using stored Elo snapshot from %s", last_day)
        return hist[last_day]
    return {}


# ------------------------------------------------------------- history/form

def _load_history() -> dict:
    if config.ELO_HISTORY.exists():
        try:
            return json.loads(config.ELO_HISTORY.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _snapshot(ratings: dict):
    hist = _load_history()
    hist[date.today().isoformat()] = ratings
    # keep at most 90 days
    for k in sorted(hist)[:-90]:
        del hist[k]
    try:
        config.ELO_HISTORY.write_text(json.dumps(hist), encoding="utf-8")
    except OSError as e:
        log.warning("could not write elo history: %s", e)


def get_form_delta(team: str) -> float:
    """Elo change for team over FORM_WINDOW_DAYS. 0.0 if not enough history."""
    hist = _load_history()
    if not hist:
        return 0.0
    team = normalize(team)
    today_key = max(hist)
    cutoff = date.today() - timedelta(days=config.FORM_WINDOW_DAYS)
    old_keys = [k for k in hist if k <= cutoff.isoformat()]
    base_key = max(old_keys) if old_keys else min(hist)
    if base_key == today_key:
        return 0.0
    now = hist[today_key].get(team)
    then = hist[base_key].get(team)
    if now is None or then is None:
        return 0.0
    delta = float(now - then)
    return max(-config.FORM_CLIP, min(config.FORM_CLIP, delta))


def data_age_days() -> int:
    """Days since the freshest Elo snapshot (999 if none)."""
    hist = _load_history()
    if not hist:
        return 999
    last = date.fromisoformat(max(hist))
    return (date.today() - last).days
