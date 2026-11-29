"""Audio outputs for the Bluetooth Speakers card: a thin wrapper over `pactl`
(PulseAudio, or PipeWire through pipewire-pulse).

The table's sound follows the SYSTEM default sink, so choosing a speaker is
`pactl set-default-sink`; mpv is never told a device from here.

Streaming safety (see integrations/relay_audio_stream.py, which this module
must never edit, import state from, or undo):
  * `sceneplay_music` is the silent capture sink the remote stream and OBS
    read. It is never an output and never the default.
  * the "mirror" (module-loopback, tagged `sceneplay-monitor`) copies that
    sink to the room. It is the ONLY part of the graph this module acts on:
    move it, mute / unmute it, or load it again with the same arguments when
    the sound server killed it together with a vanished speaker. Nothing is
    ever unloaded and the sink / remap source are never created here.
"""
import json
import os
import shutil
import subprocess

from ops.btctl import _default_run, tool_env

CAPTURE_SINK = 'sceneplay_music'
CAPTURE_SOURCE = 'sceneplay_music_src'
MIRROR_TAG = 'sceneplay-monitor'

def _stdout_run(argv, timeout, stdin=None):
    return _default_run(argv, timeout, stdin, stderr=False)     # pactl output is parsed: never mix warnings in


run = _stdout_run       # tests replace this
_muted_here = set()     # mirror stream indexes this module muted (only those are ever unmuted)


def _pactl(*args, timeout=5):
    return run(['pactl', *args], timeout)


def available():
    """A sound server pactl can reach. False on Windows and on boxes where
    mpv talks straight to ALSA (no PipeWire / PulseAudio)."""
    if os.name == 'nt' or not shutil.which('pactl'):
        return False
    rc, _ = _pactl('get-default-sink', timeout=3)
    return rc == 0


# ── sinks ─────────────────────────────────────────────────────────────────────

def _is_real(name, props):
    if name == CAPTURE_SINK or name.startswith('sceneplay_'):
        return False
    if props.get('device.class') in ('abstract', 'monitor'):
        return False
    if 'null' in (props.get('factory.name') or '') or name.endswith('.monitor'):
        return False
    return True


def _is_bluetooth(name, props):
    return (name.startswith('bluez_') or props.get('device.api') == 'bluez5'
            or props.get('device.bus') == 'bluetooth')


def parse_sinks(json_text):
    try:
        raw = json.loads(json_text)
    except (TypeError, ValueError):
        return []
    sinks = []
    for s in raw if isinstance(raw, list) else []:
        name = str(s.get('name') or '')
        if not name:
            continue
        props = s.get('properties') or {}
        sinks.append({'name': name, 'index': s.get('index'),
                      'label': s.get('description') or props.get('device.description') or name,
                      'bluetooth': _is_bluetooth(name, props), 'real': _is_real(name, props)})
    return sinks


def _parse_short(text):
    """`pactl list sinks short` — PulseAudio older than 16 has no JSON."""
    sinks = []
    for line in (text or '').splitlines():
        parts = line.split('\t')
        if len(parts) < 2 or not parts[1]:
            continue
        name = parts[1]
        try:
            index = int(parts[0])
        except ValueError:
            index = None
        sinks.append({'name': name, 'index': index, 'label': name,
                      'bluetooth': _is_bluetooth(name, {}), 'real': _is_real(name, {})})
    return sinks


def all_sinks():
    rc, out = _pactl('-f', 'json', 'list', 'sinks')
    if rc == 0:
        return parse_sinks(out)
    if rc in (124, 127):
        return []
    rc, out = _pactl('list', 'sinks', 'short')
    return _parse_short(out) if rc == 0 else []


def default_sink():
    rc, out = _pactl('get-default-sink')
    name = out.strip().splitlines()[-1].strip() if rc == 0 and out.strip() else ''
    return name or None


def outputs(sinks=None):
    """Real outputs only (never the capture sink), each with 'default'."""
    sinks = all_sinks() if sinks is None else sinks
    cur = default_sink()
    return [{'name': s['name'], 'label': s['label'], 'bluetooth': s['bluetooth'],
             'default': s['name'] == cur} for s in sinks if s['real']]


def set_default(name):
    name = str(name or '')
    if name not in [o['name'] for o in outputs()]:
        return False, 'That output is not available on this box.'
    rc, out = _pactl('set-default-sink', name)
    if rc != 0:
        return False, 'Could not switch the audio output.'
    return True, ''


def sink_for_mac(mac, sinks=None):
    needle = str(mac or '').replace(':', '_').lower()
    if not needle:
        return None
    for s in (all_sinks() if sinks is None else sinks):
        if s['real'] and needle in s['name'].lower():
            return s['name']
    return None


def guard_default(prefer=None):
    """Never leave the capture sink as the default output. Acts ONLY when the
    default is exactly that sink: an unreadable default, or somebody's own
    virtual sink, is none of this module's business. Returns the sink it
    switched to, else None."""
    if default_sink() != CAPTURE_SINK:
        return None
    real = [s for s in all_sinks() if s['real']]
    if not real:
        return None
    names = [s['name'] for s in real]
    if prefer in names:
        pick = prefer
    else:
        wired = [s['name'] for s in real if not s['bluetooth']]
        pick = (wired or names)[0]
    rc, _ = _pactl('set-default-sink', pick)
    return pick if rc == 0 else None


