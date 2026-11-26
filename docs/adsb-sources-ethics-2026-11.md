# Can we ethically take data from the adsb.im aggregators? (2026-11-26)

Question: [adsb.im/home](https://adsb.im/home) lists the aggregators its feeder
image can send to. Which of them can Velocity read from, honestly?

**Rule used:** a source is OK when it publishes an API or feed for the way we
would use it and we stay inside its stated terms (quota, licence, credit,
commercial use). A site's map backend with no published terms is not an API,
however freely it answers. A refused or redirected request is an answer, not a
puzzle to route around.

**Main finding:** for almost every one of these, data access is what you get
in return for **feeding**. A receiver running the adsb.im image (or any
readsb/ultrafeeder) earns more access than any amount of polling.

Quotes are from each source's own page, read 2026-11-26 from the dev egress.
"Blocked" means our fetch of the terms page got HTTP 403. That says nothing
about the data, and the terms stay unread until checked by hand.

## Usable now, or by feeding

| Source | Access | Terms (quoted) | Verdict |
|---|---|---|---|
| **adsb.lol** | Public REST API | "license: ODbL 1.0"; "no key: 500 requests/day per IP"; feeder key "7,200/day" and "the raw re-api"; 429 + Retry-After | **Yes.** Wired, with quota enforced (`app/upstream_policy.py`). Feed it and set `ADSB_LOL_API_KEY`. |
| **Fly Italy ADSB** | Public REST API (key) | Free plan "30 a minute and 300,000 a month (and at most 100 a minute per IP)"; "The data is CC BY-SA 4.0"; commercial use "Yes, on every plan, Free included"; feeders get "Pro limits and features for free on your Free keys, for non-commercial use"; Pro "one request covers the whole world: about 11,000 aircraft" | **Yes, the best new candidate.** Needs a free account key. Commercial use is allowed on the regular Free and paid plans; the free feeder upgrade to Pro limits is non-commercial only. Credit line: "Flight data: FlyItalyADSB (flyitalyadsb.com), CC BY-SA 4.0". Not wired yet. |
| **ADSBHub** | Raw SBS stream to feeders | "Everybody is allowed to process and publish the data for free or to use it for commercial purposes." | **Yes, if you feed.** Not wired: needs an SBS/30003 TCP reader. |
| **adsb.fi** | Public REST API | "rate limited to 1 request per second"; "for personal, non-commercial use only"; "You must cite adsb.fi and include a link"; `/v2/snapshot` is feeder-only, "1 request every 30 seconds"; 403/429 "count toward the limit" | **Yes, non-commercial, with credit.** The whole-planet snapshot only from a feeder IP. Today we still try the snapshot every 30 s and get 403s, which count against the limit (to fix). |
| **airframes.io** (ACARS/ADS-C) | REST API | "Authentication is optional on public data endpoints"; feeders after "at least 7 days" get "60 requests per minute", "Personal and non-commercial use" | **Yes, non-commercial.** Wired (`adsb_airframes`, every 3 s, i.e. 20/min). A feeder key would make it solid. |
| **1090MHz UK** | Feeder aggregate feed (AVR/BEAST, MQTT) | Feeders get the aggregate feed; terms on `legal.php`, not read | **Feeders only.** Read the legal page first. |
| **sdrmap** | Feeder API credentials by email | "We are noncommercial." Data licence not stated. | **Feeders only, ask first.** |
| **OpenSky Network** | REST API | "for research and non-commerical purposes" (sic); terms page blocked | **Yes, non-commercial.** Wired: one global pull per UTC day, plus bbox gap cells. |
| **AISHub** (AIS, from the README list) | API for contributors | "you share the data from your own receiver, and you get the data … combined feed through our API"; "new data can be requested once per minute" | **Yes, if you feed AIS.** Not wired. |

## Paid or commercial: feeding buys an account, not a data licence

| Source | What feeding gets you | Verdict |
|---|---|---|
| **FlightAware** | AeroAPI "$10 free per month for ADS-B feeders"; Personal tier "for personal or academic purposes only" | Paid API with a small feeder credit. Fine within that. |
| **ADS-B Exchange** | "ADS-B Exchange makes a low-cost API available for personal and non-commercial use"; Enterprise is paid | The low-cost API is OK within its terms. Reading the globe page (the `:8090` sidecar, the optional ADS-C tier) is not that API. |
| **AVDelphi** | "Pricing is on a pay-as-you-go basis" | Paid only. |
| **Radar Virtuel** | Contributors "unlock all features + mobile app"; "API access" on Pro | Paid API only. |
| **Flightradar24** | A paid, subscription-and-credits REST API at `fr24api.flightradar24.com`, separate from the website subscription; feeder benefits not read (page blocked) | The licensed route is that paid API. The FR24 tier does NOT use it: it reads the map backend (kept on by operator decision, 2026-11-26). |
| **Plane Finder**, **AirNav Radar**, **Planespotters.net** | Terms pages blocked | Unverified. Treat as no until read by hand. |

## No access route

| Source | Why |
|---|---|
| **TheAirTraffic** | Terms (2026-10-31): the data files "are not a public API"; "Don't bulk-download our full feed"; a key on request. Dropped from every tier this day. |
| **airplanes.live** | Their API returns 403 to this egress with a body asking us to email them; terms page blocked. Outreach draft: `docs/outreach/airplanes-live-access.md`. |
| **HPRadar** | Terms unreadable (403). Its open `aircraft.json` is still in the default feed list; its status is unknown, not cleared. |
| **plane.watch** | Non-profit; no API or data terms found. |

Not checked: adsb.win, ADSB Italia, ADSBiq, AvioADSB, Dataero, FlightDeck,
FlyOverhead, map.flights, RealTraffic, ACARS Drama, AIS Catcher, AIS Friends,
and the commercial AIS sites (MarineTraffic, MyShipTracking, shipfinder,
ShippingExplorer, ShipXplorer, VesselFinder). The last group are commercial
map backends, the same kind as FR24.

## What to do with this

1. **Run a receiver and feed:** adsb.lol, adsb.fi, Fly Italy, ADSBHub,
   airframes.io, AISHub if you add an AIS dongle. That earns keys that beat
   today's keyless tiers on both volume and terms.
2. **Wire Fly Italy:** free key, CC BY-SA; commercial use allowed on the regular
   Free and paid plans. The world-wide Pro radius is free for feeders, but that
   upgrade is non-commercial only.
3. **Stop trying adsb.fi `/v2/snapshot` unless this IP feeds** (403s count
   toward the limit).
4. **Add the credit lines:** adsb.lol (ODbL, done), adsb.fi (cite and link),
   Fly Italy (CC BY-SA line), OpenSky (cite).
