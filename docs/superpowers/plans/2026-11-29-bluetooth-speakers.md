# Bluetooth Speakers Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Utilities card where the DM pairs a Bluetooth speaker and picks the box's audio output, without touching the streaming path.

**Architecture:** `ops/btctl.py` wraps `bluetoothctl`, `media/audio_out.py` wraps `pactl`, `integrations/bluetooth.py` holds settings + the reconnect watcher + the "connect then make it the output" sequence, `routers/bluetooth.py` exposes `/api/v1/bluetooth/*`, and one frontend module renders the card. The output is the system default sink; mpv is never told a device.

**Tech Stack:** Python stdlib `subprocess`, FastAPI, vanilla ES modules, BlueZ `bluetoothctl`, `pactl` (PulseAudio or pipewire-pulse).

**Spec:** `docs/superpowers/specs/2026-11-29-bluetooth-speakers-design.md`

## Global Constraints

- **No commits.** Eric commits himself; leave everything uncommitted. There are no commit steps in this plan.
- `integrations/relay_audio_stream.py` is **not edited**. Its tests must pass unmodified.
- Never set mpv's `audio-device`. Never create, unload or rebuild the `sceneplay_music` sink, the `sceneplay_music_src` source, or ffmpeg. The only graph part this feature may act on is the mirror (`module-loopback` tagged `sceneplay-monitor`): move, mute / unmute, re-load with identical arguments.
- Judge pair / connect success by a follow-up `bluetoothctl info` (paired / connected), never by exit code.
- `sceneplay_music` and any null / monitor sink never appear in outputs and are refused as an output.
- All writes refused (409 `bluetooth_disabled`) when `config.INTEGRATIONS` is false or `os.name == 'nt'`. Tests run with `SP_INTEGRATIONS=0`: no test may run a real `bluetoothctl`, `pactl` or `rfkill`.
- No DB columns, no Alembic revision, no new appsettings rows, no new event topic. Settings in `instance/bluetooth.json`.
- `subprocess` with argument lists and timeouts only. MACs validated with `^[0-9A-F]{2}(:[0-9A-F]{2}){5}$` (upper-cased first).
- Absolute imports (`import core.config as config`), paths from `config.INSTANCE_DIR`.
- No scanning except when POST `/scan` (or a pair that needs to find the device) is called.
- Always the venv python: `.venv/bin/python -m pytest ...`.

## Review Focus

1. **Odd speaker names** (HTML, emoji, colons, leading spaces, empty) — parsed whole, shown escaped, a nameless device is skipped in scan. Test in Task 1.
2. **Two operations at once** (watcher tick during a pair, double-clicked Pair) — serialized; the second caller gets a plain "Bluetooth is busy, try again in a moment" and nothing runs twice. Test in Task 3.
3. **A hung `bluetoothctl` / `pactl`** — every call times out, returns a friendly error, and never kills the watcher thread. Tests in Tasks 1 and 3.
4. **Speaker connects but no audio sink appears** (Bluetooth audio plugin missing) — message says exactly that; the default output is left alone. Test in Task 3.
5. **Saved output no longer exists** (USB DAC unplugged, speaker forgotten elsewhere) — status still answers, dropdown shows the real current default, nothing raises. Test in Task 3.

## File Structure

| File | Responsibility |
|---|---|
| Create `ops/btctl.py` | Run and parse `bluetoothctl` / rfkill. No settings, no audio. |
| Create `media/audio_out.py` | Run and parse `pactl`: outputs, default, MAC→sink, mirror move, default guard. |
| Create `integrations/bluetooth.py` | Settings file, status snapshot, speaker/output sequences, lock, watcher. |
| Create `routers/bluetooth.py` | HTTP layer and gating only. |
| Create `web/app/views/media/utils/bluetooth.js` | The card. |
| Modify `app.py` | `_include_optional(app, 'routers.bluetooth')` after `routers.network`. |
| Modify `core/boot.py` | Start / stop the watcher. |
| Modify `web/app/views/media/utils/index.js` | Add the card and mount it. |
| Modify `requirements.sh`, `README.md`, `CLAUDE.md` | Installer + docs. |
| Create `tests/test_bluetooth.py` | All tests for the above. |

