"""Coverage specialist: no open question closes unanswered.

Confirms every open market on every open match has a submitted answer (mirrored
in data/submitted.json). Flags anything still open and unanswered, and
separately anything closing within COVERAGE_URGENT_H that is unanswered, so the
orchestrator can force a final pass. Coverage is priority one: a question closing
unanswered is lost points.

Writes status/coverage.json: {open, answered, missing, closing_soon_missing}.
"""

import json
import logging
from datetime import datetime, timezone

import config
from agents.base import STATUS_DIR, Agent

log = logging.getLogger("agent.coverage")

COVERAGE_URGENT_H = 3.0


def _parse_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def _submitted_ids() -> set:
    f = config.DATA_DIR / "submitted.json"
    try:
        return set(json.loads(f.read_text(encoding="utf-8")).keys()) \
            if f.exists() else set()
    except Exception:  # noqa: BLE001
        return set()


class CoverageAgent(Agent):
    name = "coverage"
    out_dir = STATUS_DIR

    def collect(self, ctx: dict) -> dict:
        from scrapers import platform_scraper
        submitted = _submitted_ids()
        now = datetime.now(timezone.utc)
        open_n = answered = 0
        missing, urgent = [], []
        for pm in platform_scraper.lobby_matches():
            for mk in platform_scraper.markets_for_match(pm["id"]):
                if mk.get("status") not in (None, "open"):
                    continue
                open_n += 1
                mid = mk.get("id")
                if mid in submitted:
                    answered += 1
                    continue
                rec = {"market_id": mid, "match": pm.get("name"),
                       "question": mk.get("question", "")[:80],
                       "closing": mk.get("closing_date")}
                missing.append(rec)
                dl = _parse_iso(mk.get("closing_date"))
                if dl and (dl - now).total_seconds() / 3600.0 <= COVERAGE_URGENT_H:
                    urgent.append(rec)
        result = {"open": open_n, "answered": answered,
                  "missing": missing, "missing_n": len(missing),
                  "closing_soon_missing": urgent,
                  "coverage_pct": round(100 * answered / open_n, 1)
                  if open_n else 100.0}
        if urgent:
            log.warning("COVERAGE: %d unanswered questions close within %sh",
                        len(urgent), COVERAGE_URGENT_H)
        return result

    def fallback(self, ctx: dict) -> dict:
        return {"open": None, "answered": None, "missing": [],
                "missing_n": None, "closing_soon_missing": [],
                "coverage_pct": None, "note": "coverage check failed"}
