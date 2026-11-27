// DM-only "Table" block on the battle map: steer the table display (send my view,
// follow me, auto, whole map, blank), open / close it on a chosen machine, copy its
// link, and outline on the DM's map what the table shows right now.
// Hand-written; mounted by index.js after the generated map.js. Never touches map.js state:
// it reads the DOM (#map-viewport scroll, #map-grid size) and the exposed globals.
import { api, ApiError } from '../../../api.js';
import { html, render } from '../../../lib/dom.js';
import { toast } from '../../../ui/toast.js';

const BASE = '/ttrpg/table';
const FOLLOW_MS = 250;     // at most one follow post per 250 ms, plus a trailing one
const TICK_MS = 5000;      // re-check active map / open state / current view
const NOT_ACTIVE = 'Activate this map to use the table display';
const ONLY_2D = '2D view only';

export function mountTableControl(ctx, d) {
  const sidebar = document.getElementById('sidebar');
  const viewport = document.getElementById('map-viewport');
  const mapEl = document.getElementById('map-grid');
  if (!sidebar || !viewport || !mapEl) return () => {};
  const mapId = window.MAP_ID ?? d.bm.map_id;
  const cols = () => window.GRID_COLS || d.bm.grid_cols;
  const rows = () => window.GRID_ROWS || d.bm.grid_rows;

  let dead = false;
  let active = !!(d.bm.is_active && d.sess && d.sess.status === 'active');   // re-checked against the server
  let in3d = false;
  let follow = false;
  let lastPost = 0, followTimer = null;
  let ticket = 0, applied = 0;   // each read / post takes a ticket; an older reply never overwrites a newer one
  let tokenPath = null;
  let displays = [], openOn = null;
  const offs = [];

  // ── markup ──────────────────────────────────────────────────────────────────────
  const box = document.createElement('div');
  box.id = 'tbl-control';
  render(box, html`<div class="sidebar-section-title mt-3">Table</div>
    <label class="fx-label mb-0" for="tbl-target" style="font-size:.72rem;">Show table on</label>
    <select id="tbl-target" class="form-select form-select-sm mb-1" style="font-size:.75rem;"><option value="local">This machine</option></select>
    <div class="d-flex gap-1 mb-1"><button type="button" id="tbl-open" class="btn btn-sm btn-outline-secondary flex-fill py-0" title="Open the table display full-screen on the chosen machine">Open</button><button type="button" id="tbl-close" class="btn btn-sm btn-outline-secondary flex-fill py-0" title="Close the table display on the chosen machine">Close</button></div>
    <div id="tbl-status" class="small text-muted mb-1" style="font-size:.7rem;">Not open</div>
    <div id="tbl-inactive" class="small mb-1" style="display:none;font-size:.7rem;color:var(--ttrpg-accent);">${NOT_ACTIVE}</div>
    <button type="button" id="tbl-send" class="btn btn-sm btn-ttrpg w-100 mb-1 py-0" title="Show the table exactly what you see now">Send view to table</button>
    <label class="d-flex align-items-center gap-1 mb-1" id="tbl-follow-label" style="font-size:.75rem;cursor:pointer;" title="Send every pan and zoom to the table while ticked"><input type="checkbox" id="tbl-follow"> Follow me</label>
    <div class="d-flex gap-1 mb-1"><button type="button" id="tbl-auto" class="btn btn-sm btn-outline-secondary flex-fill px-1 py-0" style="font-size:.7rem;" title="Automatic camera: frames the party, pushes in on whoever moved last">Auto</button><button type="button" id="tbl-whole" class="btn btn-sm btn-outline-secondary flex-fill px-1 py-0" style="font-size:.7rem;" title="Show the whole map">Whole map</button><button type="button" id="tbl-blank" class="btn btn-sm btn-outline-secondary flex-fill px-1 py-0" style="font-size:.7rem;" title="Show the title card">Blank</button></div>
    <div class="d-flex gap-1 mb-1"><input type="text" id="tbl-link" readonly class="form-control form-control-sm" style="font-size:.65rem;min-width:0;" placeholder="Link…" aria-label="Table display link"><button type="button" id="tbl-copy" class="btn btn-sm btn-outline-secondary py-0" title="Copy the table display link">Copy</button></div>`);
  const hint = [...sidebar.querySelectorAll('.sidebar-section-title')].find(el => el.textContent.trim() === 'Hint');
  if (hint) sidebar.insertBefore(box, hint); else sidebar.appendChild(box);
  const $ = id => box.querySelector('#' + id);
  const sel = $('tbl-target'), status = $('tbl-status'), followBox = $('tbl-follow');

  // ── frame outline (percent of the map, so zoom needs no redraw) ────────────────
  const frame = document.createElement('div');
  frame.id = 'tbl-frame';
  frame.style.cssText = 'position:absolute;display:none;pointer-events:none;z-index:15;box-sizing:border-box;'
    + 'border:2px dashed var(--ttrpg-accent);';
  mapEl.appendChild(frame);

  function showView(v, t) {
    if (!v || typeof v !== 'object' || t < applied) return;
    applied = t;
    let r = null;
    if (v.map_id === mapId && v.mode === 'rect') r = [v.x1, v.y1, v.x2, v.y2];
    else if (v.map_id === mapId && v.mode === 'whole') r = [0, 0, cols(), rows()];
    if (!r) { frame.style.display = 'none'; return; }
    const c = cols(), rw = rows();
    Object.assign(frame.style, {
      left: (r[0] / c * 100) + '%', top: (r[1] / rw * 100) + '%',
      width: ((r[2] - r[0]) / c * 100) + '%', height: ((r[3] - r[1]) / rw * 100) + '%',
      display: 'block',
    });
  }

  // ── enable / disable ───────────────────────────────────────────────────────────
  const VIEW_IDS = ['tbl-auto', 'tbl-whole', 'tbl-blank', 'tbl-send', 'tbl-follow-label'];
  for (const id of VIEW_IDS) $(id).dataset.title = $(id).title;
  function paint() {
    const off = !active;
    $('tbl-inactive').style.display = off ? '' : 'none';
    for (const id of VIEW_IDS) {
      const only2d = in3d && (id === 'tbl-send' || id === 'tbl-follow-label');
      const el = id === 'tbl-follow-label' ? followBox : $(id);
      el.disabled = off || only2d;
      $(id).title = off ? NOT_ACTIVE : only2d ? ONLY_2D : $(id).dataset.title;
    }
    if ((off || in3d) && follow) setFollow(false);
  }

  function paintStatus() {
    const hit = displays.find(x => x.id === openOn);
    status.textContent = openOn ? `Open on ${hit ? hit.label : openOn}` : 'Not open';
  }

  // ── the DM's visible rect, in grid cells ─────────────────────────────────────────
  function visibleRect() {
    const cell = mapEl.offsetWidth / cols();
    if (!(cell > 0)) return null;
    const left = viewport.scrollLeft - mapEl.offsetLeft, top = viewport.scrollTop - mapEl.offsetTop;
    return { x1: left / cell, y1: top / cell,
             x2: (left + viewport.clientWidth) / cell, y2: (top + viewport.clientHeight) / cell };
  }

  async function postView(mode, isFollow = false) {
    if (dead) return;
    const body = { map_id: mapId, mode, x1: 0, y1: 0, x2: 0, y2: 0 };
    if (mode === 'rect') { const r = visibleRect(); if (!r) return; Object.assign(body, r); }
    if (isFollow) body.follow = true;
    const t = ++ticket;
    try {
      const rec = await api.post(BASE + '/view', body, { quiet: true });
      if (!dead) showView(rec, t);
    } catch (e) {
      if (dead) return;
      if (e instanceof ApiError && e.code === 'not_active_map') { active = false; paint(); }
      if (isFollow) setFollow(false);
      toast.error(e.message || 'The table did not take that view.');
    }
  }

  // ── follow me ──────────────────────────────────────────────────────────────────
  function followNow() {
    if (!follow || dead) return;
    const wait = FOLLOW_MS - (Date.now() - lastPost);
    if (wait <= 0) { lastPost = Date.now(); postView('rect', true); return; }
    if (!followTimer) followTimer = setTimeout(() => { followTimer = null; followNow(); }, wait);
  }
  function setFollow(on) {
    follow = !!on;
    followBox.checked = follow;
    if (!follow && followTimer) { clearTimeout(followTimer); followTimer = null; }
    if (follow) followNow();
  }
  const onScroll = () => followNow();
  viewport.addEventListener('scroll', onScroll, { passive: true });
  offs.push(() => viewport.removeEventListener('scroll', onScroll));
  if (window.ResizeObserver) {
    const ro = new ResizeObserver(() => followNow());   // zoom resizes the map; a window resize the viewport
    ro.observe(mapEl); ro.observe(viewport);
    offs.push(() => ro.disconnect());
  }

  // ── 3D: Send / Follow are 2D only ────────────────────────────────────────────────
  const overlay = document.getElementById('bm3d-overlay');
  if (overlay && window.MutationObserver) {
    const mo = new MutationObserver(() => {
      const now = overlay.style.display !== 'none';
      if (now !== in3d) { in3d = now; paint(); }
    });
    mo.observe(overlay, { attributes: true, attributeFilter: ['style'] });
    offs.push(() => mo.disconnect());
  }
  // "Set Active" swaps its button for a badge without a reload: re-check at once.
  const header = document.getElementById('set-active-btn')?.parentElement;
  if (header && window.MutationObserver) {
    const mo = new MutationObserver(() => checkActive());
    mo.observe(header, { childList: true });
    offs.push(() => mo.disconnect());
  }

  // ── server reads ─────────────────────────────────────────────────────────────────
  async function checkActive() {
    try {
      const r = await api.get('/api/v1/battlemap/active', { quiet: true });
      if (dead) return;
      const now = !!r && r.map_id === mapId;
      if (now !== active) { active = now; paint(); }
    } catch (e) { /* keep the last answer */ }
  }
  async function loadDisplays() {
    try {
      const r = await api.get(BASE + '/displays', { quiet: true });
      if (dead || !r) return;
      displays = Array.isArray(r.displays) ? r.displays : [];
      openOn = r.open_on || null;
      const keep = sel.value;
      const ids = displays.map(x => x.id).join('\n');
      if (sel.dataset.ids !== ids) {
        sel.dataset.ids = ids;
        sel.replaceChildren(...displays.map(x => new Option(x.label, x.id)));
        sel.value = displays.some(x => x.id === keep) && sel.dataset.picked ? keep
          : (openOn && displays.some(x => x.id === openOn) ? openOn : 'local');
      }
      paintStatus();
    } catch (e) { /* status stays as it was */ }
  }
  async function readView() {
    if (!tokenPath) return;
    const t = ++ticket;
    try {
      const res = await fetch(tokenPath.replace(BASE, BASE + '/view'), { cache: 'no-store' });
      if (!res.ok || dead) return;
      const v = await res.json();
      if (!dead) showView(v, t);
    } catch (e) { /* outline stays */ }
  }
  async function loadLink() {
    try {
      const r = await api.get(BASE + '/link', { quiet: true });
      if (dead || !r || !r.path) return;
      tokenPath = r.path;
      $('tbl-link').value = location.origin + r.path;
      readView();
    } catch (e) { $('tbl-link').placeholder = 'Link unavailable'; }
  }
  const tick = setInterval(() => { if (!document.hidden) { checkActive(); loadDisplays(); if (!follow) readView(); } }, TICK_MS);
  offs.push(() => clearInterval(tick));

  // ── buttons ────────────────────────────────────────────────────────────────────
  async function display(action) {
    const target = sel.value;
    const label = (displays.find(x => x.id === target) || {}).label || target;
    const btn = $(action === 'open' ? 'tbl-open' : 'tbl-close');
    btn.disabled = true;
    try {
      const r = await api.post(`${BASE}/display/${action}`, { target }, { quiet: true });
      if (dead) return;
      openOn = (r && r.open_on) || null;
      paintStatus();
      toast.info(action === 'open' ? `Table display open on ${label}.` : `Table display closed on ${label}.`);
    } catch (e) {
      if (!dead) toast.error(e instanceof ApiError ? e.message : 'Could not reach ScenePlay.');
    } finally { btn.disabled = false; }
  }
  async function copyLink() {
    const el = $('tbl-link');
    if (!el.value) return;
    try { await navigator.clipboard.writeText(el.value); toast.info('Table link copied.'); }
    catch (e) { el.select(); toast.info('Press Ctrl+C to copy.'); }
  }
  const on = (id, ev, fn) => { const el = $(id); el.addEventListener(ev, fn); offs.push(() => el.removeEventListener(ev, fn)); };
  on('tbl-target', 'change', () => { sel.dataset.picked = '1'; });
  on('tbl-open', 'click', () => display('open'));
  on('tbl-close', 'click', () => display('close'));
  on('tbl-send', 'click', () => postView('rect'));
  on('tbl-auto', 'click', () => { setFollow(false); postView('auto'); });
  on('tbl-whole', 'click', () => { setFollow(false); postView('whole'); });
  on('tbl-blank', 'click', () => { setFollow(false); postView('blank'); });
  on('tbl-follow', 'change', () => setFollow(followBox.checked));
  on('tbl-copy', 'click', copyLink);

  paint();
  checkActive();
  loadDisplays();
  loadLink();

  return function dispose() {
    setFollow(false);
    dead = true;
    offs.forEach(fn => { try { fn(); } catch (e) { /* already gone */ } });
    frame.remove();
    box.remove();
  };
}
