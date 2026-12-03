"""The Pi watchdog: a slow answer must not get the app killed."""
import importlib.util
import os

import pytest

_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     'supportFiles', 'sceneplay_watchdog_service.py')


@pytest.fixture()
def wd(monkeypatch):
    pytest.importorskip('requests')
    spec = importlib.util.spec_from_file_location('sp_watchdog', _PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.log = []
    monkeypatch.setattr(mod.os, 'kill', lambda pid, sig: mod.log.append(('kill', pid)))
    monkeypatch.setattr(mod, 'start_application', lambda: mod.log.append(('start',)))
    monkeypatch.setattr(mod, 'app_running', lambda: True)
    return mod


class _Resp:
    def __init__(self, code=200, data=None):
        self.status_code = code
        self._data = {'isAlive': 'true', 'pid': 77, 'WatchManage': 1} if data is None else data

    def json(self):
        return self._data


def _answers(wd, monkeypatch, fn):
    monkeypatch.setattr(wd.requests, 'get', fn)


def _dead(url, timeout):
    raise wd_requests_error()


def wd_requests_error():
    import requests
    return requests.ConnectionError('no answer')


def test_a_healthy_app_is_left_alone(wd, monkeypatch):
    _answers(wd, monkeypatch, lambda url, timeout: _Resp())
    assert wd.check_service() == wd.CHECK_INTERVAL
    assert wd.log == [] and wd.stored_pid == 77


def test_one_slow_answer_does_not_kill_the_app(wd, monkeypatch):
    _answers(wd, monkeypatch, lambda url, timeout: _Resp())
    wd.check_service()
    _answers(wd, monkeypatch, _dead)
    for _ in range(wd.FAILS_BEFORE_RESTART - 1):
        assert wd.check_service() == wd.CHECK_INTERVAL
    assert wd.log == []
    _answers(wd, monkeypatch, lambda url, timeout: _Resp())
    wd.check_service()
    assert wd.fails == 0                        # a good answer wipes the count
    _answers(wd, monkeypatch, _dead)
    wd.check_service()
    assert wd.log == []


def test_a_hung_app_is_restarted_then_given_time_to_start(wd, monkeypatch):
    _answers(wd, monkeypatch, lambda url, timeout: _Resp())
    wd.check_service()
    _answers(wd, monkeypatch, _dead)
    waits = [wd.check_service() for _ in range(wd.FAILS_BEFORE_RESTART)]
    assert wd.log == [('kill', 77), ('start',)]
    assert waits[-1] == wd.STARTUP_GRACE and wd.fails == 0
    assert wd.STARTUP_GRACE >= 120 and wd.REQUEST_TIMEOUT >= 15


def test_an_app_that_is_not_running_is_started_at_once(wd, monkeypatch):
    monkeypatch.setattr(wd, 'app_running', lambda: False)
    _answers(wd, monkeypatch, _dead)
    assert wd.check_service() == wd.STARTUP_GRACE
    assert wd.log == [('start',)]


def test_watching_switched_off_never_restarts(wd, monkeypatch):
    _answers(wd, monkeypatch, lambda url, timeout: _Resp(data={'isAlive': 'true', 'pid': 77, 'WatchManage': 0}))
    wd.check_service()
    _answers(wd, monkeypatch, _dead)
    for _ in range(wd.FAILS_BEFORE_RESTART + 2):
        wd.check_service()
    assert wd.log == []


def test_a_bad_status_or_bad_json_counts_as_a_failure(wd, monkeypatch):
    _answers(wd, monkeypatch, lambda url, timeout: _Resp(code=500))
    wd.check_service()
    assert wd.fails == 1

    class Bad(_Resp):
        def json(self):
            raise ValueError('not json')
    _answers(wd, monkeypatch, lambda url, timeout: Bad())
    wd.check_service()
    assert wd.fails == 2
