# Table display: sticky Follow me — design (short)

Date: 2026-12-10. Builds on `2026-11-27-table-display-design.md`.

## Why
The DM turns on Follow me so the TV (Chromecast or a browser on another machine) shows what they see.
Today Follow me switches itself off whenever the DM opens or closes the 3D view, when the DM leaves
the active map, and after a single failed send, so the DM has to set it up again every time.
The DM wants Follow me to stay on until they turn it off themselves.

## Behaviour
- **Switching between 2D and 3D keeps Follow me on.** The new view is sent right away: the 3D camera
  once 3D has loaded, or the 2D area when 3D closes. Until the 3D camera is ready, the TV keeps the last 2D view.
- **Only the active map is ever sent.** When the DM looks at a map that is not active, Follow me stays ticked
  but paused ("Paused — not the active map"), nothing is sent, and the TV keeps what it was showing.
  It resumes, sending the DM's current view, when the DM goes back to the active map or presses Set Active on the map they are viewing.
- **Follow me survives moving between maps and reloading the page** in the same browser tab.
- **A failed send does not turn Follow me off.** It shows one warning, which is not repeated while the
  failures continue, and the next movement tries again.
- **Ways to turn it off:** untick it (sidebar or 3D top bar), or press Auto, Whole map or Blank. These are unchanged.
- Auto and Whole map do not follow the 2D/3D switch (option A, chosen by the DM).

## Approaches
1. **Browser-side only (chosen).** `table_control.js` keeps the Follow me choice and posts the new mode
   when 2D/3D changes. The server and the TV page already handle both modes.
2. *The server tracks whether the DM is in 2D or 3D.* Rejected: it adds state that has to be kept in sync, when
   the DM's page already knows.
3. *Store separate 2D and 3D views on the server.* Rejected: it only helps Send, not Follow me.

## Build notes
- All changes are in `web/app/views/ttrpg/battlemap/table_control.js`. The server, `table.html` and the schema do not change.
- The Follow me choice is kept in `sessionStorage`: per browser tab, so a second DM tab or device is not affected.
  `dispose()` must stop sending without clearing the saved choice.
- `paint()` shows the paused state instead of calling `setFollow(false)`. The 2D/3D MutationObserver
  resets `lastPose` and posts instead of turning Follow me off.
- The `no_3d` error, a 3D send for a map with no floor plan, warns once and leaves the TV on 2D.
- Tests: whatever the existing frontend smoke coverage allows (`scripts/spa_smoke.py`), plus a manual check
  on the Chromecast: 2D → 3D → 2D, an inactive map, then Set Active.
