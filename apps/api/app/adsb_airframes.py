"""Oceanic positions from airframes.io's public message feed, keyless:
satellite ADS-C and HF datalink (HFDL).

Space-based ADS-B (Aireon, Spire) is sold, not published. Two keyless windows
onto aircraft over open ocean go through airframes.io, which aggregates what
hobbyist feeders decode:

- **ADS-C**: the aircraft reports its own position over an Inmarsat (or
  Iridium) satellite datalink every few minutes; feeders decode it with JAERO.
- **HFDL**: the aircraft's HF radio datalink, the long-range link oceanic
  flights use; feeders decode it with dumphfdl. Its "Frequency data",
  "Performance data" and "HFDL position" frames carry the AIRCRAFT's position
  and the time it was reported.

`GET https://api.airframes.io/v1/messages` answers with NO key (measured
2026-11-24: 200; so does `/v1/flights`, which is the 500 most recently created
flights, mostly departures over land, so it is not used here).

What that endpoint is, measured the same day, and why the module is shaped so:

1. **It is the newest 100 messages of a firehose, nothing more.** Query
   parameters (`sourceType`, `hasPosition`, ...) are ignored; every call
   returns 100 rows. Polled every 2 s for 60 s, EVERY call was 100 new rows, so
   the stream runs above 50 messages/s and the catch scales with the poll
   rate (10 s polls: 3 ADS-C fixes in 150 s; 2 s polls: 11 in 60 s). Positions
   therefore ACCUMULATE here between pulls (`_FIXES`) and the whole
   accumulated set is handed to the union every pull. A call is ~41 KB
   gzipped.
2. **What is kept.** In one 60 s sample of positioned rows: 10 `aero-adsc`
   (all with an ICAO address), 21 HFDL "Frequency data" and 5 "HFDL position"
   (with an address), and 20 HFDL "Performance data" with only a callsign.
   The address is taken from `fromHex`, the decoded `ICAO address` field, or
   the resolved airframe; a callsign-only row is resolved through
   `callsign_index` (this module's own address-bearing rows plus whatever the
   caller passes, e.g. the live snapshot) and dropped if the callsign is
   unknown or ambiguous: a fix under the wrong aircraft is worse than none.
   One message heard by several ground stations arrives several times with an
   identical coordinate; that is one fix, deduped by address. (This docstring
   said those repeats were ground stations until the decoded `details` showed
   otherwise.) VDL rows are ground-receiver positions over land the ADS-B
   tiers already cover at 1 s, and are not read.
3. **Age is the REPORT time.** HFDL frames carry `Report time HH:MM:SS UTC`,
   which can trail receipt by minutes (2.5 min measured), so it is used when
   present; otherwise the receipt `timestamp`. A row with neither is dropped:
   an ageless fix would win the freshest-wins union forever.
4. **A fix is kept up to `MAX_AGE_S`.** That is the union's own live-tier serve
   cap (`_STALE_POS_CAP_S`, 900 s), and its `stale` flag (past 120 s) dims it,
   so a mid-ocean contact shows as a real "last seen" dot rather than vanishing
   between reports. Freshest-observation-wins lets any live ADS-B receiver
   beat it the moment the aircraft is back in range.
5. **The payload carries feeder personal data** (usernames, partial IPs,
   station coordinates under `station`). None of it is read.

Output is readsb-shaped, like `adsb_fr24`, so it rides the same slice store.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

MESSAGES_URL = "https://api.airframes.io/v1/messages"

_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36"
)

# Same cap the union applies to a live tier's fix (routes/adsb._STALE_POS_CAP_S).
MAX_AGE_S = 900.0

# `pos_source` tags the union carries through to the feature properties.
POS_SOURCE_ADSC = "satellite_adsc"
POS_SOURCE_HFDL = "hfdl"

# A cruise-level sanity band in feet. A value outside this is a decode error
# (VDL rows carried 192000 the same day).
_ALT_MAX_FT = 60000

# A callsign learned from an address-bearing row resolves a callsign-only row
# for this long. Flight numbers are not reused within a few hours.
_CALLSIGN_TTL_S = 6 * 3600.0

# hex -> readsb-shaped fix, with `_pos_epoch` the report time. Module state on
# purpose: each pull sees a different 100-row sample, so the picture only
# exists as the accumulation.
_FIXES: dict[str, dict[str, Any]] = {}
# CALLSIGN -> (hex, learned_at), from this feed's own address-bearing rows.
_CALLSIGNS: dict[str, tuple[str, float]] = {}


def _epoch(v: Any) -> float | None:
    if not isinstance(v, str) or not v:
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _hex(v: Any) -> str | None:
    h = str(v or "").strip().lower()
    if len(h) == 6 and all(c in "0123456789abcdef" for c in h):
        return h
    return None


def _fields(m: dict[str, Any]) -> dict[str, str]:
    det = m.get("details")
    if not isinstance(det, dict) or not isinstance(det.get("fields"), list):
        return {}
    out: dict[str, str] = {}
    for f in det["fields"]:
        if isinstance(f, dict) and isinstance(f.get("label"), str):
            out[f["label"]] = str(f.get("value") or "")
    return out


def _report_epoch(hhmmss: str, received: float) -> float | None:
    """`23:48:04 UTC` → epoch, on the receipt's UTC date. A report time
    LATER than receipt (beyond clock slack) was sent before midnight and
    received after it, so it belongs to the previous day."""
    try:
        t = datetime.strptime(hhmmss.replace("UTC", "").strip(), "%H:%M:%S").time()
    except ValueError:
        return None
    day = datetime.fromtimestamp(received, UTC).date()
    rep = datetime.combine(day, t, tzinfo=UTC)
    if rep.timestamp() > received + 60:
        rep -= timedelta(days=1)
    return rep.timestamp()


def _kind(m: dict[str, Any]) -> str | None:
    st = m.get("sourceType")
    if not isinstance(st, str):
        return None
    st = st.lower()
    if "adsc" in st:
        return POS_SOURCE_ADSC
    if st == "hfdl":
        return POS_SOURCE_HFDL
    return None


def _callsign(m: dict[str, Any], fields: dict[str, str]) -> str:
    fl = m.get("flight") if isinstance(m.get("flight"), dict) else {}
    return str(fl.get("flightIcao") or fields.get("Flight") or m.get("flightNumber") or "").strip()


def parse_messages(
    rows: Any,
    now: float | None = None,
    callsign_index: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """airframes.io message rows → readsb-shaped fixes (ADS-C and HFDL).

    `callsign_index` maps an UPPERCASE callsign to a hex for rows that carry
    no address; this module's own learned callsigns are consulted first.
    Each fix carries `_pos_epoch` (report time, epoch s) for `merge`; `seen_pos`
    is stamped against `now` there, not here, because a fix is re-served on
    later pulls and its age has to keep growing.
    """
    now = time.time() if now is None else now
    out: list[dict[str, Any]] = []
    if not isinstance(rows, list):
        return out
    pending: list[tuple[str, dict[str, Any]]] = []
    for m in rows:
        if not isinstance(m, dict):
            continue
        src = _kind(m)
        if src is None:
            continue
        lat, lon = m.get("latitude"), m.get("longitude")
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            continue
        if isinstance(lat, bool) or isinstance(lon, bool):
            continue
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0) or (lat == 0 and lon == 0):
            continue
        received = _epoch(m.get("timestamp"))
        if received is None:
            continue
        fields = _fields(m)
        ts = received
        if fields.get("Report time"):
            rep = _report_epoch(fields["Report time"], received)
            if rep is not None:
                ts = rep
        # A report "from the future" is clock skew at the feeder; clamp it.
        ts = min(ts, now)
        if now - ts > MAX_AGE_S:
            continue
        af = m.get("airframe") if isinstance(m.get("airframe"), dict) else {}
        callsign = _callsign(m, fields)
        ac: dict[str, Any] = {
            "lat": float(lat),
            "lon": float(lon),
            "_pos_epoch": ts,
            "pos_source": src,
        }
        alt = m.get("altitude")
        if isinstance(alt, (int, float)) and not isinstance(alt, bool) and 0 < alt <= _ALT_MAX_FT:
            ac["alt_baro"] = int(alt)
        if callsign:
            ac["flight"] = callsign
        tail = str(af.get("tail") or m.get("tail") or fields.get("Registration") or "").strip()
        if tail:
            ac["r"] = tail
        actype = str(af.get("icaoType") or fields.get("Aircraft type") or "").strip()
        if actype:
            ac["t"] = actype
        hex_id = _hex(m.get("fromHex")) or _hex(fields.get("ICAO address")) or _hex(af.get("icao"))
        if hex_id is None:
            # Resolved after the whole batch, so an address-bearing row later
            # in the same sample can teach the callsign first.
            if callsign:
                pending.append((callsign.upper(), ac))
            continue
        if callsign:
            _CALLSIGNS[callsign.upper()] = (hex_id, now)
        ac["hex"] = hex_id
        out.append(ac)
    for cs, ac in pending:
        learned = _CALLSIGNS.get(cs)
        hex_id = None
        if learned and now - learned[1] <= _CALLSIGN_TTL_S:
            hex_id = learned[0]
        elif callsign_index:
            hex_id = _hex(callsign_index.get(cs))
        if hex_id is None:
            continue
        ac["hex"] = hex_id
        out.append(ac)
    for cs, (_h, at) in list(_CALLSIGNS.items()):
        if now - at > _CALLSIGN_TTL_S:
            del _CALLSIGNS[cs]
    return out


def callsign_index(features: list[dict[str, Any]]) -> dict[str, str]:
    """UPPERCASE callsign -> icao24 from snapshot features, leaving out any
    callsign that more than one aircraft is flying under."""
    idx: dict[str, str] = {}
    dup: set[str] = set()
    for f in features:
        p = f.get("properties") if isinstance(f, dict) else None
        if not isinstance(p, dict):
            continue
        cs, h = p.get("callsign"), _hex(p.get("icao24"))
        if not isinstance(cs, str) or not cs.strip() or h is None:
            continue
        cs = cs.strip().upper()
        if cs in idx and idx[cs] != h:
            dup.add(cs)
        idx[cs] = h
    for cs in dup:
        idx.pop(cs, None)
    return idx


def merge(fixes: list[dict[str, Any]], now: float | None = None) -> list[dict[str, Any]]:
    """Fold new fixes into `_FIXES` (newest report per hex wins), prune past
    `MAX_AGE_S`, and return every retained fix with `seen_pos` aged to `now`."""
    now = time.time() if now is None else now
    for a in fixes:
        prev = _FIXES.get(a["hex"])
        if prev is None or a["_pos_epoch"] > prev["_pos_epoch"]:
            _FIXES[a["hex"]] = a
    out: list[dict[str, Any]] = []
    for hex_id, a in list(_FIXES.items()):
        age = now - a["_pos_epoch"]
        if age > MAX_AGE_S:
            del _FIXES[hex_id]
            continue
        served = {k: v for k, v in a.items() if k != "_pos_epoch"}
        served["seen_pos"] = max(0.0, age)
        served["_seen_at"] = now
        out.append(served)
    return out


async def fetch(
    client: httpx.AsyncClient | None = None,
    callsign_index: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """One pull: (every retained fix, stats). A failed pull still returns
    the retained fixes, aged honestly, so one bad response does not blank the
    ocean; they age out under `MAX_AGE_S` if the upstream stays down."""
    stats = {"ok": 0, "rows": 0, "new": 0}
    rows: Any = []
    own = client is None
    c = client or httpx.AsyncClient(follow_redirects=True)
    try:
        r = await c.get(
            MESSAGES_URL,
            headers={"User-Agent": _UA, "Accept": "application/json"},
            timeout=httpx.Timeout(15.0, connect=5.0),
        )
        if r.status_code == 200:
            try:
                rows = r.json()
                stats["ok"] = 1
            except ValueError:
                rows = []
    except (httpx.HTTPError, OSError):
        rows = []
    finally:
        if own:
            await c.aclose()
    now = time.time()
    fixes = parse_messages(rows, now=now, callsign_index=callsign_index)
    stats["rows"] = len(rows) if isinstance(rows, list) else 0
    stats["new"] = len(fixes)
    out = merge(fixes, now=now)
    stats["retained"] = len(out)
    stats["retained_adsc"] = sum(1 for a in out if a["pos_source"] == POS_SOURCE_ADSC)
    stats["retained_hfdl"] = sum(1 for a in out if a["pos_source"] == POS_SOURCE_HFDL)
    return out, stats
