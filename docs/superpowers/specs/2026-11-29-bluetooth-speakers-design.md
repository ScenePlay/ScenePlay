# Bluetooth speakers: pair a speaker and play the table's sound through it

Date: 2026-11-29 · Status: approved by Eric 2026-11-29 ("build it"); reviewer findings folded in afterwards · Size: project (local only)

## Intent

- The appliance (Pi or Linux PC) plays music and scene video through whatever the OS calls its default output.
- Today, using a Bluetooth speaker means a keyboard, a desktop session and the OS Bluetooth dialog.
- Fix: a card in Utilities where the DM pairs a speaker, picks it as the output, and it stays that way across restarts.
- Scope is speakers only (Eric's choice). No controllers, buttons or microphones.

## Goals

- Scan for nearby Bluetooth speakers and pair / connect / disconnect / forget them from the browser.
- A "Play through" dropdown listing every audio output on the box (HDMI, headphone jack, paired speaker).
- The chosen speaker comes back by itself after a reboot or when it is switched on again.
- Music (both engines) and scene video follow the choice with no change to the players.
- The GM-side sound keeps following the choice while remote audio streaming is on.

## Non-goals (this build)

- Pairing or output switching on Windows (see Windows below).
- More than one speaker at once, or synced multi-room sound.
- Bluetooth input devices, game controllers, microphones, BLE gadgets.
- Speakers that need a PIN typed in. Only "just works" pairing, which is what speakers use.
- A video lip-sync offset setting. mpv already compensates for the delay the audio device reports; add an offset only if real use shows it is off.
- MCP / voice tools for Bluetooth.
- Anything in `../ScenePlayRemote`. No push payload changes.

## Anti-goals

- A dev instance (`make dev`, tests, `SP_INTEGRATIONS=0`) must never scan, pair, connect or change the live box's audio output.
- No new DB columns, no Alembic revision (cut-over rule). No new appsettings rows either.
- **TTRPG streaming must not break (Eric, 2026-11-29).** The remote-player audio stream and the OBS music feed must sound and behave exactly as today, with or without a speaker. See "Streaming safety".
- A missing adapter, a blocked radio or a missing `bluetoothctl` must never break boot or the Utilities page.

## Constraints

- Linux only for control: BlueZ (`bluetoothctl`) plus the PulseAudio tooling (`pactl`, which also drives PipeWire). Both are already on Eric's PC; `pactl` is already a listed requirement.
- The app runs as a normal user. It must be allowed to talk to BlueZ (desktop session or `bluetooth` group) and the radio must not be rfkill-blocked. On this dev PC the adapter exists (`hci0`) but is soft-blocked, so "radio is off" is a real state the card has to show and fix.
- No root helper service unless the Pi proves the app user cannot reach BlueZ. If that happens, stop and come back; that is approach C and a bigger build.
- Pairing keys live in the OS (`/var/lib/bluetooth`), so pairing is per machine and is not part of Backup / Restore.
- Routers stay plain `def`. Shell calls go through list-argument `subprocess` with timeouts, never a shell string. MAC addresses are validated against `^[0-9A-F]{2}(:[0-9A-F]{2}){5}$` before use.

## Approaches

| | How | Trade-off |
|---|---|---|
| **A. System default output (picked by Eric)** | BlueZ for pairing; `pactl set-default-sink` for the output. | Smallest change; players untouched. Needs the remote-audio loopback re-pointed when the default changes. |
| B. App-only device | Store the device, pass `--audio-device` to each mpv. | Touches both music engines, the video worker and the capture path, and collides with the Windows `music_output_device` setting. |
| C. Root helper service | A daemon like `sceneplay_netwatch` owns Bluetooth. | Only needed if the app user cannot reach BlueZ. Overkill otherwise. |

Why A: the box is an appliance, so "the system's output" and "ScenePlay's output" are the same thing, and mpv already follows the default.

## Design

### Pieces

| File | Job |
|---|---|
| `ops/btctl.py` | Thin wrapper over `bluetoothctl`: adapter state, scan, list, info, pair, trust, connect, disconnect, remove, power / unblock. Pure parsers, no settings. |
| `media/audio_out.py` | Thin wrapper over `pactl`: list outputs, get / set default, find the sink that belongs to a MAC, re-point the remote-audio loopback. |
| `integrations/bluetooth.py` | Settings (`instance/bluetooth.json`), the reconnect watcher thread, and the "connect then make it the output" sequence. |
| `routers/bluetooth.py` | `/api/v1/bluetooth/*`, included with `_include_optional` like `routers.network`. |
| `web/app/views/media/utils/bluetooth.js` | The Utilities card, mounted next to Network & Hotspot. |

### Settings (`instance/bluetooth.json`)

```json
{"speaker_mac": "", "speaker_name": "", "output": "", "auto_reconnect": true}
```

- `output` is a sink name; empty means "leave the system default alone".
- Written atomically, same style as `network.json`.

### API (all under `/api/v1/bluetooth`)

| Method + path | Who | Does |
|---|---|---|
| GET `/status` | logged-in user | `available`, `reason`, adapter powered / blocked, `writes_allowed`, paired speakers with connected flag, chosen speaker, current output |
| POST `/power` | DM | Unblock and power the adapter on |
| POST `/scan` | DM | Scan about 10 s, return audio devices found (name, MAC, paired, signal) |
| POST `/pair` | DM | Pair + trust + connect `{mac}`, then make it the output and save it as the chosen speaker |
| POST `/connect` / `/disconnect` | DM | For an already paired speaker |
| POST `/forget` | DM | Remove the pairing; clear it from settings if it was the chosen one |
| GET `/outputs` | logged-in user | Every sink: name, friendly label, is default, is Bluetooth |
| POST `/output` | DM | Set the default sink `{name}`, save it, re-point the loopback |
| POST `/settings` | DM | `auto_reconnect` |

- Writes return 409 `bluetooth_disabled` when `SP_INTEGRATIONS=0` or on Windows.
- Errors use the normal envelope with a plain-language message ("The speaker did not answer. Put it in pairing mode and try again.").
- Scan lists only devices that look like audio outputs (BlueZ icon `audio-*` or the A2DP sink UUID `0000110b`). A device with no name yet is skipped.

### Making a speaker the output

1. `connect` the MAC.
2. Wait up to about 10 s for a sink whose name contains the MAC (`bluez_output.AA_BB_...`); the suffix differs between PulseAudio and PipeWire, so match on the MAC only.
3. `pactl set-default-sink` it.
4. If a playback stream tagged `sceneplay-monitor` exists (the GM-side mirror of the capture sink), move just that stream onto the new sink with `pactl move-sink-input`. If it is not there, do nothing.
5. mpv itself is not touched. A fresh player follows the default. Once the capture graph has come up in a session, mpv keeps playing into the capture sink (even after streaming is switched off), so **the mirror is the normal way the room hears music**, not an edge case.

### Streaming safety

How streaming works today (`integrations/relay_audio_stream.py`):

- With the relay or the OBS music feed on, mpv plays into a silent capture sink, `sceneplay_music`.
- The remote stream (ffmpeg) and both OBS music paths read from that sink.
- A separate "mirror" copies the sink to the room's speakers so the GM still hears it.

Rules for this build:

| Rule | Why |
|---|---|
| `integrations/relay_audio_stream.py` is **not edited**. | It runs inside the music player's own process and owns its graph; its tests stay untouched and green. |
| Bluetooth code only ever acts on the mirror (move, mute / unmute, re-load if it died). It never creates, unloads or rebuilds the capture sink, the `sceneplay_music_src` source, or ffmpeg. | Recreating the sink makes OBS go silent (the sink-epoch problem) and drops remote listeners. |
| **Mirror guard.** If the mirror ever lands on the capture sink itself (speaker was the only real output and dropped), it is moved to a real output, or muted until one exists. | Otherwise the stream would feed itself and remote players / OBS would hear an echo loop. |
| **Mirror repair.** If the sound server killed the mirror when the speaker vanished, the same `module-loopback` (identical arguments) is loaded again once a real output exists. Only when the capture sink and source are both still there. | Without it the room stays silent, and the next player restart would see an incomplete graph and rebuild the sink, which is the OBS-silence failure. |
| The guard reacts at once (it listens to `pactl subscribe`), with the 30 s tick as a backstop. | A 30 s echo loop in a live stream is not acceptable. |
| mpv's `audio-device` is never set by this feature. | The players keep deciding between capture sink and default exactly as now. |
| `sceneplay_music` (and any monitor / null sink) is never offered in "Play through" and is refused by POST `/output`. | Picking it would loop the music back into itself. |
| If the system default ever becomes `sceneplay_music` (possible when a speaker drops and it is the only sink left), the watcher moves the default back to a real output. | Same feedback loop, reached by accident. |
| Scanning happens only when the DM presses the button, lasts about 10 s, and never runs in the background. | On a Pi, Bluetooth and Wi-Fi share one radio; a scan can cause a brief Wi-Fi stutter in a live stream. The card says so next to the button. |
| With the mirror guard in place, what remote players and OBS hear does not depend on the speaker. | They read the capture sink, upstream of the speaker. A dead speaker only silences the room. |

Known effect, accepted: the Bluetooth delay (about 0.1–0.25 s) applies only to the room. Remote players already hear the stream later than the room, so nothing changes for them.

### When the speaker goes away

- The OS falls back to another output by itself (music continues from HDMI / jack). That is accepted behaviour; the card shows "Speaker not connected — playing through <other output>".
- The saved default is remembered by the sound server, so the speaker becomes the output again when it reconnects. The watcher re-checks this and re-applies step 3–4 if needed.

### Reconnect watcher

- One daemon thread, started from `boot.start_integrations` (so never on a dev instance), Linux only, boot-crash guarded.
- Every 30 s: if `auto_reconnect` is on and a chosen speaker is paired but not connected, try `connect` (short timeout), then the "make it the output" steps.
- Pairing also sets `trust`, so most speakers reconnect on their own when switched on; the watcher covers the rest.
- Every pass also runs the default guard, mirror guard and mirror repair from "Streaming safety".

### Who wins: speaker or "Play through" (my calls)

| Situation | Behaviour |
|---|---|
| DM picks HDMI while a speaker is chosen | HDMI stays. The speaker may reconnect, but sound does not jump back to it. |
| Speaker reconnects and it was the saved output | It becomes the output again. |
| DM presses Disconnect | Auto-reconnect pauses for that speaker until the DM presses Connect. Survives a restart. |
| DM presses Connect on a second paired speaker | That one becomes the chosen speaker and the output. |

### Changes after the code review (2026-11-29)

- The guards act **only** on the capture sink by name. A DM's own virtual sink (OBS routing, EasyEffects) as default or mirror target is left alone, and so is an unreadable default.
- A mute is undone only if this feature set it.
- Guard passes never overlap, and an event that arrives during a pass triggers one more pass (no 30 s gap).
- A move is judged by re-reading where the stream is, not by the exit code.
- Tools run with `LC_ALL=C` so parsing works on non-English boxes; `pactl` warnings are kept out of parsed output.
- Once the DM has chosen an output, "Play through" is the authority: each watcher pass re-points the default and the mirror to it when it is present (covers a speaker that reconnects by itself). A box where no output was ever chosen is never touched.
- A device name containing line breaks cannot fake its paired / connected state.

### Boxes with no sound service

- A Pi Lite image can run mpv straight to ALSA with no PipeWire / PulseAudio. Bluetooth audio cannot work there.
- The card then says so in one line. The installer does **not** add a sound service by itself, because that would change how HDMI audio behaves on a working appliance.
- Success of pair / connect is judged by asking BlueZ afterwards (`info`), not by exit codes (the SIGCHLD reaper makes those unreliable).
- No scanning in the background, ever.

### The card

```
Bluetooth Speakers
  Bluetooth is on · adapter hci0

  Play through:  [ JBL Flip 6 (Bluetooth)        v ]

  Paired speakers
    JBL Flip 6        Connected    [Disconnect] [Forget]
    Kitchen Soundbar  Not in range [Connect]    [Forget]

  [Scan for speakers]
    Anker Soundcore 2   strong signal   [Pair]

  [x] Reconnect the speaker automatically
```

- Radio off / blocked: one line and a **Turn Bluetooth on** button.
- Not available (Windows, no adapter, no `bluetoothctl`, dev instance): one line saying why, like the Wi-Fi card does.
- Non-DM users see status only.
- The card re-reads `/status` every 5 s while it is open. No new event topic (topics are pinned).
- Pickers are `<select>` elements or buttons, never "type a number".

### Windows

- **Changed from what I said earlier.** I offered an output dropdown on Windows. It does not hold up: Windows has no supported way to change the default output from a script, and a per-app mpv device would fight the existing `music_output_device` virtual-cable setting on the OBS page.
- So on Windows the card shows: "Pair the speaker in Windows Settings and pick it as the Windows output. ScenePlay follows it." That already works today.

### Installer and docs

- `requirements.sh`: make sure `bluez` is installed, add the app user to the `bluetooth` group, `rfkill unblock bluetooth`. On a Pi with PipeWire also the Bluetooth audio plugin (`libspa-0.2-bluetooth`); with PulseAudio, `pulseaudio-module-bluetooth`.
- README: short "Bluetooth speakers" section. CLAUDE.md: one paragraph like the netwatch one.

## Testing

- Parsers in `ops/btctl.py` and `media/audio_out.py` tested against captured real command output (fixtures), with the subprocess call stubbed.
- Router tests: 409 on writes under `SP_INTEGRATIONS=0`, 403 for non-DM, bad MAC rejected, status never raises when tools are missing.
- Settings round-trip; forget clears the chosen speaker.
- `tests/test_web_assets.py` stays green.
- `tests/test_relay_audio_graph.py`, `tests/test_obs_audio_bed.py` and the other relay tests pass unmodified.
- New tests: the capture sink is filtered out of `/outputs`, POST `/output` refuses it, and the watcher's "default became the capture sink" guard picks a real sink.
- Streaming hardware check (with Eric): start a remote audio stream and the OBS music feed, then pair, switch output, power the speaker off and on. Remote listeners and OBS must hear no gap or silence at any step.
- **Real hardware check is needed and cannot be automated:** pair, play, power-cycle the speaker, reboot the box, switch output while remote audio streaming is on. First on Eric's PC (adapter present), then on the Pi.

## Open risk, to settle first

- `bluetoothctl` is built for interactive use. Before building the rest, a short throwaway check on real hardware must confirm that scan, pair (with a no-input agent) and connect work reliably when called non-interactively. If they do not, `ops/btctl.py` talks to BlueZ over D-Bus instead (via `busctl`, which needs no new dependency). The rest of the design does not change.

## Left to the builder

- Exact `bluetoothctl` invocations and timeouts, and how scan results are collected.
- Friendly labels for sinks.
- Where exactly the card sits in the Utilities page and its wording.
- How the mirror stream is found on the native-PipeWire backend (`pw-loopback --name=sceneplay-monitor`); it normally follows the default by itself there, so "do nothing" may be correct. Verify, do not rebuild it.
