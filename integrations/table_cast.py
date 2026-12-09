"""Table display on a Chromecast / Google TV: the TV opens the same table page the
kiosk shows (/ttrpg/table?t=...), so every view, fog and token update reaches it
through the page's own polling.

The BOX sends the cast, never the DM's browser (Google's browser sender only runs
on HTTPS pages; ScenePlay is plain HTTP on the LAN). pychromecast finds devices
over mDNS and asks the device's DashCast receiver to load the page; force=True
makes it a top-level load, so the HTTPS receiver does not block an HTTP page.

Keeping the TV on the table without anyone at it:
  * the chosen device is saved in instance/table_cast.json, so after a box
    restart (new code, new IP) the page is cast again with the current address;
  * a watcher re-casts when the page has stopped asking for updates (box
    restart, new IP, TV back on its ambient screen), but never while the TV is
    off or on another input (a cast would switch it on), and at most once per
    RECAST_MIN_S;
  * when another app (YouTube, ...) takes the device, ScenePlay leaves it alone
    until the DM presses Open again.

Linux and Windows both work in principle; only Linux is tested. Never runs on a
dev instance (config.INTEGRATIONS off) and discovery never starts in tests."""
import ipaddress
import json
import logging
import os
import socket
import threading
import time

import core.config as config

log = logging.getLogger(__name__)

APP_DASHCAST = '84912283'
APP_BACKDROP = 'E8C28D3C'       # the ambient / idle screen
WATCH_S = 45                    # how often the watcher looks at the device
RECAST_MIN_S = 120              # never re-cast more often than this
CONNECT_TIMEOUT = 10
PREFIX = 'cast:'

_lock = threading.RLock()
_target = None      # {'uuid', 'name'} of the device the table is cast to, or None
_taken = False      # another app took the device: leave it alone until Open
_last_cast = 0.0    # time.monotonic() of the last cast
_backend = None     # _Pychromecast once started; tests put a fake here
_watcher = None
_start_problem = None   # why discovery did not start: 'missing' or an error text
_started_at = None      # time.monotonic() when discovery started
SEARCH_S = 30           # "searching" for this long after start, then "none found"


# ── the pychromecast side, kept behind one small class so tests can fake it ──

class _Pychromecast:
    """Discovery browser + one connection to the chosen device."""

    def __init__(self):
        import pychromecast
        import zeroconf
        self._pc = pychromecast
        self._zconf = zeroconf.Zeroconf()
        self._browser = pychromecast.discovery.CastBrowser(
            pychromecast.discovery.SimpleCastListener(add_callback=self._found), self._zconf)
        self._browser.start_discovery()
        self._cast = None
        self._cast_uuid = None

    def _found(self, uuid, service):
        info = self._browser.devices.get(uuid)
        if info is not None:
            print('table cast: found %r (%s, %s) at %s' % (info.friendly_name, info.model_name,
                                                          info.cast_type, info.host))

    def everything(self):
        """[(name, cast_type)] of every cast device found, speakers and groups too."""
        return [(i.friendly_name or i.host, i.cast_type) for i in list(self._browser.devices.values())]

    def devices(self):
        """[{'uuid', 'name', 'host', 'model'}] — video devices only (no speakers, no groups)."""
        out = []
        for uuid, info in list(self._browser.devices.items()):
            if (info.cast_type or 'cast') != 'cast':
                continue
            out.append({'uuid': str(uuid), 'name': info.friendly_name or info.host,
                        'host': info.host, 'model': info.model_name or ''})
        return out

    def _connect(self, uuid):
        if self._cast is not None and self._cast_uuid == uuid:
            return self._cast
        self._drop()
        info = next((i for u, i in list(self._browser.devices.items()) if str(u) == uuid), None)
        if info is None:
            return None
        cast = self._pc.get_chromecast_from_cast_info(info, self._zconf, tries=1, timeout=CONNECT_TIMEOUT)
        cast.wait(timeout=CONNECT_TIMEOUT)
        self._cast, self._cast_uuid = cast, uuid
        return cast

    def _drop(self):
        if self._cast is not None:
            try:
                self._cast.disconnect(timeout=2)
            except Exception:
                pass
        self._cast, self._cast_uuid = None, None

    def state(self, uuid):
        """{'app_id', 'standby', 'other_input'} or None when unreachable."""
        try:
            cast = self._connect(uuid)
            st = cast.status if cast is not None else None
        except Exception as exc:
            log.debug('table cast: %s unreachable: %s', uuid, exc)
            self._drop()
            return None
        if st is None:
            return None
        return {'app_id': st.app_id, 'standby': st.is_stand_by is True,
                'other_input': st.is_active_input is False}

    def cast_url(self, uuid, url):
        from pychromecast.controllers.dashcast import DashCastController
        cast = self._connect(uuid)
        if cast is None:
            raise RuntimeError('not found')
        dash = DashCastController()
        cast.register_handler(dash)
        dash.load_url(url, force=True)

    def stop(self, uuid):
        cast = self._connect(uuid)
        if cast is not None:
            cast.quit_app()

    def host_of(self, uuid):
        info = next((i for u, i in list(self._browser.devices.items()) if str(u) == uuid), None)
        return info.host if info else None


