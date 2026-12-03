"""yt-dlp on a small box: one run at a time, a rare refresh, small videos."""
import os
import sys
import threading
import time

import pytest

import core.procutil as procutil
import media.ytdlp_source as src


@pytest.fixture()
def inst(tmp_path, monkeypatch):
    monkeypatch.setattr(src.config, 'INSTANCE_DIR', str(tmp_path))
    return tmp_path


def test_total_memory_reads_meminfo(tmp_path):
    f = tmp_path / 'meminfo'
    f.write_text('MemFree:  1 kB\nMemTotal:         425000 kB\n')
    assert procutil.total_memory_kb(str(f)) == 425000
    assert procutil.total_memory_kb(str(tmp_path / 'missing')) is None


@pytest.mark.parametrize('kb,low', [(425000, True), (950000, True), (3800000, False), (None, False)])
def test_low_memory_threshold(monkeypatch, kb, low):
    monkeypatch.setattr(procutil, 'total_memory_kb', lambda: kb)
    assert procutil.low_memory() is low


def _git(monkeypatch, rc):
    calls = []

    class R:
        returncode = rc
        stderr = 'boom'
    monkeypatch.setattr(src.subprocess, 'run', lambda argv, **kw: calls.append(argv) or R())
    return calls


def test_refresh_runs_once_then_waits_a_day(inst, monkeypatch):
    calls = _git(monkeypatch, 0)
    assert src.refresh_due()
    src.refresh_if_due()
    src.refresh_if_due()
    assert len(calls) == 1 and not src.refresh_due()
    old = time.time() - src.REFRESH_EVERY - 5
    os.utime(src._stamp_path(), (old, old))
    src.refresh_if_due()
    assert len(calls) == 2


def test_failed_refresh_retries_after_ten_minutes_not_every_pass(inst, monkeypatch):
    calls = _git(monkeypatch, 1)
    src.refresh_if_due()
    src.refresh_if_due()
    assert len(calls) == 1                      # offline: no hammering
    age = time.time() - os.path.getmtime(src._stamp_path())
    assert src.REFRESH_EVERY - src.RETRY_AFTER - 5 < age < src.REFRESH_EVERY


def test_mark_stale_forces_the_next_refresh(inst, monkeypatch):
    calls = _git(monkeypatch, 0)
    src.refresh_if_due()
    src.mark_stale()
    src.mark_stale()                            # twice is harmless
    src.refresh_if_due()
    assert len(calls) == 2


def test_slot_is_a_noop_with_plenty_of_memory(inst, monkeypatch):
    monkeypatch.setattr(src, 'low_memory', lambda: False)
    with src.slot():
        with src.slot():
            pass
    assert not (inst / 'ytdlp.lock').exists()


