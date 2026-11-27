"""Kiosk launcher: shows the table page full-screen in Chromium on this machine (Linux only)."""
import os
import shutil
import signal
import subprocess
import threading

import core.config as config

_BROWSERS = ('chromium', 'chromium-browser', 'google-chrome', 'google-chrome-stable')
_lock = threading.Lock()
_proc = None
_url = None


def find_browser():
    for name in _BROWSERS:
        path = shutil.which(name)
        if path:
            return path
    return None


def _alive():
    return _proc is not None and _proc.poll() is None


def _close_locked():
    global _proc, _url
    proc, _proc, _url = _proc, None, None
    if proc is None:
        return
    if proc.poll() is not None:
        # The main process is gone but Chromium helpers in its group may still
        # hold the profile lock.
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        pass
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass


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
        '--user-data-dir=' + os.path.join(config.INSTANCE_DIR, 'table_display_profile'),
        '--no-first-run', '--noerrdialogs', '--disable-infobars',
        '--disable-session-crashed-bubble', '--password-store=basic',
        '--ozone-platform-hint=auto',
    ]
    with _lock:
        _close_locked()
        try:
            _proc = subprocess.Popen(cmd, start_new_session=True,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            return {'ok': False, 'error': 'Could not start Chromium: %s' % exc}
        _url = url
        return {'ok': True, 'pid': _proc.pid}


def close_display():
    with _lock:
        _close_locked()
    return {'ok': True}


def status():
    with _lock:
        if _alive():
            return {'open': True, 'url': _url}
        return {'open': False, 'url': None}
