"""Kiosk launcher: shows the table page full-screen in Chromium on this machine (Linux only).

Chromium runs in its own session, so it outlives a ScenePlay restart. An open
window is therefore also written to instance/table_display.json ({pid, url});
after a restart it is adopted from there, but only when /proc/<pid>/cmdline
proves the pid is still our Chromium (it names our profile dir). No process
group is ever signalled unless its leader is verifiably ours, so a recycled
pid (mpv, say) is never touched."""
import json
import os
import shutil
import signal
import subprocess
import threading
import time

import core.config as config

_BROWSERS = ('chromium', 'chromium-browser', 'google-chrome', 'google-chrome-stable')
_CLOSE_WAIT_S = 3
_lock = threading.Lock()
_proc = None        # Popen of the window this run opened
_adopted = None     # pid of a window an earlier run opened (no Popen)
_url = None


def find_browser():
    for name in _BROWSERS:
        path = shutil.which(name)
        if path:
            return path
    return None


def _profile_dir():
    return os.path.join(config.INSTANCE_DIR, 'table_display_profile')


def _state_path():
    return os.path.join(config.INSTANCE_DIR, 'table_display.json')


def _read_cmdline(pid):
    """/proc/<pid>/cmdline as text, or None when there is no such process."""
    try:
        with open(f'/proc/{int(pid)}/cmdline', 'rb') as f:
            return f.read().replace(b'\0', b' ').decode('utf-8', 'replace')
    except (OSError, ValueError):
        return None


def _ours(pid):
    """True only when pid is a live process started with our profile dir."""
    cmd = _read_cmdline(pid)
    return bool(cmd) and ('--user-data-dir=' + _profile_dir()) in cmd


def _write_state(pid, url):
    try:
        os.makedirs(config.INSTANCE_DIR, exist_ok=True)
        with open(_state_path(), 'w') as f:
            json.dump({'pid': pid, 'url': url}, f)
    except OSError:
        pass


def _remove_state():
    try:
        os.remove(_state_path())
    except OSError:
        pass


def _adopt():
    """Under _lock: pick up a window left open by an earlier run (Linux, real
    instances only), and forget one that has gone."""
    global _adopted, _url
    if os.name == 'nt' or not config.INTEGRATIONS or _proc is not None:
        return
    if _adopted is not None:
        if not _ours(_adopted):
            _adopted, _url = None, None
            _remove_state()
        return
    if not os.path.exists(_state_path()):
        return
    try:
        with open(_state_path()) as f:
            saved = json.load(f)
        pid, url = saved['pid'], saved['url']
        ok = isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 and isinstance(url, str)
    except (OSError, ValueError, TypeError, KeyError):
        ok = False
    if ok and _ours(pid):
        _adopted, _url = pid, url
    else:
        _remove_state()


def _alive():
    if _proc is not None:
        return _proc.poll() is None
    return _adopted is not None and _ours(_adopted)


def _killpg(pid, sig):
    try:
        os.killpg(pid, sig)
    except OSError:
        pass


def _close_adopted(pid):
    if not _ours(pid):
        return
    _killpg(pid, signal.SIGTERM)
    deadline = time.monotonic() + _CLOSE_WAIT_S
    while time.monotonic() < deadline:
        if not _ours(pid):
            return
        time.sleep(0.1)
    if _ours(pid):
        _killpg(pid, signal.SIGKILL)


def _close_popen(proc):
    if proc.poll() is not None:
        # The leader already exited; helpers may still hold the profile lock.
        # Best effort, and only when the pid is verifiably still our Chromium.
        if _ours(proc.pid):
            _killpg(proc.pid, signal.SIGTERM)
        return
    _killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=_CLOSE_WAIT_S)
    except subprocess.TimeoutExpired:
        _killpg(proc.pid, signal.SIGKILL)
        try:
            proc.wait(timeout=_CLOSE_WAIT_S)
        except subprocess.TimeoutExpired:
            pass


def _close_locked():
    global _proc, _adopted, _url
    proc, pid = _proc, _adopted
    _proc, _adopted, _url = None, None, None
    if proc is None and pid is None:
        return
    _remove_state()
    if proc is not None:
        _close_popen(proc)
    else:
        _close_adopted(pid)


def open_display(url):
    global _proc, _url
    if not config.INTEGRATIONS:
        return {'ok': False, 'error': 'Table display is off on a dev instance.'}
    if os.name == 'nt':
        return {'ok': False, 'error': 'Opening the table display is not supported on Windows yet. Use the link instead.'}
    if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
        return {'ok': False, 'error': 'This machine has no desktop session to show the table on.'}
    browser = find_browser()
    if not browser:
        return {'ok': False, 'error': 'Chromium is not installed on this machine.'}
    cmd = [
        browser, '--kiosk', '--app=' + url,
        '--user-data-dir=' + _profile_dir(),
        '--no-first-run', '--noerrdialogs', '--disable-infobars',
        '--disable-session-crashed-bubble', '--password-store=basic',
        '--ozone-platform-hint=auto',
    ]
    with _lock:
        _adopt()
        _close_locked()
        try:
            _proc = subprocess.Popen(cmd, start_new_session=True,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            return {'ok': False, 'error': 'Could not start Chromium: %s' % exc}
        _url = url
        _write_state(_proc.pid, url)
        return {'ok': True, 'pid': _proc.pid}


def close_display():
    with _lock:
        _adopt()
        _close_locked()
    return {'ok': True}


def status():
    with _lock:
        _adopt()
        if _alive():
            return {'open': True, 'url': _url}
        return {'open': False, 'url': None}
