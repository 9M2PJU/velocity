# Velocity

A self-hosted live map of aircraft, ships and satellites. It records everything
it sees, so you can rewind to any past moment. No API keys, no account.

[![License](https://img.shields.io/badge/license-AGPL--3.0-orange.svg)](./LICENSE)
[![Version](https://img.shields.io/github/v/release/AndrewCTF/velocity?label=release&color=blue)](https://github.com/AndrewCTF/velocity/releases/latest)
[![Tests](https://img.shields.io/badge/tests-3398%20passing-brightgreen.svg)](#tests)
[![No keys required](https://img.shields.io/badge/API%20keys-optional-success.svg)](#data-feeds)
[![AndrewCTF/velocity MCP server](https://glama.ai/mcp/servers/AndrewCTF/velocity/badges/score.svg)](https://glama.ai/mcp/servers/AndrewCTF/velocity)

<p align="center">
  <img src="docs/media/hero-timelapse.gif" alt="Eight hours of aircraft over Europe on 22 October 2026, replayed from the app's own archive as amber dots on a dark globe" width="900">
</p>
<p align="center"><i>Eight hours of European air traffic on 22 October 2026, replayed from the archive one computer recorded. Up to 2,000 aircraft per half hour, drawn larger for the camera.</i></p>

```bash
git clone https://github.com/AndrewCTF/velocity.git && cd velocity
docker compose up          # then open http://localhost:8080
```

**Contents:** [Why](#why-it-exists) · [Features](#features) · [Limits](#limits) ·
[Quick start](#quick-start) · [Apps](#the-apps) · [Tour](#take-the-tour) ·
[Data feeds](#data-feeds) · [AI agents (MCP)](#mcp-server-query-the-live-console-from-an-ai-agent) ·
[Export](#export) · [Storage](#storage-and-retention) ·
[Requirements](#system-requirements) · [Development](#development) ·
[License](#license)

## Why it exists

Free trackers only let you look back a little. Velocity pulls the same public
feeds and writes every position to your own disk, so the history is yours.

|                | History you can replay       | Self-hosted | Account / API key | Who owns the archive |
| -------------- | ---------------------------- | ----------- | ----------------- | -------------------- |
| **Velocity**   | As much as your disk holds   | Yes         | None              | You                  |
| Flightradar24  | 7 days on the free tier      | No          | Account           | Them                 |
| MarineTraffic  | 24 hours free (down from 72) | No          | Account           | Them                 |
| ADS-B Exchange | Free API tier discontinued   | No          | Paid API          | Them                 |

Free tiers as of July 2026; check each vendor's pricing page.

<p align="center">
  <img src="docs/media/hero-replay.gif" alt="Live world view, fly-in to Europe, an aircraft selected with its owned track, then the last hour rewound on the replay scrubber" width="900">
</p>
<p align="center"><i>One take, real data: the live world, zoom to Europe, click an aircraft, see its track, rewind the last hour.</i></p>

The point is fusion. Other sites do one feed well. Velocity looks at the
seams between feeds:

- A ship that switches its AIS off shows up against radar imagery.
- A cluster of aircraft reporting bad GPS integrity becomes a jamming hotspot.
- When two signals line up in the same place and time, they become one
  incident with a written, cited summary.

## Features

- **Records history.** Every position goes to TimescaleDB (Docker) or SQLite
  (bare metal, no `HISTORY_PG_DSN`). A scrubber rewinds the map to any moment
  you recorded.
- **Shows where each contact came from.** Every aircraft and ship lists the
  feeds that reported it, how many agreed, and how old the fix is.
  `/api/status/provenance` gives the same per feed.
- **Layers more on the same map.** GPS jamming, dark ships, flight
  restrictions, military bases, naval warnings, earthquakes, internet outages,
  conflict events.
- **Keeps evidence.** Captures get a SHA-256 hash and an append-only custody
  log. A case exports to an HTML or PPTX report that cites its sources.
- **Talks to AI agents.** It runs as an MCP server, so an agent can ask about
  live traffic instead of guessing. Anything automated is labelled.

## Limits

- Built for one person, not a team.
- Coverage is whatever the public feeds see: good over Europe and North
  America, thin elsewhere. Ship data is densest around Northern Europe. The
  map shows where coverage is thin.
- Some live state (current incidents, area selections, briefs) clears on
  restart. History, saved objects, cases and evidence stay on disk.
- The 3D satellite view needs a lot of GPU memory.
- Targeting and Video are notional by design. They carry a
  "NOTIONAL // SIMULATED" banner and run off the Sim overlay, not a live
  weapons or ISR feed.

> [!WARNING]
> **Use at your own risk.** No warranty; the authors take no responsibility for
> how you use this tool or the data it pulls. Velocity pulls from third-party
> sources that have not authorised it: their terms apply to you, the requests
> come from your IP, and rate limits, bans and legal exposure are yours. Feeds
> can be incomplete, delayed or spoofed, and AI summaries can be wrong. Don't
> use it for navigation, safety-of-life, or anything where being wrong hurts
> someone. Read [`DISCLAIMER.md`](./DISCLAIMER.md) before you run it.

Security self-assessments:
[ISO/IEC 27001:2022 controls](docs/security/isms/statement-of-applicability.md) ·
[OWASP ASVS 5.0 L2](docs/security/asvs-l2-assessment.md).

## Quick start

**You need one of:**

| Route      | Requirements                                                                           |
| ---------- | -------------------------------------------------------------------------------------- |
| Docker     | Docker 24+ with the `compose` plugin. Build from source, or pull the published images. |
| Bare metal | Node 20+, pnpm 9 (`corepack enable`), Python 3.12, `uv` (a plain venv also works)      |

**Plus:** a WebGL2 browser (recent Chrome, Edge or Firefox). On a laptop with
switchable graphics, run the browser on the discrete GPU.

**No API keys.** Planes, ships, quakes, satellites and the basemap all work
without one. Keys only add reach; see [Data feeds](#data-feeds).

### Run it with Docker

```bash
git clone https://github.com/AndrewCTF/velocity.git
cd velocity
cp .env.example .env       # optional; it works with an empty .env
docker compose up          # api + web + nginx + timescale on :8080
```

Open <http://localhost:8080>.

- It comes up live with nothing to configure.
- History starts recording to a Docker volume straight away and survives
  `docker compose down`.
- A short first-run tour shows where things are. Reopen it from **File → Settings…**.

#### Run a published release

A tagged release ships `linux/amd64` and `linux/arm64` images on GHCR, so the
API and the web builder come from the registry instead of a local source build:

```bash
git clone https://github.com/AndrewCTF/velocity.git && cd velocity
cp .env.example .env
VERSION=v1.3.1    # any published tag: https://github.com/AndrewCTF/velocity/releases
printf 'VELOCITY_VERSION=%s\nTIMESCALE_PASSWORD=%s\n' "$VERSION" "$(openssl rand -hex 24)" >> .env
docker compose -f docker-compose.prod.yml pull
docker compose -f docker-compose.prod.yml up -d
```

- `ghcr.io/andrewctf/velocity-api:<tag>` and `ghcr.io/andrewctf/velocity-web:<tag>`
  are pushed by [`publish.yml`](.github/workflows/publish.yml) only after CI and
  the booted-stack browser smoke pass on that commit.
- `VELOCITY_VERSION` must be a published tag. The prod file deliberately has no
  default, so a box never silently drifts onto whatever `:latest` is today.
- Only the two-line nginx front door is built locally: `pull` skips it with
  "No image to be pulled", then `up -d` builds it from `infra/docker/nginx.Dockerfile`.
- Each image carries an SPDX SBOM and build provenance as attestations:
  `docker buildx imagetools inspect ghcr.io/andrewctf/velocity-api:$VELOCITY_VERSION --format '{{ json .SBOM }}'`.
  Tags: <https://github.com/AndrewCTF/velocity/pkgs/container/velocity-api>.

This is the authenticated profile. It binds nginx to `127.0.0.1:8080` and
expects TLS from a reverse proxy on the host. With no `API_KEY` or Supabase the
globe, replay, evidence capture and keyless feeds still work; compute, LLM,
workflow and `/mcp` routes answer 503 instead of spending credits. See
[auth and sessions](docs/security/auth-and-sessions.md).

> **Local (open) mode.** The compute-heavy endpoints (LLM-backed Reports tabs,
> recon, OSINT enrichment) _fail closed_ on a keyless box, so a public
> deployment can't be made to spend GPU or credits by an anonymous caller.
> The dev `docker compose up` sets `ALLOW_UNAUTHENTICATED=1` for you because
> the stack is loopback-only, and the UI shows an open-mode banner. Set
> `API_KEY` or Supabase in `.env` and real auth takes over. For an
> internet-facing box use `docker-compose.prod.yml`, which leaves the flag
> unset. The globe, replay, evidence capture and keyless feeds never need it.

### Replay

![Slate's timeline opened over Europe in replay: the clock rewound to the start of the one-hour window, the incident and signal lanes across it, the transport with a Live button, speeds from 1x to 3600x, windows from 1h to 7d, a Replay-from date picker and the archive chip reading "recording since 2026-11-24 · 1.4 GB · 7,187,910 fixes"](docs/media/replay-scrubber.jpeg)

- The dock along the bottom is the archive: incident and signal lanes, with
  a clock button that opens the full timeline.
- Pick a window (1h, 6h, 24h, 3d, 7d), step or jump through it, and the globe
  rewinds with you. **Live** takes you back.
- Playback runs from 1x to 3600x. **Replay from** takes a date and time.
- The chip beside it says what your own archive holds (_recording since … ·
  GB · fixes_, from `/api/history/coverage`).
- **Aircraft reach back to 2024** through public readsb heatmap archives the
  backend proxies and caches (`/api/history/upstream/chunk|tracks|coverage`).
  One decoded adsb.lol chunk (2024-06-01 12:00 UTC) held 3,953 tracks over
  Europe.
- **Vessels** have no public archive, so they replay only as far back as your
  own recording.

### Open it on your phone

The stack listens on `127.0.0.1` only, on purpose: the dev stack runs in open
mode, so anything that can reach it can use it. Put it on your tailnet, not
your LAN:

```bash
tailscale serve --bg 8080   # https://<this-machine>.<your-tailnet>.ts.net
```

Then add that origin to `.env` and restart. Otherwise the DNS-rebinding guard
(`app/origin_guard.py`) refuses the new `Host` header:

```bash
CORS_ORIGINS=http://localhost:8080,https://<this-machine>.<your-tailnet>.ts.net
```

> [!CAUTION]
> Don't use `tailscale funnel`: it publishes the instance to the whole
> internet. For anything wider than your own devices, run
> `docker-compose.prod.yml` with Supabase sign-in
> ([auth and sessions](docs/security/auth-and-sessions.md)); it fails closed
> without a credential.

<details>
<summary><b>Run without Docker</b></summary>

```bash
make install                                      # pnpm install + api venv
bash scripts/run-api.sh                           # backend on :8000, run from the repo root
pnpm dev                                          # vite on :5173, proxies /api to :8000
```

- `API_PROXY_TARGET` points the dev server somewhere other than
  `http://127.0.0.1:8000`. It proxies `/api`, `/tiles` and `/ws`, so the
  browser stays same-origin.
- `VITE_API_URL` is different: the browser calls the API directly,
  cross-origin. Use it only for builds with no proxy in front.
- `API_KEY` is for servers, the CLI and the MCP server. **Never build it into a
  hosted web bundle**: anyone who loads the page can read it. Browsers sign in
  with Supabase instead.
- Bare metal gets full coverage from the two headless-Chrome sidecars, which
  the Docker image doesn't ship (see [Data feeds](#data-feeds)).

</details>

## The apps

Velocity is a workspace of eighteen apps. They share one selection and one
time context, so switching apps never loses what you had selected. **All
apps** in the top bar groups them; the rail on the left opens the ones you use
most.

| Group       | Apps                                                                                     | For                                                                                                                             |
| ----------- | ---------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| **Live**    | Map · Sim                                                                                | The Cesium globe (always behind everything) and a browser war-game overlay                                                      |
| **AI**      | AI · Models                                                                              | The analyst agent, automated watch and alerts, local model registry                                                             |
| **Analyze** | Explorer · Graph · Investigate · Targeting · Video · Country · Markets · Quiver · Vertex | Object table, link graph, digital OSINT, notional kill chain, FMV, country dossiers, markets, archive time series, source graph |
| **Data**    | Foundry · Workflows · Workshop                                                           | Bring your own data, automate feeds with a node graph, compose modules from widgets                                             |
| **Product** | Reports                                                                                  | Case files, watch-officer briefs, dossiers, case-to-report export                                                               |
| **3D**      | City 3D                                                                                  | Gaussian-splat city scenes from a keyless satellite AOI                                                                         |

## Take the tour

Real screenshots of the Slate interface (the default) against live feeds on
2026-11-24. The previous console is still available under **File → Settings…
→ Interface → Classic**. `node scripts/screenshot-readme.mjs` re-shoots them.

**1. It opens on a situation.** Slate lands on the first situation it detects
live, here a few hundred vessels stationary at one anchorage.

- The left panel lists possible explanations and three recommended actions
  (a SAR pass, a replay, a sanctions screening).
- Each action says what analysed it, how long it takes and how risky it is.
- **Save** keeps the situation; **New situation** starts one on the current
  view.

![Slate's landing view: a situation detected live from AIS, a red pin over an anchorage with the vessel count, and the left panel listing its recommended actions (a SAR pass, a replay, a sanctions check) with the same actions as a timeline along the bottom](docs/media/slate-situation.jpeg)

**2. The whole planet, live.** Aircraft, vessels, satellites and quakes on one
globe. Contacts are light-grey silhouettes shaped by type; colour is kept for
what needs attention (emergencies, search and rescue, dark vessels). Dense
areas cluster into count badges.

![The whole globe in Slate: live traffic clustered into count badges over Europe and the Middle East, chokepoint markers, the situation list on the left, and the incident and signals lanes along the bottom](docs/media/hero-world.jpeg)

**3. Toggle any layer.** The **Data** tab holds a layer tree with a live count
and legend per layer, filters by contact type, and the basemap picker. The map
toolbar adds **Select**, **Search Around**, **Draw**, **Capture**, **Measure**
and **Annotate**.

![The Data tab over Europe: the layer tree with live counts for aircraft, military, vessels and earthquakes and a legend under each, and the Select, Search Around, Draw, Capture, Measure and Annotate toolbar over the map](docs/media/panels/rail-layers.jpeg)

**4. Click anything.** The object panel opens on the right: identity,
position, type, registration, operator, altitude, what was detected around it
against the archive's baseline, and nearby detector observations.

![A selected airliner over central Europe, ringed and tagged with its callsign on the map, with the object panel open on the right: callsign, type, registration, altitude, the detected-activity band and observations](docs/media/panels/inspector-selection.jpeg)

**5. Search the whole store.** Explorer browses every object: filters on the
left, results in the middle, the open object on the right with each property
tagged by its feed, its links (incidents, places, sanctions lists, related
vessels), imagery and a map. Tabs switch the same objects into a graph,
timeline, dossier, slides or map.

![Explorer: a keyword search for vessels near a terminal, the result list, and one vessel open with its AIS-sourced properties, links to incidents, places, sanctions lists and related vessels, imagery thumbnails and a map](docs/media/ui-explorer.png)

**6. Watch chokepoints.** The **Ops** tab holds feed health, ACARS, the intel
picture and the chokepoint library (Hormuz, Bab-el-Mandeb, Malacca, Taiwan
Strait, the Channel and more) with daily transits and oil flow. Standing
detections run against them in the background.

![The Ops tab's chokepoint list: Hormuz, Bab-el-Mandeb, Suez, Panama, Malacca and Taiwan with a line on why each matters and their daily transit and oil-flow figures, beside the live map of Europe](docs/media/panels/rail-chokepoints.jpeg)

**7. Airspace, bases, ports and airports, keyless.**

- Live FAA flight restrictions as polygons, with altitude bands.
- 7,183 military bases (Wikidata) and NGA NAVAREA warnings with mine areas.
- 3,804 ports from the NGA World Port Index, with harbour detail.
- Airports with runways, ILS category, frequencies, live METAR and a LiveATC link.
- Nine keyless basemap styles, each probed live before it's offered.

![Live FAA temporary flight restrictions drawn as red polygons over the southern and eastern US, among the live air traffic](docs/media/places-airspace.jpeg)

**8. Satellites with real physics.** ~16k CelesTrak satellites, propagated
in-browser with SGP4 and enriched from SATCAT (owner, launch, radar
cross-section, orbit class).

![The globe wrapped in the Starlink shell and GPS constellation, propagated in the browser, with two SAR satellites' orbits and ground footprints drawn over Africa](docs/media/hero-satellites.jpeg)

**9. The watch officer fills the inbox.** It fuses jamming, dark vessels,
military air and conflict events into ranked, cited alerts. It works on a
fresh keyless boot with no setup.

- The inbox button (top right) opens one queue, filterable by severity and kind.
- Keys: j/k to move, Enter to slew, e to archive.
- **Merge review** above the queue holds records that may be the same vessel
  or aircraft. Nothing merges until you approve it.

![The inbox open over the map: identity merges waiting for review at the top, then the alert queue with severity filters and incidents corroborated by AIS gaps, military signals and GPS jamming, each with slew-to and archive](docs/media/panels/rail-inbox.jpeg)

**10. …and writes the brief.** Under **Ops → Intel**, convergences ("vessels
went dark near reported activity") become a ranked incident brief every few
minutes, each with its fused domains, signal count, radius, a **→ Situation**
button and _slew to_. Actionable incidents go into the investigation graph
automatically. The brief counts as compute: a keyless box with no accounts
serves it only with `ALLOW_UNAUTHENTICATED=1`.

![Ops → Intel: the global incident brief, 25 fused incidents led by the highest-scoring one, each with the domains it fuses, its signal count and radius, a Situation button and slew-to](docs/media/ui-briefs.png)

**11. Keep it as evidence.** Capture a URL, file, screenshot or the current
feed state. Each item is hashed (SHA-256), stored under `./data/evidence` and
logged to an append-only custody chain. Re-verify any time, or seal a case
with a hash-of-hashes manifest. See [Export](#export).

**12. Tools get their own windows.** The annotation editor, watchbox rules and
field kit open as draggable windows over the globe. _View → Re-dock every
floating panel_ clears them.

![Two floating windows over the live globe: the annotation editor with its shape, colour and style controls, and the watchbox panel with its enter/exit/loiter trigger rules](docs/media/ui-detach-toolbar.jpeg)

**13. Bring your own data (Foundry).** Upload CSV, JSON or NDJSON and shape it
through 13 transform steps. Every version is gated by health checks
(freshness, schema drift, uniqueness) and bound into the same graph as the
live feeds. Lineage, rollback and a dead-letter queue are built in. The
datasets workbench is under the app's **Apps** menu; **Seed reference data**
loads the built-in airports, ports, bases and infrastructure as datasets.

![Foundry lineage pipeline: the seeded reference datasets (airports, ports, bases, infrastructure, military facilities) on the left feeding five transforms into derived outputs, one chained into another, with raw and derived colour-coded and row counts on every node](docs/media/foundry-pipeline-new.png)

**14. Automate it (Workflows).** A node-graph editor: wire live sources
through sandboxed Python, SQL and LLM blocks into alerts, objects, datasets or
memory, then schedule it. Control blocks can call webhooks or drive a drone
over a MAVLink bridge, which rehearses log-only without a vehicle.
[Control blocks](docs/workflows-control-blocks.md).

![A Workflows DAG: live aircraft through Python and SQL into an alert](docs/media/workflows-dag.png)

## Data feeds

Live counts from a keyless backend on 2026-08-08; they move through the day.

| Feed                 | Typical count                    | Source                                               |
| -------------------- | -------------------------------- | ---------------------------------------------------- |
| Aircraft (ADS-B)     | 12–15k                           | OpenSky, airplanes.live, adsb.lol, FR24              |
| Military aircraft    | ~30–60                           | adsb.lol, airplanes.live                             |
| Vessels (AIS)        | ~50k tracked, global             | ShipXplorer, MyShipTracking, Digitraffic, Kystverket |
| GPS jamming          | ~220 flagged 1° cells            | ADS-B NACp/NIC (the GPSJam method)                   |
| Dark vessels         | radar change detection           | Sentinel-1 SAR                                       |
| Satellites           | 16,095, SATCAT-enriched          | CelesTrak                                            |
| Airspace (TFRs)      | live polygons                    | FAA                                                  |
| Military bases       | 7,183 (+1,330 MIRTA)             | Wikidata, DIA MIRTA                                  |
| Naval warnings       | ~800 points                      | NGA NAVAREA                                          |
| Ports                | 3,804                            | NGA World Port Index                                 |
| Airports             | runways, ILS, frequencies, METAR | FAA NASR, NOAA, LiveATC                              |
| Earthquakes          | ~290/day                         | USGS, EMSC                                           |
| Internet outages     | country level                    | IODA, Cloudflare                                     |
| Submarine cables     | ~700                             | TeleGeography                                        |
| Conflict events      | ~1.5k                            | GDELT, EONET, ACLED                                  |
| News + fact-check    | ~370 articles (off by default)   | publisher RSS                                        |
| Wildfires            | VIIRS hotspots                   | NASA FIRMS (needs a key)                             |
| Per-country toolkits | 53 countries                     | open data, registries, sanctions links               |

**Optional keys** add reach: AISStream (global AIS), an OpenSky login (bigger
ADS-B budget), `FIRMS_MAP_KEY` (fires), ACLED (conflict), `CLOUDFLARE_TOKEN`
(outages). `GET /api/intel/sources` shows what's live and what's waiting on a
key.

**Docker vs bare metal.** Two coverage sidecars drive a headless Chrome, which
the Docker image doesn't ship: the tar1090 ADS-B sidecar and MyShipTracking
(the main wide-area keyless AIS source). Under Docker they log a warning and
sit idle; everything else runs at full strength. Run
`bash scripts/run-api.sh` for full coverage.

### Use your own receiver

Running readsb, ultrafeeder or tar1090? Point `ADSB_FEED_URLS` at its
`aircraft.json`. The variable **replaces** the default list, so keep the
defaults if you still want them:

```bash
ADSB_FEED_URLS=http://192.168.1.20:8080/data/aircraft.json,https://skylink.hpradar.com/data/aircraft.json
```

- Contacts merge by ICAO address; the freshest fix wins.
- Feed the community too. Point the same receiver at [adsb.lol](https://www.adsb.lol/)
  and put the key it gives feeders in `ADSB_LOL_API_KEY`: the anonymous API
  allows 500 requests a day per address, a feeder key 7,200. adsb.lol data is
  ODbL 1.0, so credit adsb.lol wherever you republish it.
- Inside Docker, `localhost` is the API container. Use the receiver's LAN
  address.
- For an ESP32 or e-ink desk display, `GET /api/overhead` returns the nearest
  aircraft as compact JSON ([desk display](docs/desk-display.md)).

## MCP server: query the live console from an AI agent

The backend is also a Model Context Protocol server. An agent can ask "where
is GPS being jammed right now?" and get the answer from the live feed.
It lists 25 core tools over `app.mcp_server` by default.
`MCP_TOOLSET=full` adds the other 69 feed tools (DeepState, SatNOGS, FEMA,
GLEIF, adsb.lol lookups and more); the plugin sets it. A sample:

| Tool                                  | Returns                                                                                                   |
| ------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| `get_situation`                       | Global summary: aircraft by category, GNSS-degraded, emergencies, jamming, vessels. Cheap first call.     |
| `focus_area(lat,lon,radius_nm)`       | Makes a region priority (fresh fetch + ongoing refresh) and returns aircraft, jamming, vessels, anomalies |
| `gps_jamming`                         | Flagged 1° cells, severity, affected aircraft                                                             |
| `query_aircraft` / `lookup_aircraft`  | Filtered query, or one aircraft by ICAO24/callsign with an integrity assessment                           |
| `query_vessels`                       | AIS vessels in an area; `dark_only` for dark-vessel candidates                                            |
| `anomalies`                           | Fused report with a triage threat level                                                                   |
| `detect_deception` / `locate_emitter` | Flag spoofed tracks; triangulate a jamming source                                                         |
| `whats_changed` / `history_diff`      | Delta since your last check; what arrived, left or stayed in a box between two moments                    |
| `deep_analyze(question, lat?, lon?)`  | A reasoning model works over the intel JSON; only the conclusion comes back                               |

- Every tool returns compact, bounded JSON, so a planet-wide sweep costs a few
  hundred tokens.
- Heavy tools take `detail='short'` (default digest) or `detail='long'` (full
  bundle).
- Full reference: [docs/mcp-server.md](docs/mcp-server.md). All tools:
  `--list-tools`.

The same fusion drives the in-app **AI selection brief**
(`POST /api/ai/selection/brief`). Every claim cites a dossier field, an
uncited answer is withheld, and with no model configured it shows the raw
fields.

### Connect an agent to your instance

The server is mounted on the backend at `/mcp` (streamable HTTP). Where it
is reachable depends on how you run Velocity:

| Setup                     | MCP endpoint                                                                                                                                        |
| ------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| Bare metal                | `http://localhost:8000/mcp`                                                                                                                         |
| `docker-compose.prod.yml` | `/mcp` on the nginx port, e.g. `http://localhost:8080/mcp`                                                                                          |
| Dev `docker compose up`   | Not exposed: nginx has no `/mcp` route and port 8000 isn't published. Use the standalone stdio server (below) with `API_BASE=http://localhost:8080` |

```bash
claude mcp add --transport http osint-geoint \
  http://localhost:8000/mcp \
  --header "X-API-Key: $VELOCITY_API_KEY"
```

The header depends on how the backend authenticates:

| Backend auth          | Header                                                                                                |
| --------------------- | ----------------------------------------------------------------------------------------------------- |
| `API_KEY` set         | `X-API-Key: <key>` (a static key sent as `Bearer` is rejected)                                        |
| Supabase configured   | `Authorization: Bearer <session token>`, even with no `API_KEY`                                       |
| Neither (keyless box) | `/mcp` answers 503, even with `ALLOW_UNAUTHENTICATED=1`. Set `API_KEY`, or use the stdio server below |

### Install as a Claude Code plugin

The repo is a plugin marketplace. One install adds the MCP server, the
`osint-intel` skill, `/osint-brief`, `/osint-watch`, `/osint-jamming` and an
`osint-watch-officer` agent. Start the backend, then:

```
/plugin marketplace add /path/to/OSINT
/plugin install osint-geoint@osint-velocity
```

Set **repo_dir** and **python** (the repo venv's interpreter) when prompted.
Installers: `bash plugin/osint-geoint/install.sh` (Linux/macOS, `-y` to
register) or `plugin\osint-geoint\install.ps1` (Windows, `-Run`).

<details>
<summary><b>Run the MCP server standalone (stdio or HTTP)</b></summary>

```bash
# 1. backend must be running (it holds the warm feeds)
uv run --project apps/api uvicorn app.main:app --port 8000

# 2a. stdio (Claude Code / Desktop / Agent SDK)
uv run --project apps/api python -m app.mcp_server
# 2b. or streamable HTTP
uv run --project apps/api python -m app.mcp_server --http --port 8765
# list tools (no backend needed)
uv run --project apps/api python -m app.mcp_server --list-tools

# register stdio with Claude Code, from the repo root
claude mcp add osint-geoint -- uv run --project apps/api python -m app.mcp_server
```

- No `uv`? Run the venv Python from `apps/api`:
  `.venv/bin/python -m app.mcp_server` (Linux/macOS) or
  `.venv\Scripts\python.exe -m app.mcp_server` (Windows).
- Config (env or `apps/api/.env`): `API_BASE`, `API_KEY`, `OLLAMA_HOST`,
  `OLLAMA_MODEL` (empty picks the smallest installed model).
- It never crashes a tool call. Backend down returns `backend_unreachable`;
  no model makes `deep_analyze` return raw intel JSON.

</details>

## Export

| What             | Call                                                                                | Formats                                                               |
| ---------------- | ----------------------------------------------------------------------------------- | --------------------------------------------------------------------- |
| The live picture | `GET /api/export?fmt=geojson\|csv\|kml&kinds=aircraft,vessels&bbox=w,s,e,n&limit=N` | GeoJSON (QGIS, kepler.gl), CSV, KML (Google Earth)                    |
| A finished case  | `POST /api/situations/{id}/export?fmt=json\|html\|pptx`                             | JSON bundle, self-contained HTML with per-claim footnotes, PPTX brief |

- `kinds` defaults to `aircraft`; `bbox` clips to a viewport; vessels are
  best-effort.
- In a case export, any AI-written narrative stays in one labelled block. The
  rest is your cited evidence.

### Density maps

[`tools/density-map`](tools/density-map) draws "every aircraft position over a
region in one day" from adsb.lol's open daily data; `near.py` names the
aircraft behind a bright spot. Standalone Python, no running app needed.

<img src="docs/media/density-germany-2026-11-17.jpg" alt="24 hours of air traffic over Germany" width="420">

## Storage and retention

**Back up every store, not a single file.**

- **Bare metal:** the whole `./data` directory (plus your Postgres database if
  you set `HISTORY_PG_DSN`).
- **Docker:** the named volumes, not `./data`. The dev stack keeps the SQLite
  stores in `osint_data_dev` and position history in `timescale_data_dev`;
  the prod stack uses `osint_data` and `timescale_data`. Compose prefixes each
  with the project name (the folder name by default), so a clone into
  `velocity/` gives `velocity_osint_data_dev`. Run `docker volume ls` for the
  real names before you back up: mounting a bare key creates a new, empty
  volume.

Durable state (paths are relative to the data directory, `/srv/data` inside
the container):

| Store                         | Where                                                                                 |
| ----------------------------- | ------------------------------------------------------------------------------------- |
| Position history              | TimescaleDB (Docker); `./data/history.db` (SQLite) when `HISTORY_PG_DSN` is unset     |
| Objects, cases, situations    | `./data/ontology.db`                                                                  |
| Evidence                      | Blobs in `./data/evidence`; custody chain in the ontology store's `assertions` table  |
| Foundry, Workflows, alerts    | `foundry.db`, `workflows.db`, `alert_rules.db`                                        |
| News cache, instability index | `news_history.db`, `instability.db`                                                   |
| Audit                         | `action_log.db` (hash-chained), `audit_log.db` (only when Supabase is not configured) |
| Tile cache, local models      | `./data/tilecache`, `./data/models`                                                   |

**Cleared on restart:** the live incident list, area selections and generated
briefs.

> [!IMPORTANT]
> **Retention is capped by bytes first.** The dev compose sets
> `HISTORY_RETENTION_HOURS=48`, but `HISTORY_MAX_BYTES` (2 GB default) binds
> first. Global ADS-B + AIS ingest runs about 3 GB/h, so out of the box you get
> **under 2 hours**, not 48. A real 48-hour global archive needs about 150 GB.
> Raise `HISTORY_MAX_BYTES`, or set `ARCHIVE_MODE=1` with
> `HISTORY_DISK_BUDGET_GB` (the prod compose starts at 5 GB).
> `/api/history/coverage` reports the depth you actually have.

## What is enforced

Checks in the tree, each held by a test:

| Guarantee                     | How                                                                                                  | Test                            |
| ----------------------------- | ---------------------------------------------------------------------------------------------------- | ------------------------------- |
| Clearance on reads and writes | One predicate, `intel/ontology.visible_to`, filters every local read; a write above clearance is 403 | `test_clearance_local_reads.py` |
| Custody-chained evidence      | SHA-256 per capture, append-only log; `GET /api/evidence/{sha}/verify` re-checks the bytes           | `test_evidence.py`              |
| Hash-chained audit            | Mutations append to `action_log.db`; `GET /api/audit/verify` walks the chain                         | `test_asvs_fix_a_logging.py`    |
| No ungrounded briefs          | `LLM_REQUIRE_CITATIONS=1` (default) withholds a brief that cites none of its ids                     | `test_citations_hard.py`        |
| Human-in-the-loop write-back  | Write-back runs only from an operator-approved proposal; audit stores the payload hash, not payload  | `test_writeback_action.py`      |

All under `apps/api/tests/`.

## System requirements

The heavy part is the **browser**: a CesiumJS WebGL2 globe, bound by the GPU
and the main thread. The backend is light. WebGL2 needs Chrome/Edge 110+ or
Firefox 110+. On hybrid-graphics laptops, check `chrome://gpu` shows the
discrete adapter as ACTIVE.

| Tier          | GPU                                              | RAM   | Display     | What you get                                                                           |
| ------------- | ------------------------------------------------ | ----- | ----------- | -------------------------------------------------------------------------------------- |
| Edge / lite   | WebGL2 integrated (Iris Xe / Vega / M1)          | 8 GB  | 1080p       | `OSINT_PROFILE=lite` (default): 9k aircraft, 32k vessels, 2D dark map, ~1.5 GB backend |
| Recommended   | Discrete ≥8 GB VRAM (RTX 3060 / RX 6700 / M-Pro) | 16 GB | 1080p–1440p | Full profile. 2D smooth; 3D satellite usable at city scale                             |
| Full / 3D-sat | RTX 4070+ / 16 GB VRAM                           | 32 GB | up to 4K    | All feeds, browser sidecars, 3D terrain and buildings                                  |

- **2D dark map (default):** runs on integrated graphics with 2–4 GB VRAM.
- **3D satellite** (imagery, terrain, buildings, optional Google 3D): measured
  at 20+ GB VRAM on a 32 GB card. Smaller cards still run it with more pop-in.
- **Backend:** `lite` ~530 MB RSS; `full` ~3.2 GB. The headless-Chrome
  sidecars add about 15 GB together (ADS-B ~11 GB, AIS 3–6 GB, measured
  2026-07-24).
- Tiers come from a cgroup-isolated benchmark, `tools/perf/bench_ram.sh`.

## Development

### Stack

- **Frontend:** Vite, React 18, TypeScript, CesiumJS, MapLibre GL JS, Tailwind, Zustand
- **Backend:** FastAPI (Python 3.12), httpx, websockets
- **Data:** PostgreSQL 16 + TimescaleDB for history (6-hour chunks,
  compression, hourly `positions_hourly` rollup); SQLite for everything else
  and as the keyless history fallback
- **Agents:** MCP server (`app.mcp_server`), optional local Ollama or llama.cpp
- **Infra:** Docker Compose, nginx

### Layout

```
velocity/
├── apps/web/          # React + Cesium console
├── apps/api/          # FastAPI backend, MCP server, intel, Foundry, Workflows
├── apps/ml/           # photo geolocation and imagery models
├── apps/desktop/      # Tauri desktop shell
├── packages/shared/   # shared TS types (LayerDescriptor, Observation)
├── plugin/            # Claude Code plugin (skill, commands, agent)
├── tools/             # feeders, perf harnesses, density maps
├── scripts/           # boot, verify, kill-port, release smoke
├── infra/             # Docker, nginx, db init
└── docs/              # reference docs and specs, see docs/README.md
```

Each `apps/*` directory has a `CLAUDE.md` with the rules for that code. The
decision history is [docs/decisions.md](docs/decisions.md).

### Tests

```bash
# run from the repo ROOT (from apps/api, .env auth resolves and every call 401s)
OSINT_DISABLE_BACKGROUND=1 apps/api/.venv/bin/pytest apps/api -q   # 3398 passed + 21 skipped
pnpm -r test                          # vitest (web, shared)
pnpm -r typecheck
bash scripts/verify.sh                # typecheck + lint + web unit + api tests
```

<details>
<summary><b>Manual MCP checks (need the backend on :8000)</b></summary>

```bash
apps/api/.venv/bin/python tests/mcp_client_check.py   # stdio handshake
apps/api/.venv/bin/python tests/mcp_full_check.py     # tools end to end + Ollama
```

</details>

### Status

| Area                                                                       | State                                                                |
| -------------------------------------------------------------------------- | -------------------------------------------------------------------- |
| Live ADS-B, AIS, quakes, GPS jamming on the globe                          | ✅ Shipped                                                           |
| Replay archive and time dock                                               | ✅ Shipped                                                           |
| Fusion engine, alerts, 2D mirror                                           | ✅ Shipped                                                           |
| Sensors and agents: MCP, SAR dark vessels, watch officer, evidence, export | 🚧 Ongoing                                                           |
| Foundry: bring-your-own-data pipelines                                     | 🚧 Ongoing; next are audited write-back actions and dataset branches |
| Workflows: node-graph automation and control blocks                        | 🚧 Ongoing                                                           |

Open work and roadmaps: [docs/README.md](docs/README.md#open-work-and-roadmaps).

## License

[AGPL-3.0-or-later](./LICENSE) covers the **source code**. Upstream **data has
its own licences**, and several feeds are non-commercial or academic (ACLED,
adsb.fi, OpenSky). See [`NOTICE`](./NOTICE) for per-source terms, and check
each upstream before any commercial or redistributive use.

No warranty and no liability for how you collect or use the data. See
[`DISCLAIMER.md`](./DISCLAIMER.md), which also covers scraping, upstream terms,
personal data and prohibited uses.
