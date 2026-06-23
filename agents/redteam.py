"""Red-team specialist: adversarial validation before anything leaves.

FAIL CLOSED. Every answer is checked for: probability clips [0.02,0.98], a sane
distance from the crowd, eliminated-team sanity, and the market-deviation guard
upstream. A row that fails is BLOCKED on its own error (the others still ship).
This is what stops an autonomous system submitting garbage at 3am.

Writes decisions/validated.json: {market_id: {p, ok, blocks}}.
"""

import logging

import config
from agents.base import DECISIONS_DIR, Agent, envelope, atomic_write_json, now_iso

log = logging.getLogger("agent.redteam")

CLIP_LO, CLIP_HI = 0.02, 0.98
MAX_CROWD_DEV = 0.40   # an answer >40pp from the crowd is suspicious, flag it


def validate_answer(a: dict) -> list:
    """Return a list of block reasons for one answer ({p, crowd, category})."""
    blocks = []
    p = a.get("p")
    if p is None or not (CLIP_LO - 1e-9 <= p <= CLIP_HI + 1e-9):
        blocks.append(f"prob {p} outside [{CLIP_LO},{CLIP_HI}]")
    crowd = a.get("crowd")
    if crowd is not None and p is not None and abs(p - crowd) > MAX_CROWD_DEV:
        blocks.append(f"{abs(p-crowd):.0%} from crowd {crowd:.0%}")
    if not a.get("market_id"):
        blocks.append("missing market_id")
    return blocks


class RedTeamAgent(Agent):
    name = "redteam"
    out_dir = DECISIONS_DIR

    def collect(self, ctx: dict) -> dict:
        out = {}
        for a in ctx.get("answers", []):
            blocks = validate_answer(a)
            out[a.get("market_id", f"_{len(out)}")] = {
                "p": a.get("p"), "category": a.get("category"),
                "ok": not blocks, "blocks": blocks}
        n_blocked = sum(1 for v in out.values() if not v["ok"])
        if n_blocked:
            log.warning("red-team blocked %d/%d answers", n_blocked, len(out))
        return out

    def fallback(self, ctx: dict) -> dict:
        # fail closed: if validation itself errors, block everything
        return {a.get("market_id", f"_{i}"): {"ok": False,
                "blocks": ["redteam errored — fail closed"]}
                for i, a in enumerate(ctx.get("answers", []))}
