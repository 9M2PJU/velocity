# Docs index

Start with the [project README](../README.md). This folder has the reference
docs, the specs that guard tests cite, and the plans for work that is still
open.

Point-in-time session reports, finished audits and superseded plans were
removed on 2026-11-26. Where `decisions.md` or an older plan still names one,
find the commit that removed it and read the file from the one before:

```bash
sha=$(git log --all -1 --format=%H --diff-filter=D -- docs/<file>)
git show "$sha~1:docs/<file>"
```

## How it works

| Doc                                                                    | What it covers                                                                         |
| ---------------------------------------------------------------------- | -------------------------------------------------------------------------------------- |
| [decisions.md](decisions.md)                                           | Operator decisions and post-mortems. Read before changing guarded behaviour.           |
| [adsb-aircraft-pipeline.md](adsb-aircraft-pipeline.md)                 | How the global aircraft feed is built from keyless upstreams                           |
| [ais/ais-vessel-pipeline.md](ais/ais-vessel-pipeline.md)               | How the vessel feed is merged and deduplicated                                         |
| [mcp-server.md](mcp-server.md)                                         | The MCP server and the `/api/intel/*` HTTP reference                                   |
| [frontend.md](frontend.md)                                             | Frontend spec: stack, tokens, layout, behaviour                                        |
| [workflows-control-blocks.md](workflows-control-blocks.md)             | Workflows blocks that reach outside the app (webhook, drone, device)                   |
| [desk-display.md](desk-display.md)                                     | `/api/overhead` for ESP32 and e-ink desk displays                                      |
| [photo-geolocation-pipeline.md](photo-geolocation-pipeline.md)         | The `geolocate/` photo pipeline                                                        |
| [research.md](research.md), [research_updated.md](research_updated.md) | The original data-source and architecture field manual; many modules cite its sections |

## Feature specs (cited by tests and code)

- [foundry-plan.md](foundry-plan.md) and [foundry-gap-analysis-2026-07-08.md](foundry-gap-analysis-2026-07-08.md): bring-your-own-data layer
- [dashboard-workflows-plan.md](dashboard-workflows-plan.md): grouped tabs, Workflows, City 3D
- [dashboard-redesign-2026-08.md](dashboard-redesign-2026-08.md): navigation and panel layout
- [places-airspace-plan.md](places-airspace-plan.md): airports, ports, bases, TFRs, basemaps
- [replay-flagship-plan.md](replay-flagship-plan.md): the replay archive and time dock
- [country-osint-spec.md](country-osint-spec.md): the Country app catalog
- [osint-sources-plan.md](osint-sources-plan.md): keyless OSINT connectors
- [ontology-autopopulation-plan.md](ontology-autopopulation-plan.md): incidents flowing into the graph
- [data-layers-wave-2026-07-14-plan.md](data-layers-wave-2026-07-14-plan.md): the 12 hazard and infrastructure feeds
- [palantir-reference-2026-07.md](palantir-reference-2026-07.md): UI reference notes
- [mockups/](mockups/): HTML mockups the Slate surfaces were built from

## Open work and roadmaps

- [user-research-2026-11-05.md](user-research-2026-11-05.md): the latest ranked list of what users want
- [gap-analysis-2026-09-13.md](gap-analysis-2026-09-13.md): where the console falls short
- [plan-99-2026-08.md](plan-99-2026-08.md): plan of record
- [roadmap-users-2026-07.md](roadmap-users-2026-07.md), [roadmap-practitioners-2026-07.md](roadmap-practitioners-2026-07.md), [roadmap-ontology-2026-07.md](roadmap-ontology-2026-07.md), [roadmap-ecosystem-mobile.md](roadmap-ecosystem-mobile.md)
- [rpc-satellite-3dgs-plan.md](rpc-satellite-3dgs-plan.md): real 3D from stereo satellite imagery
- [outreach/airplanes-live-access.md](outreach/airplanes-live-access.md): access request, drafted but not sent

## Research and measurements

- [adsb-keyless-ocean-coverage.md](adsb-keyless-ocean-coverage.md) and [adsb-research/](adsb-research/): keyless ADS-B providers and coverage
- [keyless-own-network-feeds-2026-10-04.md](keyless-own-network-feeds-2026-10-04.md): own-network maritime and aviation feeds
- [ais/keyless-provider-probe-report.md](ais/keyless-provider-probe-report.md): public AIS mirrors
- [gaussian-splat-free-sources.md](gaussian-splat-free-sources.md): free 3D-of-the-world sources
- [perf-results-llm-pool-2026-08-05.md](perf-results-llm-pool-2026-08-05.md): local-inference pool sweep
- [audits/2026-08-20-api-sweep.md](audits/2026-08-20-api-sweep.md): route sweep behind the feed-honesty guard
- [reviews/palantir-stack-2026-09-17.md](reviews/palantir-stack-2026-09-17.md): adversarial review cited by tests
- [exec-report-2026-07-29.md](exec-report-2026-07-29.md): feature list the perf sweep checks

## Security, legal, operations

- [security/](security/README.md): ISMS, OWASP ASVS L2, auth and sessions, operator hardening
- [commercial-licensing.md](commercial-licensing.md): per-source licence audit
- [beta-sql-commands.md](beta-sql-commands.md): Supabase SQL for the optional sign-in tier
