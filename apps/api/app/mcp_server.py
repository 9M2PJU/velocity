"""OSINT GEOINT — Model Context Protocol server.

Exposes the live OSINT console as tools an AI agent can call. Every tool is a
thin async wrapper over the ``/api/intel/*`` HTTP surface (``app.routes.intel``)
so the agent shares the SAME warm in-process snapshot, AOI priority loader, and
fusion engine the globe uses — no second upstream fan-out, no rate-limit blowup.

Design principles (the MCP brief):
- **Context-safe.** Tools return distilled JSON (counts, grids, ≤50-item
  samples), never raw feature dumps. An agent can sweep the whole planet for a
  few hundred tokens.
- **Area-primary.** ``focus_area`` marks a region PRIMARY: a dedicated fresh
  fetch + ongoing priority refresh, independent of global rate limits. Other
  regions keep streaming from the global snapshot.
- **Think deeper, off-context.** ``deep_analyze`` pulls the relevant intel JSON
  and hands it to a real reasoning model — DeepSeek (``deepseek-reasoner``) when
  configured, else a local Ollama model — so heavy analysis happens off the
  agent's context and only the conclusion returns.

Run:
    python -m app.mcp_server                # stdio (Claude Code / Desktop / SDK)
    python -m app.mcp_server --http --port 8765   # streamable-HTTP
    python -m app.mcp_server --list-tools   # introspect, for CI / verification

Config (env or apps/api/.env): API_BASE, API_KEY, DEEPSEEK_API_KEY (or the
opencode DeepSeek key), OLLAMA_HOST, OLLAMA_MODEL.
"""

from __future__ import annotations

import argparse
import asyncio
import atexit
import functools
import inspect
import json
import math
import os
import subprocess
import sys
import time
from collections import Counter
from typing import Any
from urllib.parse import quote, urlparse

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.routing import Route

from app.config import get_settings
from app.intel.geo import NM_TO_KM, haversine_km
from app.intel.shape import normalize_detail, shape

mcp = FastMCP(
    "osint-geoint",
    instructions=(
        "Live geospatial intelligence over open ADS-B (aircraft), AIS (vessels), "
        "GPS-jamming (ADS-B NACp/NIC), Sentinel-1 SAR dark vessels, geocoded "
        "events, and a cross-domain fusion engine. Workflow: get_situation() to "
        "orient -> intel_brief() for ranked, cited cross-domain INCIDENTS (the "
        "fused picture, global or scoped) -> focus_area(lat,lon,radius_nm) to "
        "load an incident's region PRIMARY -> query_vessels / gps_jamming / "
        "query_aircraft to drill into its evidence -> deep_analyze() to have a "
        "reasoning model judge it. intel_brief is the headline tool: it chains "
        "signals into incidents so you don't correlate raw layers by hand.\n\n"
        "CONTEXT BUDGET: most tools take detail='short'|'long'. 'short' (the "
        "default) is a token-frugal digest — headline counts plus the top few "
        "items of each list, with `*_total` giving the true size — ideal for "
        "orientation and broad sweeps. Switch to detail='long' only once you've "
        "picked an incident/area worth the full, comprehensive bundle."
    ),
)


# Audit every tool invocation at the ONE dispatch point (G15). FastMCP binds
# ``self.call_tool`` as the protocol handler at construction and that delegates
# to ``_tool_manager.call_tool``, so the instance attribute is the seam that
# every transport (stdio and /mcp) goes through. Argument NAMES only: values can
# carry free text. Fire-and-forget, so the audit store never slows a tool.
_dispatch_tool = mcp._tool_manager.call_tool


async def _audited_call_tool(name: str, arguments: dict[str, Any], **kw: Any) -> Any:
    from app.audit import audit_background  # noqa: PLC0415
    from app.keys import UserCtx  # noqa: PLC0415

    audit_background(
        UserCtx(user_id="mcp", token=""), f"mcp.tool {name}", "mcp", name,
        detail={"args": sorted(arguments or {})},
    )
    listed = {t.name for t in mcp._tool_manager.list_tools()}
    if name not in listed and name in {t.name for t in _all_tools()}:
        raise ToolError(f"{name} is not in this toolset; set MCP_TOOLSET=full to list it")
    return await _dispatch_tool(name, arguments, **kw)


mcp._tool_manager.call_tool = _audited_call_tool  # type: ignore[method-assign]


# ── hosted mount (streamable-HTTP at /mcp of the FastAPI app) ──────────────────
# The agent-facing endpoint. Mounting the MCP into the SAME uvicorn process the
# globe runs lets every tool share the warm in-process snapshot + fusion engine
# (the tools still self-call /api/intel/* over localhost, authenticated by the
# static API_KEY). The Velocity gateway Worker proxies https://<host>/mcp here,
# forwarding the caller's Supabase token; the backend's ApiKeyMiddleware gates it
# like any other non-public route, so no MCP-specific auth is needed.


class _MCPASGIApp:
    """Raw-ASGI adapter for the streamable-HTTP session manager.

    A plain function endpoint would be wrapped by Starlette as a
    request/response handler; a class instance is left as a raw ASGI app, which
    is what the transport needs (it negotiates SSE itself).
    """

    def __init__(self, manager: StreamableHTTPSessionManager) -> None:
        self._manager = manager

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        await self._manager.handle_request(scope, receive, send)


