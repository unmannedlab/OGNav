// OGNav web interface: form -> /api/run, progress via server-sent events,
// input rasters and the costmap as overlays on two Leaflet maps.
'use strict';

const $ = (id) => document.getElementById(id);

const STAGES = [
  ['aoi', 'Area of interest'],
  ['lidar', 'Lidar'],
  ['imagery', 'Satellite imagery'],
  ['osm', 'OpenStreetMap'],
  ['inputs', 'Input raster'],
  ['model', 'Costmap model'],
  ['done', 'Outputs saved'],
];
const INPUT_LAYERS = [
  ['satellite', 'Satellite image'], ['height', 'Elevation'], ['slope', 'Slope'],
  ['intensity', 'Lidar intensity'], ['osm', 'OpenStreetMap'],
];
const COSTMAP_LAYERS = [['costmap', 'Cost (with OSM)'], ['terrain_costmap', 'Terrain cost (model)']];
const GRADIENTS = {
  RdYlGn_r: 'linear-gradient(90deg,#1a9850,#91cf60,#d9ef8b,#fee08b,#fc8d59,#d73027)',
  terrain: 'linear-gradient(90deg,#333399,#0099cc,#00cc66,#ffff99,#996633,#ffffff)',
  magma: 'linear-gradient(90deg,#000004,#3b0f70,#8c2981,#de4968,#fe9f6d,#fcfdbf)',
  gray: 'linear-gradient(90deg,#000,#fff)',
};
const OSM_LEGEND = [['#ff9800', 'Track / road'], ['#dc2828', 'Building'], ['#1e78ff', 'Water']];

let currentRun = null;
let events = null;
let startTime = null;
let timer = null;
let runOptions = {};

// ---------------------------------------------------------------- maps
const ESRI = 'https://server.arcgisonline.com/ArcGIS/rest/services';
function makeMap(id) {
  const map = L.map(id, { zoomControl: true }).setView([39.0, -98.0], 4);
  // labels sit above the raster overlays and do not catch clicks
  map.createPane('labels');
  map.getPane('labels').style.zIndex = 450;
  map.getPane('labels').style.pointerEvents = 'none';
  const imagery = L.tileLayer(`${ESRI}/World_Imagery/MapServer/tile/{z}/{y}/{x}`,
    { maxZoom: 19, attribution: 'Imagery &copy; Esri' });
  const osm = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',
    { maxZoom: 19, attribution: '&copy; OpenStreetMap contributors' });
  const places = L.tileLayer(`${ESRI}/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}`,
    { maxZoom: 19, pane: 'labels' });
  const roads = L.tileLayer(`${ESRI}/Reference/World_Transportation/MapServer/tile/{z}/{y}/{x}`,
    { maxZoom: 19, pane: 'labels', opacity: 0.8 });
  imagery.addTo(map);
  places.addTo(map);
  L.control.layers({ Imagery: imagery, OpenStreetMap: osm },
                   { 'Place names': places, Roads: roads }, { position: 'bottomleft' }).addTo(map);
  L.control.scale({ position: 'bottomright' }).addTo(map);
  searchControl().addTo(map);
  return map;
}

