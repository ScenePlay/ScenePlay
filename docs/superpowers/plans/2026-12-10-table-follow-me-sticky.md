# Sticky Follow me Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Follow me stays on through 2D/3D switches, map changes, reloads and failed sends, and sends only while the DM views the active map.

**Architecture:** Browser-side only, in `table_control.js`. The Follow me choice ("wish") lives in `sessionStorage`. Whether a view is actually sent is decided by `follow && active && !dead`. Server and `table.html` are unchanged.

**Tech Stack:** Vanilla ES modules; no JS test harness in the repo; verification is `make check` + a headless Playwright run against `make dev`.

**Spec:** `docs/superpowers/specs/2026-12-10-table-follow-me-sticky-design.md`

## Global Constraints
- Do not change `routers/table.py`, `web/table/table.html` or the schema.
- `tests/test_web_assets.py` must stay green.
- Leave the work uncommitted (repo rule: commits only when Eric asks).

## Review Focus
- Entering 3D before BM3D has a pose: no error toast, TV switches when the pose arrives.
- Inactive map with Follow me ticked: zero POSTs to `/ttrpg/table/view`.
- Set Active on the viewed map while Follow me is ticked: one POST with the DM's view follows within ~1 s.
- Repeated failures (`no_3d`, network): exactly one toast until a send succeeds.
- Leaving the battle map page (`dispose`) must not clear the saved choice.

---

### Task 1: Sticky Follow me in `table_control.js`

**Files:** Modify `web/app/views/ttrpg/battlemap/table_control.js`

- [ ] `FOLLOW_KEY = 'sp.table.follow'`; `follow` is read from `sessionStorage` on mount (wrapped in try/catch).
- [ ] `setFollow(on, remember = true)`: writes storage when `remember`; `dispose()` calls it with `remember = false`.
- [ ] `followNow()` and the 3D `poseTick` also require `active`.
- [ ] `paint()`: does not turn Follow off. When inactive and following, it shows "Follow me paused — this is not the active map". The Follow checkbox stays enabled. The 3D bar shows whenever 3D is open, and its Send button is disabled while the map is inactive.
- [ ] When `active` becomes true or the 2D/3D state changes while following, reset `lastPose`/`lastPost` and call `followNow()`.
- [ ] `postView` failure while following: keep Follow on; toast once (`followWarned`), reset on success.
- [ ] Verify: `make check` passes; a Playwright run on `make dev` covers 2D→3D→2D, an inactive map (no POSTs), Set Active (POST resumes), and reload (still ticked).
