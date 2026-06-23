"""Global probability calibration (Platt scaling) learned from settled
questions. If our numbers are systematically over/under-confident, this
monotonic transform corrects them — directly lowering realized Brier.

Fit:  logit(p') = a * logit(p) + b, (a,b) minimizing log-loss over all
settled (p_submitted, outcome) pairs. Shrunk toward identity (a=1,b=0) and
gated until enough data (N_MIN). Stored in data/calibration.json.
"""

import csv
import json
import logging
import math

import config

log = logging.getLogger("calibration")

CALIB_FILE = config.DATA_DIR / "calibration.json"
N_MIN = 40                 # don't touch anything below this many settled
EPOCHS = 400
LR = 0.05
A_LO, A_HI, B_LO, B_HI = 0.5, 2.0, -1.0, 1.0
_cache = None


def _logit(p):
    p = min(0.999, max(0.001, p))
    return math.log(p / (1 - p))


def _sigmoid(z):
    if z < -30:
        return 1e-13
    if z > 30:
        return 1 - 1e-13
    return 1 / (1 + math.exp(-z))


def fit() -> dict:
    """Fit (a,b) from settled props_log rows; write + return the model."""
    if not config.PROPS_LOG.exists():
        return {"a": 1.0, "b": 0.0, "n": 0}
    data = []
    with open(config.PROPS_LOG, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("outcome") in ("0", "1") and r.get("p_submitted"):
                try:
                    data.append((float(r["p_submitted"]), int(r["outcome"])))
                except ValueError:
                    pass
    n = len(data)
    model = {"a": 1.0, "b": 0.0, "n": n}
    if n >= N_MIN:
        a, b = 1.0, 0.0
        for _ in range(EPOCHS):
            ga = gb = 0.0
            for p, o in data:
                x = _logit(p)
                pred = _sigmoid(a * x + b)
                err = pred - o
                ga += err * x
                gb += err
            a -= LR * ga / n
            b -= LR * gb / n
            a = min(A_HI, max(A_LO, a))
            b = min(B_HI, max(B_LO, b))
        # shrink toward identity by evidence: full effect only for large n
        k = n / (n + 25.0)
        a = 1.0 + k * (a - 1.0)
        b = k * b
        model = {"a": round(a, 4), "b": round(b, 4), "n": n}
    tmp = CALIB_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(model, indent=1), encoding="utf-8")
    tmp.replace(CALIB_FILE)
    if n >= N_MIN:
        log.info("calibration fit: a=%.3f b=%.3f (n=%d)",
                 model["a"], model["b"], n)
    return model


def apply(p: float) -> float:
    """Apply the learned calibration to a probability (identity if ungated)."""
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(CALIB_FILE.read_text(encoding="utf-8")) \
                if CALIB_FILE.exists() else {"a": 1.0, "b": 0.0, "n": 0}
        except Exception:  # noqa: BLE001
            _cache = {"a": 1.0, "b": 0.0, "n": 0}
    if _cache.get("n", 0) < N_MIN:
        return p
    return _sigmoid(_cache["a"] * _logit(p) + _cache["b"])