// Place search (OpenStreetMap Nominatim)
function searchControl() {
  const ctl = L.control({ position: 'topleft' });
  ctl.onAdd = (map) => {
    const box = L.DomUtil.create('form', 'search');
    box.innerHTML = '<input type="search" placeholder="Search a place…" aria-label="Search a place">';
    L.DomEvent.disableClickPropagation(box);
    L.DomEvent.disableScrollPropagation(box);
    box.addEventListener('submit', async (e) => {
      e.preventDefault();
      const input = box.querySelector('input');
      const q = input.value.trim();
      if (!q) return;
      input.disabled = true;
      try {
        const res = await fetch(`https://nominatim.openstreetmap.org/search?format=json&limit=1&q=${encodeURIComponent(q)}`);
        const hits = await res.json();
        if (!hits.length) { input.value = ''; input.placeholder = `No match for “${q}”`; return; }
        const [s, n, w, e2] = hits[0].boundingbox.map(Number);
        map.fitBounds([[s, w], [n, e2]], { maxZoom: 15 });
      } catch (err) {
        input.placeholder = 'Search failed';
      } finally {
        input.disabled = false;
      }
    });
    return box;
  };
  return ctl;
}
const views = {
  inputs: { map: makeMap('map-inputs'), overlay: null, layer: null, opacity: $('opacity-inputs'),
            legend: $('legend-inputs'), list: $('input-layers'), layers: INPUT_LAYERS },
  costmap: { map: makeMap('map-costmap'), overlay: null, layer: null, opacity: $('opacity-costmap'),
             legend: $('legend-costmap'), list: $('costmap-layers'), layers: COSTMAP_LAYERS },
};
let aoiRect = null;

function aoiBounds(lat, lon, extent) {         // approximate corners, north-up
  const dLat = extent / 2 / 111320;
  const dLon = extent / 2 / (111320 * Math.cos(lat * Math.PI / 180));
  return [[lat - dLat, lon - dLon], [lat - dLat, lon + dLon],
          [lat + dLat, lon + dLon], [lat + dLat, lon - dLon]];
}
// The area is a square on its UTM grid, so it is slightly turned on this
// north-up map (grid convergence); the server gives its exact corners.
function drawAoi(corners, fit) {
  const m = views.inputs.map;
  if (aoiRect) aoiRect.setLatLngs(corners);
  else aoiRect = L.polygon(corners, { color: '#ffd54f', weight: 2, fill: false, dashArray: '6 4' }).addTo(m);
  if (fit) m.fitBounds(aoiRect.getBounds(), { padding: [30, 30] });
}
async function aoiFromForm(fit) {
  const lat = parseFloat($('lat').value), lon = parseFloat($('lon').value);
  const ext = parseFloat($('extent').value);
  if (!(Number.isFinite(lat) && Number.isFinite(lon) && ext > 0)) return;
  drawAoi(aoiBounds(lat, lon, ext), fit);              // immediate, north-up
  try {
    const res = await fetch(`/api/aoi?lat=${lat}&lon=${lon}&extent=${ext}`);
    if (res.ok) drawAoi(await res.json(), false);      // exact UTM square
  } catch (e) { /* keep the approximate box */ }
}
['lat', 'lon', 'extent'].forEach((id) => $(id).addEventListener('change', () => aoiFromForm(true)));
// ---------------------------------------------------------- draw a box
// Drag a box: the area becomes the square covering it (same centre, side =
// longer side of the box), since the model works on square areas.
let drawing = false, drawStart = null, drawBox = null, skipClick = false;
function setDrawing(on) {
  drawing = on;
  const m = views.inputs.map;
  $('draw').classList.toggle('active', on);
  $('draw').textContent = on ? 'Drag a box… (Esc cancels)' : 'Draw area on map';
  m.getContainer().classList.toggle('drawing', on);
  if (on) { m.dragging.disable(); m.boxZoom.disable(); selectTab('inputs'); }
  else { m.dragging.enable(); m.boxZoom.enable(); drawStart = null; }
  if (!on && drawBox) { m.removeLayer(drawBox); drawBox = null; }
}
$('draw').addEventListener('click', () => setDrawing(!drawing));
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && drawing) setDrawing(false); });
views.inputs.map.on('mousedown', (e) => {
  if (!drawing) return;
  drawStart = e.latlng;
  drawBox = L.rectangle([drawStart, drawStart], { color: '#4fc3f7', weight: 2, fillOpacity: 0.1 })
    .addTo(views.inputs.map);
});
views.inputs.map.on('mousemove', (e) => {
  if (drawing && drawStart) drawBox.setBounds([drawStart, e.latlng]);
});
views.inputs.map.on('mouseup', (e) => {
  if (!drawing || !drawStart) return;
  const m = views.inputs.map;
  const b = L.latLngBounds(drawStart, e.latlng);
  const c = b.getCenter();
  const w = m.distance([c.lat, b.getWest()], [c.lat, b.getEast()]);
  const h = m.distance([b.getSouth(), c.lng], [b.getNorth(), c.lng]);
  skipClick = true;                        // the mouseup also fires a click
  setDrawing(false);
  if (Math.max(w, h) < 20) return;         // a click, not a box
  $('lat').value = c.lat.toFixed(6);
  $('lon').value = c.lng.toFixed(6);
  $('extent').value = Math.min(20000, Math.max(50, Math.round(Math.max(w, h) / 10) * 10));
  aoiFromForm(true);
});

