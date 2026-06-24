"""Lineup specialist.

Owns: confirmed starting XIs and key absences, from ESPN's match summary
(`.../summary?event=<id>`), which marks each player `starter: true/false` and
gives the formation once lineups are posted (typically ~T-60-75m). This is the
one signal the casual crowd is slow on: when a featured star is confirmed OUT,
the crowd's player-prop and result numbers are stale for a window we can beat.

Writes: signals/lineups.json keyed by match_id:
    {home_confirmed, away_confirmed, formation_home/away,
     starters_home:[names], starters_away:[names], confirmed}
Fallback: confirmed=false, empty XIs (projected lineup assumed downstream).

`is_starting(signal, match_id, player_name)` lets the shadow player-prop path
ask "is this featured player actually in the XI?" before it trusts a prop.
"""

import logging
import unicodedata

from scrapers import base_scraper

from agents.base import SIGNALS_DIR, Agent

log = logging.getLogger("agent.lineup")

SUMMARY = ("https://site.api.espn.com/apis/site/v2/sports/soccer/"
           "fifa.world/summary?event={eid}")


def _norm_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.lower().strip()


def name_matches(query: str, full: str) -> bool:
    """Loose player-name match: full containment or shared surname token."""
    q, f = _norm_name(query), _norm_name(full)
    if not q or not f:
        return False
    if q in f or f in q:
        return True
    qt, ft = set(q.split()), set(f.split())
    # surnames (length>=4) overlap
    return any(t in ft for t in qt if len(t) >= 4)


def _parse_team(team_roster: dict) -> dict:
    starters, formation = [], (team_roster.get("formation") or {})
    for p in team_roster.get("roster") or []:
        if p.get("starter"):
            ath = p.get("athlete") or {}
            nm = ath.get("displayName") or ath.get("fullName")
            if nm:
                starters.append(nm)
    return {"starters": starters,
            "formation": formation.get("name") if isinstance(formation, dict)
            else formation}


class LineupAgent(Agent):
    name = "lineup"
    out_dir = SIGNALS_DIR

    def collect(self, ctx: dict) -> dict:
        out = {}
        for m in ctx.get("matches", []):
            eid = m.get("id")
            if not eid:
                continue
            if m.get("completed") or m.get("status") == "post":
                continue  # only pre-match lineups carry edge
            data = base_scraper.fetch_json(SUMMARY.format(eid=eid),
                                           ttl_hours=0.25)
            rosters = (data or {}).get("rosters") if isinstance(data, dict) else None
            if not rosters or len(rosters) < 2:
                out[eid] = self._empty(m)
                continue
            home = next((r for r in rosters if r.get("homeAway") == "home"),
                        rosters[0])
            away = next((r for r in rosters if r.get("homeAway") == "away"),
                        rosters[-1])
            ph, pa = _parse_team(home), _parse_team(away)
            hc, ac = bool(ph["starters"]), bool(pa["starters"])
            out[eid] = {
                "home": m.get("home"), "away": m.get("away"),
                "home_confirmed": hc, "away_confirmed": ac,
                "confirmed": hc and ac,
                "formation_home": ph["formation"],
                "formation_away": pa["formation"],
                "starters_home": ph["starters"],
                "starters_away": pa["starters"],
            }
        return out

    def _empty(self, m: dict) -> dict:
        return {"home": m.get("home"), "away": m.get("away"),
                "home_confirmed": False, "away_confirmed": False,
                "confirmed": False, "formation_home": None,
                "formation_away": None, "starters_home": [],
                "starters_away": []}

    def fallback(self, ctx: dict) -> dict:
        return {m.get("id"): self._empty(m)
                for m in ctx.get("matches", []) if m.get("id")}


def is_starting(signal: dict, match_id: str, player_name: str) -> "bool | None":
    """True/False if the player's XI is confirmed and we can place them;
    None if lineups are not confirmed yet (no signal, use the prior)."""
    entry = (signal.get("data") or {}).get(match_id) if signal else None
    if not entry or not entry.get("confirmed"):
        return None
    everyone = (entry.get("starters_home") or []) + \
        (entry.get("starters_away") or [])
    return any(name_matches(player_name, s) for s in everyone)
