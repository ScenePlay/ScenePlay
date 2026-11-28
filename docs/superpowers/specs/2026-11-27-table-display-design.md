# Table display: the DM steers a projector / TV view of the battle map

Date: 2026-11-27 · Status: draft for Eric's approval · Size: project (local only)

## Intent

- The DM looks at one area of the battle map on their own screen.
- A projector or TV at the table should show that same area to the players.
- Today the only way is a normal browser window on the display machine, and nobody is sitting there to scroll it.
- Fix: a full-screen page with no controls, whose camera is steered remotely from the DM's battle map.

## Goals

- A chrome-free "table display" page that any browser can open full-screen (Pi kiosk, smart TV, spare laptop).
- The DM sends their current view to it with one button. **The table does not move until they do** (Eric's choice).
- A "Follow me" toggle for when the DM wants the table to track them live.
- The table only ever receives player-safe content: solid fog, nothing hidden inside fog, no DM notes.
- No login on the display machine: a token link, like the OBS sources.
- The DM starts the display from the battle map: a "Show table on" dropdown lists this machine and every other ScenePlay box on the network; the chosen machine opens the display full-screen by itself (Eric's choice).
- The table draws the walls, doors and props players can see on the DM's 2D map (Eric's choice).
- Launching is supported on Raspberry Pi with current Pi OS (Bookworm / Trixie) and on a Linux PC (Eric's machines). The page and the link work from any server OS and any browser.

## Non-goals (this build)

- Fixed physical square size for real minis ("lock square size", calibrated per display). Planned follow-up.
- 3D on the table. The table is 2D top-down only.
- Touch or mouse interaction on the table display.
- Launching the display on Windows or older Pi OS (the link still works there by hand).
- Opening the display automatically at boot.
- A second-screen setup. On a machine that also plays scene video there is one screen and video wins (below).
- Anything in `../ScenePlayRemote`. Remote players are not affected and no push payload changes.
- More than one independently steered table display. Several screens may open the link; they all show the same view.

## Anti-goals

- The table must never show something the DM has not revealed, even for a moment (map switch, restart, first load).
- No DM-only data may be present in the page or its JSON to be dug out.
- No new DB columns, no Alembic revision (cut-over rule).
- The OBS map source must behave exactly as it does today.

## Constraints

- Display machine may be the ScenePlay box itself or another device on the LAN. It only gets a URL.
- On a machine that also plays scene video, mpv uses the same screen. **A playing video covers the table; the table shows again when the video ends** (Eric's choice). No special handling is built; the builder verifies on a Pi that mpv really opens above the kiosk window and, only if it does not, gives mpv an on-top flag.
- A dev instance (`SP_INTEGRATIONS=0`) must never open a window on the live screen: launch requests are refused there.
- Both machines need this feature for "show on another ScenePlay box"; an older box answers 404 and the DM sees a clear message.
- Endpoints the display calls are token-gated, not session-gated. DM controls are `require_dm`.
- `tests/test_web_assets.py` rules apply to the new page.

## Approaches considered

| | How | Verdict |
|---|---|---|
| **A. Table display page** | Display runs a browser on a dedicated page. DM's map sends its view rectangle; the page moves its camera. | **Picked by Eric.** Tiny messages, smooth, player-safe, any screen with a browser. |
| B. Mirror the DM's screen | Screen-cast / VNC to the display. | Rejected: shows DM secrets, menus and cursor; laggy. |
| C. Server renders images to mpv | Server draws the view, the Pi's mpv shows the picture. | Rejected: loses token animation and fog; heavy on a Pi. |

Follow behaviour, decided by Eric: **send on demand**, with an optional "Follow me" toggle. (The alternative, always-live with a Freeze button, was turned down.)

## Design

### What the DM sees

A new "Table" block in the battle map's control strip (DM only):

```
 Table
 Show table on: [ This machine      v ]  [ Open ] [ Close ]
 [ Send view to table ]
 [ ] Follow me
 [ Auto ]  [ Whole map ]  [ Blank ]
 Link: http://<this-host>/ttrpg/table?t=...   [Copy]
```

- **Show table on**: dropdown of this machine plus the active Remote-role ScenePlay boxes (the list LED patterns already go to). Open makes that machine show the display full-screen; Close takes it down. Status text shows where it is open.
- **Send view to table**: sends the rectangle currently visible in the DM's 2D map viewport.
- **Follow me**: while on, every pan / zoom is sent (throttled). Turns itself off when the DM leaves the map page.
- **Auto**: the table runs the OBS map's automatic 2D camera (frames the party, pushes in on whoever moved last). Added at Eric's request so it can be tried at the table; it is the existing OBS logic, not a new camera. Send, Whole map or Blank ends it.
- **Whole map**: table shows the full map.
- **Blank**: table shows the title card.
- **Frame on the DM's map**: a thin outline showing what the table is showing right now, so the DM can see the difference between their screen and the table's shape.
- In the DM's 3D view, Send and Follow are disabled (2D only).

### What the table shows

| State | Table shows |
|---|---|
| No active session / map, or DM pressed Blank | Title card (same one the OBS map uses) |
| A map was just activated and nothing sent yet | Title card. Held until the DM's first Send or Whole map. |
| DM pressed Auto | The automatic camera, until the DM sends something else or switches map |
| A view was sent | That rectangle, fitted inside the screen with square cells. Any spare screen shows more map, not black bars (fog still applies). |
| Server restarted | The last explicitly sent view (it is persisted). |

- Camera moves are eased, like the OBS map's camera.
- Tokens, effects and fog update as on the OBS map.
- Walls, doors (with open / closed state) and props are drawn by the same rules as the DM's 2D map: walls flagged `show`, all walls when `show_walls_2d` is on, props when `show_props_2d` is on (`_fpvSync` in `map.js` is the reference).
- Optional `?rotate=90|180|270` on the link for a projector mounted sideways or overhead.

### Data

The view is one small record:

```
{ map_id, mode: "blank" | "whole" | "rect" | "auto", x1, y1, x2, y2, seq }   // rect in grid cells, floats
```

- `auto` is tied to `map_id` like every other mode. Activating another map carries Auto over to it (changed 2026-11-28, see below).
- In `auto` the state payload also carries the fields the OBS 2D camera needs (last-moved token, zoom settings). The 2D camera code is part of what moves into the shared script.

- Kept in memory in the server process (single uvicorn process).
- Explicit actions (Send / Whole map / Blank) are also written to one appsetting, `table_view`, the same way `obs_look_at` is stored. Follow-mode updates stay in memory only, to avoid a DB write per pan.
- If `map_id` is not the active map, the record is treated as blank (for example after a session switch).
- Activating a map (`map_activate` in `routers/battlemap.py`) shows that map on the table at once, like the OBS map: Whole map, or Auto if the table was in Auto. Changed 2026-11-28 at Eric's request; the first build held the title card until the DM pressed Send. *My call.*

### Server

New `routers/table.py`, prefix `/ttrpg/table`, registered before the SPA catch-all.

| Route | Gate | Purpose |
|---|---|---|
| `GET /ttrpg/table?t=` | table token | The page |
| `GET /ttrpg/table/state?t=` | table token | Map, visible tokens, effects, fog, floorplan version, view record |
| `GET /ttrpg/table/view?t=` | table token | Just the view record (cheap, polled often) |
| `GET /ttrpg/table/floorplan?t=` | table token | **New filtered feed**: only the walls, doors and props the 2D rules above would draw. No zones, no unrevealed pieces. Walls and doors are clipped at fog: only the parts outside fog are sent; props under fog are dropped; a wall lying exactly along a fog edge counts as hidden. Only the active, live map is served. The OBS floorplan sibling is not reused: it sends the whole plan. |
| `GET /ttrpg/table/displays` | `require_dm` | This machine + Remote-role boxes, and where the display is open |
| `POST /ttrpg/table/display/open`, `/close` | `require_dm` | Open / close on the chosen machine |
| `POST /ttrpg/table/display/receive` | No session; known devices only (active rows of the servers table), loopback / proxied callers refused | What another ScenePlay box calls to open / close the display here |
| `POST /ttrpg/table/view` | `require_dm` | Set the view (`mode`, rect, `map_id`, `follow` flag) |
| `GET /ttrpg/table/link` | `require_dm` | Token path for the Copy link |

- Token: HMAC of `instance/secret_key` with its own label (`table-display`), same recipe as `_map_token`. Separate from the OBS map token.
- State payload reuses the OBS map's builders (`_map_payload`, `_fog_rects`, `_hidden_by_fog`) so the filtering cannot drift. It must work with `obs_enabled` off.
- The no-store cache rule in `app.py` covers only `/ttrpg/obs/` today; `/ttrpg/table/` is added to it.
- The Copy link is built from the DM's browser address plus the token path, not from `_card_base` (which defaults to 127.0.0.1).
- The title card art is the existing `obs_title_image` setting (set on the Broadcast page); it works with OBS off.
- No through-eyes / 3D fields. The automatic-camera fields are sent only in `auto` mode.

### Table page

- Standalone file `web/table/table.html`, no SPA, no bearer.
- 2D drawing (fit, grid, tokens, effects, fog) comes from helpers factored out of `web/obs/map.html` into one shared script that both pages load. *My call, to stop the two renders drifting.* The script lives under `web/obs/` (not `web/shared/`, which is copied to remote).
- Cameras: `auto` reuses the OBS 2D camera as it is (letterboxed to the map, never zooms out past the whole map). Sent rectangles need a new, small camera, because "spare screen shows more map" is something the OBS camera does not do.
- Polls `/view` about every 400 ms and `/state` every 2 s (and at once when the view's `map_id` or `seq` jumps). *My call: polling instead of SSE, because the event stream needs a logged-in user and the page has only a token. With the eased camera, Follow still looks smooth.*

### Opening the display on a machine

New `integrations/table_display.py`:

- `open(url)` starts Chromium (`chromium`, `chromium-browser`, or Chrome, first one found) full-screen in kiosk / app mode with its own profile folder under `instance/`, and remembers the process. `close()` ends it. Opening twice replaces the old window.
- The server already owns the screen for mpv, so the browser is started the same way, from the server process.
- Missing browser, no desktop session, Windows, or a dev instance: a plain error the DM sees. The Copy link remains the fallback for any other device.
- The page itself hides the mouse pointer (CSS). Screen blanking is left to the builder (see below).

This machine: the server opens `http://127.0.0.1:<SP_PORT>/ttrpg/table?t=...`.

Another ScenePlay box: the DM's server posts `{action, port, token}` to that box's `/ttrpg/table/display/receive`.

- The receiving box builds the address itself from **the caller's IP** plus the port and token: `http://<caller-ip>:<port>/ttrpg/table?t=<token>`. It never opens an address handed to it, so the endpoint cannot be used to make a box browse somewhere else. *My call.*
- Token must be hex, port a number; anything else is refused.
- The display box only shows the page; all map data still comes from the DM's ScenePlay (local stays the authority).
- Same 4 s timeout and failure message style as the LED push to Remotes.

### Tests

- Token gate: wrong / missing token is 403 on every display route.
- `POST /view` needs a DM.
- State drops tokens inside fog and carries no DM-only fields.
- View round-trip; Send persists, Follow does not.
- Map switch: view for the old map reads as blank.
- Filtered floorplan: unrevealed walls, zones and pieces wholly inside fog never appear; the three 2D rules each behave as on the DM map.
- Launcher with the process call stubbed: open, replace, close, missing browser, refused on a dev instance.
- Receive endpoint: builds the address from the caller's IP; rejects a bad token / port.
- OBS map tests and `test_web_assets.py` stay green; `scripts/spa_smoke.py` on the battle map.

## Left to the builder

- Exact placement and styling of the Table block and the frame outline. `map.js` is generated from the Flask tree's `battlemap.js` (which must not be edited) and a hand edit would be lost on regeneration. *My call:* the DM-side code is a separate hand-written module loaded by `battlemap/index.js` that reads the viewport from the DOM; if it needs `map.js` internals, add them through the generator's injected `glue` block instead.
- How the DM viewport rectangle is read from `#map-viewport` scroll position and cell size.
- Throttle rate for Follow (start at about 4 per second).
- Name and location of the shared 2D draw script.
- How the table page draws walls, doors and props (port of the DM map's 2D drawing; whether textures are needed for it).
- Keeping the screen awake on the display machine if blanking turns out to be a problem on the Pi.
- Kiosk flags that behave on both Pi OS (Wayland) and a Linux PC desktop.

## Changes made during the build

- **Other ScenePlay box:** it accepts open / close only from devices in its own device list (active rows of its servers table, filled by its device scan).
  - Loopback and proxied callers are refused.
  - It builds the address itself from the caller's IP.
  - Only the box that opened the display can close it.
  - So the display box must have found the DM's box in a device scan once. Both boxes need this version.
- **Fog clipping:** walls and doors are clipped at fog (only the parts outside fog are sent); props under fog are dropped; a wall exactly along a fog edge counts as hidden. The floor plan feed serves only the active, live map.
- **`/ttrpg/table/state`** carries `floorplan_key` (page refetches walls when map, plan version or fog changes), `title`, and `doors` limited to visible doors.
- **Outline on the DM map:** shows the rectangle that was sent; a wide screen shows a little extra map at the sides that the outline does not include.
- **Errors:** the table page falls back to the title card on any drawing error; network timeout is 4 s.
- **Not drawn on the table:** the DCC level-collapse banner; 3D.
