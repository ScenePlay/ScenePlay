"""Bluetooth speakers: settings, the pair / connect / "play through" sequences
and the background watcher behind routers/bluetooth.py.

  ops/btctl.py        talks to BlueZ (pairing, connections)
  media/audio_out.py  talks to the sound server (outputs, the mirror)

The table's sound is the system default output; a speaker is "chosen" by
making its sink the default. mpv is never given a device from here and
integrations/relay_audio_stream.py (the remote stream + OBS music feed) is
never touched: only the GM-side mirror is kept pointed at a real output.

Nothing in here runs on a dev / test instance (SP_INTEGRATIONS=0) or on
Windows: writes_allowed() gates every action and start() is a no-op.
Settings live in instance/bluetooth.json (no DB).
"""
import json
import logging
import os
import threading
import time

import core.config as config
from media import audio_out
from ops import btctl

log = logging.getLogger(__name__)

SETTINGS_FILE = 'bluetooth.json'
DEFAULTS = {'speaker_mac': '', 'speaker_name': '', 'output': '', 'auto_reconnect': True, 'paused': False}
TICK = 30
RETRY_MAX = 300      # an absent speaker is retried at 30 s, 60 s, 120 s ... up to this
FLAP_MAX = 3         # this many watcher reconnects ...
FLAP_WINDOW = 600    # ... inside this many seconds: the link is unstable, stop bringing it back
BUSY = 'Bluetooth is busy, try again in a moment.'
NO_SINK = ('The speaker connected, but this box has no Bluetooth audio support installed, '
           'so it cannot play through it.')
OFF = 'Bluetooth control is off on this instance.'
NO_SOUND_SERVICE = 'This box has no desktop sound service (PipeWire or PulseAudio), which Bluetooth speakers need.'

_lock = threading.Lock()        # one Bluetooth operation at a time (requests + watcher)
_stop = threading.Event()
_threads = []
_dirty = threading.Event()      # "the sound server changed something": run the guard
_guard_mutex = threading.Lock() # one guard at a time (two could both re-load the mirror)
_retry = {'at': 0.0, 'delay': TICK}
# A speaker that drops the link again right after every reconnect (many do
# when nothing is playing) would be reconnected for ever, and each round costs
# a small box a burst of work. After FLAP_MAX rounds the watcher stops until
# the DM presses Connect (or changes a setting, or the app restarts).
_flap = {'times': [], 'held': False}


def _flap_clear():
    _flap.update(times=[], held=False)