@pytest.mark.skipif(os.name == 'nt', reason='flock')
def test_slot_serializes_on_a_small_box(inst, monkeypatch):
    monkeypatch.setattr(src, 'low_memory', lambda: True)
    inside, peak = [0], [0]

    def job():
        with src.slot():
            inside[0] += 1
            peak[0] = max(peak[0], inside[0])
            time.sleep(0.05)
            inside[0] -= 1
    threads = [threading.Thread(target=job) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert peak[0] == 1


@pytest.mark.skipif(os.name == 'nt', reason='flock')
def test_slot_blocks_another_process(inst, monkeypatch):
    """The queue workers are forked processes: the lock must hold across them."""
    import fcntl
    monkeypatch.setattr(src, 'low_memory', lambda: True)
    with src.slot():
        with open(inst / 'ytdlp.lock', 'w') as other:
            with pytest.raises(OSError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with open(inst / 'ytdlp.lock', 'w') as other:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)     # free again


def test_slot_survives_an_unwritable_instance_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(src, 'low_memory', lambda: True)
    blocker = tmp_path / 'file'
    blocker.write_text('x')
    monkeypatch.setattr(src.config, 'INSTANCE_DIR', str(blocker / 'nope'))
    ran = []
    with src.slot():
        ran.append(1)
    assert ran == [1]


# ── the download worker ───────────────────────────────────────────────────────

class _Done:
    pid = 4242

    def poll(self):
        return 0


@pytest.fixture()
def yt(monkeypatch, inst):
    import media.yt_que as yt_que
    seen = {'refresh': 0, 'stale': 0}
    for name in ('appsettingYT_QuePlayFlagUpdatePID', 'update_dn_last_error'):
        monkeypatch.setattr(yt_que, name, lambda *a: None)
    monkeypatch.setattr(yt_que, 'CRUD_tblMusic', lambda row, op: None)
    monkeypatch.setattr(yt_que, 'CRUD_tblvideomedia', lambda row, op: None)
    monkeypatch.setattr(yt_que, 'play_mp3', lambda f: None)
    monkeypatch.setattr(yt_que.time, 'sleep', lambda s: None)
    monkeypatch.setattr(yt_que.ytdlp_source, 'refresh', lambda: seen.__setitem__('refresh', seen['refresh'] + 1))
    monkeypatch.setattr(yt_que.ytdlp_source, 'mark_stale', lambda: seen.__setitem__('stale', seen['stale'] + 1))
    monkeypatch.setattr(yt_que.subprocess, 'Popen', lambda argv, **kw: seen.__setitem__('argv', argv) or _Done())
    return yt_que, seen


def _fmt(argv):
    return argv[argv.index('-f') + 1]


def test_video_is_360p_on_a_small_box(yt, monkeypatch, tmp_path):
    yt_que, seen = yt
    monkeypatch.setattr(yt_que, 'low_memory', lambda: True)
    yt_que.YT_Exec([[1, str(tmp_path) + '/', 'zz_none.mp4', 'https://u', 'mp4', 'tblvideomedia']])
    assert _fmt(seen['argv']) == yt_que.LOW_MEMORY_VIDEO
    assert '720' not in _fmt(seen['argv']) and _fmt(seen['argv']).startswith('best[height<=360][ext=mp4]')


def test_video_stays_720p_elsewhere_and_music_is_untouched(yt, monkeypatch, tmp_path):
    yt_que, seen = yt
    monkeypatch.setattr(yt_que, 'low_memory', lambda: False)
    yt_que.YT_Exec([[1, str(tmp_path) + '/', 'zz_none.mp4', 'https://u', 'mp4', 'tblvideomedia']])
    assert _fmt(seen['argv']) == 'bestvideo[height<=720]+bestaudio/best[height<=720]'
    monkeypatch.setattr(yt_que, 'low_memory', lambda: True)
    yt_que.YT_Exec([[1, str(tmp_path) + '/', 'zz_none.mp3', 'https://u', 'mp3', 'tblMusic']])
    assert '-x' in seen['argv'] and '-f' not in seen['argv']
    assert seen['argv'][:3] == [sys.executable, '-m', 'yt_dlp']


def test_a_failed_download_asks_for_a_fresh_ytdlp(yt, tmp_path):
    yt_que, seen = yt
    yt_que.YT_Exec([[1, str(tmp_path) + '/', 'zz_none.mp3', 'https://u', 'mp3', 'tblMusic']])
    assert seen['stale'] == 1                   # no file appeared: failed


def test_downloads_do_not_pull_every_time(yt, tmp_path):
    yt_que, seen = yt
    src._stamp()
    yt_que.YT_Exec([[1, str(tmp_path) + '/', 'zz_none.mp3', 'https://u', 'mp3', 'tblMusic']])
    assert seen['refresh'] == 0


def test_idle_refresh_waits_for_boot_then_runs_only_when_due(yt):
    yt_que, seen = yt
    assert yt_que._refresh_when_idle(started=100.0, now=110.0) is False
    assert seen['refresh'] == 0
    assert yt_que._refresh_when_idle(started=100.0, now=100.0 + yt_que.IDLE_REFRESH_AFTER) is True
    assert seen['refresh'] == 1
    src._stamp()
    assert yt_que._refresh_when_idle(started=100.0, now=900.0) is False
    assert seen['refresh'] == 1


def test_metadata_and_playlist_lookups_take_the_slot(monkeypatch):
    import contextlib

    import media.meta_que as meta_que
    import media.playlist_que as playlist_que
    held, during = [False], []

    @contextlib.contextmanager
    def slot():
        held[0] = True
        yield
        held[0] = False

    class P:
        stdout, stderr = '', 'no'
    for mod in (meta_que, playlist_que):
        monkeypatch.setattr(mod.ytdlp_source, 'slot', slot)
        monkeypatch.setattr(mod.subprocess, 'run', lambda argv, **kw: during.append(held[0]) or P())
    meta_que.extract_metadata('https://u')
    playlist_que.expand_playlist('https://u')
    assert during == [True, True]


def _checkout(tmp_path, monkeypatch, low=True):
    repo = tmp_path / 'yt-dlp'
    (repo / 'yt_dlp' / 'extractor').mkdir(parents=True)
    (repo / '.git').mkdir()
    monkeypatch.setattr(src, 'REPO_DIR', str(repo))
    monkeypatch.setattr(src, 'low_memory', lambda: low)
    return repo


def test_small_box_prepares_the_checkout_right_after_the_refresh(inst, monkeypatch, tmp_path):
    _checkout(tmp_path, monkeypatch)
    calls = _git(monkeypatch, 0)
    src.refresh()
    assert calls[0][0] == 'git'
    assert calls[1][1:3] == ['-m', 'compileall']
    assert calls[2][1].endswith('make_lazy_extractors.py')
    assert len(calls) == 3


def test_a_big_box_does_no_prepare_step(inst, monkeypatch, tmp_path):
    _checkout(tmp_path, monkeypatch, low=False)
    calls = _git(monkeypatch, 0)
    src.refresh()
    assert len(calls) == 1 and calls[0][0] == 'git'


def test_stale_lazy_table_is_dropped_before_the_pull_and_when_the_rebuild_fails(inst, monkeypatch, tmp_path):
    _checkout(tmp_path, monkeypatch)
    lazy = src._lazy_path()
    open(lazy, 'w').close()
    seen = []

    class R:
        returncode = 1
        stderr = ''

    def run(argv, **kw):
        seen.append(os.path.exists(lazy))
        if argv[1:2] != ['-m'] and argv[0] != 'git':
            open(lazy, 'w').close()             # a half-written table
        return R()
    monkeypatch.setattr(src.subprocess, 'run', run)
    src.refresh()
    assert seen[0] is False                     # gone before git ran
    assert not os.path.exists(lazy)             # and not left behind half-built


def test_prepare_problems_never_stop_a_download(inst, monkeypatch, tmp_path):
    _checkout(tmp_path, monkeypatch)

    def boom(argv, **kw):
        raise OSError('no python')
    monkeypatch.setattr(src.subprocess, 'run', boom)
    assert src.prepare() is False
    assert src.refresh() is True                # the checkout is still usable


def test_install_step_fetches_and_prepares_under_the_slot(inst, monkeypatch, tmp_path, capsys):
    _checkout(tmp_path, monkeypatch)
    calls = _git(monkeypatch, 0)
    assert src.install() is True
    assert len(calls) == 3 and 'ready' in capsys.readouterr().out
    assert os.path.exists(os.path.join(str(inst), 'ytdlp.lock'))
    assert not src.refresh_due()                # the app has nothing to fetch on its first run


def test_install_step_survives_no_network(inst, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(src, 'REPO_DIR', str(tmp_path / 'absent'))
    _git(monkeypatch, 128)
    assert src.install() is False
    assert 'try again' in capsys.readouterr().out


def test_installers_run_the_ytdlp_step():
    root = src.config.ROOT
    for name in ('requirements.sh', 'install.bat'):
        with open(os.path.join(root, name), encoding='utf-8', errors='replace') as f:
            assert '-m media.ytdlp_source' in f.read(), name
