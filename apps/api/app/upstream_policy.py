"""Per-host access policy for community ADS-B upstreams, applied at the shared
client (upstream._InstrumentedClient.send) and the feed poller's sync client.

adsb.lol publishes its terms (www.adsb.lol/docs/open-data/api, read 2026-11-26):
ODbL 1.0; anonymous 500 requests/day per IP; a feeder key (`x-api-key`) gets
7,200/day; over quota is 429 + Retry-After. So for every adsb.lol host we
  - send an honest User-Agent (measured 200 on 2026-11-26; the old "451 to a
    non-browser UA" no longer holds),
  - add the operator's key on api.adsb.lol when ADSB_LOL_API_KEY is set,
  - count api.adsb.lol requests per UTC day and refuse past the quota,
  - honour Retry-After on 429 (delay-seconds or HTTP-date),
  - persist the day's count, so a restart does not reset the quota,
  - strip the key from any redirect hop that leaves api.adsb.lol (httpx drops
    only Authorization on a cross-origin redirect, not a custom header).
A refusal raises `PolicyRefused`, an httpx.TransportError, so every caller's
existing "transport failed, walk to the next host" path handles it unchanged.
→ tests/test_upstream_policy.py, docs/decisions.md (2026-11-26 adsb.lol)
"""
from __future__ import annotations

import datetime as dt
import email.utils
import json
import os
import threading
import time
from pathlib import Path

import httpx

HONEST_UA = "velocity-osint/1.0"

_ADSB_LOL_HOSTS = frozenset({"api.adsb.lol", "globe.adsb.lol", "adsb.lol", "www.adsb.lol"})
_QUOTA_HOST = "api.adsb.lol"
ANON_DAILY = 500
KEY_DAILY = 7200
_DEFAULT_BACKOFF_S = 300.0

_used: dict[str, tuple[dt.date, int]] = {}  # host -> (utc day, requests sent)
_blocked_until: dict[str, float] = {}  # host -> monotonic time a 429 told us to wait for
# prepare() runs on the event loop AND in to_thread feed pulls; the count is a
# read-modify-write, so it needs a real lock to stay inside the quota.
_LOCK = threading.Lock()
# shortcut: a file + an in-process lock assumes ONE API process (the shipped
# deployments run one uvicorn worker); several workers would need a shared store.
_STATE_PATH: Path | None = None
_loaded = False


class PolicyRefused(httpx.TransportError):
    """We chose not to send: quota spent or inside a Retry-After window."""


def _key() -> str:
    from app.config import get_settings  # noqa: PLC0415

    return get_settings().adsb_lol_api_key


def override_state_path(path: str | None) -> None:
    """Tests point the persisted count at a temp file (None = default)."""
    global _STATE_PATH, _loaded
    _STATE_PATH = Path(path) if path else None
    _loaded = False
    _used.clear()


def _state_path() -> Path:
    if _STATE_PATH is not None:
        return _STATE_PATH
    from app.config import get_settings  # noqa: PLC0415

    return Path(get_settings().history_db_path).resolve().parent / "adsb-lol-quota.json"


def _load_locked() -> None:
    """Read the persisted (day, count) once per process. Caller holds _LOCK."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        j = json.loads(_state_path().read_text(encoding="utf-8"))
        _used[_QUOTA_HOST] = (dt.date.fromisoformat(j["day"]), int(j["count"]))
    except (OSError, ValueError, KeyError, TypeError):
        pass  # absent or unreadable: start from zero, adsb.lol's 429 still backstops


def _save_locked(day: dt.date, n: int) -> None:
    path = _state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"day": day.isoformat(), "count": n}), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass  # a read-only data dir degrades to the in-memory count, never a failed fetch


def daily_quota() -> int:
    return KEY_DAILY if _key() else ANON_DAILY


def usage() -> dict[str, object]:
    """Served on /api/status as `adsb_lol_quota`: what we have spent today."""
    with _LOCK:
        _load_locked()
    day, n = _used.get(_QUOTA_HOST, (dt.datetime.now(dt.UTC).date(), 0))
    if day != dt.datetime.now(dt.UTC).date():
        n = 0
    wait = _blocked_until.get(_QUOTA_HOST, 0.0) - time.monotonic()
    return {"host": _QUOTA_HOST, "used_today": n, "quota": daily_quota(),
            "keyed": bool(_key()), "retry_after_s": round(wait, 1) if wait > 0 else 0}


def prepare(request: httpx.Request) -> None:
    """Mutate headers and gate the request. Raises PolicyRefused to skip it."""
    host = request.url.host
    key = _key()
    if host != _QUOTA_HOST and key and request.headers.get("x-api-key") == key:
        # A redirect hop carried our key off api.adsb.lol: never hand it on.
        del request.headers["x-api-key"]
    if host not in _ADSB_LOL_HOSTS:
        return
    request.headers["User-Agent"] = HONEST_UA
    if host != _QUOTA_HOST:
        return
    if time.monotonic() < _blocked_until.get(host, 0.0):
        raise PolicyRefused(f"{host}: inside Retry-After window", request=request)
    if key:
        request.headers["x-api-key"] = key
    quota = daily_quota()
    today = dt.datetime.now(dt.UTC).date()
    with _LOCK:
        _load_locked()
        day, n = _used.get(host, (today, 0))
        if day != today:
            n = 0
        if n >= quota:
            raise PolicyRefused(f"{host}: daily quota {quota} spent", request=request)
        _used[host] = (today, n + 1)
        _save_locked(today, n + 1)


def observe(response: httpx.Response) -> None:
    """Arm a back-off when adsb.lol says we are over quota."""
    host = response.request.url.host
    if host != _QUOTA_HOST or response.status_code != 429:
        return
    _blocked_until[host] = time.monotonic() + max(1.0, _retry_after_s(response))


def _retry_after_s(response: httpx.Response) -> float:
    """Retry-After is delay-seconds OR an HTTP-date (RFC 9110 §10.2.3)."""
    raw = response.headers.get("retry-after", "").strip()
    try:
        return float(raw)
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return _DEFAULT_BACKOFF_S
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.UTC)
    return (when - dt.datetime.now(dt.UTC)).total_seconds()


def _sync_request(request: httpx.Request) -> None:
    prepare(request)


def _sync_response(response: httpx.Response) -> None:
    observe(response)


# For an httpx.Client (sync): hooks run on EVERY redirect hop, like the async
# client's, so a hop onto adsb.lol is gated and a hop off it loses the key.
SYNC_EVENT_HOOKS = {"request": [_sync_request], "response": [_sync_response]}
