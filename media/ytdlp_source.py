"""Run yt-dlp from a git checkout, refreshed at most once a day.

Python port of youtube.sh's clone-once / pull-every-run behavior (lines
32-37 there), shared by both OSes: YouTube changes constantly and a frozen
yt-dlp starts failing, so the Linux model always pulled master first. The
checkout lives at <repo root>/yt-dlp (gitignored), exactly where youtube.sh
put it. When git or the network is unavailable the pip-installed yt_dlp is
the fallback, so downloads degrade instead of breaking.

Small boxes (core.procutil.low_memory: a Pi Zero 2 W has 415 MB) cannot hold
a download, a metadata lookup and a git clone at once: the kernel kills the
app. So the refresh is done ahead of time and rarely (refresh_if_due: once a
day, or right after a failed download), and every yt-dlp / git run there
takes slot(), a lock shared by the three queue workers.
"""
import contextlib
import os
import shutil
import stat
import subprocess
import sys
import threading
import time

import core.config as config
from core.procutil import low_memory

_BASE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
REPO_DIR = os.path.join(_BASE, 'yt-dlp')
_REPO_URL = 'https://github.com/yt-dlp/yt-dlp.git'
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
_GIT_TIMEOUT = 180
_PREPARE_TIMEOUT = 900      # a Pi Zero compiles about 1,000 files slowly
REFRESH_EVERY = 24 * 3600
RETRY_AFTER = 600           # a refresh that failed (offline) is tried again after this
_slot_thread = threading.Lock()


def _stamp_path():
    return os.path.join(config.INSTANCE_DIR, 'ytdlp_refresh.stamp')


def _stamp(age=0.0):
    """Record a refresh that happened `age` seconds ago."""
    try:
        os.makedirs(config.INSTANCE_DIR, exist_ok=True)
        path = _stamp_path()
        with open(path, 'a', encoding='ascii'):
            pass
        when = time.time() - age
        os.utime(path, (when, when))
    except OSError:
        pass


def refresh_due():
    try:
        age = time.time() - os.path.getmtime(_stamp_path())
    except OSError:
        return True
    return age < 0 or age >= REFRESH_EVERY


def mark_stale():
    """Make the next refresh_if_due() pull: a download just failed, and a
    newer yt-dlp is the usual cure."""
    try:
        os.remove(_stamp_path())
    except OSError:
        pass


def refresh_if_due():
    """refresh(), but at most once a day. Returns True when a usable checkout
    exists."""
    if not refresh_due():
        return _checkout_usable()
    return refresh()


@contextlib.contextmanager
def slot():
    """One yt-dlp / git run at a time on a low-memory box, across the queue
    workers (forked processes on Linux, threads on Windows). A no-op on a box
    with room to spare, and any locking problem lets the work go ahead."""
    if not low_memory():
        yield
        return
    handle = None
    with _slot_thread:
        try:
            import fcntl
            os.makedirs(config.INSTANCE_DIR, exist_ok=True)
            handle = open(os.path.join(config.INSTANCE_DIR, 'ytdlp.lock'), 'w', encoding='ascii')
            fcntl.flock(handle, fcntl.LOCK_EX)      # released when the holder exits, however it exits
        except (ImportError, OSError):
            pass
        try:
            yield
        finally:
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass


def _checkout_usable():
    # yt_dlp package dir present == runnable source tree
    return os.path.isdir(os.path.join(REPO_DIR, 'yt_dlp'))


def _lazy_path():
    return os.path.join(REPO_DIR, 'yt_dlp', 'extractor', 'lazy_extractors.py')


def _background():
    """Popen/run kwargs that keep a helper out of the web server's way."""
    if os.name == 'nt':
        return {'creationflags': _NO_WINDOW}
    return {'preexec_fn': lambda: os.nice(19)}


def _drop_lazy():
    try:
        os.remove(_lazy_path())
    except OSError:
        pass