views.inputs.map.on('click', (e) => {
  if (skipClick || drawing) { skipClick = false; return; }
  // inside the shown raster: inspect values; elsewhere: pick a new centre
  const ov = views.inputs.overlay;
  if (currentRun && ov && ov.getBounds().contains(e.latlng)) return showValues(e, views.inputs.map);
  $('lat').value = e.latlng.lat.toFixed(6);
  $('lon').value = e.latlng.lng.toFixed(6);
  aoiFromForm(false);
});
views.costmap.map.on('click', (e) => showValues(e, views.costmap.map));

// ------------------------------------------------------ lidar coverage
// Rough outlines of where public lidar downloads automatically
// (static/lidar_coverage.geojson, built by ognav.download.lidar.coverage).
// Clicks pass through to the map, so picking and drawing still work.
let coverage = null;
async function showCoverage(on) {
  const m = views.inputs.map;
  $('coverage-note').hidden = !on;
  if (!on) { if (coverage) m.removeLayer(coverage); return; }
  if (!coverage) {
    m.createPane('coverage');
    m.getPane('coverage').style.zIndex = 350;      // under the run's rasters
    try {
      const res = await fetch('/static/lidar_coverage.geojson');
      const data = await res.json();
      if (data.generated) $('coverage-date').textContent = ` (built ${data.generated})`;
      coverage = L.geoJSON(data, {
        pane: 'coverage',
        style: { color: '#00e5ff', weight: 1, fillColor: '#00e5ff', fillOpacity: 0.2 },
        onEachFeature: (f, layer) => layer.bindTooltip(f.properties.name, { sticky: true }),
      });
    } catch (e) {
      $('coverage-note').textContent = 'Could not load the coverage map.';
      return;
    }
  }
  if ($('coverage').checked) coverage.addTo(m);
}
$('coverage').addEventListener('change', (e) => {
  selectTab('inputs');
  showCoverage(e.target.checked);
});

// ------------------------------------------------------------- layers
function renderLayerList(view, available) {
  const v = views[view];
  v.list.innerHTML = '';
  for (const [name, label] of v.layers) {
    const ok = available.includes(name);
    const el = document.createElement('label');
    el.className = ok ? '' : 'unavailable';
    el.innerHTML = `<input type="radio" name="layer-${view}" value="${name}" ${ok ? '' : 'disabled'}
                    ${v.layer === name ? 'checked' : ''}> ${label}`;
    el.querySelector('input').addEventListener('change', () => showLayer(view, name));
    v.list.appendChild(el);
  }
}

async function showLayer(view, name, fit) {
  const v = views[view];
  const res = await fetch(`/api/runs/${currentRun}/layer/${name}/json`);
  if (!res.ok) return;
  const info = await res.json();
  const url = `/api/runs/${currentRun}/layer/${name}/png?t=${Date.now()}`;
  if (v.overlay) v.map.removeLayer(v.overlay);
  v.overlay = L.imageOverlay(url, info.bounds, { opacity: +v.opacity.value, interactive: false }).addTo(v.map);
  v.layer = name;
  const radio = v.list.querySelector(`input[value="${name}"]`);
  if (radio) radio.checked = true;
  v.legend.innerHTML = legendHtml(info);
  if (fit) v.map.fitBounds(info.bounds, { padding: [20, 20] });
}
for (const view of Object.keys(views)) {
  views[view].opacity.addEventListener('input', () => {
    if (views[view].overlay) views[view].overlay.setOpacity(+views[view].opacity.value);
  });
}

