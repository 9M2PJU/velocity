#!/usr/bin/env node
// Re-shoot every still the README embeds, at 1440p, against the running dev
// server, in the Slate interface (the default since #117). One script rather
// than fourteen invocations, because the shots have to stay in step with each
// other: they are the same console photographed at different surfaces, and a
// set half-reshot after a redesign reads worse than one that is uniformly old.
//
//   bash scripts/run-api.sh                 # :8000, wait for it to warm
//   pnpm --dir apps/web dev:poll            # :5173  (DEV globals required)
//   node scripts/screenshot-readme.mjs [--only NAME] [--list]
//
// Run the backend the way the Docker install does, with HISTORY_ENABLED=1
// (the default `lite` profile turns the recorder off outside Docker, and the
// selection, replay and activity shots read the archive), and on a keyless box
// with ALLOW_UNAUTHENTICATED=1: the Workflows, Foundry and intel-brief routes
// refuse an unauthenticated caller otherwise. The Workflows and Foundry shots
// need a saved workflow and a built pipeline to show.
//
// Headless software raster: this checks CONTENT and layout, never fps.
// executablePath is explicit — the ms-playwright cache on this box carries no
// chromium bundle, so a bare launch() fails with "Executable doesn't exist".
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { mkdirSync } from 'node:fs';

const root = dirname(dirname(fileURLToPath(import.meta.url)));
const require = createRequire(join(root, 'tools/adsb-globe-feeder/index.js'));
const { chromium } = require('playwright');

const MEDIA = join(root, 'docs/media');
const CHROME = process.env.CHROME_PATH ?? '/usr/bin/google-chrome-stable';

const WORLD = [15, 20, 24_000_000];
const EUROPE = [10, 50, 4_000_000];
const CENTRAL_EUROPE = [8, 49, 2_500_000];

/** Each shot names its file, the app it opens, the camera, and what it does
 *  before the shutter. `wait` is settle time after the actions.
 *
 *  `situation`: Slate opens the first situation it detects live and flies the
 *  camera to it. 'open' keeps it (the landing view); 'list' goes back to the
 *  situation list first, so the camera and the bottom dock are ours. */
