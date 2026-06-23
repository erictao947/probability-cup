"""Shared scraping infrastructure: retries, backoff, rate limiting, caching.

Every network access in this project goes through fetch()/fetch_json().
Failures NEVER raise out of this module unless allow_fail=False; callers get
None and decide how to degrade.
"""

import hashlib
import json
import logging
import time
from pathlib import Path

import requests

import config

log = logging.getLogger("scraper")

_session = requests.Session()
_session.headers.update({"User-Agent": config.USER_AGENT,
                         "Accept-Language": "en-US,en;q=0.9"})

_last_request_ts = 0.0
_MIN_INTERVAL = 1.5  # polite rate limit between any two requests


def _cache_path(url: str) -> Path:
    h = hashlib.sha256(url.encode()).hexdigest()[:24]
    return config.CACHE_DIR / f"{h}.json"


def _read_cache(url: str, ttl_hours: float):
    p = _cache_path(url)
    if not p.exists():
        return None
    try:
        blob = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if time.time() - blob.get("ts", 0) > ttl_hours * 3600:
        return None
    return blob.get("body")


def _write_cache(url: str, body: str):
    try:
        _cache_path(url).write_text(
            json.dumps({"ts": time.time(), "url": url, "body": body}),
            encoding="utf-8")
    except OSError as e:
        log.warning("cache write failed: %s", e)


def fetch(url: str, ttl_hours: float = config.CACHE_TTL_HOURS,
          allow_stale: bool = True) -> "str | None":
    """GET a URL with caching, retries and exponential backoff.

    Returns response text, or stale cached text if the network is down and
    allow_stale, or None if nothing is available. Never raises.
    """
    global _last_request_ts

    cached = _read_cache(url, ttl_hours)
    if cached is not None:
        return cached

    for attempt in range(config.MAX_RETRIES):
        wait = max(0.0, _MIN_INTERVAL - (time.time() - _last_request_ts))
        if wait:
            time.sleep(wait)
        try:
            _last_request_ts = time.time()
            resp = _session.get(url, timeout=config.REQUEST_TIMEOUT)
            if resp.status_code == 200 and resp.text.strip():
                _write_cache(url, resp.text)
                return resp.text
            log.warning("GET %s -> HTTP %s (attempt %d)",
                        url, resp.status_code, attempt + 1)
            if resp.status_code in (403, 404):
                break  # retrying won't help
        except requests.RequestException as e:
            log.warning("GET %s failed (attempt %d): %s", url, attempt + 1, e)
        time.sleep(config.BACKOFF_BASE * (2 ** attempt))

    if allow_stale:
        stale = _read_cache(url, ttl_hours=24 * 365)
        if stale is not None:
            log.warning("using STALE cache for %s", url)
            return stale
    log.error("all attempts failed for %s", url)
    return None


def fetch_json(url: str, ttl_hours: float = config.CACHE_TTL_HOURS):
    """fetch() then json.loads. Returns parsed object or None."""
    text = fetch(url, ttl_hours=ttl_hours)
    if text is None:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        log.error("bad JSON from %s: %s", url, e)
        return None
