// Shared 2D map drawing (OBS map source + table display). Classic script: defines window.SPMapDraw.
(function () {
  const NS = 'http://www.w3.org/2000/svg';

  function svg(tag, attrs) {
    const n = document.createElementNS(NS, tag);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    return n;
  }
  function hpColor(p) { return p > 50 ? '#3fa14a' : p > 20 ? '#c9a227' : '#c0392b'; }

  // Square cells matter more than filling the frame: a stretched grid puts
  // every token slightly off its square.
  // w/h default to the window; the table page passes its (rotated) stage size.
  function fitBox(cols, rows, w, h) {
    if (w == null) w = window.innerWidth;
    if (h == null) h = window.innerHeight;
    const cell = Math.min(w / cols, h / rows);
    return { cell, w: cell * cols, h: cell * rows };
  }

  function drawGrid(g, cols, rows, cell) {
    g.innerHTML = '';
    g.setAttribute('width', cell * cols);
    g.setAttribute('height', cell * rows);
    for (let x = 1; x < cols; x++) {
      g.appendChild(svg('line', {x1: x * cell, y1: 0, x2: x * cell, y2: cell * rows,
                                 stroke: '#000', 'stroke-width': 1}));
    }
    for (let y = 1; y < rows; y++) {
      g.appendChild(svg('line', {x1: 0, y1: y * cell, x2: cell * cols, y2: y * cell,
                                 stroke: '#000', 'stroke-width': 1}));
    }
  }

  const CONE_HALF_RAD = 26.57 * Math.PI / 180;   // same as the battle map (map.js)

  function drawEffects(host, effects, cell) {
    host.innerHTML = '';
    host.setAttribute('width', host.parentNode.clientWidth);
    host.setAttribute('height', host.parentNode.clientHeight);
    (effects || []).forEach(e => {
      const px = e.anchor_x * cell, py = e.anchor_y * cell;
      const dim = (e.size_ft / 5) * cell;
      let shape = null;
      if (e.shape === 'circle') {
        shape = svg('circle', {cx: px, cy: py, r: dim});
      } else if (e.shape === 'square') {
        shape = svg('rect', {x: px - dim, y: py - dim, width: dim * 2, height: dim * 2});
      } else if (e.shape === 'line') {
        // One cell (5 ft) wide, like the DM's map.
        const th = (e.angle || 0) * Math.PI / 180, hw = cell * 0.5;
        const nx = -Math.sin(th), ny = Math.cos(th);
        const ex = dim * Math.cos(th), ey = dim * Math.sin(th);
        shape = svg('polygon', {points: [
          [px + nx * hw, py + ny * hw], [px + ex + nx * hw, py + ey + ny * hw],
          [px + ex - nx * hw, py + ey - ny * hw], [px - nx * hw, py - ny * hw],
        ].map(p => p[0].toFixed(1) + ',' + p[1].toFixed(1)).join(' ')});
      } else if (e.shape === 'cone') {
        // A pie slice with the DM map's spread (width = length at the far end).
        const th = (e.angle || 0) * Math.PI / 180, spread = CONE_HALF_RAD;
        const p1 = [px + dim * Math.cos(th - spread), py + dim * Math.sin(th - spread)];
        const p2 = [px + dim * Math.cos(th + spread), py + dim * Math.sin(th + spread)];
        shape = svg('path', {d: `M ${px.toFixed(1)} ${py.toFixed(1)} L ${p1[0].toFixed(1)} ${p1[1].toFixed(1)} `
          + `A ${dim.toFixed(1)} ${dim.toFixed(1)} 0 0 1 ${p2[0].toFixed(1)} ${p2[1].toFixed(1)} Z`});
      }
      if (!shape) return;
      shape.setAttribute('fill', e.fill_color || '#ff4400');
      shape.setAttribute('fill-opacity', e.fill_opacity != null ? e.fill_opacity : .35);
      shape.setAttribute('stroke', e.border_color || '#ff8800');
      host.appendChild(shape);
    });
  }

  // Solid, never translucent: this is the audience's view, and the DM's
  // see-through peek would give away what the party hasn't uncovered.
  //
  // Soft edges exactly like the table's map: every rect goes into ONE group
  // that is blurred as a whole. Blurring rects individually would leave
  // lighter seams wherever two boxes touch — the union has to be blurred, not
  // its parts. The table uses an 80px fade at a 64px cell, so the sigma is
  // kept proportional to cell size and reads the same at any canvas size.
  const FOG_FADE_CELLS = 80 / 3 / 64;      // sigma as a fraction of one cell

  function drawFog(host, fog, cell) {
    host.innerHTML = '';
    host.setAttribute('width', host.parentNode.clientWidth);
    host.setAttribute('height', host.parentNode.clientHeight);
    if (!fog || !fog.length) return;
    const g = svg('g', {});
    // A gaussian blur's visible transition spans ~3 sigma, so this reads as a
    // fade centred on each box edge rather than a hard cut.
    g.style.filter = `blur(${(cell * FOG_FADE_CELLS).toFixed(2)}px)`;
    fog.forEach(r => {
      g.appendChild(svg('rect', {
        x: r.x1 * cell, y: r.y1 * cell,
        width: (r.x2 - r.x1) * cell, height: (r.y2 - r.y1) * cell,
        fill: '#05060a'}));
    });
    host.appendChild(g);
  }

  function drawTokens(host, tokens, cell) {
    host.innerHTML = '';
    (tokens || []).forEach(t => {
      const span = Math.max(1, t.size_squares || 1);
      const d = document.createElement('div');
      d.className = 'token';
      d.style.left = (t.col * cell) + 'px';
      d.style.top = (t.row * cell) + 'px';
      d.style.width = (span * cell) + 'px';
      d.style.height = (span * cell) + 'px';

      const disc = document.createElement('div');
      disc.className = 'disc';
      disc.style.setProperty('--ring', t.color || '#4a9eff');
      if (t.image_url) disc.style.backgroundImage = `url("${t.image_url}")`;
      else disc.textContent = (t.name || '?').slice(0, 2).toUpperCase();
      disc.style.fontSize = Math.max(11, cell * span * 0.3) + 'px';
      d.appendChild(disc);

      const hp = document.createElement('div');
      hp.className = 'hp';
      const bar = document.createElement('i');
      bar.style.width = Math.max(0, Math.min(100, t.hp_pct)) + '%';
      bar.style.background = hpColor(t.hp_pct);
      hp.appendChild(bar);
      d.appendChild(hp);

      const nm = document.createElement('div');
      nm.className = 'nm';
      nm.textContent = t.name || '';
      nm.style.fontSize = Math.max(10, cell * 0.22) + 'px';
      d.appendChild(nm);

      host.appendChild(d);
    });
  }

  function posSignature(tokens) {
    return (tokens || []).map(t => `${t.col},${t.row},${t.size_squares || 1}`).join(';');
  }

  // A close-up on one character: how much room to leave around them, and how
  // far in it may push. Its own ceiling because the action camera's max is
  // tuned for framing the whole party, which is far too wide for one person.
  const CLOSEUP_PAD_CELLS = 4;
  const CLOSEUP_MAX = 4;

  // state is owned by the caller: { lastMoveAt } (epoch ms of the last token move).
  function frameFor(d, fit, state) {
    const cfg = d.zoom || {};
    const boxW = fit.w, boxH = fit.h;
    if (!d.tokens || !d.tokens.length) return {s: 1, x: 0, y: 0};

    // An explicit close-up outranks the action camera and does NOT time out:
    // the DM asked for this character, so it holds until they ask for
    // something else, however long everyone stands still.
    const focus = d.focus_token_id != null
      ? d.tokens.find(t => String(t.token_id) === String(d.focus_token_id))
      : null;

    let x1, y1, x2, y2, ceiling;
    if (focus) {
      const span = Math.max(1, focus.size_squares || 1);
      x1 = focus.col - CLOSEUP_PAD_CELLS;
      y1 = focus.row - CLOSEUP_PAD_CELLS;
      x2 = focus.col + span + CLOSEUP_PAD_CELLS;
      y2 = focus.row + span + CLOSEUP_PAD_CELLS;
      ceiling = Math.max(cfg.max || 2.2, CLOSEUP_MAX);
    } else {
      if (!cfg.on) return {s: 1, x: 0, y: 0};
      const idleFor = Date.now() - state.lastMoveAt;
      if (idleFor > (cfg.hold_s || 6) * 1000) return {s: 1, x: 0, y: 0};

      // Bounding box of everyone visible, in cells, with breathing room.
      x1 = Infinity; y1 = Infinity; x2 = -Infinity; y2 = -Infinity;
      d.tokens.forEach(t => {
        const span = Math.max(1, t.size_squares || 1);
        x1 = Math.min(x1, t.col); y1 = Math.min(y1, t.row);
        x2 = Math.max(x2, t.col + span); y2 = Math.max(y2, t.row + span);
      });
      const pad = 2.0;
      x1 -= pad; y1 -= pad; x2 += pad; y2 += pad;
      ceiling = cfg.max || 2.2;
    }
    const wPx = (x2 - x1) * fit.cell, hPx = (y2 - y1) * fit.cell;
    if (wPx <= 0 || hPx <= 0) return {s: 1, x: 0, y: 0};

    // Never zoom OUT past the full map, and never past the ceiling.
    let s = Math.min(boxW / wPx, boxH / hPx);
    s = Math.max(1, Math.min(s, ceiling));
    if (!focus && s < 1.06) return {s: 1, x: 0, y: 0};   // barely worth moving

    const cx = ((x1 + x2) / 2) * fit.cell, cy = ((y1 + y2) / 2) * fit.cell;
    // Keep the frame on the map: no empty gutters at the edges.
    const tx = Math.min(0, Math.max(boxW - boxW * s, boxW / 2 - cx * s));
    const ty = Math.min(0, Math.max(boxH - boxH * s, boxH / 2 - cy * s));
    return {s, x: tx, y: ty};
  }

  window.SPMapDraw = { NS, svg, hpColor, fitBox, drawGrid, drawEffects, drawFog, drawTokens,
                       posSignature, frameFor };
})();