function fmt(x) {
  if (!Number.isFinite(x)) return '';
  return Math.abs(x) >= 100 ? x.toFixed(0) : Math.abs(x) >= 1 ? x.toFixed(1) : x.toFixed(2);
}
function legendHtml(info) {
  if (info.cmap === 'rgb') return '';
  if (info.cmap === 'osm' && info.empty) {
    return '<div class="muted">No tracks, buildings or water in OpenStreetMap here.</div>';
  }
  if (info.cmap === 'osm') {
    return OSM_LEGEND.map(([c, l]) => `<div><span class="swatch" style="background:${c}"></span>${l}</div>`).join('');
  }
  const unit = info.unit ? ` ${info.unit}` : '';
  const [lo, hi] = info.range;
  const ends = info.cmap === 'RdYlGn_r' ? ['easy', 'hard'] : [fmt(lo) + unit, fmt(hi) + unit];
  return `<div class="bar" style="background:${GRADIENTS[info.cmap] || GRADIENTS.gray}"></div>
          <div class="bar-labels"><span>${ends[0]}</span><span>${ends[1]}</span></div>`;
}

async function showValues(e, map) {
  if (!currentRun) return;
  const res = await fetch(`/api/runs/${currentRun}/value?lat=${e.latlng.lat}&lon=${e.latlng.lng}`);
  if (!res.ok) return;
  const vals = await res.json();
  const rows = Object.values(vals).map((v) =>
    `<tr><td>${v.label}</td><td>${fmt(v.value)}${v.unit ? ' ' + v.unit : ''}</td></tr>`).join('');
  const head = `<b>${e.latlng.lat.toFixed(5)}, ${e.latlng.lng.toFixed(5)}</b>`;
  L.popup().setLatLng(e.latlng)
    .setContent(`<div class="popup">${head}${rows ? `<table>${rows}</table>` : '<div>outside the area</div>'}</div>`)
    .openOn(map);
}

// ----------------------------------------------------------------- tabs
function selectTab(name) {
  document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.dataset.tab === name));
  document.querySelectorAll('.pane').forEach((p) => p.classList.toggle('active', p.id === `pane-${name}`));
  views[name].map.invalidateSize();
}
document.querySelectorAll('.tab').forEach((t) => t.addEventListener('click', () => selectTab(t.dataset.tab)));

// ------------------------------------------------------------- progress
const stageState = {};
function setStage(name, state, note) {
  stageState[name] = state;
  const li = $(`stage-${name}`);
  li.className = state;
  li.querySelector('.note').textContent = note || '';
}
function resetStages() {
  $('stages').innerHTML = STAGES.map(([k, label]) =>
    `<li id="stage-${k}"><span class="dot"></span>${label}<span class="note"></span></li>`).join('');
  STAGES.forEach(([k]) => { stageState[k] = 'pending'; });
}
function failRunning() {
  STAGES.forEach(([k]) => { if (stageState[k] === 'running') setStage(k, 'failed'); });
}
function log(line, cls) {
  const box = $('log');
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 30;
  const div = document.createElement('div');
  if (cls) div.className = cls;
  div.textContent = line;
  box.appendChild(div);
  if (atBottom) box.scrollTop = box.scrollHeight;
}
function setRunning(on) {
  $('run').disabled = on;
  $('run').textContent = on ? 'Running…' : 'Generate costmap';
}
function startClock() {
  startTime = Date.now();
  clearInterval(timer);
  timer = setInterval(() => {
    const s = Math.round((Date.now() - startTime) / 1000);
    $('elapsed').textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  }, 1000);
}

