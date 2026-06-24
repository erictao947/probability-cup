"""Referee specialist.

Owns: the assigned match official and that referee's discipline tendency.
The casual crowd ignores who is refereeing; refs vary a lot in cards/fouls, so
this is an orthogonal signal for the cards / fouls / pen categories.

Tendencies are NOT fabricated: they are learned from observed World Cup matches
this tournament (ESPN gives the ref via gameInfo.officials, and the boxscore
gives that match's cards/fouls). Early on each ref has officiated 1-2 games, so
the multiplier is heavily shrunk toward neutral (1.0) and gated until a ref has
>= MIN_REF_GAMES; it sharpens through the knockouts. Bounded so it can never
swing a prediction hard.

Writes signals/referee.json keyed by match_id:
    {ref, games, cards_mult, fouls_mult, confirmed}
Fallback: neutral (cards_mult = fouls_mult = 1.0, confirmed=false).
Persists learned tendencies in data/referees.json.
"""

import json
import logging
from datetime import date, timedelta

import config
from scrapers import base_scraper
from scrapers.matchstats_scraper import _parse_summary
from agents.base import SIGNALS_DIR, Agent

log = logging.getLogger("agent.referee")

SUMMARY = ("https://site.api.espn.com/apis/site/v2/sports/soccer/"
           "fifa.world/summary?event={eid}")
REF_DB = config.DATA_DIR / "referees.json"
REF_PARSED = config.DATA_DIR / "referees_parsed.json"

MIN_REF_GAMES = 2          # below this, no signal (neutral)
SHRINK_K = 4.0             # refs officiate few games; shrink hard
MULT_LO, MULT_HI = 0.70, 1.40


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


def referee_of(eid: str) -> "str | None":
    """Assigned referee name from ESPN gameInfo, or None."""
    data = base_scraper.fetch_json(SUMMARY.format(eid=eid), ttl_hours=6)
    for o in ((data or {}).get("gameInfo") or {}).get("officials") or []:
        pos = (o.get("position") or {}).get("displayName", "")
        if pos == "Referee" or o.get("order") in (0, 1):
            return o.get("displayName")
    return None


def update(days_back: int = 40) -> dict:
    """Accumulate per-ref match-total cards/fouls from completed matches."""
    from scrapers import schedule_scraper
    parsed = set(_load(REF_PARSED, []))
    db = _load(REF_DB, {})
    today = date.today()
    matches = schedule_scraper.fetch_matches(today - timedelta(days=days_back),
                                             today)
    new = 0
    for m in matches:
        eid = m.get("id")
        if not eid or eid in parsed or not m.get("completed"):
            continue
        ref = referee_of(eid)
        rows = _parse_summary(eid)
        if not ref or not rows:
            parsed.add(eid)  # don't re-fetch a match with no usable data
            continue
        cards = sum(v.get("yellow", 0) + v.get("red", 0) for _, v in rows)
        fouls = sum(v.get("fouls", 0) for _, v in rows)
        d = db.setdefault(ref, {"games": 0, "cards": 0.0, "fouls": 0.0})
        d["games"] += 1
        d["cards"] += cards
        d["fouls"] += fouls
        parsed.add(eid)
        new += 1
    if new:
        tg = sum(d["games"] for k, d in db.items() if k != "_league")
        if tg:
            db["_league"] = {
                "cards_pm": round(sum(d["cards"] for k, d in db.items()
                                      if k != "_league") / tg, 3),
                "fouls_pm": round(sum(d["fouls"] for k, d in db.items()
                                      if k != "_league") / tg, 3),
                "games": tg}
        _save(REF_DB, db)
        _save(REF_PARSED, sorted(parsed))
        log.info("referee: parsed %d new matches; %d refs tracked",
                 new, len([k for k in db if k != "_league"]))
    return db


def _mult(ref: str, db: dict, stat: str) -> "tuple[float, int]":
    """(multiplier, games) for a ref's stat ('cards'/'fouls'), shrunk + gated."""
    d = db.get(ref)
    league = (db.get("_league") or {}).get(f"{stat}_pm")
    if not d or not league or d["games"] < MIN_REF_GAMES:
        return 1.0, (d or {}).get("games", 0)
    raw = (d[stat] / d["games"]) / league
    shrink = d["games"] / (d["games"] + SHRINK_K)
    mult = 1.0 + shrink * (raw - 1.0)
    return max(MULT_LO, min(MULT_HI, round(mult, 3))), d["games"]


class RefereeAgent(Agent):
    name = "referee"
    out_dir = SIGNALS_DIR

    def collect(self, ctx: dict) -> dict:
        db = update()
        out = {}
        for m in ctx.get("matches", []):
            eid = m.get("id")
            if not eid or m.get("completed"):
                continue
            ref = referee_of(eid)
            if not ref:
                out[eid] = self._empty()
                continue
            cm, g = _mult(ref, db, "cards")
            fm, _ = _mult(ref, db, "fouls")
            out[eid] = {"ref": ref, "games": g, "cards_mult": cm,
                        "fouls_mult": fm, "confirmed": g >= MIN_REF_GAMES}
        return out

    def _empty(self) -> dict:
        return {"ref": None, "games": 0, "cards_mult": 1.0,
                "fouls_mult": 1.0, "confirmed": False}

    def fallback(self, ctx: dict) -> dict:
        return {m.get("id"): self._empty()
                for m in ctx.get("matches", []) if m.get("id")}


def ref_mult(signal: dict, match_id: str, stat: str) -> float:
    """cards/fouls multiplier for a match from a referee signal (1.0 if none)."""
    entry = (signal.get("data") or {}).get(match_id) if signal else None
    if not entry or not entry.get("confirmed"):
        return 1.0
    return entry.get(f"{stat}_mult", 1.0)