---

### Task 0: Capture real tool output (no speaker needed)

**Files:** Create `tests/fixtures/bluetooth/` text files.

- [ ] **Step 1:** Run and save verbatim: `bluetoothctl --help`, `bluetoothctl show`, `bluetoothctl devices`, `pactl -f json list sinks`, `pactl -f json list sink-inputs`, `pactl get-default-sink`. If the radio is soft-blocked, note the `show` output in that state too. Do not pair anything.
- [ ] **Step 2:** From `--help`, confirm the non-interactive form (`bluetoothctl [--agent CAP] [--timeout N] <command> <args>`) and record the exact flags in a comment at the top of `ops/btctl.py`. If `--agent` is not accepted together with a command, `pair` uses stdin-driven mode instead (`agent NoInputNoOutput`, `default-agent`, `pair MAC`); record which.
- [ ] **Step 3:** Hand-write `info_speaker.txt` in the real `bluetoothctl info` layout for a connected A2DP speaker, and `info_phone.txt` for a non-audio device, based on the captured layout. Mark both as synthetic in their first comment-free line is not possible, so name them `synthetic_info_*.txt`.

### Task 1: `ops/btctl.py`

**Files:** Create `ops/btctl.py`; Test `tests/test_bluetooth.py`.

**Interfaces — Produces:**

```python
MAC_RE: re.Pattern
def valid_mac(s) -> bool
def norm_mac(s) -> str | None                     # upper-case, None when invalid
run = _default_run                                 # (argv: list[str], timeout: float, stdin: str|None=None) -> (rc: int, out: str); rc 124 on timeout, 127 when missing
def available() -> tuple[bool, str]                # (False, reason) on Windows / no bluetoothctl
def parse_show(text) -> dict | None                # {'mac','name','powered': bool} or None for "No default controller available"
def rfkill_blocked(root='/sys/class/rfkill') -> bool   # any type=bluetooth entry with soft=1
def adapter() -> dict | None                       # parse_show + {'blocked': bool}
def power_on() -> tuple[bool, str]                 # rfkill unblock (then `sudo -n rfkill unblock bluetooth`), then `power on`
def parse_devices(text) -> list[dict]              # [{'mac','name'}], name may contain spaces/colons
def parse_info(text) -> dict                       # {'mac','name','paired','trusted','connected','icon','uuids': list[str],'rssi': int|None}
def is_audio(info) -> bool                         # icon startswith 'audio-' or any uuid startswith '0000110b'
def info(mac) -> dict | None
def paired() -> list[dict]                         # info dicts of paired devices that are audio
def scan(seconds=10) -> list[dict]                 # audio devices with a name, strongest rssi first
def pair(mac) -> tuple[bool, str]                  # pair + trust; scans 6 s first when the device is unknown
def connect(mac) -> tuple[bool, str]
def disconnect(mac) -> tuple[bool, str]
def remove(mac) -> tuple[bool, str]
def friendly_error(text) -> str
```

`friendly_error` mapping (exact copy): contains `not available` → "The speaker was not found. Put it in pairing mode and try again."; `AuthenticationFailed` / `AuthenticationCanceled` / `AuthenticationRejected` → "The speaker refused to pair. Put it in pairing mode and try again."; `br-connection` / `Host is down` / `page-timeout` → "The speaker did not answer. Is it switched on and in range?"; `AlreadyExists` treated as success by `pair`; timeout (rc 124) → "Bluetooth did not answer in time."; rc 127 → "Bluetooth tools are not installed on this box."; anything else → "Bluetooth error: " + first 120 chars of the last non-empty line.

A device whose name equals its MAC with dashes (`AA-BB-...`) has no name yet: `scan` skips it.

