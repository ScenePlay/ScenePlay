import json
import os
import subprocess

import pytest

import core.config as config
from integrations import table_display as td


class FakeProc:
    _next = 1000

    def __init__(self, cmd, **kw):
        FakeProc._next += 1
        self.pid = FakeProc._next
        self.cmd = cmd
        self.kw = kw
        self.code = None

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        self.code = 0
        return 0


class FakeClock:
    """Stands in for the time module: sleep() only moves the clock."""
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, s):
        self.now += s


@pytest.fixture
def procs(monkeypatch):
    """A fake /proc: pid -> cmdline text; a missing pid has no process."""
    table = {}
    monkeypatch.setattr(td, '_read_cmdline', lambda pid: table.get(pid))
    return table


@pytest.fixture
def launcher(monkeypatch, tmp_path, procs):
    td._proc = None
    td._adopted = None
    td._url = None
    monkeypatch.setattr(config, 'INSTANCE_DIR', str(tmp_path))
    monkeypatch.setattr(td, 'time', FakeClock())
    made = []

    def popen(cmd, **kw):
        p = FakeProc(cmd, **kw)
        made.append(p)
        procs[p.pid] = ' '.join(cmd)
        return p

    killed = []
    monkeypatch.setattr(subprocess, 'Popen', popen)
    monkeypatch.setattr(td.os, 'killpg', lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(td.shutil, 'which', lambda n: '/usr/bin/chromium' if n == 'chromium' else None)
    monkeypatch.setattr(td.os, 'name', 'posix')
    monkeypatch.setenv('DISPLAY', ':0')
    monkeypatch.delenv('WAYLAND_DISPLAY', raising=False)
    monkeypatch.setattr(config, 'INTEGRATIONS', True)
    yield made, killed
    td._proc = None
    td._adopted = None
    td._url = None


def test_open_starts_kiosk_with_the_url_and_profile_dir(launcher):
    made, _ = launcher
    r = td.open_display('http://x/table?t=1')
    assert r == {'ok': True, 'pid': made[0].pid}
    cmd = made[0].cmd
    assert cmd[0] == '/usr/bin/chromium'
    assert '--kiosk' in cmd and '--app=http://x/table?t=1' in cmd
    assert any(a.startswith('--user-data-dir=') and a.endswith('table_display_profile') for a in cmd)
    assert made[0].kw['start_new_session'] is True
    assert made[0].kw['stdout'] == subprocess.DEVNULL
    assert td.status() == {'open': True, 'url': 'http://x/table?t=1'}


def test_open_twice_closes_the_first_window(launcher):
    made, killed = launcher
    td.open_display('http://x/a')
    td.open_display('http://x/b')
    assert killed == [made[0].pid]
    assert len(made) == 2
    assert td.status() == {'open': True, 'url': 'http://x/b'}


def test_close_when_nothing_is_open_is_ok(launcher):
    assert td.close_display() == {'ok': True}
    td.open_display('http://x/a')
    assert td.close_display() == {'ok': True}
    assert td.status() == {'open': False, 'url': None}


def test_status_reads_closed_after_the_window_is_closed_by_hand(launcher):
    made, _ = launcher
    td.open_display('http://x/a')
    made[0].code = 0
    assert td.status() == {'open': False, 'url': None}


def test_refused_on_a_dev_instance(launcher, monkeypatch):
    made, _ = launcher
    monkeypatch.setattr(config, 'INTEGRATIONS', False)
    assert td.open_display('http://x') == {'ok': False, 'error': 'Table display is off on a dev instance.'}
    assert not made


def test_refused_on_windows(launcher, monkeypatch):
    made, _ = launcher
    monkeypatch.setattr(td.os, 'name', 'nt')
    r = td.open_display('http://x')
    assert r['error'] == 'Opening the table display is not supported on Windows yet. Use the link instead.'
    assert not made


def test_refused_without_a_desktop_session(launcher, monkeypatch):
    made, _ = launcher
    monkeypatch.delenv('DISPLAY', raising=False)
    r = td.open_display('http://x')
    assert r == {'ok': False, 'error': 'This machine has no desktop session to show the table on.'}
    assert not made


def test_refused_without_a_browser(launcher, monkeypatch):
    made, _ = launcher
    monkeypatch.setattr(td.shutil, 'which', lambda n: None)
    r = td.open_display('http://x')
    assert r == {'ok': False, 'error': 'Chromium is not installed on this machine.'}
    assert not made


def test_close_after_the_window_exited_signals_the_group_only_if_still_ours(launcher, procs, monkeypatch):
    made, _ = launcher
    sent = []
    monkeypatch.setattr(td.os, 'killpg', lambda pid, sig: sent.append((pid, sig)))
    td.open_display('http://x/a')
    made[0].code = 0                 # leader exited, pid still shows our Chromium
    td.close_display()
    assert sent == [(made[0].pid, td.signal.SIGTERM)]
    monkeypatch.setattr(td.os, 'killpg', lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError()))
    td.open_display('http://x/b')
    made[1].code = 0
    assert td.close_display() == {'ok': True}


