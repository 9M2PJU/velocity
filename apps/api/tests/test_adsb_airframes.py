"""The airframes.io ADS-C + HFDL tier (app/adsb_airframes.py) and FR24's
satellite tag and retention.

The message rows below keep the FIELD NAMES of live `/v1/messages` responses
captured 2026-11-24 (an `aero-adsc` report over the Bering Sea; HFDL
"Frequency data" and "Performance data" frames over the Caribbean and the
Atlantic) with the feeder's personal data left out: the module must never read
`station`, so the fixtures do not carry one worth reading.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

import pytest

from app import adsb_airframes, adsb_fr24
from app.routes import adsb as adsb_routes

NOW = 1795559940.0


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat().replace("+00:00", "Z")


def _msg(**over: Any) -> dict[str, Any]:
    m: dict[str, Any] = {
        "id": 8221390001,
        "sourceType": "aero-adsc",
        "latitude": 56.02684,
        "longitude": 174.921227,
        "altitude": 36548,
        "timestamp": _iso(NOW - 30.0),
        "flightNumber": "SQ27    ",
        "tail": None,
        "station": {"ident": "redacted", "sourceType": "aero"},
        "airframe": {"icao": "76CDB9", "tail": "9V-SMF", "icaoType": "A359"},
        "flight": {"flightIcao": "SIA27"},
    }
    m.update(over)
    return m


def _hfdl(kind: str, fields: dict[str, str], **over: Any) -> dict[str, Any]:
    m: dict[str, Any] = {
        "id": 8221797431,
        "sourceType": "hfdl",
        "latitude": 13.868549,
        "longitude": -58.750532,
        "altitude": None,
        "timestamp": _iso(NOW - 5.0),
        "fromHex": None,
        "flightNumber": None,
        "tail": None,
        "station": {"ident": "redacted"},
        "airframe": {"icao": None, "tail": None, "icaoType": None},
        "flight": None,
        "details": {
            "v": 1,
            "kind": kind,
            "fields": [{"label": k, "value": v} for k, v in fields.items()],
        },
    }
    m.update(over)
    return m


def _hhmmss(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%H:%M:%S UTC")


@pytest.fixture(autouse=True)
def _clean_fixes() -> Any:
    adsb_airframes._FIXES.clear()
    adsb_airframes._CALLSIGNS.clear()
    adsb_fr24._SAT_FIXES.clear()
    yield
    adsb_airframes._FIXES.clear()
    adsb_airframes._CALLSIGNS.clear()
    adsb_fr24._SAT_FIXES.clear()


def test_an_adsc_report_decodes_by_name() -> None:
    [a] = adsb_airframes.parse_messages([_msg()], now=NOW)
    assert a["hex"] == "76cdb9"
    assert (a["lat"], a["lon"]) == (56.02684, 174.921227)
    assert a["alt_baro"] == 36548  # feet, as every other readsb tier
    assert a["flight"] == "SIA27"  # the ICAO callsign, not the padded IATA number
    assert a["r"] == "9V-SMF"
    assert a["t"] == "A359"
    assert a["pos_source"] == adsb_airframes.POS_SOURCE_ADSC
    assert a["_pos_epoch"] == pytest.approx(NOW - 30.0)
    # Nothing from the feeder's station record leaves the parser.
    assert not any("station" in k or k == "id" for k in a)


def test_only_adsc_and_hfdl_rows_with_a_resolvable_address_are_kept() -> None:
    """VDL rows are over land the ADS-B tiers already cover; ACARS rows carry no
    aircraft position. A row whose address cannot be found cannot be unioned."""
    rows = [
        _msg(sourceType="vdl"),
        _msg(sourceType="aero-acars"),
        _msg(sourceType=None),
        _msg(airframe={"icao": None}, flight=None, flightNumber=None),
        _msg(airframe={"icao": "ZZZZZZ"}, flight={"flightIcao": "XXX1"}),
        _msg(airframe={"icao": "abc"}, flight={"flightIcao": "XXX2"}),
    ]
    assert adsb_airframes.parse_messages(rows, now=NOW) == []


def test_hfdl_frequency_data_is_an_aircraft_fix_aged_by_its_report_time() -> None:
    """The decoded frame names the address and WHEN the aircraft reported; that
    can trail receipt by minutes (2.5 min measured), and the age must say so."""
    row = _hfdl(
        "Frequency data",
        {
            "ICAO address": "3C4A21",
            "Registration": "D-ABQA",
            "Aircraft type": "B789",
            "Flight": "DLH518",
            "Report time": _hhmmss(NOW - 150),
        },
        fromHex="3C4A21",
        latitude=11.961044,
        longitude=-81.812595,
    )
    [a] = adsb_airframes.parse_messages([row], now=NOW)
    assert a["hex"] == "3c4a21"
    assert a["pos_source"] == adsb_airframes.POS_SOURCE_HFDL
    assert (a["lat"], a["lon"]) == (11.961044, -81.812595)
    assert a["flight"] == "DLH518"
    assert (a["r"], a["t"]) == ("D-ABQA", "B789")
    assert a["_pos_epoch"] == pytest.approx(NOW - 150, abs=1)
    assert "alt_baro" not in a  # HFDL frames here carry none; never invent one


def test_a_report_sent_before_midnight_and_received_after_belongs_to_yesterday() -> None:
    midnight = datetime(2026, 11, 25, tzinfo=UTC).timestamp()
    row = _hfdl(
        "Frequency data",
        {"ICAO address": "ABC96F", "Report time": "23:59:50 UTC"},
        timestamp=_iso(midnight + 20),
    )
    [a] = adsb_airframes.parse_messages([row], now=midnight + 25)
    assert a["_pos_epoch"] == pytest.approx(midnight - 10)


def test_one_message_heard_by_several_stations_is_one_fix() -> None:
    row = _hfdl("Frequency data", {"ICAO address": "ACED2B", "Report time": _hhmmss(NOW - 5)})
    fixes = adsb_airframes.parse_messages([row, dict(row), dict(row)], now=NOW)
    assert len(adsb_airframes.merge(fixes, now=NOW)) == 1


def test_performance_data_resolves_through_a_callsign_learned_in_the_same_sample() -> None:
    """ "Performance data" names only the flight. A Frequency-data frame for the
    same flight teaches its address, even when it comes LATER in the batch."""
    perf = _hfdl("Performance data", {"Flight": "VIR188", "Report time": _hhmmss(NOW - 5)})
    freq = _hfdl(
        "Frequency data",
        {"ICAO address": "4007F2", "Flight": "VIR188", "Report time": _hhmmss(NOW - 60)},
        latitude=13.5,
        longitude=-58.0,
    )
    fixes = adsb_airframes.parse_messages([perf, freq], now=NOW)
    assert sorted(a["hex"] for a in fixes) == ["4007f2", "4007f2"]
    [a] = adsb_airframes.merge(fixes, now=NOW)
    assert a["lat"] == 13.868549  # the newer report (Performance data) wins


def test_performance_data_resolves_through_the_snapshot_callsign_index() -> None:
    perf = _hfdl("Performance data", {"Flight": "VIR188", "Report time": _hhmmss(NOW - 5)})
    [a] = adsb_airframes.parse_messages([perf], now=NOW, callsign_index={"VIR188": "4007F2"})
    assert a["hex"] == "4007f2"
    assert adsb_airframes.parse_messages([perf], now=NOW, callsign_index={"BAW1": "400001"}) == []


def test_the_callsign_index_leaves_out_ambiguous_callsigns() -> None:
    def feat(cs: str | None, h: str) -> dict[str, Any]:
        return {"properties": {"callsign": cs, "icao24": h}}

    idx = adsb_airframes.callsign_index(
        [
            feat("VIR188 ", "4007f2"),
            feat("DUP1", "aaaaaa"),
            feat("DUP1", "bbbbbb"),
            feat(None, "cccccc"),
            feat("BAD", "nothex"),
            {"properties": None},
        ]
    )
    assert idx == {"VIR188": "4007f2"}


@pytest.mark.parametrize(
    "over",
    [
        {"latitude": None},
        {"longitude": "174.9"},
        {"latitude": 91.0},
        {"longitude": -181.0},
        {"latitude": 0, "longitude": 0},
        {"latitude": True},
    ],
)
def test_bad_positions_are_dropped(over: dict[str, Any]) -> None:
    assert adsb_airframes.parse_messages([_msg(**over)], now=NOW) == []


def test_a_report_with_no_time_is_dropped_not_stamped_fresh() -> None:
    """An ageless fix would win the freshest-wins union forever."""
    assert adsb_airframes.parse_messages([_msg(timestamp=None)], now=NOW) == []
    assert adsb_airframes.parse_messages([_msg(timestamp="yesterday")], now=NOW) == []


def test_a_report_past_the_serve_cap_is_dropped_and_a_future_one_clamped() -> None:
    old = _msg(timestamp=_iso(NOW - adsb_airframes.MAX_AGE_S - 1))
    assert adsb_airframes.parse_messages([old], now=NOW) == []
    [a] = adsb_airframes.parse_messages([_msg(timestamp=_iso(NOW + 60))], now=NOW)
    assert a["_pos_epoch"] == NOW


def test_implausible_altitude_is_omitted_not_kept() -> None:
    [a] = adsb_airframes.parse_messages([_msg(altitude=192000)], now=NOW)
    assert "alt_baro" not in a


def test_garbage_payloads_parse_to_nothing() -> None:
    for payload in (None, {}, "nope", [None, 3, "x"]):
        assert adsb_airframes.parse_messages(payload, now=NOW) == []


def test_fixes_accumulate_across_samples_and_age_honestly() -> None:
    """Each pull is a different 100-row sample, so the picture exists only as
    the accumulation; a fix re-served later must report a LARGER age."""
    first = adsb_airframes.parse_messages([_msg()], now=NOW)
    out = adsb_airframes.merge(first, now=NOW)
    assert [a["seen_pos"] for a in out] == [pytest.approx(30.0)]
    assert all("_pos_epoch" not in a for a in out)

    # Next sample has a different aircraft only; the first is still served.
    other = _msg(airframe={"icao": "750266"}, timestamp=_iso(NOW + 5))
    out = adsb_airframes.merge(adsb_airframes.parse_messages([other], now=NOW + 10), now=NOW + 10)
    by_hex = {a["hex"]: a for a in out}
    assert set(by_hex) == {"76cdb9", "750266"}
    assert by_hex["76cdb9"]["seen_pos"] == pytest.approx(40.0)
    assert by_hex["76cdb9"]["_seen_at"] == NOW + 10


def test_an_older_report_never_replaces_a_newer_one() -> None:
    newer = adsb_airframes.parse_messages([_msg(latitude=10.0)], now=NOW)
    older = adsb_airframes.parse_messages([_msg(latitude=20.0, timestamp=_iso(NOW - 200))], now=NOW)
    adsb_airframes.merge(newer, now=NOW)
    [a] = adsb_airframes.merge(older, now=NOW)
    assert a["lat"] == 10.0


def test_retained_fixes_leave_at_the_serve_cap() -> None:
    adsb_airframes.merge(adsb_airframes.parse_messages([_msg()], now=NOW), now=NOW)
    assert adsb_airframes.merge([], now=NOW + adsb_airframes.MAX_AGE_S) == []
    assert adsb_airframes._FIXES == {}


@pytest.mark.asyncio
async def test_a_failed_pull_still_serves_the_retained_fixes() -> None:
    adsb_airframes.merge(adsb_airframes.parse_messages([_msg(timestamp=_iso(time.time() - 30))]))

    class _Down:
        async def get(self, *_a: Any, **_k: Any) -> Any:
            raise OSError("down")

    ac, stats = await adsb_airframes.fetch(_Down())  # type: ignore[arg-type]
    assert [a["hex"] for a in ac] == ["76cdb9"]
    assert stats["ok"] == 0 and stats["retained"] == 1 and stats["retained_adsc"] == 1


def test_the_tier_is_its_own_flag_and_cadence(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_settings

    base = get_settings()
    for sidecar_only in (False, True):
        monkeypatch.setattr(
            "app.routes.adsb.get_settings",
            lambda so=sidecar_only: base.model_copy(
                update={"adsb_sidecar_only": so, "adsb_airframes_enabled": True}
            ),
        )
        assert adsb_routes.AIRFRAMES_FEED_KEY in adsb_routes._feed_urls(), sidecar_only
        # Never faster than the 2 s measured: somebody's free service.
        assert adsb_routes._feed_interval(adsb_routes.AIRFRAMES_FEED_KEY) >= 2.0
    monkeypatch.setattr(
        "app.routes.adsb.get_settings",
        lambda: base.model_copy(update={"adsb_airframes_enabled": False}),
    )
    assert adsb_routes.AIRFRAMES_FEED_KEY not in adsb_routes._feed_urls()


@pytest.mark.asyncio
async def test_a_live_receiver_beats_a_satellite_report_in_the_union(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Freshest observation wins: the ADS-C dot is the picture only while no
    ground receiver hears the aircraft. Away from receivers it is served, with
    its tag, so the UI can say how the position was obtained."""
    live_url = "https://feed-a/aircraft.json"
    key = adsb_routes.AIRFRAMES_FEED_KEY
    monkeypatch.setattr(adsb_routes, "_feed_urls", lambda: [live_url, key])
    far = time.monotonic() + 3600
    monkeypatch.setitem(adsb_routes._FEED_NEXT_PULL, live_url, far)
    monkeypatch.setitem(adsb_routes._FEED_NEXT_PULL, key, far)
    nowm = time.monotonic()
    sat = {
        "hex": "76cdb9",
        "lat": 56.0,
        "lon": 174.9,
        "seen_pos": 300.0,
        "pos_source": adsb_airframes.POS_SOURCE_ADSC,
    }
    ocean_only = {
        "hex": "750266",
        "lat": -16.4,
        "lon": 115.4,
        "seen_pos": 120.0,
        "pos_source": adsb_airframes.POS_SOURCE_ADSC,
    }
    live = {"hex": "76cdb9", "lat": 57.0, "lon": 175.0, "seen_pos": 1.0}
    monkeypatch.setitem(adsb_routes._FEED_SLICES, key, (nowm, [sat, ocean_only]))
    monkeypatch.setitem(adsb_routes._FEED_SLICES, live_url, (nowm, [live]))

    by_hex = {a["hex"]: a for a in await adsb_routes._readsb_feeds()}
    assert by_hex["76cdb9"]["lat"] == 57.0
    assert "pos_source" not in by_hex["76cdb9"]
    assert by_hex["750266"]["pos_source"] == adsb_airframes.POS_SOURCE_ADSC

    [feat] = adsb_routes._aircraft_geojson([by_hex["750266"]])["features"]
    assert feat["properties"]["pos_source"] == adsb_airframes.POS_SOURCE_ADSC
    twin = adsb_routes._apply_raw_to_feature(None, "750266", by_hex["750266"], "750266", None)
    assert twin["properties"]["pos_source"] == adsb_airframes.POS_SOURCE_ADSC