def prepare():
    """Pay the checkout's first-run costs now, alone, on a low-memory box.

    A fresh checkout has no bytecode and no lazy-extractor table, so the first
    download would compile about 1,000 modules and import every extractor
    while the box is also downloading. Both are done here instead (callers
    hold slot()). The lazy table is rebuilt after every refresh because a
    stale one would describe extractors that have changed; when it cannot be
    built it is removed and yt-dlp simply runs the slower way.
    """
    if not low_memory() or not _checkout_usable():
        return False
    try:
        subprocess.run([sys.executable, '-m', 'compileall', '-q', os.path.join(REPO_DIR, 'yt_dlp')],
                       capture_output=True, timeout=_PREPARE_TIMEOUT, **_background())
        r = subprocess.run([sys.executable, os.path.join('devscripts', 'make_lazy_extractors.py')],
                           cwd=REPO_DIR, capture_output=True, timeout=_PREPARE_TIMEOUT, **_background())
        if r.returncode != 0:
            _drop_lazy()
            return False
        return True
    except Exception as e:
        _drop_lazy()
        print(f'ytdlp_source: warning: could not prepare the yt-dlp checkout ({e})')
        return False


def refresh():
    """Clone once, pull otherwise. Returns True when a usable checkout exists.

    Mirrors youtube.sh: a failed PULL is a warning (keep the existing copy);
    a failed CLONE means no checkout, and popen_env() falls back to pip.
    --depth 1 keeps the first clone small; pulls stay shallow.
    """
    ok = False
    if low_memory():
        _drop_lazy()            # never left describing code a pull is about to change
    try:
        if os.path.isdir(os.path.join(REPO_DIR, '.git')):
            r = subprocess.run(['git', '-C', REPO_DIR, 'pull', '--ff-only'],
                               capture_output=True, text=True,
                               timeout=_GIT_TIMEOUT, **_background())
            ok = r.returncode == 0
            if not ok:
                print('ytdlp_source: warning: could not update yt-dlp, '
                      'using existing copy: ' + (r.stderr or '').strip())
        else:
            r = subprocess.run(['git', 'clone', '--depth', '1', _REPO_URL, REPO_DIR],
                               capture_output=True, text=True,
                               timeout=_GIT_TIMEOUT, **_background())
            ok = r.returncode == 0
            if not ok:
                print('ytdlp_source: warning: could not clone yt-dlp, '
                      'falling back to the pip-installed copy: '
                      + (r.stderr or '').strip())
    except Exception as e:
        print(f'ytdlp_source: warning: git refresh failed ({e}); '
              'using existing/pip copy')
    prepare()
    _stamp(0.0 if ok else REFRESH_EVERY - RETRY_AFTER)
    return _checkout_usable()


def _rm_readonly(func, path, _exc_info):
    # Git object files are read-only (always on Windows); make them writable
    # so rmtree can finish instead of dying halfway through .git/objects.
    os.chmod(path, stat.S_IWRITE)
    func(path)


def reset():
    """Delete the checkout and re-clone it fresh from GitHub.

    Operator escape hatch for a stale or corrupted checkout (bad merge state,
    broken .git, an upstream bug fixed only on a fresh master). A download
    running at this exact moment may fail once — the next queue run calls
    refresh() and recovers. Returns True when the fresh clone is usable;
    False means no checkout (pip fallback) until a later refresh succeeds.
    """
    try:
        if os.path.isdir(REPO_DIR):
            shutil.rmtree(REPO_DIR, onerror=_rm_readonly)
    except Exception as e:
        print(f'ytdlp_source: warning: could not fully delete yt-dlp checkout ({e})')
    return refresh()


def popen_env():
    """Environment for `python -m yt_dlp` runs: the checkout is prepended to
    PYTHONPATH so the git code wins over the pip install. Plain environment
    when no checkout exists (pip fallback)."""
    env = os.environ.copy()
    if _checkout_usable():
        prev = env.get('PYTHONPATH')
        env['PYTHONPATH'] = REPO_DIR + (os.pathsep + prev if prev else '')
    return env


def install():
    """Installer step: fetch and prepare the checkout before the app first
    runs, so the first import has nothing left to set up. Never fails the
    install: without a checkout the pip copy is used and the app retries."""
    with slot():
        usable = refresh()
    print('yt-dlp: ready' if usable else 'yt-dlp: could not be fetched now; ScenePlay will try again when it runs')
    return usable


if __name__ == '__main__':
    install()
