// Utilities → Bluetooth Speakers card: pair a speaker, pick where the box's
// sound plays. API: routers/bluetooth.py (integrations/bluetooth.py does the
// work). Remote players and OBS never depend on what is chosen here.
import { html, render } from '../../../lib/dom.js';
import { api, ApiError } from '../../../api.js';
import { toast } from '../../../ui/toast.js';

const muted = 'font-size:.85em;color:var(--sp-muted);';
const B = '/api/v1/bluetooth/';

function signal(rssi) {
  if (rssi == null) return '';
  return rssi >= -60 ? 'strong signal' : rssi >= -75 ? 'good signal' : 'weak signal';
}

export async function mountBluetooth(el, ctx, isDm) {
  let st = null, outs = [], found = null, busy = false, login = false;

  const load = async () => {
    login = false;
    try {
      st = await api.get(B + 'status', { quiet: true });
    } catch (e) {
      login = e instanceof ApiError && e.status === 401;
      st = { available: false, reason: login ? '' : 'ScenePlay did not answer. If it was just updated, restart it.' };
    }
    outs = [];
    if (st.available) outs = (await api.get(B + 'outputs', { quiet: true }).catch(() => ({ outputs: [] }))).outputs || [];
  };

  const draw = () => {
    if (login) {
      render(el, html`<p style="margin:6px 0;"><a href="/login?next=/utilities">Log in with a DM account</a> to set up Bluetooth speakers.</p>`);
      return;
    }
    if (!st.available) {
      render(el, html`<p style="margin:6px 0;"><b>Not available.</b> <span style="${muted}">${st.reason || ''}</span></p>
        <p style="${muted}">Pairs a Bluetooth speaker and plays the table's music and video through it. Linux / Raspberry Pi only.</p>`);
      return;
    }
    const a = st.adapter || {};
    const off = a.blocked || !a.powered;
    const ro = isDm && st.writes_allowed ? '' : 'disabled';
    const cur = outs.find(o => o.default);
    const chosen = st.speakers.find(s => s.chosen);
    const away = chosen && !chosen.connected && cur
      ? html`<p style="${muted}margin:2px 0;">${chosen.name} is not connected — playing through <b>${cur.label}</b>.${st.paused ? ' Press Connect to use it again.' : ''}</p>` : '';
    const unstable = st.unstable && chosen
      ? html`<p class="alert alert-warning py-1 px-2" style="font-size:.85em;margin:4px 0;">${chosen.name} kept disconnecting, so automatic reconnect has stopped. Many speakers drop the link when nothing is playing. Press Connect when you want to use it.</p>` : '';
    if (off) {
      render(el, html`<p style="margin:6px 0;"><b>Bluetooth is switched off.</b></p>
        ${isDm ? html`<button type="button" class="btn btn-sm btn-primary" data-bt="power" ${ro}>Turn Bluetooth on</button>` : ''}`);
      return;
    }
    render(el, html`
      <p style="margin:6px 0;"><b>Bluetooth is on</b>${a.name ? html` <span style="${muted}">· ${a.name}</span>` : ''}</p>
      <label for="bt-out" style="font-size:.9em;"><b>Play through</b></label>
      <div class="d-flex gap-2 align-items-center flex-wrap" style="margin:4px 0;">
        <select id="bt-out" class="form-select form-select-sm" style="max-width:340px;" ${ro}>
          ${outs.length ? outs.map(o => html`<option value="${o.name}" ${o.default ? 'selected' : ''}>${o.label}${o.bluetooth ? ' (Bluetooth)' : ''}</option>`)
            : html`<option value="">No audio outputs found</option>`}
        </select></div>
      ${away}
      ${unstable}
      <p style="${muted}margin:2px 0 8px;">Music and scene video on this box follow this choice. Remote players and OBS are not affected.</p>
      <b style="font-size:.9em;">Paired speakers</b>
      ${st.speakers.length ? html`<table style="margin:4px 0 8px;font-size:.9em;">${st.speakers.map(s => html`<tr>
          <td style="border:none;padding-right:12px;">${s.name}</td>
          <td style="border:none;padding-right:12px;">${s.connected ? html`<b style="color:var(--sp-ok, #3c9a5f);">Connected</b>` : html`<span style="${muted}">Not connected</span>`}</td>
          <td style="border:none;">${isDm ? html`<button type="button" class="btn btn-outline-secondary btn-sm" data-bt="${s.connected ? 'disconnect' : 'connect'}" data-mac="${s.mac}" data-name="${s.name}" ${ro}>${s.connected ? 'Disconnect' : 'Connect'}</button>
            <button type="button" class="btn btn-outline-danger btn-sm" data-bt="forget" data-mac="${s.mac}" data-name="${s.name}" ${ro}>Forget</button>` : ''}</td></tr>`)}</table>`
        : html`<p style="${muted}margin:4px 0 8px;">None yet.</p>`}
      ${isDm ? html`
        <button type="button" class="btn btn-sm btn-outline-secondary" data-bt="scan" ${ro}>Scan for speakers</button>
        <p style="${muted}margin:4px 0;">Scanning can cause a short Wi-Fi stutter on a Raspberry Pi. Avoid it while a stream is live.</p>
        ${found === null ? '' : found.length ? html`<table style="margin:4px 0 8px;font-size:.9em;">${found.map(d => html`<tr>
            <td style="border:none;padding-right:12px;">${d.name}</td>
            <td style="border:none;padding-right:12px;${muted}">${signal(d.rssi)}</td>
            <td style="border:none;">${d.paired ? html`<span style="${muted}">already paired</span>`
              : html`<button type="button" class="btn btn-primary btn-sm" data-bt="pair" data-mac="${d.mac}" data-name="${d.name}" ${ro}>Pair</button>`}</td></tr>`)}</table>`
          : html`<p style="${muted}margin:4px 0 8px;">No speakers found. Put the speaker in pairing mode (usually: hold its Bluetooth button until it blinks) and scan again.</p>`}
        <label style="display:block;margin:8px 0 2px;"><input type="checkbox" id="bt-auto" ${st.auto_reconnect ? 'checked' : ''} ${ro}> Reconnect the speaker automatically</label>
        ${st.writes_allowed ? '' : html`<p class="alert alert-warning py-1 px-2" style="font-size:.85em;">Bluetooth control is off on this instance (dev / test server).</p>`}`
        : html`<p style="margin:6px 0;"><a href="/login?next=/utilities">Log in with a DM account</a> to change Bluetooth speakers.</p>`}`);
  };

  const refresh = async () => { await load(); draw(); };

  // One request at a time from this card; the button shows what is happening.
  const run = async (btn, label, fn) => {
    if (busy) return;
    busy = true;
    const old = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = label; }
    try { await fn(); } catch (e) { if (!(e instanceof ApiError)) throw e; /* toasted by api.js */ } finally {
      busy = false;
      if (btn && btn.isConnected) { btn.disabled = false; btn.textContent = old; }
      await refresh();
    }
  };

  ctx.on(el, 'click', e => {
    const b = e.target.closest('[data-bt]');
    if (!b || b.disabled) return;
    const { bt: act, mac, name } = b.dataset;
    if (act === 'power') return run(b, 'Turning on…', async () => { await api.post(B + 'power'); toast.success('Bluetooth is on'); });
    if (act === 'scan') return run(b, 'Scanning… (about 15 seconds)', async () => { found = (await api.post(B + 'scan')).devices || []; });
    if (act === 'pair') return run(b, 'Pairing…', async () => {
      await api.post(B + 'pair', { mac });
      found = null;
      toast.success(`${name} is paired and playing`);
    });
    if (act === 'connect') return run(b, 'Connecting…', async () => { await api.post(B + 'connect', { mac }); toast.success(`Playing through ${name}`); });
    if (act === 'disconnect') return run(b, 'Disconnecting…', async () => { await api.post(B + 'disconnect', { mac }); });
    if (act === 'forget') {
      if (!confirm(`Forget "${name}"? It will have to be paired again before it can be used.`)) return;
      return run(b, 'Forgetting…', async () => { await api.post(B + 'forget', { mac }); toast.success('Forgotten'); });
    }
  });
  ctx.on(el, 'change', e => {
    if (e.target.id === 'bt-out' && e.target.value) {
      const name = e.target.value;
      run(null, '', async () => { await api.post(B + 'output', { name }); toast.success('Output changed'); });
    } else if (e.target.id === 'bt-auto') {
      const on = e.target.checked;
      run(null, '', async () => { await api.post(B + 'settings', { auto_reconnect: on }); toast.success('Saved'); });
    }
  });

  await refresh();
  ctx.every(5000, async () => {
    if (busy || !el.isConnected || !el.closest('details')?.open) return;
    if (el.contains(document.activeElement) && document.activeElement.tagName === 'SELECT') return;   // a dropdown is open
    try { await refresh(); } catch (e) { /* next tick */ }
  });
}