def _flap_note(now):
    """Record one watcher reconnect; True when the watcher should now stop."""
    _flap['times'] = [t for t in _flap['times'] if now - t < FLAP_WINDOW] + [now]
    if len(_flap['times']) >= FLAP_MAX:
        _flap['held'] = True
        log.warning('bluetooth: the speaker dropped %d times in %d minutes; automatic reconnect '
                    'is off until Connect is pressed', FLAP_MAX, FLAP_WINDOW // 60)
    return _flap['held']


# ── settings ──────────────────────────────────────────────────────────────────

def settings_path():
    return os.path.join(config.INSTANCE_DIR, SETTINGS_FILE)


def load_settings(path=None):
    data = dict(DEFAULTS)
    try:
        with open(path or settings_path(), encoding='utf-8') as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return data
    if isinstance(raw, dict):
        data['speaker_mac'] = btctl.norm_mac(raw.get('speaker_mac')) or ''
        for key in ('speaker_name', 'output'):
            v = raw.get(key)
            data[key] = v if isinstance(v, str) else ''
        data['auto_reconnect'] = bool(raw.get('auto_reconnect', True))
        data['paused'] = bool(raw.get('paused', False))
    return data


def save_settings(data, path=None):
    path = path or settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump({k: data.get(k, DEFAULTS[k]) for k in DEFAULTS}, f)
    os.replace(tmp, path)


def _update(**changes):
    s = load_settings()
    s.update(changes)
    save_settings(s)
    return s


def writes_allowed():
    return bool(config.INTEGRATIONS) and os.name != 'nt'


# ── status ────────────────────────────────────────────────────────────────────

def status():
    """Everything the card shows. Never raises."""
    s = load_settings()
    st = {'available': False, 'reason': '', 'writes_allowed': writes_allowed(), 'adapter': None,
          'speakers': [], 'speaker_mac': s['speaker_mac'], 'output': '', 'output_label': '',
          'auto_reconnect': s['auto_reconnect'], 'paused': s['paused'], 'unstable': _flap['held']}
    try:
        ok, reason = btctl.available()
        if not ok:
            st['reason'] = reason
            return st
        if not writes_allowed():
            # a dev / test instance never even asks the live box's Bluetooth
            st['reason'] = OFF + ' (dev / test server)'
            return st
        if not audio_out.available():
            st['reason'] = NO_SOUND_SERVICE
            return st
        a = btctl.adapter()
        if a is None:
            st['reason'] = 'This box has no Bluetooth adapter.'
            return st
        st['available'] = True
        st['adapter'] = a
        outs = audio_out.outputs()
        cur = next((o for o in outs if o['default']), None)
        if cur:
            st['output'], st['output_label'] = cur['name'], cur['label']
        if a['powered']:
            st['speakers'] = [{'mac': i['mac'], 'name': i['name'] or i['mac'], 'connected': i['connected'],
                               'chosen': i['mac'] == s['speaker_mac']} for i in btctl.paired()]
    except Exception as exc:                # a broken tool must not break the Utilities page
        log.warning('bluetooth status failed: %s', exc)
        st['available'] = False
        st['reason'] = 'Bluetooth did not answer.'
    return st


# ── actions ───────────────────────────────────────────────────────────────────

def _locked(fn):
    def wrapper(*args, **kwargs):
        if not writes_allowed():
            return False, OFF
        if not _lock.acquire(blocking=False):
            return False, BUSY
        try:
            return fn(*args, **kwargs)
        finally:
            _lock.release()
    wrapper.__name__ = fn.__name__
    return wrapper


def _apply_output():
    """Make the default output and the mirror match "Play through", when that
    output is present. Covers a speaker that reconnected by itself, a sound
    server that jumped onto it uninvited, and a sink that showed up late. A box
    whose DM never chose an output (output == '') is left alone."""
    want = load_settings()['output']
    if not want or want not in [o['name'] for o in audio_out.outputs()]:
        return False
    if audio_out.default_sink() != want:
        if not audio_out.set_default(want)[0]:
            return False
    audio_out.move_mirror(want)
    return True


def _use_speaker(mac, wait, sleep, make_output):
    ok, err = btctl.connect(mac) if make_output else btctl.connect(mac, timeout=8)
    if not ok:
        return False, err
    sink, waited = audio_out.sink_for_mac(mac), 0.0
    while sink is None and waited < wait:
        sleep(0.5)
        waited += 0.5
        sink = audio_out.sink_for_mac(mac)
    s = load_settings()
    if make_output is None:
        # the watcher: the speaker is back, "Play through" decides what plays
        _apply_output()
        return True, ''
    if sink is None:
        return False, NO_SINK
    ok, err = audio_out.set_default(sink)
    if not ok:
        return False, err
    audio_out.move_mirror(sink)
    i = btctl.info(mac) or {}
    _update(speaker_mac=mac, speaker_name=i.get('name') or s['speaker_name'] or mac, output=sink, paused=False)
    _flap_clear()                       # the DM asked for it: the watcher may try again
    return True, ''


@_locked
def use_speaker(mac, wait=10.0, sleep=time.sleep, make_output=True):
    """Connect a paired speaker and (make_output=True) play through it."""
    mac = btctl.norm_mac(mac)
    if not mac:
        return False, btctl.BAD_MAC
    return _use_speaker(mac, wait, sleep, make_output)


@_locked
def pair_speaker(mac, wait=10.0, sleep=time.sleep):
    mac = btctl.norm_mac(mac)
    if not mac:
        return False, btctl.BAD_MAC
    ok, err = btctl.pair(mac)
    if not ok:
        return False, err
    return _use_speaker(mac, wait, sleep, True)


@_locked
def disconnect(mac):
    mac = btctl.norm_mac(mac)
    if not mac:
        return False, btctl.BAD_MAC
    if load_settings()['speaker_mac'] == mac:
        _update(paused=True)            # before the call: the watcher must not race it back on
        _flap_clear()
    ok, err = btctl.disconnect(mac)
    _guard()
    return ok, err


@_locked
def forget(mac):
    mac = btctl.norm_mac(mac)
    if not mac:
        return False, btctl.BAD_MAC
    sink = audio_out.sink_for_mac(mac)
    ok, err = btctl.remove(mac)
    if not ok:
        return False, err
    s = load_settings()
    changes = {}
    if s['speaker_mac'] == mac:
        changes.update(speaker_mac='', speaker_name='', paused=False)
        _flap_clear()
    if sink and s['output'] == sink or s['speaker_mac'] == mac and s['output'].startswith('bluez_'):
        changes['output'] = ''
    if changes:
        _update(**changes)
    _guard()
    return True, ''


@_locked
def set_output(name):
    ok, err = audio_out.set_default(name)
    if not ok:
        return False, err
    audio_out.move_mirror(name)
    _update(output=name)
    return True, ''


@_locked
def power_on():
    return btctl.power_on()


@_locked
def set_auto_reconnect(on):
    _update(auto_reconnect=bool(on))
    _flap_clear()
    return True, ''


def scan():
    """(devices, '') or (None, error)."""
    if not writes_allowed():
        return None, OFF
    if not _lock.acquire(blocking=False):
        return None, BUSY
    try:
        a = btctl.adapter()
        if a is None or not a['powered']:
            return None, 'Bluetooth is switched off.'
        return [{'mac': i['mac'], 'name': i['name'], 'paired': i['paired'], 'rssi': i['rssi']}
                for i in btctl.scan()], ''
    finally:
        _lock.release()


# ── watcher ───────────────────────────────────────────────────────────────────

def _guard():
    """Keep the capture sink from being the default or the mirror's target.
    One at a time; never raises."""
    with _guard_mutex:
        try:
            audio_out.guard_default(prefer=load_settings()['output'] or None)
            return audio_out.guard_mirror()
        except Exception as exc:
            log.warning('bluetooth audio guard failed: %s', exc)
            return 'none'


def _guard_soon():
    """Ask for a guard pass. An event that lands WHILE a pass is running is
    not lost: the flag stays set and the loop runs once more after it."""
    _dirty.set()


def _guard_once(settle=0.3):
    """Wait for a request, let the burst of events settle, run one pass."""
    if not _dirty.wait(1):
        return False
    if _stop.wait(settle):
        return False
    _dirty.clear()
    _guard()
    return True


def _guard_loop():
    while not _stop.is_set():
        _guard_once()


def tick():
    """One watcher pass: guard the outputs, bring the chosen speaker back."""
    try:
        if not writes_allowed() or not audio_out.available():
            return
        _guard()
        s = load_settings()
        if not _lock.acquire(blocking=False):
            return
        try:
            if not (s['auto_reconnect'] and s['speaker_mac']) or s['paused'] or not btctl.available()[0]:
                _apply_output()
                return
            i = btctl.info(s['speaker_mac'])
            if not (i and i['paired']) or i['connected']:
                _retry.update(at=0.0, delay=TICK)
                if i and i['connected']:
                    _apply_output()     # it came back by itself: re-point default + mirror
                return
            # Paging a speaker that is switched off keeps the radio busy (a Pi
            # shares it with Wi-Fi), so back off instead of trying every pass.
            if _flap['held']:
                return
            now = time.monotonic()
            if now < _retry['at']:
                return
            ok, _ = _use_speaker(s['speaker_mac'], 6.0, time.sleep, None)
            if ok:
                _retry.update(at=0.0, delay=TICK)
                _flap_note(now)
            else:
                _retry['at'] = now + _retry['delay']
                _retry['delay'] = min(_retry['delay'] * 2, RETRY_MAX)
        finally:
            _lock.release()
    except Exception as exc:
        log.warning('bluetooth watcher pass failed: %s', exc)


def _watch_loop():
    if _stop.wait(10):
        return
    while not _stop.is_set():
        tick()
        if _stop.wait(TICK):
            return


def _subscribe_loop():
    while not _stop.is_set():
        try:
            if audio_out.available():
                audio_out.subscribe(_guard_soon, _stop)
        except Exception as exc:
            log.warning('bluetooth audio event watch failed: %s', exc)
        if _stop.wait(5):
            return


def start():
    if not writes_allowed() or any(t.is_alive() for t in _threads):
        return
    _stop.clear()
    del _threads[:]
    for name, target in (('bluetooth-watch', _watch_loop), ('bluetooth-audio-events', _subscribe_loop),
                         ('bluetooth-audio-guard', _guard_loop)):
        t = threading.Thread(target=target, name=name, daemon=True)
        t.start()
        _threads.append(t)


def stop():
    _stop.set()