- [ ] **Step 1: Write failing tests** (stub `btctl.run` with a recorder that maps argv tails to canned output):

```python
def test_valid_mac(): assert btctl.norm_mac('aa:bb:cc:dd:ee:0f') == 'AA:BB:CC:DD:EE:0F'; assert btctl.norm_mac('AA:BB; rm') is None
def test_parse_devices_keeps_odd_names():
    out = 'Device AA:BB:CC:DD:EE:01 JBL: Flip <b>6</b> \U0001F50A\nDevice AA:BB:CC:DD:EE:02 AA-BB-CC-DD-EE-02\n[CHG] noise\n'
    assert btctl.parse_devices(out) == [{'mac': 'AA:BB:CC:DD:EE:01', 'name': 'JBL: Flip <b>6</b> \U0001F50A'}, {'mac': 'AA:BB:CC:DD:EE:02', 'name': 'AA-BB-CC-DD-EE-02'}]
def test_parse_info_speaker():       # synthetic_info_speaker.txt -> paired/trusted/connected True, icon 'audio-card', is_audio True
def test_parse_info_phone_is_not_audio()
def test_parse_show_no_controller(): assert btctl.parse_show('No default controller available\n') is None
def test_rfkill_blocked(tmp_path)    # fake rfkill0/{type,soft}
def test_scan_filters_non_audio_unnamed_and_sorts_by_signal()
def test_pair_trusts_and_maps_errors()   # failure text 'Failed to pair: org.bluez.Error.AuthenticationFailed' -> the exact refused message; no 'trust' call made
def test_pair_already_exists_is_success()
def test_timeout_and_missing_tool_messages()   # rc 124 / 127
def test_bad_mac_never_reaches_the_runner()    # connect('x; reboot') -> (False, ...), recorder.calls == []
```

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_bluetooth.py -q` → fails on import.
- [ ] **Step 3:** Implement. `_default_run` uses `subprocess.run(argv, capture_output=True, text=True, timeout=timeout, input=stdin)`, strips ANSI escapes (`\x1b\[[0-9;]*[A-Za-z]` and `\x01`/`\x02`) from output, returns stdout+stderr. Timeouts: info/show/devices 5 s, connect 20 s, pair 35 s, scan `seconds + 5`.
- [ ] **Step 4:** Run → pass.

### Task 2: `media/audio_out.py`

**Files:** Create `media/audio_out.py`; Test `tests/test_bluetooth.py`.

**Interfaces — Produces:**

```python
CAPTURE_SINK = 'sceneplay_music'
MIRROR_TAG = 'sceneplay-monitor'
run = _default_run                                 # same contract as btctl.run
def available() -> bool
def parse_sinks(json_text) -> list[dict]           # [{'name','label','bluetooth': bool,'real': bool}]
def outputs() -> list[dict]                        # real sinks only, + 'default': bool
def default_sink() -> str | None
def set_default(name) -> tuple[bool, str]          # refuses any name not in outputs()
def sink_for_mac(mac, sinks=None) -> str | None    # name contains mac with ':'->'_', case-insensitive
def move_mirror(sink) -> bool                      # moves the MIRROR_TAG sink-input; False when absent
def guard_default(prefer=None) -> str | None       # default missing or not real -> set `prefer` if real, else first real non-bluetooth, else first real; returns the new name, None when nothing changed
def mirror() -> dict | None                        # {'index': int, 'sink': str, 'muted': bool} of the tagged sink-input, None when absent
def guard_mirror() -> str                          # 'ok' | 'moved' | 'muted' | 'reloaded' | 'none'
def subscribe(on_event, stop) -> None              # blocks: runs `pactl subscribe`, calls on_event() for lines mentioning sink / sink-input / server; returns when the process ends or stop.is_set()
```

`real` is False when `name == CAPTURE_SINK`, name starts with `sceneplay_`, `properties['device.class']` is `abstract` or `monitor`, or `properties['factory.name']` contains `null`. `bluetooth` is True when name starts with `bluez_` or `properties['device.api'] == 'bluez5'` or `properties['device.bus'] == 'bluetooth'`. `label` is `properties['device.description']` or the description field or the name. When `pactl -f json` fails (old PulseAudio), fall back to `pactl list sinks short` (names only, `real`/`bluetooth` from the name rules). The mirror is the sink-input whose `properties['media.name']`, `['node.name']` or `['application.name']` equals / contains `MIRROR_TAG`.

`guard_mirror()`: no capture sink among the sinks → `'none'`. Mirror present on a real sink → unmute if muted, `'ok'`. Mirror present on a non-real sink → move to the default real sink and unmute (`'moved'`), or `set-sink-input-mute <idx> 1` when no real sink exists (`'muted'`). Mirror absent → only if `pactl list modules short` shows `module-null-sink` with `sink_name=sceneplay_music` AND `module-remap-source` with `source_name=sceneplay_music_src` AND no `module-loopback` with `source=sceneplay_music.monitor`, AND a real default exists: `pactl load-module module-loopback source=sceneplay_music.monitor sink=<default> sink_input_properties=media.name=sceneplay-monitor` (`'reloaded'`); otherwise `'none'`.

- [ ] **Step 1: Write failing tests:**

```python
def test_guard_mirror_moves_it_off_the_capture_sink()
def test_guard_mirror_mutes_when_no_real_output_exists()
def test_guard_mirror_unmutes_on_a_real_sink()
def test_guard_mirror_reloads_a_dead_mirror_with_adoptable_args()   # the load-module argv passes relay_audio_stream._list_pactl_graph's 'loop' test
def test_guard_mirror_never_reloads_mid_build()                     # sink module present, remap absent -> 'none', no load-module
def test_guard_mirror_never_unloads_anything()                      # no 'unload-module' argv in any scenario above
def test_constants_match_the_streaming_module():
    import integrations.relay_audio_stream as ras
    assert audio_out.CAPTURE_SINK == ras.SINK_NAME and audio_out.MIRROR_TAG == ras._LOOPBACK_TAG
def test_outputs_hide_the_capture_sink_and_null_sinks()      # json with hdmi, bluez_output.AA_BB_CC_DD_EE_01.1, sceneplay_music, a null sink -> two outputs
def test_set_default_refuses_the_capture_sink()              # (False, msg); no 'set-default-sink' call recorded
def test_sink_for_mac_matches_either_suffix()                # '.1' and '.a2dp-sink'
def test_move_mirror_moves_only_the_tagged_stream()          # two sink-inputs, one tagged -> one 'move-sink-input <idx> <sink>' call
def test_move_mirror_absent_is_a_no_op()
def test_guard_default_leaves_a_real_default_alone()         # returns None, no set call
def test_guard_default_when_default_is_the_capture_sink()    # sets the first real non-bluetooth sink
def test_short_list_fallback_when_json_unsupported()
def test_pactl_timeout_returns_empty_outputs()               # rc 124 -> outputs() == [], default_sink() is None
```

- [ ] **Step 2:** Run → fail. **Step 3:** Implement. **Step 4:** Run → pass.

### Task 3: `integrations/bluetooth.py`

**Files:** Create `integrations/bluetooth.py`; Modify `core/boot.py`; Test `tests/test_bluetooth.py`.

**Interfaces — Consumes:** everything in Tasks 1–2. **Produces:**

```python
DEFAULTS = {'speaker_mac': '', 'speaker_name': '', 'output': '', 'auto_reconnect': True, 'paused': False}
TICK = 30
BUSY = 'Bluetooth is busy, try again in a moment.'
NO_SINK = 'The speaker connected, but this box has no Bluetooth audio support installed, so it cannot play through it.'
def settings_path() -> str                          # config.INSTANCE_DIR/bluetooth.json
def load_settings(path=None) -> dict
def save_settings(data, path=None) -> None          # tmp file + os.replace
def writes_allowed() -> bool
def status() -> dict        # {'available','reason','writes_allowed','adapter': {...}|None,'speakers': [{'mac','name','connected','chosen'}],'speaker_mac','output': current default sink or '', 'output_label','auto_reconnect'}
def power_on() -> tuple[bool, str]
def scan() -> tuple[list[dict] | None, str]         # [{'mac','name','paired','rssi'}]
def pair_speaker(mac) -> tuple[bool, str]           # pair, then use_speaker, save speaker_mac/name
def use_speaker(mac, wait=10.0, sleep=time.sleep) -> tuple[bool, str]   # connect, poll sink_for_mac every 0.5 s, set_default, move_mirror, save output
def disconnect(mac) -> tuple[bool, str]
def forget(mac) -> tuple[bool, str]                 # clears speaker_mac/name/output when it was the chosen one
def set_output(name) -> tuple[bool, str]            # set_default + move_mirror + save
def tick() -> None                                  # one watcher pass, never raises
def start() -> None; def stop() -> None
```

- All mutating functions take `_lock` with `acquire(blocking=False)`; when held they return `(False, BUSY)` (scan returns `(None, BUSY)`). `tick()` skips silently when held.
- `guard()` = `audio_out.guard_default(prefer=settings['output'])` then `audio_out.guard_mirror()`, never raises. `start()` also runs a second daemon thread `bluetooth-audio-guard` looping `audio_out.subscribe(guard_debounced, _stop)` (restart after 5 s if it returns); debounce 0.3 s.
- `tick()`: return unless `writes_allowed()` and `audio_out.available()`. Run `guard()`. Then, if `btctl.available()[0]` and `auto_reconnect` and not `paused` and `speaker_mac` set: `info(mac)`; paired and not connected → `use_speaker(mac, wait=6, make_output=None)`.
- `use_speaker(..., make_output=True)`: `True` (manual Connect / pair) always makes the speaker the output, saves it as chosen and clears `paused`. `None` (watcher) makes it the output only when the saved `output` is empty or is that speaker's sink; otherwise, if the default drifted onto the speaker, set the default back to the saved output.
- `disconnect(mac)` sets `paused` True when `mac` is the chosen speaker. `set_output(name)` never changes `speaker_mac` or `paused`.
- `status()` when `audio_out.available()` is false on Linux: reason "This box has no desktop sound service (PipeWire or PulseAudio), which Bluetooth speakers need."
- `status()` never raises: any exception inside becomes `available: False` with a reason. When not available on Windows the reason is "Pair the speaker in Windows Settings and pick it as the Windows output. ScenePlay follows it."
- `start()` no-ops unless `writes_allowed()`; daemon thread named `bluetooth-watch`, first tick after 10 s, each tick wrapped in `try/except Exception` with `log.warning`.
- `core/boot.py`: in `start_integrations()` right after `_backfill_artists_async()`: `try: import integrations.bluetooth as _bt; _bt.start()` / `except Exception: log/print and continue`. In `stop_integrations()` add `('integrations.bluetooth', 'stop')` to the tuple.

- [ ] **Step 1: Write failing tests** (monkeypatch `btctl` / `audio_out` functions on the module, settings path in `tmp_path`, `sleep=lambda s: None`):

```python
def test_settings_round_trip_and_garbage_file(tmp_path)        # corrupt json -> DEFAULTS
def test_use_speaker_sets_default_moves_mirror_and_saves()
def test_use_speaker_no_sink_reports_NO_SINK_and_leaves_default()   # set_default never called
def test_use_speaker_never_touches_mpv_or_capture_modules()    # 'integrations.relay_audio_stream' functions not called: patch its _teardown_graph/_ensure_graph to raise
def test_forget_clears_the_chosen_speaker()
def test_busy_lock_refuses_second_operation()                  # hold bluetooth._lock -> pair_speaker == (False, BUSY), btctl.pair not called
def test_tick_reconnects_a_paired_disconnected_speaker()
def test_tick_does_not_reconnect_when_paused()
def test_disconnect_pauses_and_connect_resumes()
def test_watcher_reconnect_keeps_hdmi_when_dm_picked_hdmi()     # saved output 'hdmi': set_default never called with the bluez sink
def test_connect_second_speaker_makes_it_chosen_and_output()
def test_tick_runs_the_mirror_guard()
def test_tick_guard_restores_default_from_capture_sink()
def test_tick_swallows_exceptions()                            # btctl.info raises -> tick() returns None
def test_tick_does_nothing_when_writes_not_allowed()           # default test env: no btctl/audio_out call at all
def test_status_with_stale_saved_output()                      # saved 'gone_sink', outputs lack it -> status()['output'] == real default, no raise
def test_status_when_tools_missing()                           # available False + reason, no raise
def test_start_is_a_no_op_on_a_dev_instance()                  # no thread named 'bluetooth-watch'
```

- [ ] **Step 2:** Run → fail. **Step 3:** Implement. **Step 4:** Run → pass.

### Task 4: `routers/bluetooth.py`

**Files:** Create `routers/bluetooth.py`; Modify `app.py` (add `_include_optional(app, 'routers.bluetooth')` after the `routers.network` line); Test `tests/test_bluetooth.py`.

**Interfaces — Consumes:** `integrations.bluetooth` (Task 3), `security.deps.require_user`, `require_dm`, `ApiError`, `routers._util.json_body`. **Produces** (all under `/api/v1/bluetooth`):

| Route | Dep | Body | Returns |
|---|---|---|---|
| GET `/status` | `require_user` | | `bluetooth.status()` |
| GET `/outputs` | `require_user` | | `{'outputs': audio_out.outputs()}` |
| POST `/power` | `require_dm` | | `{'ok': True}` |
| POST `/scan` | `require_dm` | | `{'devices': [...]}` |
| POST `/pair`, `/connect`, `/disconnect`, `/forget` | `require_dm` | `{mac}` | `{'ok': True}` |
| POST `/output` | `require_dm` | `{name}` | `{'ok': True}` |
| POST `/settings` | `require_dm` | `{auto_reconnect}` | `{'auto_reconnect': bool}` |

- Every POST first calls `_need_writes()` → `ApiError(409, 'Bluetooth control is off on this instance.', code='bluetooth_disabled')`.
- Bad / missing MAC → `ApiError(400, 'Pick a speaker first.', code='bad_request')`. `(False, BUSY)` → 409 `busy`. Other `(False, msg)` → 400 `bad_request` with `msg`.
- `/connect` calls `bluetooth.use_speaker`.

- [ ] **Step 1: Write failing tests** (fixtures `client`, `dm_token`, `player_token`, `auth` from `tests/conftest.py`):

```python
def test_status_needs_login(client): assert client.get('/api/v1/bluetooth/status').status_code == 401
def test_status_answers_on_a_dev_instance(client, player_token)    # 200, writes_allowed False
def test_writes_refused_on_a_dev_instance(client, dm_token)        # each POST -> 409, code 'bluetooth_disabled'
def test_writes_need_dm(client, player_token)                      # 403
def test_bad_mac_is_400(client, dm_token, monkeypatch)             # writes_allowed patched True; btctl.run recorder stays empty
def test_output_refuses_capture_sink(client, dm_token, monkeypatch)  # name 'sceneplay_music' -> 400
def test_busy_maps_to_409(client, dm_token, monkeypatch)
```

- [ ] **Step 2:** Run → fail. **Step 3:** Implement. **Step 4:** Run → pass.

### Task 5: The card

**Files:** Create `web/app/views/media/utils/bluetooth.js`; Modify `web/app/views/media/utils/index.js`.

**Interfaces — Consumes:** the Task 4 routes; `html, render, esc` from `../../../lib/dom.js`, `api, ApiError` from `../../../api.js`, `toast` from `../../../ui/toast.js`. **Produces:** `export async function mountBluetooth(el, ctx, isDm)`.

- `index.js`: add `${card('Bluetooth Speakers', html\`<div id="bt-card"><p style="font-size:.85em;color:var(--sp-muted);">Loading…</p></div>\`, 'bt-card-wrap')}` directly after the Network & Hotspot card, import `mountBluetooth`, and call it next to `mountNetwork` with the same `.catch`.
- Follow `network.js` for structure, styles and the `ctx.on` / `ctx.every(5000, ...)` patterns (poll only while `el.isConnected` and the enclosing `<details>` is open; skip the poll while a request of this card is in flight).
- States, in order: status 401 → "Log in with a DM account" link; `!available` → one line with `reason`; adapter `blocked` or not `powered` → line + **Turn Bluetooth on** button (DM only); otherwise the full card from the spec sketch.
- "Play through" is a `<select>` of `/outputs` (label, "(Bluetooth)" suffix when `bluetooth`); change → POST `/output`.
- Paired list rows: name, "Connected" / "Not connected", buttons Connect or Disconnect, and Forget (with `confirm`).
- Scan button → "Scanning… (about 10 seconds)", then rows with a Pair button; pairing shows "Pairing…" on the button. Under the button, exact copy: "Scanning can cause a short Wi-Fi stutter on a Raspberry Pi. Avoid it while a stream is live."
- Empty scan, exact copy: "No speakers found. Put the speaker in pairing mode (usually: hold its Bluetooth button until it blinks) and scan again."
- Checkbox "Reconnect the speaker automatically" → POST `/settings`.
- `writes_allowed` false → controls `disabled` + the same warning style as the network card: "Bluetooth control is off on this instance (dev / test server)."
- Non-DM: status lines only.
- Every device / sink name goes through the `html` tag or `esc()`; never raw `innerHTML`.

- [ ] **Step 1:** Implement.
- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_web_assets.py -q` → pass.
- [ ] **Step 3:** `make dev` in the background, then `scripts/spa_smoke.py http://127.0.0.1:8087 yllonnoce x /utilities` → no console errors; the card shows the "off on this instance" state. Stop the dev server.

### Task 6: Installer and docs

**Files:** Modify `requirements.sh`, `README.md`, `CLAUDE.md`.

- [ ] **Step 1:** `requirements.sh`, after the `pulseaudio-utils` line, with a comment in the file's style: `sudo apt-get -y install bluez`; install `libspa-0.2-bluetooth` when `pipewire` is installed (`dpkg -s pipewire`), `pulseaudio-module-bluetooth` when `pulseaudio` is installed, and nothing (with a printed note) when neither is: never install a sound service; `sudo usermod -aG bluetooth "$USER"`; `sudo rfkill unblock bluetooth || true`.
- [ ] **Step 2:** README: a "Bluetooth speakers" section — where the card is, pairing steps, Linux / Pi only, the Windows note, "remote players and OBS are not affected".
- [ ] **Step 3:** CLAUDE.md: one paragraph after the netwatch one naming the four modules, the settings file, the streaming rules (never edit the capture graph from here; only the mirror stream is moved), and the `SP_INTEGRATIONS=0` refusal.

### Task 7: Full verification

- [ ] **Step 1:** `make check` → ruff clean, full pytest green, with `tests/test_relay_audio_graph.py` and `tests/test_obs_audio_bed.py` unmodified (`git status` shows no change to them or to `integrations/relay_audio_stream.py`).
- [ ] **Step 2:** Read-only check against the live tools on this PC (no pairing, no output change): `btctl.adapter()`, `audio_out.outputs()`, `audio_out.default_sink()` print sensible values.
- [ ] **Step 3 (needs Eric and a speaker):** pair, play music, power-cycle the speaker, restart ScenePlay, switch output mid-stream with the remote audio stream and the OBS music feed running; listeners and OBS hear no gap.
