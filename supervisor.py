"""Supervisor / health heartbeat.

The agents run in-process inside main.py's shadow orchestrator, and launchd
already restarts main.py every interval and keeps the Mac awake, so the
supervisor's job is to VERIFY the system is alive and loud when it is not:
it reads status/health.json and the run log, checks freshness, and writes a
heartbeat. Run standalone (or from a second launchd job) to alert on staleness.

Run:  python3 supervisor.py
"""

import logging
from datetime import datetime, timezone

from agents.base import STATUS_DIR, atomic_write_json, now_iso, read_json

log = logging.getLogger("supervisor")

STALE_MINUTES = 180   # health older than this means the bot may be stuck


def _age_minutes(iso: str) -> "float | None":
    try:
        t = datetime.fromisoformat(iso)
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - t).total_seconds() / 60.0
    except (ValueError, TypeError):
        return None


def check() -> dict:
    h = read_json(STATUS_DIR / "health.json", default={})
    age = _age_minutes(h.get("generated_at", "")) if h else None
    stale = age is None or age > STALE_MINUTES
    agents = h.get("agents", {})
    degraded = [a for a, s in agents.items() if s.get("fallback")]
    status = {
        "checked_at": now_iso(),
        "health_age_min": round(age, 1) if age is not None else None,
        "stale": stale,
        "ok": bool(h.get("ok")) and not stale,
        "degraded_agents": degraded,
        "n_agents": len(agents),
    }
    atomic_write_json(STATUS_DIR / "heartbeat.json", status)
    if stale:
        log.warning("SUPERVISOR: health stale (%s min) — bot may be stuck",
                    status["health_age_min"])
    elif degraded:
        log.warning("SUPERVISOR: degraded agents: %s", degraded)
    else:
        log.info("SUPERVISOR: healthy, %d agents", status["n_agents"])
    return status


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    s = check()
    print(s)
