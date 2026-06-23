"""FIFA rankings — sanity cross-check only (Elo outperforms it predictively).

Scraped from Wikipedia's FIFA Men's World Ranking page (fifa.com is
JS-rendered and bot-hostile). Used by safety_checks to flag matches where
FIFA rank order and our predicted favorite disagree wildly.
"""

import logging

import config
from scrapers import base_scraper
from scrapers.team_names import normalize

log = logging.getLogger("fifa")


def get_rankings() -> dict:
    """{canonical_team_name: rank_int}. Empty dict on failure (non-fatal)."""
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return {}
    html = base_scraper.fetch(config.FIFA_RANKING_WIKI, ttl_hours=24 * 7)
    if not html:
        return {}
    soup = BeautifulSoup(html, "html.parser")
    ranks = {}
    for table in soup.select("table.wikitable"):
        header = table.get_text(" ", strip=True).lower()
        if "rank" not in header:
            continue
        for row in table.select("tr"):
            cells = row.select("td")
            if len(cells) < 2:
                continue
            rank_txt = cells[0].get_text(strip=True).rstrip(".")
            link = row.select_one("td a[title]")
            if rank_txt.isdigit() and link:
                name = normalize(link.get_text(strip=True))
                if name and name not in ranks:
                    ranks[name] = int(rank_txt)
        if len(ranks) >= 20:
            break
    return ranks
