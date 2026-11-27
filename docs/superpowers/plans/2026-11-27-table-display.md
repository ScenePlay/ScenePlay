# Table Display Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A full-screen, login-free battle map page for a projector / TV whose camera the DM steers from the battle map, opened on this machine or another ScenePlay box by a DM button.

**Architecture:** A new token-gated router (`routers/table.py`) serves a standalone page (`web/table/table.html`) plus player-safe state, a filtered floor plan and a small "view record" the DM writes. The page polls; 2D drawing is shared with the OBS map through one script. A launcher module starts Chromium in kiosk mode locally, or asks a Remote-role ScenePlay box to do so.

**Tech Stack:** FastAPI (plain `def` endpoints), SQLAlchemy models via `core/db.py`, `appsettingGet/Set` from `sql.py`, vanilla JS (no build), pytest, Chromium.

**Spec:** `docs/superpowers/specs/2026-11-27-table-display-design.md` (read it first; this plan argues from it).

## Global Constraints

- **Work happens in the git worktree on branch `worktree-table-display` (Eric approved this).** Every "Checkpoint" step means: run the named tests, then make ONE local commit for the task on this branch, as `SP_NO_BUMP=1 git commit ...` (the hook's own switch: keeps its secret guard, skips the version bump). **Never push, never touch `master`, never use `--no-verify`.** Run git as plain single commands from the worktree root (no `cd`, no `&&` chains, no heredocs around git). Merging is Eric's.
- The worktree has no venv of its own. Use the main checkout's: `/mnt/Transfer/5FD1E1415AC80F29/dev/ScenePlay/.venv/bin/python -m pytest ...`, run from the worktree root. Wherever a step says `.venv/bin/python`, `make dev` or `make check`, use that interpreter (`make check` = `<python> -m ruff check .` then `<python> -m pytest tests/ -q`).
- A dev instance for manual checks runs FROM THE WORKTREE on port **8088** against a **copy** of the database, never the live one: copy the live DB file (where `core/config.py` resolves `DB_PATH` in the main checkout `/mnt/Transfer/5FD1E1415AC80F29/dev/ScenePlay`) into your scratch directory and set `SP_DB_PATH`, `SP_PORT=8088`, `SP_WORKERS=0`, `SP_INTEGRATIONS=0`, `SP_DEV=1` (see `docs/DEV_SERVER.md`). Never restart, stop or reconfigure the live instance on :8086. Stop your dev instance when done.
- No new DB columns, no Alembic revision. Persistent state goes in `tblAppSettings` through `appsettingGet` / `appsettingSet`.
- Never edit `../ScenePlay_Flask_Media_Wrapper`. `web/app/views/ttrpg/battlemap/map.js` is generated from it: do not hand-edit `map.js`.
- Nothing in `../ScenePlayRemote` changes. Do not put new files in `web/shared/` (it is copied to remote).
- The OBS map source (`web/obs/map.html`, `/ttrpg/obs/map*`) must behave exactly as before.
- Display routes are token-gated (`?t=`), DM controls use `require_dm`, errors use `ApiError` (envelope `{"error","code","detail"}`).
- A dev instance (`config.INTEGRATIONS` false) must never open a window or push to another box.
- `tests/test_web_assets.py` must stay green: no `url_for`, Jinja, or `static/scripts/` strings under `web/`.
- Launching is supported on Linux only (Pi OS Bookworm / Trixie, Linux PC). `os.name == 'nt'` returns a clear "not supported" error.
- UI choices are dropdowns (`<select>`), never "type a number".
- Anything written for Eric (README text, messages): short bullets, no long paragraphs.

## Review Focus

1. **Display opened with no active session or map** → title card, no JS error, keeps polling. (Task 2 test, Task 4 check)
2. **Bad rectangle from the DM page** (NaN, zero or negative size, wholly outside the map) → `400`, stored view unchanged; a rect partly outside the map is clamped to it. (Task 1 tests)
3. **Server restarts while the display is open** → page keeps polling and recovers; the last *sent* view comes back only if its map is still the active map. (Task 1 test, Task 4 check)
4. **Chosen ScenePlay box is off, or runs an older version** → the DM gets a message within about 4 s; the request never hangs. (Task 6 tests)
5. **Someone closes the browser window by hand on the display machine** → status reports closed, Open works again. (Task 5 test)

## File Structure

| File | Responsibility |
|---|---|
| `routers/table.py` (create) | All `/ttrpg/table*` routes, the table token, the view record |
| `ttrpg/floorplan.py` (modify) | `player_2d_view()`: the pure filter for what players may see in 2D |
| `integrations/table_display.py` (create) | Start / stop / report the kiosk browser on this machine |
| `web/obs/map_draw.js` (create) | 2D draw helpers shared by the OBS map and the table page |
| `web/obs/map.html` (modify) | Uses `map_draw.js` instead of its inline copies |
| `web/table/table.html` (create) | The table page |
| `web/app/views/ttrpg/battlemap/table_control.js` (create) | DM "Table" block and frame outline |
| `web/app/views/ttrpg/battlemap/index.js` (modify) | Mounts `table_control.js` for the DM |
| `routers/battlemap.py` (modify) | `map_activate` clears the view |
| `app.py` (modify) | Router, `_NOT_SPA`, no-store rule |
| `tests/test_table_display.py`, `tests/test_table_floorplan.py`, `tests/test_table_launcher.py` (create) | Tests |
| `README.md`, `CLAUDE.md` (modify) | Docs |

---

### Task 1: Router skeleton, table token, view record

**Files:**
- Create: `routers/table.py`, `web/table/table.html` (placeholder: a valid HTML page with `<title>ScenePlay table</title>`), `tests/test_table_display.py`
- Modify: `app.py` (`_NOT_SPA`, no-store branch near line 63, `include_router`), `routers/battlemap.py` (`map_activate`)

**Interfaces:**
- Consumes: `routers.obs.token_ok(given, expected)`, `config.SECRET_KEY`, `appsettingGet/appsettingSet`, `require_dm`, `ApiError`, `json_body`.
- Produces (in `routers/table.py`):
  - `router = APIRouter(prefix='/ttrpg/table')`
  - `table_token() -> str`: same recipe as `routers.obs._map_token` with label `'table-display'`
  - `check_table_token(t: str) -> None`: raises `ApiError(403, 'forbidden', code='forbidden')`
  - `get_view() -> dict`: `{'map_id': int|None, 'mode': 'blank'|'whole'|'rect'|'auto', 'x1','y1','x2','y2': float, 'seq': int}`; returns mode `'blank'` whenever `map_id` is not the active map of the active session
  - `set_view(map_id: int, mode: str, rect: tuple|None, persist: bool) -> dict`: bumps `seq`, keeps the record in a module global, writes JSON to appsetting `table_view` only when `persist`
  - `clear_view() -> None`: mode `'blank'`, persisted
  - Routes: `GET ''` (page, token), `GET /view` (token), `POST /view` (DM; body `{map_id, mode, x1,y1,x2,y2, follow}`; `follow: true` means `persist=False`), `GET /link` (DM; returns `{'path': '/ttrpg/table?t=<token>'}`)

- [ ] **Step 1: Write the failing tests** in `tests/test_table_display.py`

Build one helper `_live_map(app)` that creates an active session and an active battle map (10 x 8 cells, `bg_image` set) the way existing battle map tests do (`tests/test_map_repush.py` is the model). Tests:

```python
def test_page_and_view_need_the_token(client):
    assert client.get('/ttrpg/table').status_code == 403
    assert client.get('/ttrpg/table/view?t=wrong').status_code == 403
    assert client.get(f'/ttrpg/table?t={table.table_token()}').status_code == 200

def test_table_token_differs_from_the_obs_map_token():
    assert table.table_token() != obs._map_token()

def test_set_view_needs_a_dm(client, player_token):   # 403 for a player, 401 with no login

def test_send_roundtrip_and_seq(client, dm_token, live_map):
    # POST rect 1,1 -> 5,4 ; GET /view returns mode 'rect', same numbers, seq increased by 1

def test_send_persists_follow_does_not(client, dm_token, live_map):
    # after a normal Send appsettingGet('table_view') holds the rect;
    # after follow:true with a different rect the appsetting still holds the first one

def test_restart_restores_only_the_sent_view(client, dm_token, live_map):
    # Send rect A, follow rect B, then set table._view = None (simulated restart)
    # -> get_view() is rect A

def test_view_for_a_non_active_map_reads_blank(client, dm_token, live_map, other_map):
    # view stored for live_map, then other_map made active directly in the DB -> mode 'blank'

def test_activating_a_map_clears_the_view(client, dm_token, live_map, other_map):
    # Send on live_map; POST /ttrpg/battlemap/<other>/activate; POST activate live_map again
    # -> GET /view mode 'blank'   (A -> B -> A must not bring A's view back)

@pytest.mark.parametrize('rect', [(3, 3, 3, 6), (5, 5, 2, 2), (float('nan'), 0, 4, 4), (20, 20, 30, 30)])
def test_bad_rect_is_refused_and_view_unchanged(client, dm_token, live_map, rect):   # 400

def test_rect_partly_off_the_map_is_clamped(client, dm_token, live_map):
    # (-2, -1, 6, 5) on a 10x8 map -> stored (0, 0, 6, 5)

def test_unknown_mode_is_refused(client, dm_token, live_map):   # mode 'spin' -> 400
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_table_display.py -q` — Expected: FAIL (module `routers.table` missing).

- [ ] **Step 3: Implement `routers/table.py`** to the Interfaces block. Rect rules: all four numbers finite, `x2 > x1`, `y2 > y1`, must overlap the map, then clamp to `0..grid_cols` / `0..grid_rows`. `whole`, `auto` and `blank` ignore the rect. `map_id` must be the active map or the request is `400`.

- [ ] **Step 4: Wire `app.py`**: `app.include_router(table.router)` with the other routers; add `'/ttrpg/table/'` to `_NOT_SPA`; extend the no-store branch so the policy also applies when `path == '/ttrpg/table' or path.startswith('/ttrpg/table/')`.

- [ ] **Step 5: `map_activate`** in `routers/battlemap.py`: call `routers.table.clear_view()` (import inside the function) right after the first `db.session.commit()`.

- [ ] **Step 6: Run** the file again plus `tests/test_map_repush.py` — Expected: PASS.

- [ ] **Step 7: Checkpoint** (uncommitted).

---

### Task 2: Player-safe state and filtered floor plan

**Files:**
- Modify: `ttrpg/floorplan.py`, `routers/table.py`
- Test: `tests/test_table_floorplan.py`, `tests/test_table_display.py`

**Interfaces:**
- Consumes: `routers.obs._map_payload(bm)`, `_fog_rects(effects)`, `_hidden_by_fog(token, fog)`, `_title_payload(sess)`, `_last_moved_token_id(bm)`, the `zoom` block `routers.obs.map_state` builds; `get_view()` from Task 1.
- Produces:
  - `ttrpg.floorplan.player_2d_view(plan: dict, fog: list[tuple]) -> dict` returning `{'walls': [...], 'doors': [...], 'props': [...]}`
  - `GET /ttrpg/table/state?t=` → `{'live': False, 'title': ...}` or `{'live': True, 'map_id', 'bg_url', 'is_video', 'cols', 'rows', 'tokens', 'effects', 'fog', 'floorplan_version', 'doors', 'collapse', 'view'}`; when `view.mode == 'auto'` also `zoom`, `through_token_id`, `focus_token_id` exactly as the OBS map state builds them
  - `GET /ttrpg/table/floorplan?t=&map_id=` → `{'ok': True, 'version', 'floorplan': player_2d_view(...)}` (or `floorplan: None`)

`player_2d_view` rules (they mirror `_fpvSync` in `map.js`, lines 487-516):
- walls: all when `plan['show_walls_2d']`, else only those with `show`
- doors: all when `show_walls_2d`, else none
- props: all when `show_props_2d`, else none
- never `zones`, `lights`, or any other key
- drop a wall / door whose both endpoints lie inside one fog rect, and a prop whose point lies inside a fog rect (fog rects are `(x1, y1, x2, y2)` in cells, test with `x1 <= x <= x2`)

- [ ] **Step 1: Write the failing tests**

`tests/test_table_floorplan.py` (pure, no DB):

```python
PLAN = {'walls': [{'x1': 0, 'y1': 0, 'x2': 4, 'y2': 0, 'show': True},
                  {'x1': 0, 'y1': 2, 'x2': 4, 'y2': 2},
                  {'x1': 7, 'y1': 7, 'x2': 8, 'y2': 7, 'show': True}],
        'doors': [{'id': 'd1', 'x1': 4, 'y1': 0, 'x2': 5, 'y2': 0}],
        'props': [{'type': 'table', 'x': 2, 'y': 1}, {'type': 'chest', 'x': 7.5, 'y': 7.5}],
        'zones': [{'name': 'secret vault'}], 'lights': [{'x': 1, 'y': 1}]}
FOG = [(6, 6, 9, 9)]

def test_only_shown_walls_by_default():          # 1 wall (the fogged 'show' wall is dropped), no doors, no props
def test_show_walls_2d_sends_all_walls_and_doors():   # 2 walls (third is in fog), 1 door
def test_show_props_2d_sends_props_outside_fog():     # only 'table'
def test_never_sends_zones_or_lights():               # result keys == {'walls','doors','props'}
def test_piece_partly_in_fog_is_kept():               # wall (5,7)->(8,7) stays
def test_empty_or_missing_plan():                     # {} -> three empty lists
```

`tests/test_table_display.py` additions:

```python
def test_state_without_a_live_map_is_the_title_card(client):      # live False, has 'title'
def test_state_drops_tokens_inside_fog(client, live_map_with_fog):
def test_state_has_no_obs_only_or_dm_fields(client, live_map):
    # no 'through', 'look_at', 'obs', 'roller_sig'; and no 'zoom' unless mode is 'auto'
def test_auto_mode_adds_the_camera_fields(client, dm_token, live_map):
def test_state_works_with_obs_disabled(client, live_map):         # appsetting obs_enabled '0'
def test_floorplan_route_filters(client, live_map_with_plan):     # body has no 'zones'
def test_state_and_floorplan_need_the_token(client):              # 403
def test_video_background_is_flagged(client, live_map_mp4):       # is_video True
```

- [ ] **Step 2: Run** both files — Expected: FAIL.
- [ ] **Step 3: Implement** `player_2d_view` and the two routes. Reuse the OBS builders by import; do not copy their bodies. If `routers.obs.map_state` builds the `zoom` block inline, lift that block into a small helper in `routers/obs/__init__.py` and call it from both places (no behaviour change).
- [ ] **Step 4: Run** both files plus `.venv/bin/python -m pytest tests/ -q -k "obs_ or floorplan"` — Expected: PASS.
- [ ] **Step 5: Checkpoint.**

---

### Task 3: Share the 2D draw helpers with the OBS map

**Files:**
- Create: `web/obs/map_draw.js`
- Modify: `web/obs/map.html`

**Interfaces:**
- Produces: a classic script defining `window.SPMapDraw = { NS, svg, hpColor, fitBox, drawGrid, drawEffects, drawFog, drawTokens, posSignature, frameFor }`.
  - Moved verbatim from `web/obs/map.html`: `svg` (145), `hpColor` (150), `fitBox` (154), `drawGrid` (159), `drawEffects` (173), `FOG_FADE_CELLS` + `drawFog` (212-214), `drawTokens` (232), `posSignature` (333), `CLOSEUP_PAD_CELLS`, `CLOSEUP_MAX`, `frameFor` (340-343).
  - `fitBox` gains optional `(w, h)` parameters defaulting to the window size, so the table page can fit to a rotated stage. Any module-level state `frameFor` reads (`lastMoveAt`, `lastPosSig`) becomes an explicit `state` argument owned by the caller.

- [ ] **Step 1:** Create `web/obs/map_draw.js` with the functions above. It is served at `/obs/map_draw.js` by the existing `web/obs` mount.
- [ ] **Step 2:** In `web/obs/map.html` add `<script src="/obs/map_draw.js"></script>` after `overlay_common.js`, delete the moved definitions, and bind the old names (`const { svg, hpColor, fitBox, drawGrid, drawEffects, drawFog, drawTokens, posSignature, frameFor } = SPMapDraw;`) so the rest of the file is untouched.
- [ ] **Step 3: Verify nothing changed for OBS.** Run `.venv/bin/python -m pytest tests/ -q -k "obs_ or web_assets"` — Expected: PASS. Then `make dev`, open `http://127.0.0.1:8087` as DM, copy the OBS map URL from the Broadcast page, open it in a normal browser tab with a map active: map, grid, tokens, fog and the push-in camera look as before and the console shows no errors. Report what was checked.
- [ ] **Step 4: Checkpoint.**

---

### Task 4: The table page

**Files:**
- Modify: `web/table/table.html` (replace the Task 1 placeholder)

**Interfaces:**
- Consumes: `SPMapDraw` (Task 3); `GET /ttrpg/table/view`, `/state`, `/floorplan` (Tasks 1-2). The token comes from `?t=` on the page URL; sibling URLs are `location.pathname + '/view' + location.search` etc.
- Produces: nothing other tasks call.

Behaviour to build:
- **Layout:** `#stage` fills the window; `html, body { cursor: none; overflow: hidden; background: #0c0d12 }`. `?rotate=90|180|270` rotates `#stage` with a CSS transform and swaps the width / height used for fitting.
- **Layers** inside one transformed `#map-inner`, bottom to top: background (`img` or looping muted `video` when `is_video`), grid, floor plan SVG, effects, tokens, fog. Fog stays on top so it paints over partly covered walls.
- **Floor plan layer:** port of `_fpvRender` (`map.js` 436-485): same two-stroke walls, door colours (`#4caf50` dashed when open, `#e6a23c` when closed), prop squares with two-letter labels, with stroke widths scaled by `cell / 64` instead of fixed pixels. Door open state comes from `state.doors` (id → open) over the plan's own `open`. Refetch `/floorplan` only when `floorplan_version` changes.
- **Polling:** `/view` every 400 ms; `/state` every 2000 ms and immediately when `view.seq` or `view.map_id` differs from the last one seen. Failed fetches are swallowed and retried on the next tick (this is what survives a server restart).
- **Modes:**
  - `live: false` or `view.mode == 'blank'` → title card, drawn like `showTitle` in `map.html`.
  - `whole` → whole map fitted and centred.
  - `auto` → `SPMapDraw.frameFor(state, fit, camState)` and the same transform `applyZoom` builds in `map.html`.
  - `rect` → the rect camera below.
- **Rect camera** (cells → pixels; `W`,`H` stage size after rotation; rect `x1,y1,x2,y2`; map `cols`,`rows`):

```
c  = min(W / (x2 - x1), H / (y2 - y1))          // pixels per cell: whole rect visible, squares stay square
tx = W / 2 - c * (x1 + x2) / 2                  // centre the rect
ty = H / 2 - c * (y1 + y2) / 2
// spare screen shows more map, never past its edges; a map smaller than the screen is centred
tx = cols * c <= W ? (W - cols * c) / 2 : min(0, max(W - cols * c, tx))
ty = rows * c <= H ? (H - rows * c) / 2 : min(0, max(H - rows * c, ty))
```

  Lay the map out at a base cell size and apply `translate(tx, ty) scale(c / base)` to `#map-inner` with `transform-origin: 0 0` and `transition: transform 1100ms cubic-bezier(.22,.61,.36,1)` (the OBS camera's easing). In Follow the 400 ms updates retarget the same transition.

- [ ] **Step 1:** Build the page to the list above. No bearer, no SPA imports, no `EventSource`.
- [ ] **Step 2: Asset rules:** `.venv/bin/python -m pytest tests/test_web_assets.py tests/test_table_display.py -q` — Expected: PASS.
- [ ] **Step 3: Drive it by hand on the dev instance** (`make dev`, a session with an active map that has fog, a floor plan with `show_walls_2d`, and a few tokens). Open `/ttrpg/table?t=<token>` (token from `GET /ttrpg/table/link`) in a second window and set views with `curl -X POST .../ttrpg/table/view` as the DM. Confirm and report each:
  - blank → title card; whole → full map; rect → that area with square cells and no black bars when the map is larger than the screen
  - a token moved on the DM map moves on the table within about 2 s; a fogged token never appears; walls, doors and props match the DM's 2D map; toggling a door changes its colour
  - `?rotate=90` turns the picture and still fits
  - no active map → title card, console clean
  - stop and restart the dev server → the page recovers by itself
- [ ] **Step 4: Checkpoint.**

---

### Task 5: Kiosk launcher for this machine

**Files:**
- Create: `integrations/table_display.py`, `tests/test_table_launcher.py`

**Interfaces:**
- Produces:
  - `find_browser() -> str | None`: first of `chromium`, `chromium-browser`, `google-chrome`, `google-chrome-stable` found with `shutil.which`
  - `open_display(url: str) -> dict`: `{'ok': True, 'pid': int}` or `{'ok': False, 'error': str}`
  - `close_display() -> dict`: `{'ok': True}` (also when nothing was open)
  - `status() -> dict`: `{'open': bool, 'url': str | None}`; a process that has exited reads as closed

Rules:
- Refuse, with these exact messages, in this order: `not config.INTEGRATIONS` → `'Table display is off on a dev instance.'`; `os.name == 'nt'` → `'Opening the table display is not supported on Windows yet. Use the link instead.'`; neither `DISPLAY` nor `WAYLAND_DISPLAY` in the environment → `'This machine has no desktop session to show the table on.'`; no browser → `'Chromium is not installed on this machine.'`
- Command: `[browser, '--kiosk', '--app=' + url, '--user-data-dir=' + os.path.join(config.INSTANCE_DIR, 'table_display_profile'), '--no-first-run', '--noerrdialogs', '--disable-infobars', '--disable-session-crashed-bubble', '--password-store=basic', '--ozone-platform-hint=auto']`, started with `subprocess.Popen(..., start_new_session=True)`, stdout / stderr to `DEVNULL`.
- `open_display` while one is open closes the old one first. `close_display` terminates the process group, waits up to 3 s, then kills.
- One module-level lock around open / close.

- [ ] **Step 1: Write the failing tests** (stub `subprocess.Popen`, `shutil.which`, the environment and `config.INTEGRATIONS` with `monkeypatch`):

```python
def test_open_starts_kiosk_with_the_url_and_profile_dir():
def test_open_twice_closes_the_first_window():
def test_close_when_nothing_is_open_is_ok():
def test_status_reads_closed_after_the_window_is_closed_by_hand():   # fake proc.poll() returns 0
def test_refused_on_a_dev_instance():          # Popen never called, exact message
def test_refused_on_windows():
def test_refused_without_a_desktop_session():
def test_refused_without_a_browser():
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_table_launcher.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement** `integrations/table_display.py`.
- [ ] **Step 4: Run** again — Expected: PASS.
- [ ] **Step 5: Checkpoint.**

---

### Task 6: Open / close on this machine or another ScenePlay box

**Files:**
- Modify: `routers/table.py`, `tests/test_table_display.py`

**Interfaces:**
- Consumes: `integrations.table_display.open_display / close_display / status` (Task 5); `table_token()`; the Remote-role query in `integrations/remotes.py` (`tblserversip` joined to `tblserverrole`, `Role.name == 'Remote'`, `IP.active == 1`); `config.PORT`; `REMOTE_TIMEOUT = 4`.
- Produces:
  - `GET /ttrpg/table/displays` (DM) → `{'displays': [{'id': 'local', 'label': 'This machine'}, {'id': '<ip>', 'label': '<name or ip>'}...], 'open_on': 'local' | '<ip>' | None}`
  - `POST /ttrpg/table/display/open` (DM), body `{'target': 'local' | '<ip>'}` → `{'ok': True, 'open_on': ...}` or `ApiError(502 / 400, <message>)`
  - `POST /ttrpg/table/display/close` (DM), body `{'target': ...}`
  - `POST /ttrpg/table/display/receive` (no session), body `{'action': 'open' | 'close', 'port': int, 'token': str}` → the launcher's dict

Rules:
- `local` opens `http://127.0.0.1:{config.PORT}/ttrpg/table?t={table_token()}`.
- Another box: `requests.post(f'http://{ip}:{config.PORT}/ttrpg/table/display/receive', json={'action', 'port': config.PORT, 'token': table_token()}, timeout=4)`. `target` must be one of the listed Remote IPs, otherwise `400`.
- `receive` builds `http://{request.client.host}:{port}/ttrpg/table?t={token}` itself. `token` must match `^[0-9a-f]{32}$`, `port` must be an int 1-65535, otherwise `400`. It never accepts a URL.
- Messages for the DM: connection error / timeout → `'<label> did not answer. Is it switched on?'`; HTTP 404 from the box → `'<label> runs an older ScenePlay without the table display.'`; launcher refusal → its own error text.
- `open_on` is remembered in a module global and reported by `/displays`; for `local` it is re-checked against `status()` so a window closed by hand reads as not open.
- With `config.INTEGRATIONS` false, a non-local target is refused with `'Table display is off on a dev instance.'` and no request is sent.
- Add `'/ttrpg/table/display/receive'` handling to nothing else: it is already covered by the `_NOT_SPA` prefix from Task 1.

- [ ] **Step 1: Write the failing tests** (stub `integrations.table_display` functions and `requests.post`):

```python
def test_displays_lists_this_machine_and_active_remotes(client, dm_token, remote_box):
def test_open_and_close_need_a_dm(client, player_token):
def test_open_local_passes_the_loopback_url(client, dm_token):
def test_open_on_a_remote_posts_port_and_token_with_a_4s_timeout(client, dm_token, remote_box):
def test_open_on_an_unlisted_ip_is_refused(client, dm_token):                 # 400, no request made
def test_remote_that_does_not_answer_gives_a_clear_message(client, dm_token, remote_box):   # requests.ConnectionError and Timeout
def test_remote_on_an_old_version_gives_a_clear_message(client, dm_token, remote_box):      # 404
def test_receive_builds_the_url_from_the_callers_address(client):
    # body token 'a'*32, port 8086 -> launcher called with 'http://testclient:8086/ttrpg/table?t=' + 'a'*32
def test_receive_rejects_a_bad_token_or_port(client):   # 'zz', 32 chars with '/', port 0, port 'x' -> 400, launcher not called
def test_receive_ignores_any_url_field(client):          # extra 'url': 'http://evil' has no effect
def test_local_open_then_closed_by_hand_reads_not_open(client, dm_token):
def test_remote_target_refused_on_a_dev_instance(client, dm_token, remote_box):
```

- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement** the four routes.
- [ ] **Step 4: Run** `tests/test_table_display.py tests/test_table_launcher.py` — Expected: PASS.
- [ ] **Step 5: Checkpoint.**

---

### Task 7: The DM's "Table" block and frame outline

**Files:**
- Create: `web/app/views/ttrpg/battlemap/table_control.js`
- Modify: `web/app/views/ttrpg/battlemap/index.js`

**Interfaces:**
- Consumes: `api` from `web/app/api.js`; `toast`; routes from Tasks 1 and 6; the page data `d` (`d.is_dm`, `d.bm`), the exposed globals `MAP_ID`, `GRID_COLS`, `GRID_ROWS`; DOM `#map-viewport` and `#sidebar`.
- Produces: `export function mountTableControl(ctx, d) -> dispose()`, called from `index.js` only when `d.is_dm`, after `init(ctx, d, G)`; `dispose` is called inside the existing `ctx.cleanup`.

Behaviour:
- Inserts a "Table" section into `#sidebar`, styled like the other `sidebar-section-title` blocks: a `<select>` "Show table on" filled from `GET /ttrpg/table/displays`, **Open**, **Close**, **Send view to table**, a **Follow me** checkbox, **Auto**, **Whole map**, **Blank**, the display link (`location.origin + path` from `GET /ttrpg/table/link`) with a **Copy** button, and one status line ("Open on This machine" / "Not open").
- **Reading the DM's view:** the map element is the scrolled child of `#map-viewport` that holds the grid. `cell = mapEl.offsetWidth / GRID_COLS`; `x1 = viewport.scrollLeft / cell`, `y1 = viewport.scrollTop / cell`, `x2 = (scrollLeft + clientWidth) / cell`, `y2 = (scrollTop + clientHeight) / cell`, minus any offset of the map inside the viewport. Do not read `CELL_PX`: zoom changes it and the DOM is always current.
- **Send** posts `mode: 'rect'`. **Follow me** posts the same with `follow: true` on `scroll` of `#map-viewport` and on a `ResizeObserver` of the map element (catches zoom), throttled to one post per 250 ms with a trailing call. Turning Follow off sends nothing. `dispose` turns Follow off and removes every listener.
- **3D:** while the 3D view is open (find the flag `enter3d` / `exit3d` set in `map.js`; if none is reachable from outside, detect the 3D canvas container being visible), Send and Follow are disabled with the title "2D view only".
- **Frame outline:** an absolutely positioned, `pointer-events: none` box inside the map element showing the last view the server returned (`rect` → that rect, `whole` → the full map, `blank` / `auto` → hidden). Positions are in percent of the map (`x1 / GRID_COLS * 100` etc.) so zoom needs no redraw. Dashed 2px border in `var(--ttrpg-accent)`.
- On mount, `GET /ttrpg/table/view` is not available to the DM without the token: use the `path` from `/link` to read it once (`fetch(path.replace('/ttrpg/table', '/ttrpg/table/view'))`) so the outline and status are right after a page reload.
- Errors from Open / Close (`ApiError`) show as `toast.error(e.message)`; success as `toast.info`.

- [ ] **Step 1:** Write `table_control.js` and the two-line hook in `index.js` (import, call when `d.is_dm`, dispose in `ctx.cleanup`).
- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_web_assets.py -q` — Expected: PASS. Then `scripts/spa_smoke.py http://127.0.0.1:8087 yllonnoce x /ttrpg/battlemap/<id>/view` against `make dev` — Expected: no console errors.
- [ ] **Step 3: Drive it on the dev instance** with the table page open in a second window. Confirm and report each:
  - Send moves the table to what the DM sees; panning afterwards does not move it
  - Follow me tracks pan and zoom smoothly; leaving the map page stops it
  - Auto, Whole map and Blank each do what the spec's table says; activating another map returns the table to the title card
  - the outline matches what the table shows, at several zoom levels
  - a player account sees no Table block
  - Open on "This machine" shows `'Table display is off on a dev instance.'` (expected on :8087)
- [ ] **Step 4: Checkpoint.**

---

### Task 8: Docs, full check, and the on-hardware checks

**Files:**
- Modify: `README.md`, `CLAUDE.md`

- [ ] **Step 1: `README.md`:** a "Table display" section in bullets: what it is, the Table block's buttons, "Show table on" (this machine or another ScenePlay box, both on this version), the copy-link fallback for any browser, `?rotate=`, video covers the table while it plays, needs Chromium on the display machine, not yet on Windows / older Pi OS.
- [ ] **Step 2: `CLAUDE.md`:** one paragraph after the producer console one: `routers/table.py` is the table display (`/ttrpg/table*`): token-gated page / state / filtered floor plan, DM-set view record (memory + `table_view` appsetting, cleared by `map_activate`), `integrations/table_display.py` launches Chromium kiosk (Linux only, refused when `SP_INTEGRATIONS=0`), other boxes are asked through `/ttrpg/table/display/receive`, which builds the URL from the caller's IP. Design: the spec path.
- [ ] **Step 3:** `make check` — Expected: ruff clean, full pytest PASS. Report the real output.
- [ ] **Step 4: Hand Eric the hardware checklist** (these cannot be run from the dev box; list them in the final report, do not claim them):
  - On the live Linux PC: Open on "This machine" shows the kiosk window; Close removes it.
  - On a Pi (Bookworm / Trixie): same, and the mouse pointer is hidden.
  - Pi to Pi: Open on another ScenePlay box from the dropdown.
  - **Start a scene video while the table is open: the video must appear on top and the table must return when it ends.** If the video opens behind the browser, the fix is an on-top flag on the classic video mpv launch (`media/` video worker), as a follow-up change with Eric's go-ahead.
  - The screen does not blank during a long fight. If it does, add a Wake Lock request to `table.html` (works on `127.0.0.1`; a LAN address needs a system setting instead).
- [ ] **Step 5: Checkpoint** (uncommitted; Eric commits).