const SHOTS = [
  {
    name: 'slate-situation',
    out: 'slate-situation.jpeg',
    situation: 'open',
    wait: 6_000,
  },
  {
    name: 'hero-world',
    out: 'hero-world.jpeg',
    situation: 'list',
    view: WORLD,
    wait: 8_000,
  },
  {
    // The Data tab swaps the map into its tool mode: the layer tree with live
    // counts and legends, and the Select / Draw / Measure / Annotate bar.
    name: 'rail-layers',
    out: 'panels/rail-layers.jpeg',
    situation: 'list',
    view: EUROPE,
    press: ['Data'],
    wait: 8_000,
  },
  {
    name: 'inspector-selection',
    out: 'panels/inspector-selection.jpeg',
    situation: 'list',
    view: CENTRAL_EUROPE,
    select: true,
    wait: 8_000,
  },
  {
    // Explorer opens on the situation's own filter path; "Back to home" lands
    // on the Browser with a search already run and the first object open.
    name: 'ui-explorer',
    out: 'ui-explorer.png',
    app: 'explorer',
    press: ['Back to home'],
    wait: 8_000,
  },
  {
    name: 'rail-chokepoints',
    out: 'panels/rail-chokepoints.jpeg',
    situation: 'list',
    view: EUROPE,
    press: ['Ops', 'Chokepoints'],
    wait: 6_000,
  },
  {
    name: 'places-airspace',
    out: 'places-airspace.jpeg',
    situation: 'list',
    // Closer than the whole CONUS: airports and ports load per viewport, so at
    // 6,000 km both counted zero and the figure was TFR polygons alone.
    view: [-92, 32, 3_000_000],
    layers: ['airspace.tfr', 'places.airports', 'places.ports', 'aviation.sigmet'],
    wait: 16_000,
  },
  {
    name: 'hero-satellites',
    out: 'hero-satellites.jpeg',
    situation: 'list',
    view: WORLD,
    layers: [
      'space.celestrak.stations',
      'space.celestrak.starlink',
      'space.celestrak.gps',
      'space.celestrak.visual',
    ],
    // SGP4 propagation is chunked and client-side; the constellation is not on
    // the globe the moment the layer flips on.
    wait: 45_000,
  },
  {
    name: 'rail-inbox',
    out: 'panels/rail-inbox.jpeg',
    situation: 'list',
    view: EUROPE,
    click: 'button[aria-label^="Inbox"]',
    wait: 6_000,
  },
  {
    name: 'ui-briefs',
    out: 'ui-briefs.png',
    situation: 'list',
    view: EUROPE,
    press: ['Ops', 'Intel'],
    // The incident brief fuses on request and renders "(loading…)" for a while
    // (close to a minute on a busy 4-core box).
    untilGone: '(loading…)',
    wait: 6_000,
  },
  {
    // README §11: the annotation editor and the watchbox rules as floating
    // windows over the globe, through the floating-window store.
    name: 'ui-detach-toolbar',
    out: 'ui-detach-toolbar.jpeg',
    situation: 'list',
    view: EUROPE,
    floatPanels: [
      { id: 'annotate', rect: { x: 560, y: 170, w: 420, h: 560 } },
      { id: 'watch', rect: { x: 1020, y: 300, w: 420, h: 520 } },
    ],
    wait: 6_000,
  },
  {
    // Slate's Foundry lands on its ontology pages; the datasets / pipeline /
    // builds workbench is behind the Apps menu.
    name: 'foundry-pipeline',
    out: 'foundry-pipeline-new.png',
    app: 'foundry',
    click: '.fxn-btn, .om-btn',
    press: ['Datasets, pipelines and builds', 'Pipeline'],
    wait: 10_000,
  },
  {
    name: 'workflows-dag',
    out: 'workflows-dag.png',
    app: 'workflows',
    // The app opens on an empty canvas ("No blocks yet"); a DAG only draws once
    // a saved workflow is opened from the list.
    press: ['high-altitude-watch'],
    wait: 8_000,
  },
  {
    // With a situation open the bottom dock is that situation's action
    // timeline; back on the list it is the lanes, whose clock button opens
    // the full timeline. "Jump to start" seeks to the head of the loaded
    // window, which puts the clock in replay.
    name: 'replay-scrubber',
    out: 'replay-scrubber.jpeg',
    situation: 'list',
    view: EUROPE,
    press: ['Playback and replay controls', 'Show the playback controls', 'Jump to start'],
    wait: 12_000,
  },
];

function arg(name, def) {
  const i = process.argv.indexOf(`--${name}`);
  if (i === -1) return def;
  const v = process.argv[i + 1];
  return v && !v.startsWith('--') ? v : true;
}

if (arg('list', false) === true) {
  for (const s of SHOTS) console.log(`${s.name.padEnd(22)} docs/media/${s.out}`);
  process.exit(0);
}

const only = arg('only', null);
const todo = only ? SHOTS.filter((s) => s.name === only) : SHOTS;
if (todo.length === 0) {
  console.error(`ERROR: no shot named ${only}. Try --list.`);
  process.exit(2);
}

mkdirSync(join(MEDIA, 'panels'), { recursive: true });

// The GPU watchdog kills a software-rastered frame that runs long, which on a
// small box is most of them while the globe first textures.
const browser = await chromium.launch({ executablePath: CHROME, args: ['--disable-gpu-watchdog'] });

/** Wait for the globe's tiles. Software raster textures a fresh view in one to
 *  two minutes on a 4-core box; a timeout is reported, not fatal. */
async function waitGlobe(page, name) {
  await page
    .waitForFunction(() => window.__viewer?.scene.globe.tilesLoaded, null, {
      timeout: 180_000,
      polling: 2_000,
    })
    .catch(() => console.error(`WARN ${name}: globe tiles still loading`));
}