# ── saved target ─────────────────────────────────────────────────────────────

def _state_path():
    return os.path.join(config.INSTANCE_DIR, 'table_cast.json')


def _save():
    try:
        if _target is None:
            os.remove(_state_path())
        else:
            os.makedirs(config.INSTANCE_DIR, exist_ok=True)
            with open(_state_path(), 'w') as f:
                json.dump(_target, f)
    except OSError:
        pass


def _load():
    try:
        with open(_state_path()) as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get('uuid'), str) and d['uuid']:
            return {'uuid': d['uuid'], 'name': str(d.get('name') or d['uuid'])}
    except (OSError, ValueError):
        pass
    return None


# ── the URL the TV loads ─────────────────────────────────────────────────────

def _lan_ip_towards(host):
    """This box's own address on the route to the TV (no packet is sent)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((host, 8009))
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return None


def page_url(uuid, token):
    host = _backend.host_of(uuid) if _backend else None
    ip = _lan_ip_towards(host) if host else None
    if not ip or ipaddress.ip_address(ip).is_loopback:
        return None
    return f'http://{ip}:{config.PORT}/ttrpg/table?t={token}'


def _token():
    from routers.table import table_token
    return table_token()


# ── public API (routers/table.py) ────────────────────────────────────────────

def devices():
    """[{'id': 'cast:<uuid>', 'label': '<name> (Chromecast)'}] seen on the network.
    The saved device is listed even while discovery has not found it yet."""
    found = []
    if _backend is not None:
        try:
            found = _backend.devices()
        except Exception:
            found = []
    out = [{'id': PREFIX + d['uuid'], 'label': f"{d['name']} (Chromecast)"} for d in found]
    with _lock:
        if _target and not any(x['id'] == PREFIX + _target['uuid'] for x in out):
            out.append({'id': PREFIX + _target['uuid'], 'label': f"{_target['name']} (Chromecast)"})
    return out


def discovery_status():
    """What the DM's Table block says about Chromecasts:
    {'state': off|missing|error|searching|none|ready, 'count', 'others', 'detail'}.
    'others' names devices found that cannot show a page (speakers, groups)."""
    out = {'state': 'off', 'count': 0, 'others': [], 'detail': ''}
    if not config.INTEGRATIONS:
        return out
    if _backend is None:
        if _start_problem == 'missing':
            out['state'] = 'missing'
        elif _start_problem:
            out.update(state='error', detail=_start_problem)
        else:
            out['state'] = 'searching'           # boot has not reached start() yet
        return out
    try:
        count = len(_backend.devices())
        others = [n for n, kind in _backend.everything() if (kind or 'cast') != 'cast']
    except Exception as exc:
        return dict(out, state='error', detail=str(exc))
    out.update(count=count, others=others)
    if count:
        out['state'] = 'ready'
    elif _started_at is not None and time.monotonic() - _started_at < SEARCH_S:
        out['state'] = 'searching'
    else:
        out['state'] = 'none'
    return out


def current():
    """'cast:<uuid>' while the table is cast to a device, else None."""
    with _lock:
        return PREFIX + _target['uuid'] if _target else None


def _do_cast(uuid):
    """Under _lock. Returns an error string or None."""
    global _last_cast
    url = page_url(uuid, _token())
    if url is None:
        return 'Could not work out this box\'s network address for the TV.'
    try:
        _backend.cast_url(uuid, url)
    except Exception as exc:
        log.info('table cast to %s failed: %s', uuid, exc)
        return 'The Chromecast did not answer. Is it switched on and on this network?'
    _last_cast = time.monotonic()
    return None


def open_cast(target_id):
    global _target, _taken
    if not config.INTEGRATIONS:
        return {'ok': False, 'error': 'Table display is off on a dev instance.'}
    if _backend is None:
        return {'ok': False, 'error': 'Chromecast support is not running on this box '
                                      '(the pychromecast package may be missing — run Software Update).'}
    uuid = target_id[len(PREFIX):]
    hit = next((d for d in _backend.devices() if d['uuid'] == uuid), None)
    if hit is None:
        return {'ok': False, 'error': 'That Chromecast is not on the network right now.'}
    with _lock:
        err = _do_cast(uuid)
        if err:
            return {'ok': False, 'error': err}
        _target, _taken = {'uuid': uuid, 'name': hit['name']}, False
        _save()
    _ensure_watcher()
    return {'ok': True}


def close_cast(target_id):
    """Stop our page on the device. Another app that took the TV is left running."""
    global _target, _taken
    uuid = target_id[len(PREFIX):]
    with _lock:
        if _target and _target['uuid'] == uuid:
            _target, _taken = None, False
            _save()
        if _backend is not None:
            st = _backend.state(uuid)
            if st and st['app_id'] == APP_DASHCAST:
                try:
                    _backend.stop(uuid)
                except Exception:
                    pass
    return {'ok': True}


# ── the watcher ──────────────────────────────────────────────────────────────
# The surest sign the TV still shows the table is the page itself: it asks
# /ttrpg/table/state every 2 s. saw_page() records those requests by address;
# while they keep coming nothing is done, whatever the device reports. Only
# when they stop does the watcher look at what the device is showing.

PAGE_ALIVE_S = 20
_seen = {}          # requesting address -> time.monotonic() of its last /state
_our_apps = {APP_DASHCAST}   # app ids seen while our page was alive


def saw_page(addr):
    if addr:
        _seen[addr] = time.monotonic()


def _page_alive(host):
    t = _seen.get(host)
    return t is not None and time.monotonic() - t < PAGE_ALIVE_S


def check_once():
    """One watcher step: re-cast when the page has stopped and the device is
    idle; mark the device taken when another app is on it."""
    global _taken
    with _lock:
        if _target is None or _taken or _backend is None:
            return
        uuid = _target['uuid']
        host = _backend.host_of(uuid)
        st = _backend.state(uuid)
        if host and _page_alive(host):
            if st and st['app_id']:
                _our_apps.add(st['app_id'])          # whatever the receiver calls itself
            return
        if st is None:
            return                                   # unreachable: try next round
        app = st['app_id']
        if app not in (None, APP_BACKDROP) and app not in _our_apps:
            _taken = True                            # someone else is using the TV
            log.info('table cast: %s is showing another app (%s); leaving it alone', _target['name'], app)
            return
        if st['standby'] or st['other_input']:
            return                                   # TV off / other input: a cast would wake it
        if time.monotonic() - _last_cast < RECAST_MIN_S:
            return
        log.info('table cast: page on %s stopped (app %s); casting again', _target['name'], app)
        err = _do_cast(uuid)
        if err:
            log.info('table cast: re-cast to %s failed: %s', _target['name'], err)


def _watch():
    while True:
        time.sleep(WATCH_S)          # first look only after the page had time to report
        try:
            with _lock:
                if _target is None:
                    return
            check_once()
        except Exception as exc:
            log.info('table cast watcher: %s', exc)


def _ensure_watcher():
    global _watcher
    with _lock:
        if _watcher is not None and _watcher.is_alive():
            return
        _watcher = threading.Thread(target=_watch, name='table-cast', daemon=True)
        _watcher.start()


def start():
    """Boot (core.boot.start_integrations): start discovery, resume a saved cast."""
    global _backend, _target, _last_cast, _start_problem, _started_at
    if not config.INTEGRATIONS or _backend is not None:
        return
    try:
        _backend = _Pychromecast()
    except ImportError:
        _start_problem = 'missing'
        print('Chromecast table display unavailable: pychromecast is not installed.')
        return
    except Exception as exc:
        _start_problem = str(exc) or exc.__class__.__name__
        print('Chromecast table display not started: %s' % exc)
        return
    _started_at = time.monotonic()
    print('table cast: looking for Chromecasts on the network')
    with _lock:
        _target = _load()
    if _target:
        # The watcher's first look comes WATCH_S after boot: by then discovery
        # has found the device, and a page still open from before the restart
        # has had time to show up through saw_page().
        _last_cast = time.monotonic() - RECAST_MIN_S
        _ensure_watcher()
