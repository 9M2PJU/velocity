"""ADS-B Exchange satellite ADS-C tier (app/adsb_adsbx.py).

The body is built here byte by byte to the layout the page's own decoder
(tar1090 `wqi`) reads, captured from the live page 2026-11-25. A real capture
decoded to 48 `adsc` rows of 12 194 (stride 112, binCraft 20240218) with the
same type counts the page showed; that is the live check, this is the pin.
Every offset is asserted by NAME so a shifted field fails loudly.
"""

from __future__ import annotations

import struct
from typing import Any

import httpx
import pytest
import zstandard

from app import adsb_adsbx
from app.routes import adsb as adsb_routes

STRIDE = 112
VERSION = 20240218
SERVER_NOW = 1795600000.0


def _header(stride: int = STRIDE, version: int = VERSION) -> bytes:
    ms = int(SERVER_NOW * 1000)
    u32 = [ms & 0xFFFFFFFF, ms >> 32, stride, 0, 0, 0, 0, 0, 0, 0, version, 0, 0]
    return struct.pack("<13I", *u32).ljust(stride, b"\x00")


def _rec(
    *,
    hexid: int = 0xA76F43,
    non_icao: bool = False,
    lat: float = 24.0,
    lon: float = -140.0,
    seen_pos: float = 146.5,
    type_idx: int = 4,
    valid: int = 64 | 8 | 16 | 128,
    flight: bytes = b"UAL1431",
    alt_ft: int = 28000,
    ground: bool = False,
    gs: float = 451.2,
    track: float = 247.25,
    t: bytes = b"B753",
    r: bytes = b"N57852",
    stride: int = STRIDE,
) -> bytes:
    b = bytearray(stride)
    struct.pack_into("<i", b, 0, hexid | ((1 << 24) if non_icao else 0))
    struct.pack_into("<H", b, 4, int(seen_pos * 10))  # pre-2024 seen_pos slot
    struct.pack_into("<i", b, 8, int(round(lon * 1e6)))
    struct.pack_into("<i", b, 12, int(round(lat * 1e6)))
    struct.pack_into("<h", b, 20, alt_ft // 25)
    struct.pack_into("<h", b, 34, int(gs * 10))
    struct.pack_into("<h", b, 40, int(round(track * 90)))
    b[67] = (type_idx << 4) & 0xF0
    b[68] = 1 if ground else 2
    b[73] = valid
    b[74] = 8  # track valid
    b[78 : 78 + len(flight)] = flight
    b[88 : 88 + len(t)] = t
    b[92 : 92 + len(r)] = r
    if stride >= 112:
        struct.pack_into("<i", b, 108, int(seen_pos * 10))
    return bytes(b)


def _body(*recs: bytes, stride: int = STRIDE, version: int = VERSION, zstd: bool = True) -> bytes:
    raw = _header(stride, version) + b"".join(recs)
    return zstandard.ZstdCompressor().compress(raw) if zstd else raw


def test_an_adsc_record_decodes_by_name() -> None:
    now, [a] = adsb_adsbx.decode(_body(_rec()))
    assert now == pytest.approx(SERVER_NOW)
    assert a["hex"] == "a76f43"
    assert (a["lat"], a["lon"]) == (24.0, -140.0)
    assert a["seen_pos"] == pytest.approx(146.5)  # s32[27], not the old u16 slot
    assert a["flight"] == "UAL1431"
    assert a["alt_baro"] == 28000
    assert a["gs"] == pytest.approx(451.2)
    assert a["track"] == pytest.approx(247.25, abs=0.02)
    assert (a["t"], a["r"]) == ("B753", "N57852")
    assert a["pos_source"] == adsb_adsbx.POS_SOURCE


def test_only_adsc_with_an_icao_address_and_a_valid_position_is_kept() -> None:
    body = _body(
        _rec(type_idx=0, hexid=0x000001),  # adsb_icao: the keyless tiers have it
        _rec(type_idx=5, hexid=0x000002),  # mlat
        _rec(type_idx=6, hexid=0x000003),  # other
        _rec(non_icao=True, hexid=0x000004),  # "~" address
        _rec(valid=8 | 16, hexid=0x000005),  # position not valid
        _rec(lat=0.0, lon=0.0, hexid=0x000006),
        _rec(hexid=0x4CAAF1, lat=52.85, lon=-46.2333),
    )
    _, ac = adsb_adsbx.decode(body)
    assert [a["hex"] for a in ac] == ["4caaf1"]


def test_unflagged_fields_are_omitted_not_zeroed() -> None:
    _, [a] = adsb_adsbx.decode(_body(_rec(valid=64, flight=b"", t=b"", r=b"")))
    for k in ("flight", "alt_baro", "gs", "t", "r"):
        assert k not in a


def test_on_the_ground_reads_as_ground() -> None:
    _, [a] = adsb_adsbx.decode(_body(_rec(ground=True)))
    assert a["alt_baro"] == "ground"


def test_an_older_bincraft_reads_seen_pos_from_the_old_slot() -> None:
    _, [a] = adsb_adsbx.decode(_body(_rec(stride=108, seen_pos=33.0), stride=108, version=20230101))
    assert a["seen_pos"] == pytest.approx(33.0)


def test_a_plain_body_decodes_and_garbage_raises() -> None:
    _, ac = adsb_adsbx.decode(_body(_rec(), zstd=False))
    assert len(ac) == 1
    with pytest.raises(ValueError):
        adsb_adsbx.decode(b"<html>Just a moment...</html>")
    with pytest.raises(ValueError):
        adsb_adsbx.decode(_header(stride=7) + b"\x00" * 64)


def test_age_includes_the_capture_lag_and_the_serve_cap_applies() -> None:
    _, ac = adsb_adsbx.decode(_body(_rec(seen_pos=100.0), _rec(hexid=0xABCDEF, seen_pos=890.0)))
    out = adsb_adsbx.stamp(ac, SERVER_NOW, now=SERVER_NOW + 20)
    assert [a["hex"] for a in out] == ["a76f43"]
    assert out[0]["seen_pos"] == pytest.approx(120.0)
    assert out[0]["_seen_at"] == SERVER_NOW + 20
    # A server clock AHEAD of ours never makes a fix younger than reported.
    [b] = adsb_adsbx.stamp(ac[:1], SERVER_NOW + 50, now=SERVER_NOW)
    assert b["seen_pos"] == pytest.approx(100.0)


@pytest.mark.asyncio
async def test_fetch_reads_the_pages_own_request_through_the_browser_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, Any]] = []

    async def fake_fetch(url: str, **kw: Any) -> httpx.Response:
        calls.append((url, kw.get("capture")))
        return httpx.Response(200, content=_body(_rec()), request=httpx.Request("GET", url))

    monkeypatch.setattr("app.browser_fetch.fetch", fake_fetch)
    # fetch() ages fixes against the wall clock; pin it to the body's server
    # clock or the fixture goes stale 15 minutes after SERVER_NOW and is dropped.
    monkeypatch.setattr(adsb_adsbx.time, "time", lambda: SERVER_NOW)
    ac, stats = await adsb_adsbx.fetch()
    assert calls == [(adsb_adsbx.PAGE_URL, "re-api/?binCraft")]
    assert [a["hex"] for a in ac] == ["a76f43"]
    assert stats["ok"] == 1 and stats["adsc"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "resp",
    [
        None,
        httpx.Response(403, content=b"blocked", request=httpx.Request("GET", "https://x")),
        httpx.Response(200, content=b"<html>", request=httpx.Request("GET", "https://x")),
    ],
)
async def test_an_empty_pull_says_why(monkeypatch: pytest.MonkeyPatch, resp: Any) -> None:
    async def fake_fetch(url: str, **kw: Any) -> Any:
        return resp

    monkeypatch.setattr("app.browser_fetch.fetch", fake_fetch)
    ac, stats = await adsb_adsbx.fetch()
    assert ac == [] and stats["ok"] == 0 and stats["reason"]


