"""adsb.lol access policy: honest UA, operator key, daily quota, Retry-After.

docs/decisions.md#adsblol-published-quota-and-the-dead-planet-query-2026-11-26
"""
from __future__ import annotations

import datetime as dt

import httpx
import pytest

from app import upstream, upstream_policy
from app.config import get_settings


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("ADSB_LOL_API_KEY", raising=False)
    get_settings.cache_clear()
    upstream_policy._used.clear()
    upstream_policy._blocked_until.clear()
    yield
    upstream_policy._used.clear()
    upstream_policy._blocked_until.clear()
    get_settings.cache_clear()


def _client(handler) -> httpx.AsyncClient:
    return upstream._InstrumentedClient(
        transport=httpx.MockTransport(handler),
        headers={"User-Agent": "Mozilla/5.0 Chrome/124"},
    )


@pytest.mark.asyncio
async def test_honest_ua_and_no_key_by_default() -> None:
    seen: list[httpx.Request] = []

    async def h(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"ac": []})

    async with _client(h) as c:
        await c.get("https://api.adsb.lol/v2/hex/abc123", headers={"User-Agent": "Mozilla/5.0"})
        await c.get("https://globe.adsb.lol/data/traces/23/trace_full_abc123.json")
        await c.get("https://opendata.adsb.fi/api/v2/hex/abc123")
    assert seen[0].headers["user-agent"] == upstream_policy.HONEST_UA
    assert "x-api-key" not in seen[0].headers
    assert seen[1].headers["user-agent"] == upstream_policy.HONEST_UA
    # Not an adsb.lol host: the policy leaves it alone.
    assert seen[2].headers["user-agent"] == "Mozilla/5.0 Chrome/124"


@pytest.mark.asyncio
async def test_operator_key_is_sent_and_raises_the_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADSB_LOL_API_KEY", "feeder-key")
    get_settings.cache_clear()
    seen: list[httpx.Request] = []

    async def h(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"ac": []})

    async with _client(h) as c:
        await c.get("https://api.adsb.lol/v2/mil")
    assert seen[0].headers["x-api-key"] == "feeder-key"
    assert upstream_policy.daily_quota() == upstream_policy.KEY_DAILY