/** Wait until no visible "loading…" label is left (lazy app chunks compile on
 *  first visit to the dev server). */
async function waitLoaded(page, name) {
  await page
    .waitForFunction(
      () =>
        ![...document.querySelectorAll('body *')].some(
          (e) =>
            e.childElementCount === 0 &&
            /^loading(…|\.\.\.)$/i.test((e.textContent ?? '').trim()) &&
            e.getBoundingClientRect().width > 0,
        ),
      null,
      { timeout: 120_000, polling: 1_000 },
    )
    .catch(() => console.error(`WARN ${name}: a surface still reads "loading…"`));
}

for (const shot of todo) {
  // 1920x1080 CSS at 4/3 device scale is a 2560x1440 picture: Slate is laid
  // out for a 1080p window, and the globe renders at CSS resolution, so this is
  // also four ninths of the raster work a 2560-wide window would cost.
  const page = await browser.newPage({
    viewport: { width: 1920, height: 1080 },
    deviceScaleFactor: 4 / 3,
  });
  // Suppress every first-run overlay and standing banner. The tour dims and
  // blurs the whole app; the low-end, degraded-feed and open-mode banners each
  // eat two rows of chrome at the top of the window and are environment notes
  // about THIS box, not the product. All are localStorage-dismissible, and the
  // session flag is the dev-server-only sign-in skip (AppRouter).
  await page.addInitScript(() => {
    localStorage.setItem('velocity.onboarded.v1', '1');
    localStorage.setItem('velocity.onboarding.v1', '1');
    localStorage.setItem('velocity.lowEndDismissed', '1');
    localStorage.setItem('velocity.degradedDismissed', '1');
    localStorage.setItem('velocity.openModeDismissed', '1');
    localStorage.setItem('velocity.aiSetupSeen', '1');
    sessionStorage.setItem('velocity.devNoLogin', '1');
  });

  await page.goto('http://127.0.0.1:5173/', { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => Boolean(window.__viewer), null, { timeout: 120_000 });
  await waitGlobe(page, shot.name);

  if (shot.situation) {
    // The first live situation opens on its own once detection has run.
    const opened = await page
      .waitForSelector('button[aria-label="All situations"]', { timeout: 60_000 })
      .then(() => true)
      .catch(() => false);
    if (shot.situation === 'open' && !opened)
      console.error(`WARN ${shot.name}: no situation opened on its own`);
    if (shot.situation === 'list' && opened) {
      await page.evaluate(() =>
        document.querySelector('button[aria-label="All situations"]')?.click(),
      );
      await page.waitForTimeout(2_000);
    }
  }

  if (shot.app) {
    await page.evaluate((id) => window.__useAppView.getState().setApp(id), shot.app);
    await page.waitForTimeout(3_000);
    await waitLoaded(page, shot.name);
  }

  if (shot.view) {
    await page.evaluate((v) => {
      window.__viewer.camera.setView({
        destination: window.__Cesium.Cartesian3.fromDegrees(v[0], v[1], v[2]),
      });
    }, shot.view);
  }

  if (shot.layers) {
    await page.evaluate((ids) => {
      for (const id of ids) window.__registry.enable(id);
    }, shot.layers);
  }

  // Feeds paint on a 1 s cadence; give them cycles before touching the DOM.
  await page.waitForTimeout(8_000);

  if (shot.click) {
    // The live feed mutates the DOM every second, so Playwright's actionability
    // wait never settles here. A native el.click() still bubbles a MouseEvent
    // React's delegated handler catches.
    const hit = await page.evaluate((sel) => {
      const el = document.querySelector(sel);
      el?.click();
      return Boolean(el);
    }, shot.click);
    if (!hit) console.error(`WARN ${shot.name}: nothing matches ${shot.click}`);
    await page.waitForTimeout(2_500);
  }

  for (const label of shot.press ?? []) {
    // A control by its accessible name, its title or its text. Exact first;
    // then a prefix, for rail rows whose text runs a caption on after the
    // label ("Pipelinetransforms + lineage").
    const hit = await page.evaluate((want) => {
      const els = [...document.querySelectorAll('button, [role="tab"], [role="menuitem"]')].filter(
        (b) => b.getBoundingClientRect().width > 0,
      );
      const names = (b) => [
        b.getAttribute('aria-label') ?? '',
        b.getAttribute('title') ?? '',
        (b.textContent ?? '').trim(),
      ];
      const el =
        els.find((b) => names(b).includes(want)) ??
        els.find((b) => names(b).some((n) => n.startsWith(want)));
      el?.click();
      return Boolean(el);
    }, label);
    if (!hit) console.error(`WARN ${shot.name}: no control named "${label}"`);
    await page.waitForTimeout(2_500);
    await waitLoaded(page, shot.name);
  }

  if (shot.select) {
    // After a camera move the aircraft layer refills for the new viewport;
    // on a slow box that takes a while, and picking before it lands selects
    // whatever is nearest elsewhere. Wait for contacts near the view first.
    await page
      .waitForFunction(
        (v) => {
          const C = window.__Cesium;
          const now = window.__viewer.clock.currentTime;
          const target = C.Cartesian3.fromDegrees(v[0], v[1], 0);
          let near = 0;
          const ds = window.__viewer.dataSources;
          for (let i = 0; i < ds.length; i++) {
            for (const e of ds.get(i).entities?.values ?? []) {
              if (typeof e.id !== 'string' || !e.id.startsWith('aircraft:')) continue;
              const pos = e.position?.getValue?.(now);
              if (pos && C.Cartesian3.distance(pos, target) < 300_000) near++;
            }
          }
          return near >= 20;
        },
        shot.view ?? EUROPE,
        { timeout: 90_000, polling: 2_000 },
      )
      .catch(() => console.error(`WARN ${shot.name}: few aircraft near the view yet`));
    const id = await page.evaluate((v) => {
      const C = window.__Cesium;
      const now = window.__viewer.clock.currentTime;
      const target = C.Cartesian3.fromDegrees(v[0], v[1], 0);
      let best = null;
      let bestDist = Infinity;
      const ds = window.__viewer.dataSources;
      for (let i = 0; i < ds.length; i++) {
        const src = ds.get(i);
        if (!src.entities?.values) continue;
        for (const e of src.entities.values) {
          if (typeof e.id !== 'string' || !e.id.startsWith('aircraft:') || !e.position) continue;
          const pos = e.position.getValue ? e.position.getValue(now) : null;
          if (!pos) continue;
          const d = C.Cartesian3.distance(pos, target);
          if (d < bestDist) {
            bestDist = d;
            best = e.id;
          }
        }
      }
      return best;
    }, shot.view ?? EUROPE);
    if (id) {
      await page.evaluate((i) => window.__useSelection.getState().select(i), id);
      await page.waitForTimeout(6_000);
    } else {
      console.error(`WARN ${shot.name}: no aircraft near the view to select`);
    }
  }

  if (shot.floatPanels) {
    await page.evaluate((wanted) => {
      const st = window.__useFloatingPanels.getState();
      for (const p of wanted) st.detach(p.id, p.rect);
    }, shot.floatPanels);
    await page.waitForTimeout(3_000);
  }

  if (shot.untilGone) {
    await page
      .waitForFunction((t) => !document.body.innerText.includes(t), shot.untilGone, {
        timeout: 180_000,
        polling: 2_000,
      })
      .catch(() => console.error(`WARN ${shot.name}: still shows "${shot.untilGone}"`));
  }

  // The camera moved: let the new view texture before the shutter.
  if (!shot.app) await waitGlobe(page, shot.name);
  await page.waitForTimeout(shot.wait ?? 8_000);

  const out = join(MEDIA, shot.out);
  const opts = out.endsWith('.jpeg') || out.endsWith('.jpg') ? { quality: 88 } : {};
  await page.screenshot({ path: out, ...opts });
  console.log(`saved docs/media/${shot.out}`);
  await page.close();
}

await browser.close();