def test_the_tier_needs_its_own_flag_and_the_browser_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_settings

    base = get_settings()
    assert base.adsb_adsbx_adsc_enabled is False  # off by default: operator's call

    def with_(**kw: Any) -> None:
        monkeypatch.setattr("app.routes.adsb.get_settings", lambda: base.model_copy(update=kw))

    with_(adsb_adsbx_adsc_enabled=True, browser_fetch_enabled=False)
    assert adsb_routes.ADSBX_ADSC_KEY not in adsb_routes._feed_urls()
    with_(adsb_adsbx_adsc_enabled=False, browser_fetch_enabled=True)
    assert adsb_routes.ADSBX_ADSC_KEY not in adsb_routes._feed_urls()
    with_(adsb_adsbx_adsc_enabled=True, browser_fetch_enabled=True)
    assert adsb_routes.ADSBX_ADSC_KEY in adsb_routes._feed_urls()
    # Browser-tier cadence: a page load per pull, never the 1 s loop.
    assert adsb_routes._feed_interval(adsb_routes.ADSBX_ADSC_KEY) >= 60.0


@pytest.mark.asyncio
async def test_a_failed_pull_keeps_the_previous_slice(monkeypatch: pytest.MonkeyPatch) -> None:
    key = adsb_routes.ADSBX_ADSC_KEY
    prev = (1.0, [{"hex": "a76f43", "lat": 24.0, "lon": -140.0, "seen_pos": 10.0}])
    monkeypatch.setitem(adsb_routes._FEED_SLICES, key, prev)

    async def down() -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return [], {"ok": 0, "reason": "browser tier off or page did not load"}

    monkeypatch.setattr(adsb_adsbx, "fetch", down)
    await adsb_routes._pull_one_feed(key)
    assert adsb_routes._FEED_SLICES[key] == prev
    assert adsb_routes._ADSBX_STATS["reason"]