def build_mcp_mount() -> tuple[list[Route], StreamableHTTPSessionManager]:
    """Return (routes, session_manager) to serve this server at ``/mcp``.

    A FRESH manager per call — ``StreamableHTTPSessionManager.run()`` is one-shot
    (it raises if entered twice), so every FastAPI app instance, including each
    test app, needs its own. Usage::

        routes, mgr = build_mcp_mount()
        app.router.routes.extend(routes)         # in the app factory
        async with mgr.run():  ...  yield         # in the app lifespan

    Served as exact ``Route``s (``/mcp`` and ``/mcp/``), NOT a ``Mount`` — a
    mount 307-redirects ``/mcp`` → ``/mcp/`` with a Location built from the
    request host, which through the gateway Worker would point a client at the
    bare backend origin. DNS-rebinding protection is disabled: the endpoint is
    reached server-to-server through the Worker (the Host header is the
    deployment origin, not a browser tab), and the Supabase-token check in
    ``app.auth.ApiKeyMiddleware`` is the real gate.
    """
    manager = StreamableHTTPSessionManager(
        app=mcp._mcp_server,
        json_response=False,
        stateless=False,
        security_settings=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    endpoint = _MCPASGIApp(manager)
    routes = [Route("/mcp", endpoint), Route("/mcp/", endpoint)]
    return routes, manager


# ── backend HTTP plumbing ─────────────────────────────────────────────────────


def _api_base() -> str:
    return (os.environ.get("API_BASE") or get_settings().api_base).rstrip("/")


# Cache one minted internal token per secret until ~60 s before it expires, so a
# burst of tool calls re-signs at most once a minute instead of per request.
_INTERNAL_JWT_TTL_S = 600  # 10 min token lifetime
_minted_jwt: tuple[str, float] | None = None  # (token, wall-clock expiry)


def _mint_internal_jwt(secret: str) -> str | None:
    """Mint a short-lived HS256 SERVICE token for the MCP's self-hop to the API.

    In prod the gate is Supabase-JWT-only (no static ``API_KEY``); a server-to-
    server hop carries no browser session, so we sign our own. It is NOT a user
    session (ASVS V9.2.4 / V6.8.1): ``aud`` and ``iss`` are
    ``app.auth.INTERNAL_AUDIENCE`` / ``INTERNAL_ISSUER`` and ``role`` is not
    ``authenticated``, so ``app.auth`` accepts it at ``ApiKeyMiddleware`` and
    ``require_api_key`` only. A route that resolves a user (``current_user``)
    refuses it, a WS refuses it, and PostgREST refuses it. Cached until ~60 s
    before ``exp``.
    """
    from app.auth import INTERNAL_AUDIENCE, INTERNAL_ISSUER  # noqa: PLC0415

    global _minted_jwt
    now = time.time()
    if _minted_jwt is not None:
        token, expiry = _minted_jwt
        if expiry - 60 > now:
            return token
    try:
        import jwt  # noqa: PLC0415 — pyjwt
    except Exception:  # noqa: BLE001 — pyjwt missing → no Authorization header
        return None
    exp = int(now) + _INTERNAL_JWT_TTL_S
    claims = {
        "role": "velocity-internal",
        "aud": INTERNAL_AUDIENCE,
        "iss": INTERNAL_ISSUER,
        "sub": "osint-mcp-internal",
        "iat": int(now),
        "exp": exp,
    }
    try:
        token = jwt.encode(claims, secret, algorithm="HS256")
    except Exception:  # noqa: BLE001 — encode failure → degrade to no auth header
        return None
    _minted_jwt = (token, float(exp))
    return token


def _headers() -> dict[str, str]:
    s = get_settings()
    key = os.environ.get("API_KEY") or s.api_key
    if key:
        return {"X-API-Key": key}
    # No static key (prod): if a Supabase JWT secret is configured, mint an
    # internal token so the self-hop to /api/intel/* authenticates. Otherwise
    # (fully open local box) send nothing, as before.
    secret = s.supabase_jwt_secret
    if secret:
        token = _mint_internal_jwt(secret)
        if token:
            return {"Authorization": f"Bearer {token}"}
    return {}


# ── backend auto-start ────────────────────────────────────────────────────────
# The MCP server is a thin client over the OSINT backend. If that backend is
# not running, every tool errors and a driving agent can spin in a retry loop.
# So on the first tool call we make sure a backend exists: reuse one already
# listening, else spawn uvicorn ourselves (localhost only) and wait — bounded —
# for it to come up. Set OSINT_MCP_NO_AUTOSTART=1 to disable.

_BACKEND_LOCK = asyncio.Lock()
_BACKEND_READY = False
_BACKEND_PROC: subprocess.Popen[bytes] | None = None
_AUTOSTART_WAIT_S = 60


def _is_localhost(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"}


def _api_port() -> int:
    return urlparse(_api_base()).port or 8000


def _apps_api_dir() -> str:
    import app  # noqa: PLC0415

    return os.path.dirname(os.path.dirname(os.path.abspath(app.__file__)))


async def _backend_healthy(timeout_s: float = 2.0) -> bool:
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as c:
            r = await c.get(_api_base() + "/api/intel/sources", headers=_headers())
        return r.status_code == 200
    except Exception:
        return False


def _spawn_uvicorn(cmd: list[str]) -> subprocess.Popen[bytes]:
    """Sync spawn (Popen returns immediately; isolated from the async path)."""
    return subprocess.Popen(
        cmd,
        cwd=_apps_api_dir(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=dict(os.environ),
    )


def _terminate_backend() -> None:
    proc = _BACKEND_PROC
    if proc is not None and proc.poll() is None:
        proc.terminate()


async def _prewarm() -> None:
    """Kick the global ADS-B snapshot so the first get_situation isn't slow."""
    try:
        async with httpx.AsyncClient(timeout=120.0) as c:
            await c.get(_api_base() + "/api/adsb/global", headers=_headers())
    except Exception:
        pass


async def _ensure_backend() -> None:
    """Idempotent: guarantee a reachable backend before a tool runs."""
    global _BACKEND_READY, _BACKEND_PROC
    if _BACKEND_READY:
        return
    async with _BACKEND_LOCK:
        if _BACKEND_READY:
            return
        if await _backend_healthy():
            _BACKEND_READY = True
            return
        # Only auto-start a LOCAL backend, and only if not opted out.
        if os.environ.get("OSINT_MCP_NO_AUTOSTART") or not _is_localhost(_api_base()):
            return
        # Spawn at most ONCE per process. If a prior attempt didn't come up,
        # don't re-spawn (avoids stacking uvicorns / re-waiting every call) —
        # just let later calls re-check health in case it's still warming.
        if _BACKEND_PROC is not None:
            return
        cmd = [
            sys.executable, "-m", "uvicorn", "app.main:app",
            "--host", "127.0.0.1", "--port", str(_api_port()), "--log-level", "warning",
        ]
        try:
            _BACKEND_PROC = _spawn_uvicorn(cmd)
        except Exception:
            return  # can't spawn (e.g. uvicorn missing) — tools report cleanly
        atexit.register(_terminate_backend)
        for _ in range(_AUTOSTART_WAIT_S):
            await asyncio.sleep(1.0)
            if await _backend_healthy():
                _BACKEND_READY = True
                asyncio.create_task(_prewarm())  # warm snapshot off the hot path
                return
        # Did not come up in time; leave _BACKEND_READY False so the next tool
        # call retries once more rather than looping on a dead spawn.


async def _get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """GET an intel endpoint. Returns parsed JSON or a structured error dict —
    never raises, so a tool call always yields something the agent can read."""
    await _ensure_backend()
    url = _api_base() + path
    clean = {k: v for k, v in (params or {}).items() if v is not None}
    # Generous ceiling: the backend's FIRST global call cold-starts the ADS-B
    # snapshot (firehose fetch + backoff) and can take up to ~75s. After that
    # every call is instant. A short timeout here would mis-report a healthy
    # backend as unreachable on the agent's very first query.
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            r = await client.get(url, params=clean, headers=_headers())
    except Exception as exc:  # noqa: BLE001 — surface, don't crash the tool
        return {
            "error": "backend_unreachable",
            "detail": str(exc),
            "url": url,
            "hint": "Backend auto-start did not come up in time. It may still be "
            "warming — retry once. Or start it manually: uv run --project "
            f"{_apps_api_dir()} uvicorn app.main:app --port {_api_port()}",
        }
    if r.status_code != 200:
        return {"error": f"backend_{r.status_code}", "detail": r.text[:400], "url": url}
    try:
        data: Any = r.json()
    except ValueError:
        return {"error": "bad_json", "detail": r.text[:400], "url": url}
    return data if isinstance(data, dict) else {"result": data}


async def _post(path: str, body: dict[str, Any]) -> dict[str, Any]:
    """POST an intel endpoint. Same non-raising, structured-error contract as
    ``_get`` (None fields dropped so the route's own Pydantic defaults apply,
    a non-2xx status becomes a structured error dict, never HTML/an exception)."""
    await _ensure_backend()
    url = _api_base() + path
    clean = {k: v for k, v in body.items() if v is not None}
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            r = await client.post(url, json=clean, headers=_headers())
    except Exception as exc:  # noqa: BLE001 — surface, don't crash the tool
        return {"error": "backend_unreachable", "detail": str(exc), "url": url}
    if r.status_code not in (200, 201):
        return {"error": f"backend_{r.status_code}", "detail": r.text[:400], "url": url}
    try:
        data: Any = r.json()
    except ValueError:
        return {"error": "bad_json", "detail": r.text[:400], "url": url}
    return data if isinstance(data, dict) else {"result": data}


async def _delete(path: str) -> dict[str, Any]:
    """DELETE an intel endpoint. Same non-raising, structured-error contract
    as ``_get``/``_post``. A 204 (no body) is the success case."""
    await _ensure_backend()
    url = _api_base() + path
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            r = await client.delete(url, headers=_headers())
    except Exception as exc:  # noqa: BLE001 — surface, don't crash the tool
        return {"error": "backend_unreachable", "detail": str(exc), "url": url}
    if r.status_code not in (200, 204):
        return {"error": f"backend_{r.status_code}", "detail": r.text[:400], "url": url}
    return {"ok": True}


# ── error contract ────────────────────────────────────────────────────────────
# The tool helpers below (_get/_post/_delete) never raise: an unreachable
# backend or a non-2xx becomes a structured dict {"error": ..., "detail": ...}.
# That is deliberate — an agent gets a parseable failure instead of a stack
# trace — but it was ALSO being handed back with the protocol's isError unset,
# so a driving agent saw a successful tool call whose payload happened to
# describe a failure. Agents act on isError; several will happily feed that
# body forward as data.
#
# Registration is wrapped once here rather than editing 85 tool functions. A
# top-level non-empty "error" key IS the documented contract, so it is the
# signal; anything else passes through untouched. The raise costs the
# structuredContent field (the low-level server builds an error result from the
# message alone), so the message carries the same dict as JSON — the agent keeps
# every field it had, and now also knows the call failed.
_ERROR_PREFIX = "tool_error: "
_register_tool = mcp.tool


def _tool(*d_args: Any, **d_kwargs: Any) -> Any:
    decorate = _register_tool(*d_args, **d_kwargs)

    def wrap(fn: Any) -> Any:
        if inspect.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def inner(*args: Any, **kwargs: Any) -> Any:
                return _raise_on_error(await fn(*args, **kwargs))

        else:

            @functools.wraps(fn)
            def inner(*args: Any, **kwargs: Any) -> Any:  # type: ignore[misc]
                return _raise_on_error(fn(*args, **kwargs))

        decorate(inner)
        # Return the ORIGINAL function, not the wrapper. The transport calls
        # what was registered; everything in-process that imports these names
        # (the tests, the REST-parity checks) keeps the non-raising dict
        # contract the helpers were built around. Two callers, two contracts,
        # one definition.
        return fn

    return wrap


def _raise_on_error(out: Any) -> Any:
    if isinstance(out, dict) and isinstance(out.get("error"), str) and out["error"]:
        raise ToolError(_ERROR_PREFIX + json.dumps(out, default=str))
    return out


mcp.tool = _tool  # type: ignore[method-assign]


# ── tools ─────────────────────────────────────────────────────────────────────


@mcp.tool()
async def get_situation(detail: str = "short") -> dict[str, Any]:
    """Global situational snapshot: the cheap first call to orient.

    Returns aircraft {total, airborne, on_ground, by_category, gnss_degraded,
    emergencies[], snapshot_age_s}, gps_jamming {cells_flagged, high, medium,
    worst[]}, vessels {tracked, by_category}, fusion_alerts {recent,
    by_severity}. Whole planet, no scoping, a few hundred tokens. Read-only,
    served from the in-memory snapshot; the very first call after a cold start can
    take up to ~75 s while the backend warms.

    Next steps: intel_brief for ranked incidents, focus_area to load a region,
    answer for named yes/no questions.

    Args:
        detail: 'short' (default) trims the jamming/vessel/alert samples to their
            top few; 'long' returns the full bundle."""
    return shape(await _get("/api/intel/situation"), detail)


# ── focus_area polygon support ────────────────────────────────────────────────
# /api/intel/area only knows a circle. A ring is therefore served as its BOUNDING
# circle (registered PRIMARY exactly like a plain focus_area call) and the bundle
# that comes back is clipped to the ring here. No new route, no new dependency.

_AREA_MAX_NM = 250.0  # routes/intel.py: radius_nm is Query(le=250)
_RING_MAX_VERTICES = 500


def _parse_ring(polygon: Any) -> list[tuple[float, float]]:
    """Validate a ring of [lon, lat] pairs; return it open, as (lon, lat) tuples.

    Raises ValueError with a one-line reason that names the offending vertex."""
    if not isinstance(polygon, (list, tuple)):
        raise ValueError("polygon must be a list of [lon, lat] pairs")
    if len(polygon) > _RING_MAX_VERTICES + 1:  # +1: a closed ring repeats its first vertex
        raise ValueError(f"polygon has {len(polygon)} entries; the limit is {_RING_MAX_VERTICES}")
    ring: list[tuple[float, float]] = []
    for i, vtx in enumerate(polygon):
        if (
            not isinstance(vtx, (list, tuple))
            or len(vtx) not in (2, 3)  # GeoJSON positions may carry a third (altitude) member
            or any(isinstance(c, bool) or not isinstance(c, (int, float)) for c in vtx)
        ):
            raise ValueError(f"vertex {i} must be a [lon, lat] pair of numbers")
        try:
            finite = all(math.isfinite(c) for c in vtx)
        except OverflowError:  # an int too large to be a float
            finite = False
        if not finite:
            raise ValueError(f"vertex {i} is not a finite number")
        lon, lat = float(vtx[0]), float(vtx[1])
        if not -180.0 <= lon <= 180.0:
            raise ValueError(f"vertex {i}: lon {lon} is outside -180..180")
        if not -90.0 <= lat <= 90.0:
            raise ValueError(f"vertex {i}: lat {lat} is outside -90..90 (pairs are [lon, lat])")
        ring.append((lon, lat))
    if len(ring) > 1 and ring[0] == ring[-1]:
        ring.pop()  # a closed ring repeats its first vertex; the open form is the working one
    if len(ring) > _RING_MAX_VERTICES:
        raise ValueError(f"polygon has {len(ring)} vertices; the limit is {_RING_MAX_VERTICES}")
    if len(set(ring)) < 3:
        raise ValueError("polygon needs at least 3 distinct vertices")
    (x0, y0), (x1, y1) = ring[0], next(p for p in ring if p != ring[0])
    if all(abs((x1 - x0) * (y - y0) - (y1 - y0) * (x - x0)) < 1e-12 for x, y in ring):
        raise ValueError("polygon vertices are collinear (zero area)")
    return ring


def _bounding_circle(ring: list[tuple[float, float]]) -> tuple[float, float, float]:
    """(lat, lon, radius_nm) of a circle that holds every vertex of ``ring``.

    The radius is the farthest vertex, measured from the centre that is actually
    sent, + 1 % + 2 nm, rounded UP to a whole nm: ``aoi._clamp_radius`` floors with
    ``int()`` (a fractional radius would shave the outermost vertex) and the 4 s
    fetch cache keys the centre to 0.01 deg. Not clamped; the caller applies the
    250 nm ceiling."""
    # ponytail: lon is averaged as a plain number, so a ring that crosses the
    # antimeridian lands its centre near lon 0 and is not supported; split it at 180.
    c_lon = round(sum(x for x, _ in ring) / len(ring), 4)
    c_lat = round(sum(y for _, y in ring) / len(ring), 4)
    far_nm = max(haversine_km(c_lon, c_lat, x, y) for x, y in ring) / NM_TO_KM
    return c_lat, c_lon, float(math.ceil(far_nm * 1.01 + 2.0))


def _rec_lonlat(rec: Any) -> tuple[float, float] | None:
    """(lon, lat) of one bundle record: flat ``lon``/``lat`` keys (aircraft, vessels,
    grid and jamming cells) or a fusion alert's ``geom`` Point. None if it has none."""
    if not isinstance(rec, dict):
        return None
    lon, lat = rec.get("lon"), rec.get("lat")
    if lon is None and lat is None:
        geom = rec.get("geom")
        coords = geom.get("coordinates") if isinstance(geom, dict) else None
        if isinstance(coords, (list, tuple)) and len(coords) >= 2:
            lon, lat = coords[0], coords[1]
    try:
        return float(lon), float(lat)
    except (TypeError, ValueError):
        return None


def _clip_area_bundle(
    data: dict[str, Any], ring: list[tuple[float, float]]
) -> tuple[dict[str, Any], dict[str, int], bool]:
    """Clip an ``/api/intel/area`` bundle to ``ring`` -> (bundle, dropped-per-list,
    rescoped). ``data`` is not mutated.

    Every list of positioned records is cut to the ring; a record with no position
    cannot be shown to be inside, so it goes. A section's totals are recomputed from
    the clipped list only when that list was COMPLETE before clipping (the bundle's
    own total equalled its length). The bundle caps its samples (50 aircraft and
    vessels, 25 per anomaly list), and a total the ring cannot give is not invented
    from a sample: the circle-level figure moves to ``<name>_in_circle`` and
    ``rescoped`` is True. ``anomalies.score``/``threat_level`` are analytics
    verdicts over the whole circle; they are never recomputed here, so they always
    move. Grid cells and jamming hexes are kept by their centre point."""
    from app.geo.adminshapes import _ring_contains  # noqa: PLC0415

    xs, ys = [x for x, _ in ring], [y for _, y in ring]
    box = (min(xs), min(ys), max(xs), max(ys))
    dropped: dict[str, int] = {}
    rescoped = False

    def inside(rec: Any) -> bool:
        ll = _rec_lonlat(rec)
        return (
            ll is not None
            and box[0] <= ll[0] <= box[2]
            and box[1] <= ll[1] <= box[3]
            and _ring_contains(ring, ll[0], ll[1])
        )

    def clip(path: str, rows: list[Any]) -> list[Any]:
        kept = [r for r in rows if inside(r)]
        if len(kept) < len(rows):
            dropped[path] = len(rows) - len(kept)
        return kept

    def rescope(sec: dict[str, Any], exact: dict[str, Any], complete: bool) -> dict[str, Any]:
        nonlocal rescoped
        new = dict(sec)
        for key, value in exact.items():
            if key not in new:
                continue
            if complete:
                new[key] = value
            else:
                new[f"{key}_in_circle"] = new.pop(key)
                rescoped = True
        return new

    out = dict(data)

    ac = data.get("aircraft")
    if isinstance(ac, dict) and isinstance(ac.get("sample"), list):
        rows = clip("aircraft.sample", ac["sample"])
        exact = {
            "count": len(rows),
            "by_category": dict(Counter(r.get("category") for r in rows)),
            "gnss_degraded": sum(1 for r in rows if r.get("gnss_degraded")),
        }
        out["aircraft"] = {
            **rescope(ac, exact, ac.get("count") == len(ac["sample"])),
            "sample": rows,
        }

    dn = data.get("density")
    if isinstance(dn, dict) and isinstance(dn.get("cells"), list):
        rows = clip("density.cells", dn["cells"])
        by_cat: Counter[str] = Counter()
        for cell in rows:
            by_cat.update(cell.get("by_category") or {})
        exact = {
            "total": sum(cell.get("count") or 0 for cell in rows),
            "by_category": dict(by_cat),
            "occupied_cells": len(rows),
            "peak_cell": rows[0] if rows else None,  # cells arrive sorted by count
        }
        out["density"] = {
            **rescope(dn, exact, dn.get("occupied_cells") == len(dn["cells"])),
            "cells": rows,
        }

    jm = data.get("gps_jamming")
    if isinstance(jm, dict) and isinstance(jm.get("cells"), list):
        rows = clip("gps_jamming.cells", jm["cells"])
        sev = Counter(c.get("severity") for c in rows)
        new = dict(jm)
        if isinstance(jm.get("summary"), dict):
            exact = {
                "cells_flagged": sum(1 for c in rows if c.get("severity") != "none"),
                "high": sev["high"],
                "medium": sev["medium"],
                "low": sev["low"],
            }
            new["summary"] = rescope(
                jm["summary"], exact, jm["summary"].get("cells_flagged") == len(jm["cells"])
            )
        new["cells"] = rows
        if isinstance(jm.get("affected_aircraft_sample"), list):
            new["affected_aircraft_sample"] = clip(
                "gps_jamming.affected_aircraft_sample", jm["affected_aircraft_sample"]
            )
        out["gps_jamming"] = new

    vs = data.get("vessels")
    if isinstance(vs, dict) and isinstance(vs.get("vessels"), list):
        rows = clip("vessels.vessels", vs["vessels"])
        exact = {
            "matched_total": len(rows),
            "by_category": dict(Counter(v.get("category") for v in rows)),
        }
        out["vessels"] = {
            **rescope(vs, exact, vs.get("matched_total") == len(vs["vessels"])),
            "returned": len(rows),
            "vessels": rows,
        }

    an = data.get("anomalies")
    if isinstance(an, dict):
        new = rescope(an, dict.fromkeys(("score", "threat_level")), False)
        for key in ("emergency_aircraft", "jamming_hotspots", "dark_vessel_candidates",
                    "fusion_alerts"):
            if isinstance(an.get(key), list):
                new[key] = clip(f"anomalies.{key}", an[key])
        out["anomalies"] = new

    return out, dropped, rescoped


@mcp.tool()
async def focus_area(
    lat: float | None = None,
    lon: float | None = None,
    radius_nm: float = 200.0,
    label: str | None = None,
    cell_deg: float = 1.0,
    detail: str = "short",
    polygon: list[list[float]] | None = None,
) -> dict[str, Any]:
    """Load a region PRIMARY and return its full intel bundle in one call.

    SIDE EFFECT: triggers a dedicated, always-fresh upstream fetch for the area
    (bypassing global rate limits) and registers it for ongoing priority refresh,
    so it keeps costing fetches after the call. Returns aircraft summary + sample,
    an aircraft-density grid, GPS-jamming assessment, vessels, and fused anomalies
    (emergencies, jamming hotspots, dark vessels, alerts) with a threat level.
    Use it once an area is worth watching; for a cheap one-off read of an area use
    anomalies, gps_jamming, query_aircraft or query_vessels, which do not register
    anything.

    Args:
        lat, lon: centre of the area, degrees. Required unless polygon is given,
            in which case they are ignored.
        radius_nm: radius in nautical miles (1-250; default 200).
        label: optional human name for the AOI (<=80 chars, e.g. "Kaliningrad").
        cell_deg: density grid cell size in degrees (0.1-10; default 1.0).
        detail: 'short' (default) trims lists to a digest; 'long' is the full bundle.
        polygon: optional irregular region as ONE ring of [lon, lat] pairs (longitude
            FIRST; 3-500 vertices, closed or open; no holes, no antimeridian crossing).
            Overrides lat/lon/radius_nm: its bounding circle (max 250 nm, else
            polygon_truncated) is loaded PRIMARY and every record outside the ring is
            dropped. Grid cells and jamming hexes are kept by centre point, so use a
            small cell_deg for a small ring. A total the capped samples cannot give for
            the ring comes back as <name>_in_circle (the bounding circle's figure)."""
    if polygon is None:
        if lat is None or lon is None:
            return {
                "error": "missing_area",
                "detail": "give lat and lon (with radius_nm), or a polygon",
            }
        data = await _get(
            "/api/intel/area",
            {
                "lat": lat,
                "lon": lon,
                "radius_nm": radius_nm,
                "label": label,
                "primary": True,
                "cell_deg": cell_deg,
            },
        )
        return shape(data, detail)

    try:
        ring = _parse_ring(polygon)
    except ValueError as exc:
        return {
            "error": "bad_polygon",
            "detail": str(exc),
            "hint": "polygon is one ring of [lon, lat] pairs, longitude first, e.g. "
            "[[24.0, 54.0], [25.0, 54.0], [24.5, 55.0]].",
        }
    c_lat, c_lon, need_nm = _bounding_circle(ring)
    radius = min(need_nm, _AREA_MAX_NM)
    data = await _get(
        "/api/intel/area",
        {
            "lat": c_lat,
            "lon": c_lon,
            "radius_nm": radius,
            "label": label,
            "primary": True,
            "cell_deg": cell_deg,
        },
    )
    if "error" in data:
        return shape(data, detail)
    out, dropped, rescoped = _clip_area_bundle(data, ring)
    out["polygon_vertices"] = len(ring)
    out["bounding_circle"] = {"lat": c_lat, "lon": c_lon, "radius_nm": radius}
    out["polygon_dropped"] = dropped
    notes: list[str] = []
    if need_nm > _AREA_MAX_NM:
        out["polygon_truncated"] = True
        notes.append(
            f"Ring needs a {need_nm:.0f} nm circle; capped at 250 nm, so its outer edge "
            "may be missing."
        )
    if rescoped:
        notes.append(
            "Totals suffixed _in_circle cover the bounding circle; lists are clipped to the ring."
        )
    if notes:
        out["polygon_note"] = " ".join(notes)
    return shape(out, detail)


@mcp.tool()
async def aircraft_density(
    lat: float | None = None,
    lon: float | None = None,
    radius_nm: float = 200.0,
    min_lon: float | None = None,
    min_lat: float | None = None,
    max_lon: float | None = None,
    max_lat: float | None = None,
    cell_deg: float = 1.0,
    detail: str = "short",
) -> dict[str, Any]:
    """Aircraft density over an area as a grid of cells (count, by category,
    GNSS-degraded per cell) plus totals, peak cell, and in-area vessel count.

    Give either a centre (lat, lon [, radius_nm]) or an explicit bbox
    (min_lon, min_lat, max_lon, max_lat). cell_deg sets grid resolution."""
    data = await _get(
        "/api/intel/density",
        {
            "lat": lat, "lon": lon, "radius_nm": radius_nm,
            "min_lon": min_lon, "min_lat": min_lat,
            "max_lon": max_lon, "max_lat": max_lat, "cell_deg": cell_deg,
        },
    )
    return shape(data, detail)


@mcp.tool()
async def gps_jamming(
    lat: float | None = None,
    lon: float | None = None,
    radius_nm: float = 500.0,
    min_lon: float | None = None,
    min_lat: float | None = None,
    max_lon: float | None = None,
    max_lat: float | None = None,
    detail: str = "short",
) -> dict[str, Any]:
    """GPS/GNSS jamming assessment from ADS-B integrity (GPSJam method: NACp < 8 or
    NIC < 7, binned into 1-degree cells). Returns {bbox, summary {cells_flagged,
    high, medium, low, method}, cells[] ranked by severity (lon, lat, total, bad,
    percent_bad, severity), affected_aircraft_sample[]}. Read-only, from the live
    snapshot.

    Use for where jamming is and how bad. To estimate where the emitter is use
    locate_emitter; to tell jamming from manipulated tracks use detect_deception;
    for linked incidents use intel_brief.

    Args:
        lat, lon, radius_nm: circle scope (radius_nm default 500, 1-5000). lat AND lon must
        both be given; if only one is, the scope silently becomes global.
    min_lon, min_lat, max_lon, max_lat: bbox in degrees, all four required
        (min < max, else 422); overrides the circle.
        Omit all coordinates for a global view.
        detail: 'short' (default) keeps the first 5 items of each list with a
        `<list>_total` count; 'long' returns the full payload."""
    data = await _get(
        "/api/intel/jamming",
        {
            "lat": lat, "lon": lon, "radius_nm": radius_nm,
            "min_lon": min_lon, "min_lat": min_lat,
            "max_lon": max_lon, "max_lat": max_lat,
        },
    )
    return shape(data, detail)


@mcp.tool()
async def query_aircraft(
    lat: float | None = None,
    lon: float | None = None,
    radius_nm: float = 200.0,
    min_lon: float | None = None,
    min_lat: float | None = None,
    max_lon: float | None = None,
    max_lat: float | None = None,
    category: str | None = None,
    squawk: str | None = None,
    callsign_contains: str | None = None,
    min_alt_m: float | None = None,
    max_alt_m: float | None = None,
    emergency: bool | None = None,
    gnss_degraded: bool | None = None,
    on_ground: bool | None = None,
    limit: int = 50,
    detail: str = "short",
) -> dict[str, Any]:
    """Filtered aircraft search over the live global ADS-B snapshot, in memory, read-only.
    Returns {matched_total, returned, truncated, aircraft[]}; each record has icao24,
    callsign, category, type, lon, lat, alt_m, speed_ms,
    track_deg, squawk, on_ground, nac_p, nic, gnss_degraded.

    Use to list/filter many aircraft (by area, category, squawk, callsign, altitude,
    emergency or GNSS state). For ONE known aircraft with registration, route/ETA and
    a threat assessment use lookup_aircraft; for its history use aircraft_dossier.

    Args:
        lat, lon, radius_nm: circle scope; radius default 200, 1-2000 (both lat and
            lon needed, else the filter is global).
        min_lon, min_lat, max_lon, max_lat: bbox in degrees, all four required.
        category: airliner | private | helicopter | glider | military | emergency.
        squawk: exact transponder code, e.g. '7700'.
        callsign_contains: case-insensitive callsign substring.
        min_alt_m, max_alt_m: altitude band in metres (geometric, else barometric);
            aircraft with no altitude are excluded when either is set.
        emergency, gnss_degraded, on_ground: true/false filters; omit to ignore.
        limit: max records returned (default 50, capped at 200); matched_total is
            still the true count.
        detail: 'short' (default) keeps the first 5 records; 'long' returns `limit`."""
    data = await _get(
        "/api/intel/aircraft",
        {
            "lat": lat, "lon": lon, "radius_nm": radius_nm,
            "min_lon": min_lon, "min_lat": min_lat,
            "max_lon": max_lon, "max_lat": max_lat,
            "category": category, "squawk": squawk,
            "callsign_contains": callsign_contains,
            "min_alt_m": min_alt_m, "max_alt_m": max_alt_m,
            "emergency": emergency, "gnss_degraded": gnss_degraded,
            "on_ground": on_ground, "limit": limit,
        },
    )
    return shape(data, detail)


@mcp.tool()
async def lookup_aircraft(ident: str) -> dict[str, Any]:
    """Look up ONE aircraft in the live snapshot by ICAO24 hex (exact) or callsign
    (substring; first match, an exact hex wins). Returns {found, aircraft (compact
    record), registration, source, assessment ('nominal', GNSS-degraded, or
    EMERGENCY squawk), route (departure/destination and, when moving, distance and
    ETA from adsbdb), time_utc, server_track_point}; {found: false} if it is not in
    the snapshot. Read-only; may make one adsbdb lookup for the route.

    Use when you already have an identifier. To search by area/category/squawk use
    query_aircraft; for the track and pattern-of-life use aircraft_dossier.

    Args:
        ident: 6-char ICAO24 hex (e.g. 'a1b2c3') or a callsign / callsign fragment."""
    # quote(): ident is agent-supplied free text going into a URL path —
    # escape it so "x/../y" style values cannot re-route the request.
    return await _get(f"/api/intel/aircraft/{quote(ident, safe='')}")


@mcp.tool()
async def query_vessels(
    lat: float | None = None,
    lon: float | None = None,
    radius_nm: float = 500.0,
    min_lon: float | None = None,
    min_lat: float | None = None,
    max_lon: float | None = None,
    max_lat: float | None = None,
    dark_only: bool = False,
    limit: int = 50,
    detail: str = "short",
) -> dict[str, Any]:
    """Vessels (AIS) from the live store, classified and filterable. Returns
    {matched_total, returned, truncated, by_category, vessels[]}; each vessel has
    mmsi, name, category (cargo|tanker|fishing|passenger|military|sailing|pleasure|
    tug|sar|other), lon, lat, sog, cog, ship_type, dark_candidate, age_s. Read-only,
    from the keyless AIS union, which is densest over Northern Europe; sparse
    results elsewhere mean thin coverage, not empty seas.

    dark_only=True keeps only dark-vessel candidates (no name and no ship type, a
    heuristic). For ONE vessel's behaviour use vessel_dossier; for per-strait counts
    use maritime_chokepoints.

    Args:
        lat, lon, radius_nm: circle scope (radius_nm default 500, 1-5000). lat AND lon must
        both be given; if only one is, the scope silently becomes global.
    min_lon, min_lat, max_lon, max_lat: bbox in degrees, all four required
        (min < max, else 422); overrides the circle.
        dark_only: only dark-vessel candidates (default false).
        limit: max vessels returned (default 50, capped at 200).
        detail: 'short' (default) keeps the first 5 items of each list with a
        `<list>_total` count; 'long' returns the full payload."""
    data = await _get(
        "/api/intel/vessels",
        {
            "lat": lat, "lon": lon, "radius_nm": radius_nm,
            "min_lon": min_lon, "min_lat": min_lat,
            "max_lon": max_lon, "max_lat": max_lat,
            "dark_only": dark_only, "limit": limit,
        },
    )
    return shape(data, detail)


@mcp.tool()
async def anomalies(
    lat: float | None = None,
    lon: float | None = None,
    radius_nm: float = 500.0,
    min_lon: float | None = None,
    min_lat: float | None = None,
    max_lon: float | None = None,
    max_lat: float | None = None,
    detail: str = "short",
) -> dict[str, Any]:
    """Fused anomaly report for an area or the globe: emergency aircraft
    (emergency squawks), GPS-jamming hotspots, dark-vessel candidates and
    recent fusion alerts. Returns {threat_level (low|elevated|high), score,
    coverage_confidence, emergency_aircraft[], jamming_hotspots[],
    jamming_summary, dark_vessel_candidates[], fusion_alerts[]}. Read-only, from
    live in-memory feeds; does NOT register the area for refresh.

    Use for a quick triage number. For cross-domain linked incidents with
    narrative and evidence use intel_brief; for the jamming cells alone use
    gps_jamming; to load and keep refreshing a region use focus_area.

    Args:
        lat, lon, radius_nm: circle scope (radius_nm default 500, 1-5000). lat AND lon must
        both be given; if only one is, the scope silently becomes global.
    min_lon, min_lat, max_lon, max_lat: bbox in degrees, all four required
        (min < max, else 422); overrides the circle.
        detail: 'short' (default) keeps the first 5 items of each list with a
        `<list>_total` count; 'long' returns the full payload."""
    data = await _get(
        "/api/intel/anomalies",
        {
            "lat": lat, "lon": lon, "radius_nm": radius_nm,
            "min_lon": min_lon, "min_lat": min_lat,
            "max_lon": max_lon, "max_lat": max_lat,
        },
    )
    return shape(data, detail)


@mcp.tool()
async def intel_brief(
    lat: float | None = None,
    lon: float | None = None,
    radius_nm: float = 500.0,
    min_lon: float | None = None,
    min_lat: float | None = None,
    max_lon: float | None = None,
    max_lat: float | None = None,
    link_km: float = 50.0,
    window_hours: float = 6.0,
    detail: str = "short",
) -> dict[str, Any]:
    """Ranked, cited cross-domain INCIDENTS: the headline analytic tool.

    Fuses GPS-jamming, dark/AIS-off vessels, military air, AIS gaps, emergencies,
    geocoded events and quakes. An incident is signals within link_km across >=2
    domains, or one critical/high signal. Returns {generated_at, scope
    (global|area), top_threat_level (low|elevated|high), coverage_confidence,
    incident_count, by_level, incidents[]}; each incident has id, threat_level,
    score, domains, centroid, a rule-based narrative, evidence (with refs such as
    ICAO24/MMSI, tagged measured or inferred) and recommended follow-ups.
    Read-only, computed from live in-memory feeds.

    Start here after get_situation; drill into an incident's centroid with
    query_vessels, gps_jamming, query_aircraft or deep_analyze. For only what moved
    since last time use whats_changed; for a timeline of one window use
    set MCP_TOOLSET=full (incident_history).

    Args:
        lat, lon, radius_nm: circle scope (radius_nm default 500, 1-5000). lat AND lon must
        both be given; if only one is, the scope silently becomes global.
    min_lon, min_lat, max_lon, max_lat: bbox in degrees, all four required
        (min < max, else 422); overrides the circle.
        link_km: convergence distance in km (default 50, 1-500).
        window_hours: signal recency window in hours (default 6, 0.25-72).
        detail: 'short' (default) keeps the first 5 items of each list with a
        `<list>_total` count; 'long' returns the full payload."""
    data = await _get(
        "/api/intel/brief",
        {
            "lat": lat, "lon": lon, "radius_nm": radius_nm,
            "min_lon": min_lon, "min_lat": min_lat,
            "max_lon": max_lon, "max_lat": max_lat,
            "link_km": link_km, "window_hours": window_hours,
        },
    )
    return shape(data, detail)


@mcp.tool()
async def detect_deception(
    lat: float | None = None,
    lon: float | None = None,
    radius_nm: float = 500.0,
    detail: str = "short",
) -> dict[str, Any]:
    """Denial and deception sweep ("am I being fed?"): flags MANIPULATED tracks, which
    is different from jamming. AIS duplicate-MMSI (one identity, two hulls) and
    impossible teleports; ADS-B GPS spoofing (many aircraft snapped to one false
    position) and kinematic position injection. Read-only, from live in-memory
    feeds. Run before trusting a feed in a contested area; for signal degradation
    rather than manipulation use gps_jamming.

    Args:
        lat, lon: centre in degrees; both or neither (neither = global).
        radius_nm: radius in nautical miles (default 500, 1-5000).
        detail: 'short' (default) trims lists to a digest; 'long' returns the full
            report."""
    data = await _get(
        "/api/intel/deception", {"lat": lat, "lon": lon, "radius_nm": radius_nm}
    )
    return shape(data, detail)


@mcp.tool()
async def locate_emitter(
    lat: float | None = None,
    lon: float | None = None,
    radius_nm: float = 500.0,
    detail: str = "short",
) -> dict[str, Any]:
    """Estimate where a GPS jammer/spoofer is, from the degraded-ADS-B footprint
    (severity-weighted centroid, CEP and a confidence). A footprint-centroid
    estimate good to tens of km, NOT RF direction-finding; the response says so.
    Read-only. Needs an area: a call without lat+lon fails with 422 because a global
    estimate is meaningless.

    Use after gps_jamming shows a cluster. For the cells themselves use gps_jamming.

    Args:
        lat, lon: centre of the area to analyse, degrees (both required).
        radius_nm: radius in nautical miles (default 500, 1-5000).
        detail: 'short' (default) trims lists to a digest; 'long' returns the full
            estimate."""
    data = await _get(
        "/api/intel/emitter", {"lat": lat, "lon": lon, "radius_nm": radius_nm}
    )
    return shape(data, detail)


@mcp.tool()
async def area_baseline(
    lat: float | None = None,
    lon: float | None = None,
    radius_nm: float = 500.0,
    detail: str = "short",
) -> dict[str, Any]:
    """Is this normal? Current vessel / dark-vessel / jamming / military counts
    z-scored against a rolling baseline, with anomalies called out (e.g. "dark
    vessels +5σ", "traffic -3σ"). Global uses the background sampler; polling an
    AOI repeatedly builds that area's baseline. Distinguishes a real shift from
    a normal day."""
    data = await _get(
        "/api/intel/baseline", {"lat": lat, "lon": lon, "radius_nm": radius_nm}
    )
    return shape(data, detail)


@mcp.tool()
async def whats_changed(
    lat: float | None = None,
    lon: float | None = None,
    radius_nm: float = 500.0,
    detail: str = "short",
) -> dict[str, Any]:
    """Standing watch: incidents that are NEW, ESCALATED, DE-ESCALATED or RESOLVED
    since the last check, not the full picture. Returns {top_threat_level,
    incident_count, by_level, changes {new[], escalated[], deescalated[],
    resolved[], steady, active, had_baseline}}.

    Global (no coords): reflects the background watch loop (recomputed about every
    60 s); read-only. AOI (lat+lon): WRITES a fresh snapshot for that area and
    diffs it against YOUR previous whats_changed call for the same area, so the
    first AOI call has no baseline and each call moves the baseline. Poll one
    region to be told only what moved; use intel_brief for the whole picture.

    Args:
        lat, lon: centre of the AOI in degrees; both or neither (neither = global).
        radius_nm: AOI radius in nautical miles (default 500, 1-5000).
        detail: 'short' (default) keeps the first 5 items of each list with
            `<list>_total` counts; 'long' returns the full payload."""
    data = await _get(
        "/api/intel/watch", {"lat": lat, "lon": lon, "radius_nm": radius_nm}
    )
    return shape(data, detail)


def _compact_points(points: list[dict[str, Any]], max_points: int) -> list[dict[str, Any]]:
    """Downsample one incident's observation series to its meaningful shape.

    Keeps the first + last point and every point whose threat ``level`` differs
    from its predecessor (a flat run of identical (level, score) is noise on a
    timeline). If transitions alone still exceed ``max_points`` it strides them
    down. Each kept point is shrunk to ``[t, level, score]`` (a list, not a
    verbose dict) so the wire form is a fraction of the size."""
    if not points:
        return []
    keep: list[dict[str, Any]] = [points[0]]
    prev = points[0].get("level")
    for p in points[1:-1]:
        if p.get("level") != prev:
            keep.append(p)
            prev = p.get("level")
    if len(points) > 1:
        keep.append(points[-1])
    if len(keep) > max_points:
        # Stride the kept transitions, but always retain the endpoints.
        step = (len(keep) - 1) / (max_points - 1)
        idx = sorted({0, *(round(i * step) for i in range(max_points)), len(keep) - 1})
        keep = [keep[i] for i in idx][:max_points]
    return [[p.get("t"), p.get("level"), p.get("score")] for p in keep]


def _compact_history(data: dict[str, Any], limit: int, max_points: int) -> dict[str, Any]:
    """Cap + condense the incident-history payload so the default call fits well
    under the MCP response token cap.

    The backend route returns EVERY incident in the window, each with its full
    per-snapshot ``points`` series and full ``narrative`` — ~89 KB at the
    default 6 h, which overflows the cap and hard-errors the tool. We keep the
    most-active incidents (the route already sorts by point-count desc), compact
    each one's series, trim the narrative, and report an honest "showing N of M".
    """
    incidents = data.get("incidents")
    if not isinstance(incidents, list):
        return data  # error payload or unexpected shape — pass through untouched
    total = len(incidents)
    kept = incidents[:limit]
    compact: list[dict[str, Any]] = []
    for inc in kept:
        narrative = inc.get("narrative")
        if isinstance(narrative, str) and len(narrative) > 240:
            narrative = narrative[:237] + "…"
        compact.append(
            {
                "key": inc.get("key"),
                "domains": inc.get("domains"),
                "centroid": inc.get("centroid"),
                "narrative": narrative,
                # series is [[t, level, score], …] — compact list form
                "series": _compact_points(inc.get("points") or [], max_points),
            }
        )
    out = {
        "scope": data.get("scope"),
        "window_hours": data.get("window_hours"),
        "snapshots": data.get("snapshots"),
        "incident_count": total,
        "returned": len(compact),
        "truncated": total > len(compact),
        "incidents": compact,
    }
    if out["truncated"]:
        out["note"] = (
            f"showing {len(compact)} of {total} incidents (most-active first); "
            "raise `limit` or scope with lat/lon/hours for more"
        )
    return out


@mcp.tool()
async def incident_history(
    lat: float | None = None,
    lon: float | None = None,
    radius_nm: float = 500.0,
    hours: float = 6.0,
    limit: int = 25,
    max_incidents: int | None = None,
    detail: str = "short",
) -> dict[str, Any]:
    """Timeline of how each incident built up over the recent window — per
    incident, a compact ``series`` of ``[time, threat_level, score]`` points.
    Reveals sequence (e.g. jamming first, then dark vessels, then a reported
    event). Global uses the background watch history; an AOI uses your prior
    watch calls.

    The full window can hold many incidents; this returns the ``limit`` most
    active ones (default 25, alias ``max_incidents``) with each series
    downsampled to its threat-level transitions, and reports
    ``incident_count`` / ``returned`` / ``truncated`` so you know if more exist.
    Raise ``limit`` or narrow with lat/lon/hours to drill in.
    """
    cap = max_incidents if max_incidents is not None else limit
    cap = max(1, min(int(cap), 200))
    data = await _get(
        "/api/intel/incident-history",
        {"lat": lat, "lon": lon, "radius_nm": radius_nm, "hours": hours},
    )
    # detail='long' keeps a denser timeline (more transition points) per incident.
    max_points = 40 if normalize_detail(detail) == "long" else 12
    return _compact_history(data, cap, max_points=max_points)


@mcp.tool()
async def vessel_dossier(mmsi: int | str, detail: str = "short") -> dict[str, Any]:
    """Pattern-of-life dossier for one vessel (MMSI): recent track, AIS gaps,
    derived speed profile (loiter / transit / loiter-then-dash), area covered,
    resolved identity (aliases, IMO), which live incidents it appears in, and a
    behaviour assessment. Read-only; built from the live store (about 1 h) merged
    with the position archive. Returns {found: false} when no fix exists. The
    profile is inferred from track shape, not a stated mission.

    Use for one known vessel; to find vessels use query_vessels; for raw archived
    positions use track_history.

    Args:
        mmsi: 9-digit MMSI as int or string.
        detail: 'short' (default) trims long arrays to a digest; 'long' returns the
            full dossier."""
    # MMSI is numeric; agents pass it as an int or a string — accept both.
    return shape(await _get(f"/api/intel/dossier/vessel/{quote(str(mmsi), safe='')}"), detail)


@mcp.tool()
async def aircraft_dossier(ident: str, detail: str = "short") -> dict[str, Any]:
    """Pattern-of-life dossier for ONE aircraft: recent track statistics, position
    gaps, derived speed profile, GNSS-integrity, emergency/military flags and the
    live incidents it appears in, plus an assessment. Read-only; built from the live
    store merged with the position archive. Returns {found: false} when no fix is
    known.

    Use for behaviour of a known aircraft. For just its current state use
    lookup_aircraft; for the raw archived positions use track_history.

    Args:
        ident: ICAO24 hex or callsign.
        detail: 'short' (default) trims long arrays to a digest; 'long' returns the
            full dossier."""
    return shape(await _get(f"/api/intel/dossier/aircraft/{quote(ident, safe='')}"), detail)


@mcp.tool()
async def list_focus_areas() -> dict[str, Any]:
    """List the priority areas currently loaded PRIMARY (with fetch stats and
    whether each is served by a dedicated fetch or the degraded snapshot
    fallback)."""
    return await _get("/api/intel/aois")


@mcp.tool()
async def data_sources() -> dict[str, Any]:
    """Which feeds are always-on vs key-gated, and the configured Ollama
    host/model. Use to explain coverage gaps (e.g. fires need a FIRMS key)."""
    return await _get("/api/intel/sources")


# ── 2026-07-14 data-layers wave: 12 keyless feeds ────────────────────────────
# Each is a GeoJSON FeatureCollection whose Feature ids are `<kind>:<rawid>`, so
# an agent can pivot from any hit to /api/entity/<id> and /api/correlations/<id>.


@mcp.tool()
async def disaster_alerts(detail: str = "short") -> dict[str, Any]:
    """GDACS severity-scored global disasters (earthquake, cyclone, flood, volcano,
    drought, wildfire) from gdacs.org. Returns a GeoJSON FeatureCollection of
    Points; properties: event_type, alert (green|orange|red by modelled impact),
    name, country, from, to, severity, url. Cached 10 min; read-only, keyless.

    Use to see what natural hazards are active worldwide and how serious GDACS
    rates them. For aviation weather or other hazard feeds, set MCP_TOOLSET=full.

    Args:
        detail: 'short' (default) keeps the first 5 events with `features_total`;
            'long' returns all."""
    return shape(await _get("/api/hazards/gdacs"), detail)


@mcp.tool()
async def fire_perimeters(detail: str = "short") -> dict[str, Any]:
    """Active wildfire burn-area polygons (NIFC/WFIGS) — the AREA behind FIRMS
    hotspot points, with incident name + size in acres."""
    return shape(await _get("/api/hazards/fire-perimeters"), detail)


@mcp.tool()
async def tropical_cyclones(detail: str = "short") -> dict[str, Any]:
    """Active tropical cyclones (NHC) with center fix, classification, intensity
    and pressure."""
    return shape(await _get("/api/hazards/cyclones"), detail)


@mcp.tool()
async def volcanoes(detail: str = "short") -> dict[str, Any]:
    """Smithsonian GVP Holocene volcanoes — location, type, elevation, last
    eruption year."""
    return shape(await _get("/api/hazards/volcanoes"), detail)


@mcp.tool()
async def radiation(detail: str = "short") -> dict[str, Any]:
    """Most recent Safecast crowd-sourced radiation measurements worldwide (newest
    1000 by capture time). Returns a GeoJSON FeatureCollection of Points;
    properties: value, unit (as reported), captured_at,
    device. Cached 10 min; read-only, keyless.
    Coverage is wherever volunteers measure, so absence is not "no radiation".
    For Ukrainian monitoring stations use
    deepstate_radiation_stations.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/hazards/radiation"), detail)


@mcp.tool()
async def relief_disasters(detail: str = "short") -> dict[str, Any]:
    """ReliefWeb current humanitarian disasters, placed at the affected country's
    location. Returns a GeoJSON FeatureCollection; properties: name, status,
    disaster_type, country, date (created). Cached 15 min; read-only.
    CAVEAT from the route: the ReliefWeb v1 API it calls is decommissioned
    upstream, so unless an approved appname is configured this returns an empty
    collection with degraded=true and a note, not "no disasters".
    Alternatives: disaster_alerts (GDACS, global, severity-scored) and
    fema_disasters (US declarations).
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/hazards/reliefweb"), detail)


@mcp.tool()
async def air_quality(detail: str = "short") -> dict[str, Any]:
    """Air quality (US AQI + PM2.5/PM10) sampled across major world cities —
    a proxy for industrial activity, smoke drift, and chemical release."""
    return shape(await _get("/api/env/air-quality"), detail)


@mcp.tool()
async def marine_buoys(detail: str = "short") -> dict[str, Any]:
    """Latest NOAA NDBC buoy and coastal-station observations. Returns a GeoJSON
    FeatureCollection of Points; properties: station, wave_height_m,
    wind_speed_ms, wind_dir_deg, pressure_hpa, air_temp_c, water_temp_c (null
    where the station reports "MM"). Cached 15 min; read-only, keyless.
    Use for sea state and weather at sea. For ships use query_vessels; for
    strait congestion maritime_chokepoints; for upper-air balloons
    weather_sondes.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/maritime/buoys"), detail)


@mcp.tool()
async def maritime_chokepoints(detail: str = "short") -> dict[str, Any]:
    """Live vessel congestion at named straits (Hormuz, Suez, Bab-el-Mandeb,
    Bosphorus, Malacca, Panama, Gibraltar, Dover, Danish Straits, Taiwan Strait,
    ...), derived in-process from the live AIS union with no extra upstream. Returns
    a GeoJSON FeatureCollection of Points at each strait's centre; properties:
    name, vessels (count in the strait box), stationary (speed under 1 kn),
    congestion (normal < 25 <= elevated < 60 <= high vessels). Cached 60 s;
    read-only. Counts are only as good as AIS coverage there.

    Use for current congestion. For a verdict against this deployment's own history
    ("is the strait moving traffic?") use answer; for individual ships use
    query_vessels.

    Args:
        detail: 'short' (default) keeps the first 5 features with `features_total`;
            'long' returns every strait."""
    return shape(await _get("/api/maritime/chokepoints"), detail)


@mcp.tool()
async def space_weather(detail: str = "short") -> dict[str, Any]:
    """SWPC space weather — solar X-ray flares, active alerts, and the auroral
    oval. The causal layer under GPS/HF degradation."""
    return shape(await _get("/api/weather/swpc/space"), detail)


@mcp.tool()
async def power_plants(detail: str = "short") -> dict[str, Any]:
    """WRI global power plants (≥200 MW) — name, fuel, capacity, country. Static
    energy-infra targets to correlate strikes/outages against."""
    return shape(await _get("/api/infra/powerplants"), detail)


@mcp.tool()
async def aviation_sigmet(detail: str = "short") -> dict[str, Any]:
    """Active AIRMET/SIGMET hazard polygons from aviationweather.gov (turbulence,
    icing, IFR, volcanic ash, convective). Returns a GeoJSON FeatureCollection of
    Polygon features; properties: hazard, severity, advisory_type, from, to
    (validity window as published). Multi-polygon advisories are split into one
    feature per ring. Cached 10 min; read-only, keyless.
    Use to see what weather constrains flying in an area; for airport ground
    stops/delays use nas_status.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/aviation/sigmet"), detail)


# ── 2026-07-21 context+markets wave ──────────────────────────────────────────


@mcp.tool()
async def travel_advisories(detail: str = "short") -> dict[str, Any]:
    """Government travel advisories pooled from three official feeds: US State
    Dept, UK FCDO and Australia Smartraveller. Returns {items[], sources[],
    unavailable}; one item per country PER SOURCE (not merged) with country, iso3
    (null if unmatched), level (integer 1-4: 4 = do not travel), source, title,
    link, updated_utc. unavailable=true only if all three feeds failed. Cached
    30 min; read-only, keyless.
    Take the max level across items for a country's worst rating. Advisory
    levels are government judgments, not measured risk; compare displacement and
    climate_anomalies for other country context.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/advisories"), detail)


@mcp.tool()
async def displacement(detail: str = "short") -> dict[str, Any]:
    """UN OCHA HAPI country-level IDP and refugee figures, latest reporting
    period per country."""
    return shape(await _get("/api/displacement"), detail)


@mcp.tool()
async def nas_status(detail: str = "short") -> dict[str, Any]:
    """FAA National Airspace System ground stops, ground delays, arrival/
    departure delays, and airport closures, as points at the affected airport."""
    return shape(await _get("/api/airspace/nas-status"), detail)


@mcp.tool()
async def climate_anomalies(detail: str = "short") -> dict[str, Any]:
    """Temperature and precipitation anomalies over conflict-dense countries, from
    the Open-Meteo ERA5 archive. Returns a GeoJSON FeatureCollection of country
    centroid Points (top 25 countries by armed-conflict events in the last 72 h,
    or a static chronic-conflict list when that feed is thin/down, flagged by
    `degraded`). Properties: iso3, anomaly_c (last 30 days mean temp minus the
    mean of the same window in each of the previous 5 years), precip_pct_of_normal
    (null when the baseline total is 0), window_days, baseline. Cached 12 h;
    read-only, keyless.
    Use as context for unrest, crop or displacement questions; it is not a
    weather forecast (see space_weather, aviation_sigmet for other hazards).
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/climate/anomalies"), detail)


@mcp.tool()
async def markets_snapshot(detail: str = "short") -> dict[str, Any]:
    """Batched keyless market quote snapshot: indices, commodities, fx, crypto."""
    return shape(await _get("/api/markets/snapshot"), detail)


@mcp.tool()
async def market_stress(detail: str = "short") -> dict[str, Any]:
    """Composite 0-100 market-stress score (higher = more stress) with its parts.
    Returns {score, components[], degraded, asof_utc}; each component has key,
    value, normalized, weight, inputs. Components: equity_drawdown (S&P 500 vs
    30-day high), vix_level, gold_move and oil_move (5-day %), usd_flight (EUR
    and JPY crosses), btc_drawdown. Weights are renormalized over the components
    that could be fetched; degraded=true means some are missing. If every source
    is down it returns score 0 with degraded=true, which is NO SIGNAL, not calm.
    Sources are keyless (Stooq/FRED/CoinGecko); read-only.
    For the raw quotes behind it use markets_snapshot.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/markets/stress"), detail)


# ── 2026-07-24 REST-parity wave: eq geo-filter, history, watch rules ────────
# These three capabilities (geo-filtered /api/eq, identity-scoped
# /api/history/track, per-identity watch-rule CRUD) shipped REST-only in the
# prior wave with no MCP wrapper — an MCP-restricted agent had no way to reach
# them. Thin wrappers only; the routes already do the validation.


@mcp.tool()
async def quakes_near(
    lat: float, lon: float, radius_km: float, range: str = "day", detail: str = "short"
) -> dict[str, Any]:
    """Earthquakes (USGS) within radius_km of a point (GET /api/eq).

    lat, lon, and radius_km must ALL be given together — the route 422s on a
    partial set rather than silently falling back to the unfiltered global
    feed (agent-safe: pass all three or none). range is 'hour'|'day'
    (default)|'week'|'month'. For a severity-scored global disaster view
    instead, use disaster_alerts()."""
    data = await _get(
        "/api/eq", {"lat": lat, "lon": lon, "radius_km": radius_km, "range": range}
    )
    return shape(data, detail)


@mcp.tool()
async def track_history(
    id: str,
    from_ts: float | None = None,
    to_ts: float | None = None,
    detail: str = "short",
) -> dict[str, Any]:
    """Archived position track for ONE aircraft or vessel over a time window
    (where was this tail/MMSI). Read-only, from the owned position archive, so it
    reaches past the live store. Returns {tracks: [at most one track]} with up to
    5000 positions; empty when the archive has nothing for that id and window.

    Use for a known identity over time. For the live pattern-of-life assessment of
    one entity use aircraft_dossier or vessel_dossier; for everything that moved in
    a box use history_diff.

    Args:
        id: 'aircraft:<icao24hex>' or 'vessel:<mmsi>', or a bare id whose shape is
            unambiguous (6-char ICAO24 hex or 9-digit MMSI); anything else returns a
            422 explaining to add the 'kind:' prefix.
        from_ts, to_ts: window bounds as unix epoch seconds. Defaults: to_ts = now,
            from_ts = now minus one hour.
        detail: 'short' (default) trims long arrays to a digest; 'long' returns the
            full track."""
    data = await _get("/api/history/track", {"id": id, "from_ts": from_ts, "to_ts": to_ts})
    return shape(data, detail)


@mcp.tool()
async def create_watch_rule(
    label: str,
    lat: float | None = None,
    lon: float | None = None,
    radius_nm: float | None = None,
    kinds: list[str] | None = None,
    min_severity: int = 1,
    channel: str = "inapp",
    sink_url: str | None = None,
    enabled: bool = True,
    icao24: str | None = None,
    mmsi: str | None = None,
    callsign: str | None = None,
) -> dict[str, Any]:
    """Create a standing watch rule that the background evaluator checks
    continuously. WRITES: persists a rule for the calling identity and returns it
    (with its id). Use list_watch_rules to avoid duplicates and delete_watch_rule to
    remove one; for a one-off check use anomalies or whats_changed instead.

    A rule needs a gate: either an identity pin (icao24, mmsi or callsign: follows
    that one entity globally, no AOI needed) or a complete AOI (lat and lon, with
    radius_nm defaulting to 50). The route validates and returns 400/422 on a bad
    gate, channel, sink_url or kind; this wrapper passes the error through.

    Args:
        label: rule name, 1-120 chars.
        lat, lon: AOI centre in degrees (lat -90..90, lon -180..180).
        radius_nm: AOI radius in nautical miles (> 0, up to 5000; default 50).
        kinds: signal kinds that fire it: jamming, dark_vessel, military_air,
            military_vessel, incident, quake, fire, ais_gap, rendezvous, loiter.
            Omit for all.
        min_severity: minimum severity to fire, 1-5 (default 1).
        channel: 'inapp' (default), 'discord', 'webhook' or 'ntfy'. The last three
            require sink_url.
        sink_url: delivery URL for discord/webhook/ntfy (ntfy: must end in a topic,
            e.g. https://ntfy.sh/my-topic). Must be a PUBLIC host; loopback, private
            and link-local addresses are refused with 422.
        enabled: whether the rule is active (default true).
        icao24, mmsi, callsign: identity pins (<=32 chars, stored lower-case)."""
    body = {
        "label": label,
        "lat": lat,
        "lon": lon,
        "radius_nm": radius_nm,
        "kinds": kinds,
        "min_severity": min_severity,
        "channel": channel,
        "sink_url": sink_url,
        "enabled": enabled,
        "icao24": icao24,
        "mmsi": mmsi,
        "callsign": callsign,
    }
    return await _post("/api/alerts/rules", body)


@mcp.tool()
async def list_watch_rules(detail: str = "short") -> dict[str, Any]:
    """List your standing watch rules. Read-only; returns {"result": [rule, ...]}
    scoped to the calling identity. Each rule has id, label, lat, lon, radius_nm,
    kinds, min_severity, channel, sink_url, enabled, icao24, mmsi, callsign,
    created_at.

    Call before create_watch_rule (avoid duplicates) and to get the rule id that
    delete_watch_rule needs. This lists configuration, not firings or alerts.

    Args:
        detail: 'short' (default) keeps the first 5 rules with a `result_total`
            count; 'long' returns every rule."""
    return shape(await _get("/api/alerts/rules"), detail)


@mcp.tool()
async def delete_watch_rule(rule_id: str) -> dict[str, Any]:
    """Delete one standing watch rule by id. WRITES and is irreversible: the rule
    is removed and cannot be restored (recreate it with
    create_watch_rule). Returns {"ok": true} on success, or an error such as
    {"error": "backend_<status>"} when the backend rejects it.

    Get ids from list_watch_rules. There is no update tool: to change a rule,
    delete it and create a new one.

    Args:
        rule_id: the rule's id string exactly as returned by list_watch_rules."""
    return await _delete(f"/api/alerts/rules/{quote(rule_id, safe='')}")


# ── governed write-back: propose, then a human approves ──────────────────────
# The ONLY write path an agent gets. Nothing here dispatches an action: an
# agent proposes, the operator approves in the console, and approval executes
# through the same audited `dispatch` a direct POST /api/actions/{name} takes.
# Every call through this server is already audited at one seam
# (`_audited_call_tool`, argument NAMES only), so a proposal that is never
# approved still leaves a record that it was made.


@mcp.tool()
async def propose_action(
    name: str,
    params: dict[str, Any] | None = None,
    confidence: float = 0.0,
) -> dict[str, Any]:
    """Queue a governed action for the operator to approve. This does NOT run the
    action: it only writes a pending proposal (expires after 15 minutes) that the
    operator approves or rejects in the console; approval is not available from
    this toolset (set MCP_TOOLSET=full for the approve/reject tools). Returns
    {id, name, operator_only}. Use list_proposals to see what is pending.

    Args:
        name: a registered action: flag_entity (params target_id, note, severity
            1-5), promote_incident (target_id, title, note), nominate_target
            (target_id, priority 1-5, note), add_watch (target_id, label, lat, lon,
            radius_nm, kinds, min_severity), or writeback.
        params: that action's own param object. Validated now, so a malformed
            proposal is rejected immediately rather than at approval time.
        confidence: your own confidence in the proposal, 0-1 (default 0); recorded
            with it.

    `writeback` sends a record OUT to a system the operator runs (an allow-listed
    HTTP endpoint or a Foundry sql connection) and is operator-only: send
    `dry_run: true` first, which validates the target and the SSRF policy without
    sending anything.

    Multi-user (Supabase) deployments: this server uses an internal token that is
    never a user, so propose_action and list_proposals answer 401 by design; they
    are for the single-operator box."""
    return await _post(
        "/api/actions/proposals",
        {"name": name, "params": params or {}, "confidence": confidence},
    )


@mcp.tool()
async def list_proposals() -> dict[str, Any]:
    """List pending action proposals awaiting operator approval, oldest first.
    Read-only. Returns {"result": [proposal, ...]} where each has id, name, params,
    confidence and created time; proposals older than 15 minutes are not shown.

    Use after propose_action to check whether it is still pending. It does not show
    approved, rejected or expired proposals. On multi-user deployments it answers 401
    by design, see propose_action."""
    return await _get("/api/actions/proposals")


@mcp.tool()
async def approve_proposal(proposal_id: str) -> dict[str, Any]:
    """Approve and EXECUTE a queued proposal
    (POST /api/actions/proposals/{id}/approve).

    Only call this when the operator has told you to. The receipt carries the
    audit row the execution wrote. 404 for an unknown or expired proposal
    (the queue has a 15-minute TTL); 403 when the action is operator-only and
    the caller is not the operator; 401 on a multi-user deployment by design —
    see propose_action."""
    return await _post(
        f"/api/actions/proposals/{quote(proposal_id, safe='')}/approve", {}
    )


@mcp.tool()
async def reject_proposal(proposal_id: str) -> dict[str, Any]:
    """Drop a queued proposal without executing it
    (POST /api/actions/proposals/{id}/reject). 401 on a multi-user deployment
    by design — see propose_action."""
    return await _post(
        f"/api/actions/proposals/{quote(proposal_id, safe='')}/reject", {}
    )


# ── deep analysis (DeepSeek reasoner, Ollama fallback) ────────────────────────

_SYS_PROMPT = (
    "You are a GEOINT analyst working a live open-source intelligence console. "
    "You are given distilled JSON from live ADS-B (aircraft), AIS (vessels), a "
    "GPS-jamming layer (ADS-B NACp/NIC, GPSJam method), and a cross-domain "
    "fusion engine whose `incident_brief` already chains co-located signals into "
    "ranked, cited INCIDENTS — lead your analysis from those incidents, then use "
    "the raw situation/area data to corroborate or challenge them. "
    "Reason ONLY over the provided JSON. Cite concrete numbers and IDs. Flag: "
    "GPS jamming/spoofing footprints, emergency squawks (7500 hijack / 7600 "
    "radio-fail / 7700 general), dark vessels, abnormal traffic density, and "
    "military activity. Be concise and structured: (1) ASSESSMENT (2 lines), "
    "(2) KEY FINDINGS (bullets with numbers), (3) RECOMMENDED FOLLOW-UP "
    "queries. If the data is thin, say so plainly — do not invent."
)


@mcp.tool()
async def deep_analyze(
    question: str,
    lat: float | None = None,
    lon: float | None = None,
    radius_nm: float = 250.0,
    model: str | None = None,
    tier: str = "reason",
) -> dict[str, Any]:
    """Have a reasoning model judge the live intel and return only its conclusion.

    Gathers the global situation plus an intel brief (and, when lat+lon are given, a
    focus_area bundle, which REGISTERS that area for priority refresh), then sends
    that JSON to the first LLM that answers: MiniMax-M3 via NVIDIA NIM when
    MINIMAX_API_KEY or NVIDIA_API_KEY is set (reason tier only), then DeepSeek when
    its key is set, then the local engine (Ollama, llama.cpp or vLLM). The local
    engine goes first when local mode is on. With a cloud key set, the gathered intel
    leaves the box to that provider. Slow and costly: waits up to 90 s (reason) or
    60 s (fast). Returns
    {analysis, model, backend, focused_on, data_summary}; if no LLM is reachable,
    analysis is null and the gathered structured data comes back in `data` instead.

    Use after intel_brief has surfaced something worth judging, not as a first call;
    for plain data use the other tools, which are read-only and fast.

    Args:
        question: what to analyse, e.g. "Is there coordinated GPS jamming near the
            Baltic, and which aircraft are affected?".
        lat, lon: optional focus centre in degrees (both or neither); omit for global.
        radius_nm: focus radius in nautical miles (default 250).
        model: local model name, used only on the local fallback.
        tier: 'reason' (default: MiniMax-M3 or deepseek-reasoner, judgement) or
            'fast' (skips MiniMax; deepseek-chat, quicker and shallower)."""
    import json as _json

    from app import llm  # noqa: PLC0415

    # 1) gather context. Pull detail='long' internally — the reasoner runs
    #    off-context with its own large window, so it should judge the FULL fused
    #    picture, not the token-frugal digest the agent-facing default returns.
    context: dict[str, Any] = {
        "question": question,
        "situation": await get_situation(detail="long"),
    }
    context["incident_brief"] = await intel_brief(
        lat=lat, lon=lon, radius_nm=radius_nm,
        window_hours=12.0 if lat is None else 6.0,
        detail="long",
    )
    if lat is not None and lon is not None:
        context["focus_area"] = await focus_area(lat, lon, radius_nm, detail="long")

    # 2) reason off-context (DeepSeek → Ollama → raw data). Cap the wait so a
    #    slow upstream can't hang the tool for the 180 s default — the fast tier
    #    should answer well under 60 s, the deeper reason tier under 90 s.
    timeout_s = 60.0 if (tier or "").lower() == "fast" else 90.0
    res = await llm.complete(
        _SYS_PROMPT,
        f"QUESTION: {question}\n\nLIVE INTEL JSON:\n"
        + _json.dumps(context, separators=(",", ":"))[:60000],
        tier=tier,
        temperature=0.2,
        max_tokens=2048,
        timeout_s=timeout_s,
        ollama_model=model or "",
    )
    if not res.ok:
        return {
            "analysis": None,
            "model": res.model,
            "backend": res.backend,
            "note": f"No LLM backend reachable ({res.error}). Returning structured "
            "intel for you to analyse directly. Configure DEEPSEEK_API_KEY / the "
            "opencode DeepSeek key, or `ollama pull qwen2.5:3b`.",
            "data": context,
        }

    return {
        "analysis": res.text,
        "model": res.model,
        "backend": res.backend,
        "focused_on": (
            {"lat": lat, "lon": lon, "radius_nm": radius_nm} if lat is not None else "global"
        ),
        "data_summary": {
            "aircraft_total": context["situation"].get("aircraft", {}).get("total"),
            "jamming_high": context["situation"].get("gps_jamming", {}).get("high"),
        },
    }


# ── news intelligence (debias / fact-check) ──────────────────────────────────


@mcp.tool()
async def news_analysis() -> dict[str, Any]:
    """Cross-source, debiased world-news intelligence.

    Scrapes ~12 outlets (BBC, Reuters, AP, Al Jazeera, Guardian, CNN, Fox, …),
    then a reasoning model strips bias/propaganda and separates VERIFIED FACTS
    (corroborated by ≥2 independent outlets) from ATTRIBUTED CLAIMS and
    rhetoric. A leader promising "the war will end soon" is flagged as rhetoric,
    never reported as fact. Returns events with neutral_summary, verified_facts,
    attributed_claims, bias_flags, propaganda_techniques, rhetoric_flags and a
    confidence. May take ~30s when the cache is cold (it reasons over the feed).
    """
    return await _get("/api/news/analysis")


@mcp.tool()
async def fact_check(claim: str) -> dict[str, Any]:
    """Adjudicate one free-text claim against current world-news headlines.

    Returns ``{verdict: true|false|misleading|unverified, reasoning,
    supporting_sources, confidence}``. Use it to sanity-check a statement before
    treating it as fact.
    """
    return await _get("/api/news/factcheck", {"claim": claim})


@mcp.tool()
async def news_brief(detail: str = "short") -> dict[str, Any]:
    """Latest assembled morning brief: top story per category plus a short
    synthesis paragraph tying the leads together. Built on a ~20h cadence by
    the background news refresher, not on-demand — use ``news_analysis`` or
    the edition route for the freshest per-story detail.
    """
    return shape(await _get("/api/news/brief"), detail)


@mcp.tool()
async def aoi_imagery(
    before: str,
    after: str,
    lat: float | None = None,
    lon: float | None = None,
    radius_km: float = 5.0,
    min_lon: float | None = None,
    min_lat: float | None = None,
    max_lon: float | None = None,
    max_lat: float | None = None,
    window_days: int = 30,
) -> dict[str, Any]:
    """Building imagery for a location at two dates — set time + place directly.

    Give a location (lat/lon + radius_km, OR an explicit min/max bbox) and a
    before + after date (YYYY-MM-DD). Returns what imagery is available for each
    date WITHOUT downloading: Maxar Open Data VHR (~0.3-0.5 m, event-gated — only
    where a disaster/conflict event covers the AOI) and Sentinel (10 m, global,
    any date). `best_source` says which to use. Reconstruction downloads the
    scenes to a temp dir on demand and discards them — nothing is stored.

    Args:
        before, after: dates as YYYY-MM-DD.
        lat, lon, radius_km: centre + radius (km) of the AOI.
        min_lon/min_lat/max_lon/max_lat: explicit bbox (overrides lat/lon).
        window_days: ± days around each date to search Maxar (events are sparse).
    """
    params: dict[str, Any] = {
        "before": before,
        "after": after,
        "radius_km": radius_km,
        "window_days": window_days,
    }
    if None not in (min_lon, min_lat, max_lon, max_lat):
        params.update(min_lon=min_lon, min_lat=min_lat, max_lon=max_lon, max_lat=max_lat)
    else:
        params.update(lat=lat, lon=lon)
    return await _get("/api/imagery/aoi", params)


# ── entrypoint ─────────────────────────────────────────────────────────────────


@mcp.tool()
async def answer(question_id: str = "") -> dict[str, Any]:
    """Named questions answered with a VERDICT instead of data to interpret.

    Read-only. Each answer has id, question, verdict (open | reduced | closed |
    unknown), threshold (the rule in words), as_of, data_lag_s, confidence, detail,
    inputs and `stale`. Registered questions are aircraft-coverage plus one
    traffic-flow question per maritime chokepoint. Counts come from this
    deployment's own recorded history, so they describe what it can see.

    Relay two contracts verbatim: `unknown` is a real answer and `detail` says why;
    and data_lag_s null means NO EVIDENCE WAS OBSERVED, never "fresh". Always report
    `stale` next to a verdict. For live vessel counts per strait use
    maritime_chokepoints; for a raw situation use get_situation.

    Args:
        question_id: id of one question (take it from the list call). Omit to list
            every registered question with its current verdict; an unknown id returns
            a 404 error."""
    if question_id:
        return await _get(f"/api/answers/{question_id}")
    return await _get("/api/answers")


@mcp.tool()
async def contact_provenance() -> dict[str, Any]:
    """Which sources are seeing the sky right now, and how much they agree.

    Per tier: how many contacts it reported and how many ONLY it reported, plus
    the share of contacts with two or more independent observers and the
    confidence rule in force.

    The exclusive count is the column that matters. Crowd-sourced ADS-B accepts
    whatever is uploaded to it, so a contact only one tier can see is not
    corroborated, and a tier contributing thousands of exclusive contacts is
    either unique coverage or an unverifiable claim. Say which when you report
    it, and never present an uncorroborated contact as confirmed."""
    return await _get("/api/status/provenance")


@mcp.tool()
async def history_diff(
    lamin: float,
    lomin: float,
    lamax: float,
    lomax: float,
    at_a: float,
    at_b: float | None = None,
    window_sec: int = 600,
    kind: str | None = None,
) -> dict[str, Any]:
    """What changed inside a lat/lon box between two moments in the archived
    position history: which aircraft/vessels ARRIVED, DEPARTED or STAYED.
    Read-only; answers from the owned position archive, so any still-retained past
    window works, not only the present. Returns {bbox, kind, window_a, window_b,
    counts {a, b, arrived, departed, stayed}, arrived[], departed[], stayed[],
    recorded}; rows are {id, t, lon, lat}, newest first, at most 500 per list.

    `recorded: false` means the archive held nothing for that box and window, which
    is NOT the same as "nothing changed"; never report it as a quiet period. For one
    entity's own path use track_history; for the live picture use intel_brief.

    Args:
        lamin, lamax: south and north bounds, degrees (-90..90).
        lomin, lomax: west and east bounds, degrees (-180..180).
        at_a: centre of the earlier window, unix epoch seconds.
        at_b: centre of the later window, epoch seconds (default: now).
        window_sec: half-width of each window in seconds (default 600, 60-86400);
            positions are samples, so a single instant mostly answers "nobody".
        kind: 'aircraft' or 'vessel'; omit for both."""
    params: dict[str, Any] = {
        "lamin": lamin,
        "lomin": lomin,
        "lamax": lamax,
        "lomax": lomax,
        "at_a": at_a,
        "window_sec": window_sec,
    }
    if at_b is not None:
        params["at_b"] = at_b
    if kind:
        params["kind"] = kind
    return await _get("/api/history/diff", params)


@mcp.tool()
async def system_doctor() -> dict[str, Any]:
    """Report what is configured, what is missing, and the exact KEY=value line that
    fixes it. Read-only; reports only whether each setting is populated, never its
    value. Returns {as_of, required_missing (always 0), optional_not_configured,
    configured[], problems[]}; each problem has capability, state, detail (what you
    lose) and fix.

    Use when a layer looks empty, before concluding the world is quiet: a blank
    layer is far more often an unconfigured optional source than no activity. Every
    capability listed is optional (the console runs keyless), so a long `problems`
    list is not a fault list; never report a missing optional key as a defect."""
    return await _get("/api/status/doctor")


# ── 2026-08-06 mega-ledger wave ────────────────────────────────────────────


@mcp.tool()
async def ukraine_alerts(detail: str = "short") -> dict[str, Any]:
    """Current air-raid alert status per Ukrainian region (25: oblasts plus Kyiv city) from
    alerts.com.ua. Returns a GeoJSON FeatureCollection of Points at fixed oblast
    centroids (not alert polygons); properties: name (Ukrainian), alert (bool,
    true = alert active), changed (timestamp of last change when given). Cached
    30 s; read-only, keyless.
    Use for live warning status. For front-line events use deepstate_war_news,
    for fire hotspots deepstate_firms.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/alerts/ukraine"), detail)


@mcp.tool()
async def deepstate_firms(detail: str = "short") -> dict[str, Any]:
    """Fire hotspots inside the Ukrainian theater from DeepStateMap's FIRMS
    relay (deepstatemap.live). Returns a GeoJSON FeatureCollection of Points;
    properties: kind='ds_fire', updated_at, weight (third value of the upstream
    [lat, lon, weight] triple). Cached 10 min; read-only, keyless.
    Use for burn/strike signatures in Ukraine specifically. For US wildfire burn
    AREAS use fire_perimeters; for Ukraine radiation sensors use
    deepstate_radiation_stations.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/conflict/deepstate-firms"), detail)


@mcp.tool()
async def deepstate_radiation_stations(detail: str = "short") -> dict[str, Any]:
    """Radiation monitoring stations in Ukraine from DeepStateMap
    (deepstatemap.live). Returns a GeoJSON FeatureCollection of Points;
    properties: name, value (the reading), unit (defaults to uSv/h when the
    upstream omits it), updated. Cached 10 min; read-only, keyless.
    Use for sensor readings near Ukrainian nuclear sites/front lines. For global
    crowd-sourced Safecast measurements use radiation instead.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/conflict/deepstate-radiation"), detail)


@mcp.tool()
async def radio_reports(minutes: int = 10, detail: str = "short") -> dict[str, Any]:
    """Amateur-radio reception reports from PSKReporter, plotted at the transmitter.

    Each feature is an emitter that an independent receiving station decoded in
    the last `minutes`, carrying callsign, Maidenhead grid, band, mode and SNR.
    Positions are grid-square CENTRES, so read properties.precision_km before
    treating one as a location.
    """
    return shape(
        await _get("/api/sigint/pskreporter", {"minutes": minutes}), detail
    )


@mcp.tool()
async def deepstate_war_news(detail: str = "short") -> dict[str, Any]:
    """Geolocated war-news entries from the DeepStateMap public history feed,
    newest first (up to 200). Each Point's location is the map pin embedded in the
    entry's description link; entries without one are dropped. Properties:
    title (markup stripped, <=300 chars), date, when, source='DeepStateMap'.
    Cached 10 min; read-only, keyless.
    Use for front-line events in Ukraine; for article-level news search across
    the world use gdelt_articles, for assembled stories news_brief.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/conflict/deepstate-news"), detail)


@mcp.tool()
async def satnogs_observations(detail: str = "short") -> dict[str, Any]:
    """The 50 most recent SatNOGS Network satellite observations. Returns a GeoJSON
    FeatureCollection whose Points sit at the RECEIVING STATION, not the
    satellite; properties: norad_cat_id, satellite, station, status, start, end,
    frequency (downlink low), mode. Cached 5 min; read-only, keyless.
    Use for recent decoded passes; stations alone are satnogs_ground_stations,
    per-satellite frequencies are satnogs_transmitters, LoRa packets are
    tinygs_packets.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/space/satnogs/observations"), detail)


@mcp.tool()
async def satnogs_ground_stations(detail: str = "short") -> dict[str, Any]:
    """Active SatNOGS Network ground stations (amateur satellite receivers; the
    upstream is queried with status=2). Returns a GeoJSON FeatureCollection of Points; properties:
    name, altitude, min_horizon, observations (count), status. Cached 1 h;
    read-only, keyless.
    Use for WHERE receivers are. For what they recently heard use
    satnogs_observations; for which satellite frequencies exist use
    satnogs_transmitters; for HF receivers use kiwisdr_stations.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/space/satnogs/stations"), detail)


@mcp.tool()
async def satnogs_transmitters(satellite: int = 0, detail: str = "short") -> dict[str, Any]:
    """Known satellite transmitter frequencies from the SatNOGS database.
    Pass a NORAD catalog ID to filter to one satellite."""
    params: dict[str, Any] = {}
    if satellite:
        params["satellite"] = satellite
    return shape(await _get("/api/space/satnogs/transmitters", params), detail)


@mcp.tool()
async def weather_sondes(detail: str = "short") -> dict[str, Any]:
    """Live radiosonde (weather balloon) positions worldwide from SondeHub.
    Returns a GeoJSON FeatureCollection of Points; properties: type,
    frequency, alt, temp, humidity, pressure, vel_v (vertical velocity), heading,
    datetime. Cached 2 min; read-only, keyless.
    Use for balloon flights and upper-air readings; sea-surface readings are
    marine_buoys, solar/geomagnetic conditions are space_weather.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/space/sondes"), detail)


@mcp.tool()
async def cisa_kev(detail: str = "short") -> dict[str, Any]:
    """CISA Known Exploited Vulnerabilities catalog (CVEs confirmed exploited in the
    wild). Returns {title, count, catalog_version, date_released,
    vulnerabilities[<=500]}; each entry has cve, vendor, product, name,
    date_added, due_date (federal remediation deadline), action, ransomware
    (known ransomware use). Pulled from cisa.gov, cached 1 h; read-only, keyless.
    Use for "what is being exploited"; for the exposed services of one IP use
    shodan_ip.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/cyber/kev"), detail)


@mcp.tool()
async def shodan_ip(ip: str) -> dict[str, Any]:
    """Shodan InternetDB lookup for one IPv4 address — ports, vulns, hostnames.
    NO API key needed."""
    return await _get(f"/api/cyber/shodan/{ip}")


@mcp.tool()
async def fema_disasters(detail: str = "short") -> dict[str, Any]:
    """Recent FEMA disaster declarations (OpenFEMA), newest first, latest 100.
    Returns a GeoJSON FeatureCollection of Points placed at the STATE/territory
    centroid, not the incident site. Properties: name (declaration title), state,
    type (incident type), declaration_type, date. Cached 1 h; read-only, keyless.
    US only. For global humanitarian disasters use relief_disasters, for
    severity-scored global events (quake/cyclone/flood) use disaster_alerts.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/alerts/fema"), detail)


@mcp.tool()
async def spc_storm_reports(detail: str = "short") -> dict[str, Any]:
    """Today's NOAA Storm Prediction Center local storm reports (tornado, wind,
    hail) from spc.noaa.gov today.csv. Returns a GeoJSON FeatureCollection of
    Points; properties: time (as published), event (the raw F-scale/speed/size
    column; the tornado/wind/hail category is not a separate field), location,
    county, state. Cached 10 min; read-only, keyless. US only, today's file only.
    For official warnings and delays use nas_status (aviation) and disaster_alerts
    (global).
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/alerts/spc-storms"), detail)


@mcp.tool()
async def osm_military_objects(bbox: str, detail: str = "short") -> dict[str, Any]:
    """Military-tagged OpenStreetMap objects inside a bounding box (Overpass
    query for any `military=*` tag, nodes/ways/relations). Returns a GeoJSON
    FeatureCollection of Points (ways/relations at their centre); properties:
    name, military (tag value, e.g. airfield, barracks), landuse, operator,
    osm_type. Cached 24 h per bbox; read-only, keyless; the Overpass query has a
    25 s timeout.
    bbox: REQUIRED string 'lon_min,lat_min,lon_max,lat_max' (west,south,east,
    north in degrees, NOT south-first); an empty value gives an empty
    collection and an invalid/inverted box a backend_400 error. Keep boxes small.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/osm/military", {"bbox": bbox}), detail)


@mcp.tool()
async def mineral_sites(
    bbox: str = "", commodity: str = "", detail: str = "short",
) -> dict[str, Any]:
    """USGS MRDS mineral deposit sites inside a bbox.

    bbox is REQUIRED for data (lon_min,lat_min,lon_max,lat_max): the whole
    catalogue is ~300k sites, so with no viewport this answers an empty
    collection. `commodity` matches the MRDS CODE ("CU", "AU"), not a name.
    """
    params: dict[str, Any] = {}
    if bbox:
        params["bbox"] = bbox
    if commodity:
        params["commodity"] = commodity
    return shape(await _get("/api/infra/mines", params), detail)


@mcp.tool()
async def gleif_lookup(q: str) -> dict[str, Any]:
    """Look up a legal entity in the GLEIF LEI register by name (fulltext filter).
    Returns {count, results[<=20]}, each {lei, name, jurisdiction, status,
    category, registration}. Cached 1 h; read-only, keyless.
    q: company name, max 200 chars. Gives corporate identity and
    registration status only, not ownership or sanctions data. For court
    records on a party use courtlistener_search."""
    return await _get("/api/legal/gleif", {"q": q})


@mcp.tool()
async def courtlistener_search(q: str) -> dict[str, Any]:
    """Full-text search of US court opinions on CourtListener.
    Returns {count (upstream total), results[<=50]}, each {id, case_name, court,
    date_filed, snippet (<=300 chars), absolute_url}. On upstream failure returns
    an empty list with degraded=true and a note. Cached 1 h; read-only, keyless.
    q: search text, max 200 chars. Opinions only (not dockets or filings). For
    company identity and registration use gleif_lookup."""
    return await _get("/api/legal/courtlistener", {"q": q})


@mcp.tool()
async def unhcr_refugees(year: int = 2024) -> dict[str, Any]:
    """UNHCR population statistics by origin/asylum country pair for one year.
    Returns {year, count, populations[<=500]}, each {country_origin,
    country_origin_iso, country_asylum, country_asylum_iso, refugees,
    asylum_seekers, idps, stateless, total}. Pulled from api.unhcr.org, cached
    24 h; read-only, keyless.
    year: 2000-2030, default 2024 (out of range returns a backend_422 error; a
    year not yet published may come back empty). Compare displacement, which
    gives OCHA HAPI latest-period IDP/refugee totals per country."""
    return await _get("/api/displacement/unhcr", {"year": year})


@mcp.tool()
async def worldpop(iso3: str = "") -> dict[str, Any]:
    """WorldPop population-grid dataset metadata (hub.worldpop.org, wpgp series).
    Returns {count, datasets[<=100]}, each {id, title, iso3, popyear,
    description (<=200 chars), files}. Metadata and file links only: no raster
    is downloaded. Cached 24 h; read-only, keyless.
    iso3: 3-letter country code (e.g. 'UKR'), upper-cased by the route; empty
    (default) lists the unfiltered catalogue, capped at 100. For displaced
    populations use displacement or unhcr_refugees."""
    params: dict[str, Any] = {}
    if iso3:
        params["iso3"] = iso3
    return await _get("/api/population/worldpop", params)


@mcp.tool()
async def hdx_datasets(q: str = "ukraine") -> dict[str, Any]:
    """Search humanitarian dataset metadata on HDX (data.humdata.org, CKAN
    package_search). Returns {count (total hits), datasets[<=50]}, each {id,
    name, title, organization, updated, num_resources}. Metadata only: no
    resource files or rows are downloaded. Cached 1 h; read-only, keyless.
    q: search text, default 'ukraine', max 100 chars. For figures already
    parsed, use displacement (OCHA HAPI) or unhcr_refugees."""
    return await _get("/api/humanitarian/hdx", {"q": q})


@mcp.tool()
async def adsb_by_hex(icao: str) -> dict[str, Any]:
    """Live aircraft by ICAO24 hex code (e.g. 'a1b2c3')."""
    return await _get(f"/api/adsb/hex/{quote(icao, safe='')}")


@mcp.tool()
async def adsb_by_registration(reg: str) -> dict[str, Any]:
    """Live aircraft by tail/registration number (e.g. 'N12345')."""
    return await _get(f"/api/adsb/registration/{quote(reg, safe='')}")


@mcp.tool()
async def adsb_by_callsign(cs: str) -> dict[str, Any]:
    """Live aircraft matched by callsign (e.g. 'UAL123') through the adsb.lol v2
    /callsign lookup; the first of adsb.lol / adsb.fi / airplanes.live to answer
    HTTP 200 is used. Returns a GeoJSON FeatureCollection with one Feature per
    matching aircraft that has a position (properties: icao24, callsign,
    registration, type, on_ground, velocity_ms, track_deg, baro_alt_m, geo_alt_m,
    squawk, emergency, nac_p, nic). Cached 15 s; read-only, keyless.
    cs: 1-12 letters/digits, case-insensitive; anything else returns a backend_400 error.
    Use for one known flight number. For partial callsigns or area/category
    filters use query_aircraft(callsign_contains=...); for hex or callsign plus a
    threat assessment use lookup_aircraft; for hex/tail use adsb_by_hex /
    adsb_by_registration."""
    return await _get(f"/api/adsb/callsign/{quote(cs, safe='')}")


@mcp.tool()
async def adsb_by_type(type_code: str) -> dict[str, Any]:
    """Live aircraft by ICAO type designator (e.g. 'B738', 'A320')."""
    return await _get(f"/api/adsb/type/{quote(type_code, safe='')}")


@mcp.tool()
async def adsb_ladd() -> dict[str, Any]:
    """Aircraft on FAA's Limiting Aircraft Data Displayed (LADD) list."""
    return await _get("/api/adsb/ladd")


@mcp.tool()
async def adsb_pia() -> dict[str, Any]:
    """Live aircraft broadcasting a Privacy ICAO Address (PIA, a randomized hex
    code instead of the airframe's real one). Takes no parameters. Polls all
    adsb.lol-compatible hosts concurrently and de-duplicates by hex, then returns
    a GeoJSON FeatureCollection (same aircraft properties as adsb_by_callsign:
    icao24, callsign, type, altitude, velocity_ms, squawk, ...). Not digested, so
    the whole set comes back. Cached 30 s; read-only, keyless.
    Compare adsb_ladd (FAA LADD-listed aircraft) and query_aircraft for
    general filtering."""
    return await _get("/api/adsb/pia")


@mcp.tool()
async def fr24_search(q: str) -> dict[str, Any]:
    """Search FlightRadar24's unauthenticated web search for aircraft, airports and
    flights matching free text. Returns {count, results[<=20]}, each result {id, name, type, match,
    detail}; on upstream failure an empty results list with degraded=true and a
    note. Cached 5 min; read-only, unofficial endpoint, no key.
    q: search text, max 32 chars. This is a name/identifier search, not a
    position feed: for live positions use adsb_by_callsign / adsb_by_registration
    / query_aircraft."""
    return await _get("/api/adsb/fr24/search", {"q": q})


@mcp.tool()
async def gdelt_articles(q: str = "conflict") -> dict[str, Any]:
    """Article-level search over global news via the GDELT DOC 2 API (list mode).
    Returns {count, articles[<=50]}, each {title, url, source (domain),
    language, seendate, socialimage, tone}. GDELT rate-limits to one request per
    5 s; when throttled you get count 0 with a note, which is NOT "no coverage".
    Cached 5 min; read-only, keyless.
    q: search text, default 'conflict', max 200 chars. Use it to find articles on
    a topic; news_brief is the pre-assembled daily digest, news_analysis the
    debiased cross-outlet analysis, fact_check judges one claim."""
    return await _get("/api/events/gdelt-doc", {"q": q})


@mcp.tool()
async def telegram_channel(channel: str = "intelslava") -> dict[str, Any]:
    """Recent public posts from an allow-listed Telegram OSINT channel, scraped from
    the t.me/s web preview (no account). Returns {channel, count, messages[<=20],
    url}; each message {text (<=500 chars), url (permalink), datetime, views}.
    Photo-only posts are skipped. Cached 2 min; read-only, keyless.
    channel: default 'intelslava'. Allowed: PikudHaOref_all, intelslava,
    warmonitors, clashreport, sentdefender, middleeast_spectator, Faytuks,
    Osinttechnical, war_monitor, AuroraIntel, DDGeopolitics, UkraineNow,
    Ukr_G_M, idf_telegram, Rybar, grey_zone, SputnikInt, Tass_agency,
    insiderpaper; anything else returns a backend_400 error. Several are
    state-aligned (e.g. Rybar, grey_zone, SputnikInt, Tass_agency, idf_telegram):
    treat as claims, not facts. For vetted articles use gdelt_articles."""
    return await _get("/api/news/telegram", {"channel": channel})


@mcp.tool()
async def source_catalog(category: str = "") -> dict[str, Any]:
    """Master catalog of all data sources the platform knows about — tile
    providers, SAR archives, SDR directories, splat sources, streaming
    endpoints, and more. Filter by category."""
    params: dict[str, Any] = {}
    if category:
        params["category"] = category
    return await _get("/api/sources/catalog", params)


@mcp.tool()
async def splat_search(q: str = "gaussian splat") -> dict[str, Any]:
    """Search Sketchfab for DOWNLOADABLE 3D models matching free text (aimed at
    Gaussian splats); returns up to 24. Returns {count, results[]}, each {uid,
    name, uri, viewerUrl, thumbnails (first image url), user, license, faceCount,
    vertexCount, publishedAt}. Cached 1 h; read-only, keyless; on failure an empty
    list with degraded=true and a note.
    q: search text, default 'gaussian splat', max 100 chars. Finds models only,
    it does not download or render them; for imagery of a place use
    esri_wayback or aoi_imagery."""
    return await _get("/api/splats/search", {"q": q})


@mcp.tool()
async def esri_wayback() -> dict[str, Any]:
    """ESRI World Imagery Wayback manifest: the catalogue of historical imagery
    versions back to 2014. Takes no parameters. Returns {source, description,
    tile_url (a {z}/{y}/{x} template), info (the raw ArcGIS MapServer JSON)}.
    It is a catalogue of versions, not images of a place. Cached 24 h; read-only,
    keyless.
    For before/after imagery at a specific location and dates use aoi_imagery."""
    return await _get("/api/imagery/wayback")


@mcp.tool()
async def ms_global_buildings() -> dict[str, Any]:
    """Microsoft Global Buildings manifest — 1.3 billion footprint polygons,
    download links per quadkey region."""
    return await _get("/api/buildings/microsoft")


@mcp.tool()
async def kiwisdr_stations(detail: str = "short") -> dict[str, Any]:
    """Public KiwiSDR web-SDR receivers worldwide, from a plain-HTTP mirror of the
    kiwisdr.com list (rx.linkfanel.net; the route turns it off if
    KIWISDR_ALLOW_HTTP=0). Returns a GeoJSON FeatureCollection of Points;
    properties: name, url, bands, users, users_max, antenna.
    Cached 1 h; read-only, keyless; on failure an empty collection with
    degraded=true and a note.
    Use to find a receiver near a region to listen to HF. For decoded amateur
    transmissions use radio_reports; for satellite ground stations use
    satnogs_ground_stations.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/sdr/kiwisdr"), detail)


@mcp.tool()
async def tinygs_packets(detail: str = "short") -> dict[str, Any]:
    """Recent LoRa satellite packets reported by the tinyGS community ground
    network (api.tinygs.com). Returns {count, packets[<=100]} with id, satellite,
    station, rssi, snr, frequency, timestamp; there is NO position, so it is a
    list, not a map layer. The upstream accepts connections and then hangs, so on
    timeout you get count 0 plus a note, which is NOT "no packets". Cached 5 min;
    read-only, keyless.
    Use for LoRa satellite activity; for SatNOGS decoded observations use
    satnogs_observations.
    detail='short' (default) keeps the first 5 items of each list with a
    `<list>_total` count; detail='long' returns the full payload."""
    return shape(await _get("/api/space/tinygs"), detail)


# ── 2026-10-04 AIS pipeline: the freshness-wins vessel store + SAR scenes ────
# These read app.ais_pipeline's own store (ShipXplorer + OpenWaters), which is
# also bridged into the union query_vessels reads. Use these when the question
# is about COVERAGE or source health; use query_vessels for classified traffic.


@mcp.tool()
async def maritime_pipeline_stats() -> dict[str, Any]:
    """Health of the keyless AIS pipeline: vessels per source, the OpenWaters
    sweep (tiles failed/truncated, whether it completed), fix-age percentiles,
    and the standing note that keyless AIS is coastal, not open-ocean."""
    return await _get("/api/maritime/pipeline/stats")


@mcp.tool()
async def maritime_coverage(max_age_s: float = 3600.0) -> dict[str, Any]:
    """Where keyless AIS actually reaches: a dense 36x72 grid of live-vessel
    counts in 5 degree cells (row 0 = 90S..85S, col 0 = 180W..175W). A zero
    cell means no feed reports there, not that the sea is empty. Returned
    whole; a trimmed grid would be unreadable."""
    return await _get("/api/maritime/coverage", {"max_age_s": max_age_s})


@mcp.tool()
async def maritime_vessels_bbox(
    bbox: str, max_age_s: float = 3600.0, limit: int = 200, detail: str = "short"
) -> dict[str, Any]:
    """Vessels in a box from the freshness-wins AIS store, freshest first, each
    with its fix age and every source that reported it. bbox =
    lon0,lat0,lon1,lat1 (lon0 > lon1 crosses the antimeridian). `count` is the
    true number in the box even when the list is trimmed."""
    data = await _get(
        "/api/maritime/vessels", {"bbox": bbox, "max_age_s": max_age_s, "limit": limit}
    )
    return shape(data, detail)


@mcp.tool()
async def sar_scenes(
    bbox: str, days: int = 2, limit: int = 3, detect: bool = False, detail: str = "short"
) -> dict[str, Any]:
    """Recent keyless Sentinel-1 SAR scenes over a box, for water AIS does not
    reach. bbox = lon0,lat0,lon1,lat1. By default a SCENE INVENTORY (id, time,
    footprint, public download URL). detect=True also returns LOCATED radar
    contacts for a box up to one degree a side, each classified against AIS:
    'dark' only where enough nearby AIS makes absence meaningful, otherwise
    'unknown'. Read `note`: it says when detection did not run and why."""
    data = await _get(
        "/api/maritime/dark", {"bbox": bbox, "days": days, "limit": limit, "detect": detect}
    )
    return shape(data, detail)


@mcp.tool()
async def maritime_satellite_positions(
    bbox: str | None = None, detail: str = "short"
) -> dict[str, Any]:
    """Unidentified satellite AIS positions: where ships are in OPEN OCEAN,
    beyond coastal AIS. Each is a position, a type class and a heading only;
    upstream publishes no MMSI, name or position age for them, so do not
    present one as a tracked, identified vessel. bbox = lon0,lat0,lon1,lat1
    (optional). `count` is the true total even when the list is trimmed."""
    return shape(await _get("/api/maritime/satellite", {"bbox": bbox}), detail)


# ── default toolset + annotations ─────────────────────────────────────────────
# 94 tools is more than an agent can choose between, so MCP_TOOLSET=core (the
# default) lists these 25 and refuses the rest; MCP_TOOLSET=full lists all.
CORE_TOOLS = frozenset({
    "get_situation", "intel_brief", "focus_area", "anomalies", "whats_changed",
    "history_diff", "track_history", "deep_analyze", "answer",
    "query_aircraft", "lookup_aircraft", "aircraft_dossier", "gps_jamming",
    "detect_deception", "locate_emitter",
    "query_vessels", "vessel_dossier", "maritime_chokepoints", "disaster_alerts",
    "create_watch_rule", "list_watch_rules", "delete_watch_rule",
    "propose_action", "list_proposals", "system_doctor",
})
# Tools that change state; every other tool only reads. focus_area,
# deep_analyze and whats_changed(lat, lon) re-scope priority refresh or move a
# baseline, which is bookkeeping, not data loss, so they are not destructive.
def _w(destructive: bool, idempotent: bool) -> ToolAnnotations:
    return ToolAnnotations(
        readOnlyHint=False, destructiveHint=destructive, idempotentHint=idempotent
    )


_WRITES = {
    "create_watch_rule": _w(False, False),
    "delete_watch_rule": _w(True, True),
    "propose_action": _w(False, False),
    "approve_proposal": _w(True, False),
    "reject_proposal": _w(True, True),
    "focus_area": _w(False, True),
    "deep_analyze": _w(False, False),
    "whats_changed": _w(False, False),
}
for _tool in mcp._tool_manager.list_tools():
    _tool.annotations = _WRITES.get(_tool.name, ToolAnnotations(readOnlyHint=True))
_missing = CORE_TOOLS - {t.name for t in mcp._tool_manager.list_tools()}
assert not _missing, f"CORE_TOOLS names missing tools: {_missing}"

_all_tools = mcp._tool_manager.list_tools


def _listed_tools() -> list[Any]:
    tools = _all_tools()
    if get_settings().mcp_toolset.strip().lower() == "full":
        return tools
    return [t for t in tools if t.name in CORE_TOOLS]


mcp._tool_manager.list_tools = _listed_tools  # type: ignore[method-assign]


def main() -> None:
    parser = argparse.ArgumentParser(description="OSINT GEOINT MCP server")
    parser.add_argument("--http", action="store_true", help="serve over streamable-HTTP")
    parser.add_argument("--port", type=int, default=8765, help="HTTP port (with --http)")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP host (with --http)")
    parser.add_argument(
        "--list-tools", action="store_true", help="print registered tools and exit"
    )
    args = parser.parse_args()

    if args.list_tools:
        tools = asyncio.run(mcp.list_tools())
        print(f"osint-geoint MCP — {len(tools)} tools:")
        for t in tools:
            summary = (t.description or "").split("\n", 1)[0]
            print(f"  • {t.name}: {summary}")
        return

    if args.http:
        mcp.settings.host = args.host
        mcp.settings.port = args.port
        mcp.run(transport="streamable-http")
    else:
        mcp.run()  # stdio


if __name__ == "__main__":
    main()