# ── the mirror ────────────────────────────────────────────────────────────────

def _mirror_of(inputs, sinks):
    by_index = {s['index']: s for s in sinks}
    for i in inputs:
        props = i.get('properties') or {}
        tags = (props.get('media.name'), props.get('node.name'), props.get('application.name'))
        if any(t and MIRROR_TAG in str(t) for t in tags):
            s = by_index.get(i.get('sink'))
            return {'index': i.get('index'), 'sink': s['name'] if s else '',
                    'real': bool(s and s['real']), 'muted': bool(i.get('mute'))}
    return None


def _inputs():
    rc, out = _pactl('-f', 'json', 'list', 'sink-inputs')
    if rc != 0:
        return []
    try:
        raw = json.loads(out)
    except ValueError:
        return []
    return raw if isinstance(raw, list) else []


def mirror(sinks=None):
    """{'index','sink','real','muted'} of the GM-side mirror stream, or None."""
    return _mirror_of(_inputs(), all_sinks() if sinks is None else sinks)


def move_mirror(sink):
    """Point the mirror at `sink` (a real output). False when there is no
    mirror or the target is not a real output."""
    sinks = all_sinks()
    if sink not in [s['name'] for s in sinks if s['real']]:
        return False
    m = _mirror_of(_inputs(), sinks)
    if m is None or m['index'] is None:
        return False
    if m['sink'] != sink:
        _pactl('move-sink-input', str(m['index']), sink)
        m = _mirror_of(_inputs(), sinks)        # judge by where it is now, not by an exit code
        if m is None or m['sink'] != sink:
            return False
    _unmute_ours(m)
    return True


def _unmute_ours(m):
    if m['muted'] and m['index'] in _muted_here:
        _pactl('set-sink-input-mute', str(m['index']), '0')
    _muted_here.discard(m['index'])


def _mirror_missing_from_complete_graph():
    """The capture sink AND its remap source are loaded, the loopback is not.
    (Mid-build the order is sink, loopback, remap — so a sink without a remap
    is a build in progress and is left alone.)"""
    rc, out = _pactl('list', 'modules', 'short')
    if rc != 0:
        return False
    sink = loop = remap = False
    for line in out.splitlines():
        parts = line.split('\t')
        if len(parts) < 3:
            continue
        name, args = parts[1], parts[2]
        if name == 'module-null-sink' and f'sink_name={CAPTURE_SINK}' in args:
            sink = True
        elif name == 'module-loopback' and f'source={CAPTURE_SINK}.monitor' in args:
            loop = True
        elif name == 'module-remap-source' and f'source_name={CAPTURE_SOURCE}' in args:
            remap = True
    return sink and remap and not loop


def guard_mirror():
    """Keep the mirror off the capture sink and alive.
    'ok' | 'moved' | 'muted' | 'reloaded' | 'none'."""
    sinks = all_sinks()
    if not any(s['name'] == CAPTURE_SINK for s in sinks):
        return 'none'
    real = [s['name'] for s in sinks if s['real']]
    cur = default_sink()
    target = cur if cur in real else (real[0] if real else None)
    m = _mirror_of(_inputs(), sinks)
    if m is not None and m['index'] is not None:
        idx = str(m['index'])
        if m['sink'] != CAPTURE_SINK:
            # On a real output, on someone's own virtual sink, or between
            # sinks: leave it. Only a mute THIS module set is undone.
            if m['real']:
                _unmute_ours(m)
            return 'ok'
        if target:
            _pactl('move-sink-input', idx, target)
            now = _mirror_of(_inputs(), sinks)
            if now is not None and now['real']:
                # it was looping on the capture sink: any mute on it was ours
                if now['muted']:
                    _pactl('set-sink-input-mute', str(now['index']), '0')
                _muted_here.discard(now['index'])
                return 'moved'
        # nowhere real to play: silence it so the stream cannot feed itself
        if not m['muted']:
            _pactl('set-sink-input-mute', idx, '1')
        _muted_here.add(m['index'])
        return 'muted'
    if target and _mirror_missing_from_complete_graph():
        rc, _ = _pactl('load-module', 'module-loopback', f'source={CAPTURE_SINK}.monitor',
                       f'sink={target}', f'sink_input_properties=media.name={MIRROR_TAG}')
        if rc == 0:
            return 'reloaded'
    return 'none'


def subscribe(on_event, stop, popen=subprocess.Popen):
    """Block on `pactl subscribe`, calling on_event() whenever a sink, a
    playback stream or the server (default sink) changes. Returns when pactl
    exits or `stop` is set."""
    try:
        proc = popen(['pactl', 'subscribe'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                     env=tool_env())
    except OSError:
        return
    try:
        for line in proc.stdout:
            if stop.is_set():
                break
            if ' on sink #' in line or ' on sink-input #' in line or ' on server' in line:
                on_event()
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            pass
