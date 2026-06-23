"""Specialist-agent framework.

Every agent owns ONE external data source or ONE question category, writes a
clean timestamped output file keyed by match_id / market_id, and ALWAYS
degrades to a documented fallback rather than blocking. An agent that raises is
a bug; `Agent.run` catches everything and emits a fallback envelope so a single
failing agent degrades one signal, never the whole pipeline.

Output envelope (every agent writes this shape):
    {
      "agent": "<name>",
      "generated_at": "<iso-utc>",
      "fallback": false,            # true if the real source failed
      "fallback_reason": null,      # str when fallback is true
      "data": { "<match_id>": {...} | "<market_id>": {...} }
    }

The envelope makes every signal auditable: the post-mortem can score each
agent's realised Brier per market_id and the blender can learn per-agent trust.
"""

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import config

log = logging.getLogger("agents")

# Output roots. Each agent class declares which dir it writes under.
SIGNALS_DIR = config.BASE_DIR / "signals"
MODEL_DIR = config.BASE_DIR / "model"
DECISIONS_DIR = config.BASE_DIR / "decisions"
PERF_DIR = config.BASE_DIR / "perf"
STATUS_DIR = config.BASE_DIR / "status"
RESEARCH_DIR = config.BASE_DIR / "research"
SHADOW_DIR = config.BASE_DIR / "shadow"
for _d in (SIGNALS_DIR, MODEL_DIR, DECISIONS_DIR, PERF_DIR, STATUS_DIR,
           RESEARCH_DIR, SHADOW_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def atomic_write_json(path: Path, obj) -> None:
    """Write JSON via .tmp + replace so a reader never sees a half file."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, default=_json_default),
                   encoding="utf-8")
    tmp.replace(path)


def _json_default(o):
    if isinstance(o, set):
        return sorted(o)
    return str(o)


def read_json(path: Path, default=None):
    """Read JSON, returning `default` on any missing/corrupt file."""
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        log.warning("read_json %s failed: %s", path, e)
    return default


def envelope(name: str, data: dict, fallback: bool = False,
             reason: "str | None" = None) -> dict:
    return {"agent": name, "generated_at": now_iso(), "fallback": fallback,
            "fallback_reason": reason, "data": data}


class Agent:
    """Base class. Subclasses set `name` and `out_dir`, and implement
    `collect(ctx) -> dict` (keyed by match_id/market_id) and
    `fallback(ctx) -> dict` (the documented degraded output).

    `run(ctx)` never raises: real source failure -> fallback envelope.
    """

    name: str = "agent"
    out_dir: Path = SIGNALS_DIR

    @property
    def out_path(self) -> Path:
        return self.out_dir / f"{self.name}.json"

    def collect(self, ctx: dict) -> dict:  # pragma: no cover - overridden
        raise NotImplementedError

    def fallback(self, ctx: dict) -> dict:
        """Documented degraded output. Default: empty (no signal)."""
        return {}

    def run(self, ctx: dict) -> dict:
        """Collect, write the envelope, return it. Degrades on any failure."""
        try:
            data = self.collect(ctx)
            env = envelope(self.name, data, fallback=False)
        except Exception as e:  # noqa: BLE001 - an agent must never block
            log.exception("agent %s failed; using fallback", self.name)
            try:
                data = self.fallback(ctx)
            except Exception:  # noqa: BLE001
                data = {}
            env = envelope(self.name, data, fallback=True, reason=str(e)[:200])
        atomic_write_json(self.out_path, env)
        return env

    def latest(self) -> dict:
        """Most recent envelope this agent wrote (or an empty one)."""
        return read_json(self.out_path,
                         default=envelope(self.name, {}, fallback=True,
                                          reason="no output yet"))