async function refreshInputs(fit) {
  const runs = await (await fetch('/api/runs')).json();
  const r = runs.find((x) => x.run === currentRun);
  const avail = r ? r.layers : [];
  renderLayerList('inputs', avail);
  const pick = views.inputs.layer && avail.includes(views.inputs.layer) ? views.inputs.layer
    : ['height', 'satellite'].find((n) => avail.includes(n));
  if (pick) await showLayer('inputs', pick, fit);
  return avail;
}

function handleEvent(ev) {
  if (ev.kind === 'log') {
    log(ev.line, /error|Traceback|failed/i.test(ev.line) ? 'err' : '');
  } else if (ev.kind === 'stage') {
    const info = ev.info;
    switch (ev.stage) {
      case 'aoi':
        setStage('aoi', 'done', `${Math.round(info.extent)} m`);
        ['lidar', 'imagery', 'osm'].forEach((k) => setStage(k, 'running'));
        drawAoi(info.corners, true);
        break;
      case 'imagery':
        setStage('imagery', 'done');
        refreshInputs(false);
        break;
      case 'osm':
        setStage('osm', info ? 'done' : 'skipped', info ? '' : 'none');
        break;
      case 'lidar':
        setStage('lidar', 'done', info ? `${info.source}${info.date && info.date !== 'None' ? ' · ' + info.date.slice(0, 4) : ''}` : '');
        setStage('inputs', 'running');
        break;
      case 'inputs':
        setStage('inputs', 'done', `${info[1]}×${info[0]}`);
        if (views.inputs.layer === 'satellite') views.inputs.layer = null;   // switch to height
        if (runOptions.inputs_only) setStage('model', 'skipped');
        else setStage('model', 'running');
        refreshInputs(false);
        break;
      case 'model':
        setStage('model', 'running', info);
        break;
      case 'done':
        // device is null when the model was not run (inputs only)
        setStage('model', info.device ? 'done' : 'skipped', info.device || 'skipped');
        setStage('done', 'done');
        break;
    }
  } else if (ev.kind === 'finished') {
    clearInterval(timer);
    events.close();
    events = null;
    setRunning(false);
    if (ev.ok) {
      loadRun(currentRun, false);
    } else {
      failRunning();
      log(`Failed: ${ev.error}`, 'err');
    }
    loadRuns();
  }
}

function listen(from) {
  if (events) events.close();
  events = new EventSource(`/api/events?from=${from || 0}`);
  events.onmessage = (m) => handleEvent(JSON.parse(m.data));
}

// ------------------------------------------------------------------ run
$('form').addEventListener('submit', async (e) => {
  e.preventDefault();
  $('form-error').hidden = true;
  runOptions = {
    lat: $('lat').value, lon: $('lon').value, extent: $('extent').value,
    resolution: $('resolution').value, lidar: $('lidar').value.trim(),
    lidar_epsg: $('lidar_epsg').value, lidar_source: $('lidar_source').value,
    device: $('device').value, no_osm: $('no_osm').checked, inputs_only: $('inputs_only').checked,
  };
  const res = await fetch('/api/run', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(runOptions),
  });
  const body = await res.json();
  if (!res.ok) {
    $('form-error').textContent = body.error;
    $('form-error').hidden = false;
    return;
  }
  currentRun = body.run;
  $('run-name').textContent = currentRun;
  setRunning(true);
  $('log').innerHTML = '';
  resetStages();
  setStage('aoi', 'running');
  views.inputs.layer = null;
  for (const v of Object.values(views)) { if (v.overlay) { v.map.removeLayer(v.overlay); v.overlay = null; } v.legend.innerHTML = ''; }
  renderLayerList('inputs', []);
  document.querySelector('.tab[data-tab="costmap"]').disabled = true;
  selectTab('inputs');
  startClock();
  listen(0);
});

