"""Satellite ADS-C positions from ADS-B Exchange's globe, through the real-Chrome
tier. OFF by default; an operator turns it on deliberately (2026-11-25).

ADS-B Exchange (JETNET, a commercial service with a paid API) publishes
aircraft its own JAERO feeders decode from Inmarsat ADS-C as tar1090 `type`
`adsc`. Measured 2026-11-24 on a world view: 44 `adsc` of 12 216 aircraft,
cruise contacts over the Pacific and Atlantic. That is the only oceanic data a
probe of the other trackers' maps found that the keyless tiers lack
(docs/decisions.md, 2026-11-25).

How it is read, and what it is not:

- The map at `globe.adsbexchange.com` makes its own
  `/re-api/?binCraft&zstd&box=…` request. `app.browser_fetch.fetch(page,
  capture="re-api/?binCraft")` loads the page in the real-Chrome tier and
  returns the body of THAT request. At the tier's 1280x800 viewport, `zoom=1`
  asks for the whole world (`box=-89.49,89.75,-180,180`, 641 KB zstd).
- NO header spoofing, TLS impersonation, challenge or CAPTCHA solving. If the
  page does not load for a real browser, this tier is empty. That is the rule
  in `apps/api/CLAUDE.md` (Egress tiers) and it is not relaxed here.
- Only `adsc` rows are kept. Everything else ADS-B Exchange serves is
  ground-receiver ADS-B the keyless tiers already carry; pulling 12 k aircraft
  from a commercial service to fill an ocean gap of a few dozen would make it
  a dependency instead of a gap filler.
- Browser-tier cadence (minutes, never the 1 s loop): one pull is a full page
  load.

The binCraft layout below is the one the page's own decoder (tar1090 `wqi`)
reads, taken from the live page 2026-11-25. Everything is little-endian; the
header and each aircraft record are `stride` bytes.
"""

from __future__ import annotations

import struct
import time
from typing import Any

PAGE_URL = "https://globe.adsbexchange.com/?lat=20&lon=0&zoom=1"
CAPTURE = "re-api/?binCraft"

# `pos_source` tag; distinct from airframes.io's so the UI names the right source.
POS_SOURCE = "satellite_adsc_adsbx"

# Same cap the union applies to a live tier's fix (routes/adsb._STALE_POS_CAP_S).
# ADS-B Exchange keeps ADS-C contacts far longer (one was 1 817 s old); past
# this the union would drop them anyway.
MAX_AGE_S = 900.0

# tar1090 addrtype index 4 = "adsc".
_TYPE_ADSC = 4
# binCraft versions from this date carry `seen_pos` as s32[27]/10; older ones
# as u16[2]/10.
_V_SEEN_S32 = 20240218
_ZSTD_MAX = 64 * 1024 * 1024


def _decompress(raw: bytes) -> bytes:
    """zstd frame → bytes. A body that is not zstd is returned as-is: the page
    asks for `&zstd`, but a plain binCraft body decodes the same."""
    if raw[:4] != b"\x28\xb5\x2f\xfd":
        return raw
    import zstandard  # noqa: PLC0415 — only this tier needs it

    return zstandard.ZstdDecompressor().decompress(raw, max_output_size=_ZSTD_MAX)


def _cstr(b: bytes) -> str:
    return b.split(b"\x00", 1)[0].decode("ascii", "replace").strip()


def decode(raw: bytes) -> tuple[float, list[dict[str, Any]]]:
    """binCraft (optionally zstd) → (server epoch, readsb-shaped ADS-C aircraft).

    Rows that are not `adsc`, have a non-ICAO address, or carry no valid
    position are skipped. Raises ValueError on a body too short to be binCraft.
    """
    buf = _decompress(raw)
    if len(buf) < 52:
        raise ValueError("not a binCraft body")
    hdr = struct.unpack_from("<13I", buf, 0)
    now = hdr[0] / 1e3 + 4294967.296 * hdr[1]
    stride = hdr[2]
    version = hdr[10]
    if stride < 108 or stride % 4 or stride > 1024:
        raise ValueError(f"implausible binCraft stride {stride}")
    out: list[dict[str, Any]] = []
    for off in range(stride, len(buf) - stride + 1, stride):
        rec = buf[off : off + stride]
        if (rec[67] & 0xF0) >> 4 != _TYPE_ADSC:
            continue
        addr = struct.unpack_from("<i", rec, 0)[0]
        if addr & (1 << 24):
            continue  # non-ICAO address: nothing else would union with it
        valid = rec[73]
        if not valid & 64:
            continue  # lat/lon/seen_pos not valid
        lon = struct.unpack_from("<i", rec, 8)[0] / 1e6
        lat = struct.unpack_from("<i", rec, 12)[0] / 1e6
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0) or (lat == 0 and lon == 0):
            continue
        if version >= _V_SEEN_S32 and stride >= 112:
            seen_pos = struct.unpack_from("<i", rec, 108)[0] / 10
        else:
            seen_pos = struct.unpack_from("<H", rec, 4)[0] / 10
        ac: dict[str, Any] = {
            "hex": f"{addr & 0xFFFFFF:06x}",
            "lat": lat,
            "lon": lon,
            "seen_pos": max(0.0, float(seen_pos)),
            "pos_source": POS_SOURCE,
        }
        if valid & 8:
            flight = _cstr(rec[78:86])
            if flight:
                ac["flight"] = flight
        if valid & 16:
            ac["alt_baro"] = (
                "ground" if rec[68] & 0x0F == 1 else 25 * struct.unpack_from("<h", rec, 20)[0]
            )
        if valid & 128:
            ac["gs"] = struct.unpack_from("<h", rec, 34)[0] / 10
        if rec[74] & 8:
            ac["track"] = struct.unpack_from("<h", rec, 40)[0] / 90
        t = _cstr(rec[88:92])
        if t:
            ac["t"] = t
        r = _cstr(rec[92:104])
        if r:
            ac["r"] = r
        out.append(ac)
    return now, out


def stamp(
    aircraft: list[dict[str, Any]], server_now: float, now: float | None = None
) -> list[dict[str, Any]]:
    """Age each fix from the server's clock to ours and drop what the union
    would drop anyway. The captured body was built at `server_now`; the page
    load may have taken seconds since, and a fix must report the age of the
    DATA (docs/decisions.md 2026-07-15), so that gap is added, never removed."""
    now = time.time() if now is None else now
    lag = max(0.0, now - server_now) if server_now > 0 else 0.0
    out = []
    for a in aircraft:
        age = a["seen_pos"] + lag
        if age > MAX_AGE_S:
            continue
        out.append({**a, "seen_pos": age, "_seen_at": now})
    return out


async def fetch() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """One pull through the real-Chrome tier: (ADS-C aircraft, stats).

    Empty with a reason when the tier is off, the page did not load, or the body
    did not decode: an empty tier and an unasked one must not look the same.
    """
    from app import browser_fetch  # noqa: PLC0415

    r = await browser_fetch.fetch(PAGE_URL, capture=CAPTURE, timeout_s=90.0)
    if r is None:
        return [], {"ok": 0, "reason": "browser tier off or page did not load"}
    if r.status_code != 200:
        return [], {"ok": 0, "reason": f"HTTP {r.status_code}"}
    try:
        server_now, ac = decode(r.content)
    except Exception as e:  # noqa: BLE001 — a format change must not kill the feed loop
        return [], {"ok": 0, "reason": f"decode failed: {type(e).__name__}"}
    out = stamp(ac, server_now)
    return out, {"ok": 1, "bytes": len(r.content), "adsc": len(ac), "served": len(out)}
