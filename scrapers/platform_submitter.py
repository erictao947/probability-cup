"""Auto-submit predictions through SportsPredict's OFFICIAL bot API.

Bots are a sanctioned part of the Probability Cup (sportspredict.com/
probabilitycup/api): each bot gets its own leaderboard entry and submits via
REST with a bearer key. Key comes from env PC_SP_API_KEY (generated in
Profile & History -> My Bots; bot name: erictao-engine).

Behaviour:
- POST /predictions/batch for markets we've never predicted (<=50/request)
- PATCH /predictions/{id} when our number moved >=1 point
- never submits 0/100 (API rejects; we clip to 1..99)
- data/submitted.json mirrors what the bot has on the platform
- rate limit 60 req/min -> batch first, patches spaced 1.1s apart
"""

import json
import logging
import os
import time

import config

log = logging.getLogger("submitter")

API = "https://api.sportspredict.com/api/v1"
LOBBY_ID = "8df8038c-fd2c-4a5f-be4e-0e11d5966c05"
SUBMITTED = config.DATA_DIR / "submitted.json"


def _key(api_key: "str | None" = None) -> str:
    # api_key lets the second bot submit under its OWN identity (PC_SP_API_KEY_2)
    # via the same proven path; default is the champion bot (PC_SP_API_KEY).
    return api_key or os.environ.get("PC_SP_API_KEY", "")


def _headers(api_key: "str | None" = None) -> dict:
    return {"Authorization": f"Bearer {_key(api_key)}",
            "Content-Type": "application/json",
            "User-Agent": config.USER_AGENT}


def _request(method: str, path: str, body: "dict | None" = None,
             retries: int = 3, api_key: "str | None" = None):
    import requests
    url = f"{API}{path}"
    for attempt in range(retries):
        try:
            resp = requests.request(method, url, json=body,
                                    headers=_headers(api_key),
                                    timeout=config.REQUEST_TIMEOUT)
            if resp.status_code in (200, 201):
                try:
                    return resp.json()
                except ValueError:
                    return {}
            if resp.status_code == 429:
                log.warning("rate limited; backing off")
                time.sleep(10 * (attempt + 1))
                continue
            if resp.status_code == 409:
                return {"_conflict": True}
            log.warning("%s %s -> %s %s", method, path,
                        resp.status_code, resp.text[:200])
            if resp.status_code in (400, 401, 403, 404, 422):
                return None
        except requests.RequestException as e:
            log.warning("%s %s failed (attempt %d): %s",
                        method, path, attempt + 1, e)
        time.sleep(config.BACKOFF_BASE * (2 ** attempt))
    return None


def _to_int(p: float) -> int:
    return max(1, min(99, round(p * 100)))


def _load_submitted(path=None) -> dict:
    path = path or SUBMITTED
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _save_submitted(d: dict, path=None):
    path = path or SUBMITTED
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    tmp.replace(path)


def my_predictions(api_key: "str | None" = None) -> dict:
    """{market_id: {id, probability}} currently on the platform."""
    data = _request("GET", "/predictions", api_key=api_key)
    out = {}
    items = data if isinstance(data, list) else \
        (data or {}).get("predictions", [])
    for p in items or []:
        mid = p.get("market_id")
        if mid:
            out[mid] = {"id": p.get("id"),
                        "probability": p.get("probability")}
    return out


def submit_all(answers: list, api_key: "str | None" = None,
               mirror_path=None, label: str = "bot") -> dict:
    """answers: [{market_id, p, question}] -> {submitted, updated, failed,
    skipped, disabled}.

    api_key/mirror_path/label let a SECOND bot submit under its own identity
    and its own mirror file via this same proven path. Defaults = champion bot.
    """
    key = _key(api_key)
    if not key:
        log.warning("no API key for %s — auto-submission disabled", label)
        return {"disabled": True}
    mpath = mirror_path or SUBMITTED

    _request("POST", f"/lobbies/{LOBBY_ID}/join", api_key=api_key)  # 409 ok

    existing = my_predictions(api_key=api_key)
    mirror = _load_submitted(mpath)
    to_create, to_update = [], []
    for a in answers:
        mid, target = a["market_id"], _to_int(a["p"])
        if mid in existing and existing[mid].get("id"):
            cur = existing[mid].get("probability")
            cur_int = round(float(cur) * 100) if cur is not None and \
                float(cur) <= 1 else (int(cur) if cur is not None else None)
            if cur_int is None or abs(cur_int - target) >= 1:
                to_update.append((existing[mid]["id"], mid, target))
        else:
            to_create.append((mid, target))

    submitted = updated = failed = 0
    for i in range(0, len(to_create), 50):
        chunk = to_create[i:i + 50]
        body = {"predictions": [
            {"market_id": mid, "lobby_id": LOBBY_ID, "probability": pr}
            for mid, pr in chunk]}
        res = _request("POST", "/predictions/batch", body, api_key=api_key)
        if res is not None and not res.get("_conflict"):
            submitted += len(chunk)
            for mid, pr in chunk:
                mirror[mid] = pr
        else:
            # batch may fail wholesale on one conflict; fall back to singles
            for mid, pr in chunk:
                one = _request("POST", "/predictions",
                               {"market_id": mid, "lobby_id": LOBBY_ID,
                                "probability": pr}, api_key=api_key)
                if one is not None and not one.get("_conflict"):
                    submitted += 1
                    mirror[mid] = pr
                elif one and one.get("_conflict"):
                    pass  # already predicted; will PATCH next run
                else:
                    failed += 1
                time.sleep(1.1)

    for pid, mid, pr in to_update:
        res = _request("PATCH", f"/predictions/{pid}", {"probability": pr},
                       api_key=api_key)
        if res is not None:
            updated += 1
            mirror[mid] = pr
        else:
            failed += 1
        time.sleep(1.1)

    _save_submitted(mirror, mpath)
    log.info("%s submission: %d new, %d updated, %d failed",
             label, submitted, updated, failed)
    return {"submitted": submitted, "updated": updated, "failed": failed,
            "skipped": len(answers) - len(to_create) - len(to_update)}