@pytest.mark.parametrize('cmdline', [None, '', '/usr/bin/mpv --input-ipc-server=/tmp/mpvsocket-music'])
def test_no_signal_for_an_exited_leader_that_cannot_be_verified(launcher, procs, cmdline):
    made, killed = launcher
    td.open_display('http://x/a')
    made[0].code = 0
    if cmdline is None:
        del procs[made[0].pid]       # gone
    else:
        procs[made[0].pid] = cmdline  # zombie (empty) or a recycled pid
    assert td.close_display() == {'ok': True}
    assert killed == []


# --- surviving a ScenePlay restart (pidfile + /proc check) ---

def _state_file():
    return os.path.join(config.INSTANCE_DIR, 'table_display.json')


def _ours_cmdline():
    return ('/usr/lib/chromium/chromium --kiosk --app=http://x/a --user-data-dir='
            + os.path.join(config.INSTANCE_DIR, 'table_display_profile') + ' --no-first-run')


def _restart():
    """What a ScenePlay restart loses: the module state, not the window."""
    td._proc = None
    td._adopted = None
    td._url = None


def test_open_writes_the_pidfile_and_close_removes_it(launcher):
    made, _ = launcher
    td.open_display('http://x/a')
    with open(_state_file()) as f:
        assert json.load(f) == {'pid': made[0].pid, 'url': 'http://x/a'}
    td.close_display()
    assert not os.path.exists(_state_file())


def test_window_from_before_a_restart_is_adopted(launcher, procs):
    with open(_state_file(), 'w') as f:
        json.dump({'pid': 4242, 'url': 'http://192.168.9.60:8086/ttrpg/table?t=a'}, f)
    procs[4242] = _ours_cmdline()
    assert td.status() == {'open': True, 'url': 'http://192.168.9.60:8086/ttrpg/table?t=a'}
    assert td._adopted == 4242 and td._proc is None


@pytest.mark.parametrize('cmdline', [None, '/usr/bin/mpv --input-ipc-server=/tmp/mpvsocket-music',
                                     '/usr/bin/chromium --user-data-dir=/home/someone/.config/chromium'])
def test_stale_pidfile_is_ignored_and_deleted(launcher, procs, cmdline):
    _, killed = launcher
    with open(_state_file(), 'w') as f:
        json.dump({'pid': 4242, 'url': 'http://x/a'}, f)
    if cmdline is not None:
        procs[4242] = cmdline
    assert td.status() == {'open': False, 'url': None}
    assert not os.path.exists(_state_file())
    assert td.close_display() == {'ok': True}
    assert killed == []


def test_garbled_pidfile_is_deleted(launcher):
    with open(_state_file(), 'w') as f:
        f.write('{not json')
    assert td.status() == {'open': False, 'url': None}
    assert not os.path.exists(_state_file())


def test_close_of_an_adopted_window_signals_its_group(launcher, procs, monkeypatch):
    sent = []

    def killpg(pid, sig):
        sent.append((pid, sig))
        procs.pop(pid, None)         # the window goes on SIGTERM

    monkeypatch.setattr(td.os, 'killpg', killpg)
    td.open_display('http://x/a')
    pid = td._proc.pid
    _restart()
    assert td.close_display() == {'ok': True}
    assert sent == [(pid, td.signal.SIGTERM)]
    assert not os.path.exists(_state_file())
    assert td.status() == {'open': False, 'url': None}


def test_adopted_window_that_ignores_sigterm_gets_sigkill_after_3s(launcher, procs, monkeypatch):
    sent = []
    monkeypatch.setattr(td.os, 'killpg', lambda pid, sig: sent.append((pid, sig)))
    td.open_display('http://x/a')
    pid = td._proc.pid
    _restart()
    td.close_display()
    assert sent == [(pid, td.signal.SIGTERM), (pid, td.signal.SIGKILL)]
    assert td.time.now >= 3


def test_second_open_after_a_restart_closes_the_adopted_window(launcher, procs):
    made, killed = launcher
    td.open_display('http://x/a')
    _restart()
    td.open_display('http://x/b')
    assert killed[0] == made[0].pid
    with open(_state_file()) as f:
        assert json.load(f) == {'pid': made[1].pid, 'url': 'http://x/b'}


def test_dev_instance_never_adopts_or_deletes_the_pidfile(launcher, procs, monkeypatch):
    with open(_state_file(), 'w') as f:
        json.dump({'pid': 4242, 'url': 'http://x/a'}, f)
    procs[4242] = _ours_cmdline()
    monkeypatch.setattr(config, 'INTEGRATIONS', False)
    assert td.status() == {'open': False, 'url': None}
    td.close_display()
    assert os.path.exists(_state_file())