@pytest.mark.asyncio
async def test_daily_quota_refuses_before_sending(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(upstream_policy, "ANON_DAILY", 2)
    sent = 0

    async def h(req: httpx.Request) -> httpx.Response:
        nonlocal sent
        sent += 1
        return httpx.Response(200, json={"ac": []})

    async with _client(h) as c:
        await c.get("https://api.adsb.lol/v2/mil")
        await c.get("https://api.adsb.lol/v2/mil")
        with pytest.raises(httpx.TransportError):
            await c.get("https://api.adsb.lol/v2/mil")
    assert sent == 2
    assert upstream_policy.usage()["used_today"] == 2


@pytest.mark.asyncio
async def test_retry_after_is_honoured() -> None:
    sent = 0

    async def h(req: httpx.Request) -> httpx.Response:
        nonlocal sent
        sent += 1
        return httpx.Response(429, headers={"Retry-After": "120"})

    async with _client(h) as c:
        r = await c.get("https://api.adsb.lol/v2/mil")
        assert r.status_code == 429
        with pytest.raises(upstream_policy.PolicyRefused):
            await c.get("https://api.adsb.lol/v2/hex/abc123")
    assert sent == 1
    assert upstream_policy.usage()["retry_after_s"] > 100


def _feat(icao: str, squawk: str | None = None, lon: float = 1.0) -> dict:
    return {"type": "Feature", "id": f"aircraft:{icao}",
            "geometry": {"type": "Point", "coordinates": [lon, 50.0, 0]},
            "properties": {"icao24": icao, "squawk": squawk, "source": "adsb"}}


@pytest.fixture
def _snapshot(monkeypatch: pytest.MonkeyPatch):
    from app.routes import adsb

    snap = {"type": "FeatureCollection", "features": [
        _feat("aaa001", "7700"), _feat("aaa002", "1200"), _feat("aaa003", "7500"),
        _feat("bbb001", lon=9.0),
    ]}
    monkeypatch.setattr(adsb, "_LATEST_SNAPSHOT", snap)
    monkeypatch.setattr(adsb, "_SNAPSHOT_STARTED", True)
    return adsb


@pytest.mark.asyncio
async def test_emergencies_come_from_the_snapshot_not_upstream(
    _snapshot, monkeypatch: pytest.MonkeyPatch
) -> None:
    adsb = _snapshot

    async def no_upstream(*a, **k):
        raise AssertionError("emergencies must not call an upstream verb")

    monkeypatch.setattr(adsb, "_union_verb", no_upstream)
    fc = await adsb.adsb_live_emergencies()
    assert sorted(f["id"] for f in fc["features"]) == ["aircraft:aaa001", "aircraft:aaa003"]


@pytest.mark.asyncio
async def test_mil_set_from_upstream_positions_from_snapshot(
    _snapshot, monkeypatch: pytest.MonkeyPatch
) -> None:
    adsb = _snapshot
    calls: list[float] = []

    async def fake_get_or_fetch(key, ttl, load):
        calls.append(ttl)
        return await load()

    async def members(verb, source=None):
        # Upstream position is stale (lon 0); the snapshot's (lon 9) must win.
        # ccc001 is not in the snapshot and must not be drawn.
        return {"features": [_feat("bbb001", lon=0.0), _feat("ccc001")]}

    monkeypatch.setattr(adsb.cache, "get_or_fetch", fake_get_or_fetch)
    monkeypatch.setattr(adsb, "_union_verb", members)
    fc = await adsb.adsb_live_mil()
    assert [f["id"] for f in fc["features"]] == ["aircraft:bbb001"]
    assert fc["features"][0]["geometry"]["coordinates"][0] == 9.0
    assert fc["features"][0]["properties"]["source"] == "adsb_mil"
    # Anonymous: the set refresh is paced to the 500/day quota.
    assert calls == [adsb._MIL_SET_TTL_ANON_S]
    # The served copy is isolated from the live snapshot.
    assert adsb._LATEST_SNAPSHOT["features"][3]["properties"]["source"] == "adsb"


def test_feed_poller_sync_client_obeys_the_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routes import adsb

    seen: list[httpx.Request] = []

    def h(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(429, headers={"Retry-After": "60"})

    client = httpx.Client(
        transport=httpx.MockTransport(h), event_hooks=upstream_policy.SYNC_EVENT_HOOKS
    )
    monkeypatch.setattr(adsb, "_sync_feed_client", lambda: client)
    url = "https://api.adsb.lol/v2/point/51/0/50"
    adsb._fetch_one_feed_sync(url)
    assert seen[0].headers["user-agent"] == upstream_policy.HONEST_UA
    adsb._fetch_one_feed_sync(url)  # inside Retry-After: refused, never sent
    assert len(seen) == 1


def test_sync_redirect_hop_onto_adsb_lol_is_policed() -> None:
    seen: list[httpx.Request] = []

    def h(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.host == "mirror.test":
            return httpx.Response(302, headers={"Location": "https://api.adsb.lol/v2/mil"})
        return httpx.Response(200, json={"ac": []})

    with httpx.Client(
        transport=httpx.MockTransport(h),
        follow_redirects=True,
        event_hooks=upstream_policy.SYNC_EVENT_HOOKS,
    ) as c:
        c.get("https://mirror.test/aircraft.json", headers={"User-Agent": "Mozilla/5.0"})
    assert seen[1].headers["user-agent"] == upstream_policy.HONEST_UA
    assert upstream_policy.usage()["used_today"] == 1


@pytest.mark.asyncio
async def test_key_never_follows_a_redirect_off_adsb_lol(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADSB_LOL_API_KEY", "feeder-key")
    get_settings.cache_clear()
    seen: list[httpx.Request] = []

    async def h(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.host == "api.adsb.lol":
            return httpx.Response(301, headers={"Location": "https://elsewhere.test/x"})
        return httpx.Response(200, json={})

    async with _client(h) as c:
        await c.get("https://api.adsb.lol/v2/mil")
    assert seen[0].headers["x-api-key"] == "feeder-key"
    assert seen[1].url.host == "elsewhere.test"
    assert "x-api-key" not in seen[1].headers


def test_retry_after_http_date_is_honoured() -> None:
    import email.utils

    when = email.utils.format_datetime(
        dt.datetime.now(dt.UTC) + dt.timedelta(hours=1), usegmt=True
    )
    r = httpx.Response(
        429, headers={"Retry-After": when}, request=httpx.Request("GET", "https://api.adsb.lol/v2/mil")
    )
    upstream_policy.observe(r)
    assert 3500 < upstream_policy.usage()["retry_after_s"] <= 3600


def test_daily_count_survives_a_restart(tmp_path) -> None:
    path = tmp_path / "q.json"
    upstream_policy.override_state_path(str(path))
    for _ in range(3):
        upstream_policy.prepare(httpx.Request("GET", "https://api.adsb.lol/v2/mil"))
    # A fresh process: in-memory state gone, the file remains.
    upstream_policy.override_state_path(str(path))
    assert upstream_policy.usage()["used_today"] == 3
    # Yesterday's count does not carry into today.
    path.write_text('{"day": "2000-01-01", "count": 499}', encoding="utf-8")
    upstream_policy.override_state_path(str(path))
    assert upstream_policy.usage()["used_today"] == 0


@pytest.mark.asyncio
async def test_aoi_direct_fetch_indexes_the_same_list_it_hashes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.intel import aoi

    asked: list[str] = []

    async def h(req: httpx.Request) -> httpx.Response:
        asked.append(req.url.host)
        return httpx.Response(200, json={"ac": []})

    client = _client(h)
    monkeypatch.setattr(aoi, "get_client", lambda: client)
    for lat in range(-30, 60, 7):
        await aoi._direct_point(float(lat), 10.0, 50)
    assert asked and "api.adsb.lol" not in asked  # keyless: never on the quota



def test_grid_leaves_keyless_adsb_lol_quota_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routes import adsb

    assert not any("api.adsb.lol" in h for h in adsb.grid_hosts())
    monkeypatch.setenv("ADSB_LOL_API_KEY", "feeder-key")
    get_settings.cache_clear()
    assert any("api.adsb.lol" in h for h in adsb.grid_hosts())


@pytest.mark.asyncio
async def test_policy_refusal_is_not_scored_as_a_host_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(upstream_policy, "ANON_DAILY", 0)
    upstream._SOURCES.pop("api.adsb.lol", None)

    async def h(req: httpx.Request) -> httpx.Response:
        raise AssertionError("must not be sent")

    async with _client(h) as c:
        with pytest.raises(upstream_policy.PolicyRefused):
            await c.get("https://api.adsb.lol/v2/mil")
    assert "api.adsb.lol" not in upstream._SOURCES


@pytest.mark.asyncio
async def test_a_redirect_hop_onto_adsb_lol_is_policed() -> None:
    seen: list[httpx.Request] = []

    async def h(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.host == "example.test":
            return httpx.Response(301, headers={"Location": "https://api.adsb.lol/v2/mil"})
        return httpx.Response(200, json={"ac": []})

    async with _client(h) as c:
        await c.get("https://example.test/old")
    assert seen[1].url.host == "api.adsb.lol"
    assert seen[1].headers["user-agent"] == upstream_policy.HONEST_UA
    assert upstream_policy.usage()["used_today"] == 1


@pytest.mark.asyncio
async def test_empty_mil_refresh_keeps_the_last_good_set(
    _snapshot, monkeypatch: pytest.MonkeyPatch
) -> None:
    adsb = _snapshot
    answers = [{"features": [_feat("bbb001")]}, {"features": []}]
    shortened: list[tuple[str, float]] = []

    async def fake_get_or_fetch(key, ttl, load):
        return answers.pop(0)

    monkeypatch.setattr(adsb.cache, "get_or_fetch", fake_get_or_fetch)
    monkeypatch.setattr(adsb.cache, "shorten", lambda k, t: shortened.append((k, t)))
    monkeypatch.setattr(adsb, "_MIL_LAST_IDS", set())
    assert [f["id"] for f in (await adsb.adsb_live_mil())["features"]] == ["aircraft:bbb001"]
    # The failed refresh draws the last good set and is retried soon.
    assert [f["id"] for f in (await adsb.adsb_live_mil())["features"]] == ["aircraft:bbb001"]
    assert shortened == [("adsb:mil:set", adsb._MIL_SET_EMPTY_RETRY_S)]