// -------------------------------------------------------------- results
async function loadRun(run, fromList) {
  currentRun = run;
  history.replaceState(null, '', `?run=${encodeURIComponent(run)}`);
  const m = run.match(/^aoi_(-?[\d.]+)_(-?[\d.]+)_(\d+)m$/);   // fill the form from the run name
  if (m) { $('lat').value = m[1]; $('lon').value = m[2]; $('extent').value = m[3]; aoiFromForm(false); }
  $('run-name').textContent = run;
  const avail = await refreshInputs(fromList);
  const hasCost = avail.includes('costmap');
  const tab = document.querySelector('.tab[data-tab="costmap"]');
  tab.disabled = !hasCost;
  renderLayerList('costmap', avail);
  renderDownloads(avail);
  if (hasCost) {
    selectTab('costmap');
    await showLayer('costmap', views.costmap.layer || 'costmap', true);
    renderStats();
  } else {
    selectTab('inputs');
  }
}

function renderDownloads(avail) {
  const files = [];
  if (avail.includes('costmap')) files.push('costmap.tif', 'costmap.npy', 'terrain_costmap.tif', 'costmap.png');
  if (avail.includes('height')) files.push('inputs.tif');
  files.push('metadata.json');
  $('downloads').innerHTML = files.map((f) =>
    `<a href="/api/runs/${currentRun}/file/${f}" download>${f}</a>`).join('');
}

async function renderStats() {
  const res = await fetch(`/api/runs/${currentRun}/meta`);
  if (!res.ok) { $('stats').textContent = ''; return; }
  const m = await res.json();
  const lid = m.sources && m.sources.lidar ? m.sources.lidar : {};
  $('stats').innerHTML = `${m.shape[1]}×${m.shape[0]} cells · ${m.resolution_m} m · EPSG:${m.epsg}<br>
    Lidar: ${lid.source || '?'}${lid.collection && typeof lid.collection === 'string' ? ' (' + lid.collection + ')' : ''}`;
}

async function loadRuns() {
  const runs = await (await fetch('/api/runs')).json();
  const ul = $('runs');
  if (!runs.length) { ul.innerHTML = '<li class="muted">None yet</li>'; return; }
  ul.innerHTML = '';
  for (const r of runs) {
    const li = document.createElement('li');
    const done = r.layers.includes('costmap') ? 'costmap' : r.layers.includes('height') ? 'inputs only' : 'incomplete';
    li.innerHTML = `${r.run}<br><span class="tag">${done}${r.created ? ' · ' + r.created.replace('T', ' ') : ''}</span>`;
    li.addEventListener('click', () => {
      if (r.center) { $('lat').value = r.center.lat; $('lon').value = r.center.lon; }
      if (r.extent_m) $('extent').value = Math.round(r.extent_m);
      aoiFromForm(false);
      loadRun(r.run, true);
    });
    ul.appendChild(li);
  }
}

$('open-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  $('open-error').hidden = true;
  const res = await fetch('/api/open', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path: $('open-path').value }),
  });
  const body = await res.json();
  if (!res.ok) { $('open-error').textContent = body.error; $('open-error').hidden = false; return; }
  await loadRuns();
  loadRun(body.run, true);
});

// ----------------------------------------------------------------- init
resetStages();
renderLayerList('inputs', []);
renderLayerList('costmap', []);
loadRuns().then(() => {
  const run = new URLSearchParams(location.search).get('run');   // ?run=<name> opens a run
  if (run) loadRun(run, true);
});
fetch('/api/job').then((r) => r.json()).then((job) => {
  if (job.run && !job.finished) {          // page reloaded during a run: replay its events
    currentRun = job.run;
    $('run-name').textContent = job.run;
    setRunning(true);
    setStage('aoi', 'running');
    startClock();
    listen(0);
  }
});