# ── FR24's own satellite receivers ───────────────────────────────────────────

# A live FR24 row from 2026-11-24, received through `F-SAT2` over the Indian Ocean.
SAT_ROW = [
    "76CDB2",
    -16.26,
    69.52,
    249,
    39000,
    458,
    "",
    "F-SAT2",
    "A359",
    "9V-SMR",
    1795559683,
    "SIN",
    "JNB",
    "SQ478",
    0,
    0,
    "SIA478",
    0,
    "SIA",
]


def test_fr24_satellite_rows_are_tagged_and_ground_rows_are_not() -> None:
    [a] = adsb_fr24.parse_feed({"42b69ff9": SAT_ROW}, now=1795559690.0)
    assert a["pos_source"] == adsb_fr24.POS_SOURCE_SATELLITE
    ground = list(SAT_ROW)
    ground[7] = "F-BDWY1"
    [b] = adsb_fr24.parse_feed({"k": ground}, now=1795559690.0)
    assert "pos_source" not in b


def _fr24_row(radar: str, epoch: float) -> list[Any]:
    row = list(SAT_ROW)
    row[7] = radar
    row[10] = epoch
    return row


def test_fr24_keeps_a_satellite_contact_that_left_the_rotating_subset() -> None:
    """The anonymous subset rotates between pulls; a contact missing from one
    pull is still flying and is re-served at its last fix, aged honestly."""
    t0 = 1795559690.0
    first = {a["hex"]: a for a in adsb_fr24.parse_feed({"k": _fr24_row("F-SAT2", t0 - 4)}, now=t0)}
    assert adsb_fr24.retain_satellite(first, now=t0) == 0
    later: dict[str, dict[str, Any]] = {}
    assert adsb_fr24.retain_satellite(later, now=t0 + 60) == 1
    assert later["76cdb2"]["seen_pos"] == pytest.approx(64.0)
    assert later["76cdb2"]["_seen_at"] == t0 + 60
    assert later["76cdb2"]["pos_source"] == adsb_fr24.POS_SOURCE_SATELLITE
    # Past the serve cap it is gone for good.
    gone: dict[str, dict[str, Any]] = {}
    assert adsb_fr24.retain_satellite(gone, now=t0 + adsb_fr24.SAT_MAX_AGE_S + 1) == 0
    assert adsb_fr24._SAT_FIXES == {}


def test_fr24_drops_the_satellite_fix_once_a_ground_receiver_has_the_aircraft() -> None:
    """Re-serving the older satellite fix after a newer ground fix would fly the
    aircraft backwards along its own track."""
    t0 = 1795559690.0
    sat = {a["hex"]: a for a in adsb_fr24.parse_feed({"k": _fr24_row("F-SAT2", t0 - 4)}, now=t0)}
    adsb_fr24.retain_satellite(sat, now=t0)
    ground = {
        a["hex"]: a for a in adsb_fr24.parse_feed({"k": _fr24_row("F-BDWY1", t0 + 18)}, now=t0 + 20)
    }
    adsb_fr24.retain_satellite(ground, now=t0 + 20)
    empty: dict[str, dict[str, Any]] = {}
    assert adsb_fr24.retain_satellite(empty, now=t0 + 40) == 0
