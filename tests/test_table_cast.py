"""Chromecast table display (integrations/table_cast.py): open / close, the
saved target, and the watcher that keeps the TV on the table. pychromecast is
replaced by a fake device; no network, no discovery."""
import json

import pytest

import core.config as config
import integrations.table_cast as tc

UUID = '11111111-2222-3333-4444-555555555555'
TV = 'cast:' + UUID


class FakeBackend:
    def __init__(self):
        self.devs = [{'uuid': UUID, 'name': 'Living Room TV', 'host': '192.168.1.80', 'model': 'Chromecast'}]
        self.st = {'app_id': None, 'standby': False, 'other_input': False}
        self.casts, self.stops = [], 0
        self.fail = False

    def devices(self):
        return list(self.devs)

    def state(self, uuid):
        return dict(self.st) if self.st is not None else None

    def cast_url(self, uuid, url):
        if self.fail:
            raise RuntimeError('no answer')
        self.casts.append(url)
        self.st = dict(self.st, app_id=tc.APP_DASHCAST)

    def stop(self, uuid):
        self.stops += 1
        self.st = dict(self.st, app_id=tc.APP_BACKDROP)

    def host_of(self, uuid):
        return next((d['host'] for d in self.devs if d['uuid'] == uuid), None)

    def everything(self):
        return [(d['name'], 'cast') for d in self.devs] + getattr(self, 'extra', [])


class Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now


@pytest.fixture()
def tv(monkeypatch, tmp_path):
    be = FakeBackend()
    clock = Clock()
    monkeypatch.setattr(config, 'INSTANCE_DIR', str(tmp_path))
    monkeypatch.setattr(config, 'INTEGRATIONS', True)
    monkeypatch.setattr(tc, '_backend', be)
    monkeypatch.setattr(tc, '_target', None)
    monkeypatch.setattr(tc, '_taken', False)
    monkeypatch.setattr(tc, '_last_cast', 0.0)
    monkeypatch.setattr(tc, '_seen', {})
    monkeypatch.setattr(tc, '_our_apps', {tc.APP_DASHCAST})
    monkeypatch.setattr(tc, '_ensure_watcher', lambda: None)
    monkeypatch.setattr(tc, '_start_problem', None)
    monkeypatch.setattr(tc, '_started_at', None)
    monkeypatch.setattr(tc, '_lan_ip_towards', lambda host: '192.168.1.10')
    monkeypatch.setattr(tc, '_token', lambda: 'a' * 32)
    monkeypatch.setattr(tc, 'time', clock)
    be.clock = clock
    return be


def _url():
    return f'http://192.168.1.10:{config.PORT}/ttrpg/table?t=' + 'a' * 32


# ── open / close ─────────────────────────────────────────────────────────────

def test_devices_are_labelled_chromecast(tv):
    assert tc.devices() == [{'id': TV, 'label': 'Living Room TV (Chromecast)'}]


def test_no_devices_without_discovery(tv, monkeypatch):
    monkeypatch.setattr(tc, '_backend', None)
    assert tc.devices() == []


def test_open_casts_the_table_page_at_the_box_lan_address(tv, tmp_path):
    assert tc.open_cast(TV) == {'ok': True}
    assert tv.casts == [_url()]
    assert tc.current() == TV
    assert json.loads((tmp_path / 'table_cast.json').read_text()) == {'uuid': UUID, 'name': 'Living Room TV'}


def test_open_refused_on_a_dev_instance(tv, monkeypatch):
    monkeypatch.setattr(config, 'INTEGRATIONS', False)
    assert tc.open_cast(TV)['ok'] is False and tv.casts == []


def test_open_refused_without_pychromecast(tv, monkeypatch):
    monkeypatch.setattr(tc, '_backend', None)
    r = tc.open_cast(TV)
    assert r['ok'] is False and 'pychromecast' in r['error']


def test_open_an_unknown_device_is_refused(tv):
    r = tc.open_cast('cast:not-there')
    assert r['ok'] is False and tc.current() is None


def test_open_without_a_lan_address_is_refused(tv, monkeypatch):
    monkeypatch.setattr(tc, '_lan_ip_towards', lambda host: '127.0.0.1')
    assert tc.open_cast(TV)['ok'] is False and tv.casts == []


def test_device_not_answering_is_reported_and_not_saved(tv, tmp_path):
    tv.fail = True
    r = tc.open_cast(TV)
    assert r['ok'] is False and 'did not answer' in r['error']
    assert tc.current() is None and not (tmp_path / 'table_cast.json').exists()


def test_close_stops_our_page_and_forgets_the_device(tv, tmp_path):
    tc.open_cast(TV)
    assert tc.close_cast(TV) == {'ok': True}
    assert tv.stops == 1 and tc.current() is None
    assert not (tmp_path / 'table_cast.json').exists()


def test_close_leaves_another_app_running(tv):
    tc.open_cast(TV)
    tv.st['app_id'] = '233637DE'           # YouTube
    tc.close_cast(TV)
    assert tv.stops == 0 and tc.current() is None


def test_saved_device_is_listed_before_discovery_finds_it(tv):
    tc.open_cast(TV)
    tv.devs = []
    assert tc.devices() == [{'id': TV, 'label': 'Living Room TV (Chromecast)'}]


# ── the watcher ──────────────────────────────────────────────────────────────

def _opened(tv):
    tc.open_cast(TV)
    tv.casts.clear()
    tv.clock.now += tc.RECAST_MIN_S + 1


def test_page_still_asking_means_nothing_to_do(tv):
    _opened(tv)
    tv.st['app_id'] = tc.APP_BACKDROP      # whatever the device says
    tc.saw_page('192.168.1.80')
    tc.check_once()
    assert tv.casts == []


def test_stopped_page_on_the_ambient_screen_is_cast_again(tv):
    _opened(tv)
    tv.st['app_id'] = tc.APP_BACKDROP
    tc.check_once()
    assert tv.casts == [_url()]


def test_stopped_page_still_in_dashcast_is_cast_again(tv):
    """An error page after a box restart: the receiver runs, the page is gone."""
    _opened(tv)
    tc.check_once()
    assert tv.casts == [_url()]


def test_another_app_takes_the_tv_and_is_left_alone(tv):
    _opened(tv)
    tv.st['app_id'] = '233637DE'
    tc.check_once()
    tv.st['app_id'] = tc.APP_BACKDROP      # even once it has finished
    tv.clock.now += 1000
    tc.check_once()
    assert tv.casts == []
    assert tc.current() == TV              # still "open" until the DM acts


def test_open_again_after_a_takeover_resumes_watching(tv):
    _opened(tv)
    tv.st['app_id'] = '233637DE'
    tc.check_once()
    tc.open_cast(TV)
    tv.casts.clear()
    tv.clock.now += tc.RECAST_MIN_S + 1
    tv.st['app_id'] = tc.APP_BACKDROP
    tc.check_once()
    assert tv.casts == [_url()]


def test_app_id_seen_while_our_page_was_alive_counts_as_ours(tv):
    _opened(tv)
    tv.st['app_id'] = 'ABCD1234'           # what a forced DashCast load may report
    tc.saw_page('192.168.1.80')
    tc.check_once()
    tv.clock.now += tc.PAGE_ALIVE_S + 1    # the page stops asking
    tc.check_once()
    assert tv.casts == [_url()]


@pytest.mark.parametrize('flag', ['standby', 'other_input'])
def test_tv_off_or_on_another_input_is_not_woken(tv, flag):
    _opened(tv)
    tv.st['app_id'] = tc.APP_BACKDROP
    tv.st[flag] = True
    tc.check_once()
    assert tv.casts == []


def test_unreachable_device_is_tried_next_round(tv):
    _opened(tv)
    tv.st = None
    tc.check_once()
    assert tv.casts == [] and tc.current() == TV


def test_recasts_are_rate_limited(tv):
    _opened(tv)
    tv.st['app_id'] = tc.APP_BACKDROP
    tc.check_once()
    tv.st['app_id'] = tc.APP_BACKDROP
    tv.clock.now += 30
    tc.check_once()
    assert len(tv.casts) == 1


def test_closed_cast_is_never_recast(tv):
    _opened(tv)
    tc.close_cast(TV)
    tv.clock.now += 1000
    tc.check_once()
    assert tv.casts == []


# ── boot ─────────────────────────────────────────────────────────────────────

def test_start_resumes_the_saved_device(tv, monkeypatch, tmp_path):
    (tmp_path / 'table_cast.json').write_text(json.dumps({'uuid': UUID, 'name': 'Living Room TV'}))
    monkeypatch.setattr(tc, '_backend', None)
    monkeypatch.setattr(tc, '_Pychromecast', lambda: tv)
    started = []
    monkeypatch.setattr(tc, '_ensure_watcher', lambda: started.append(1))
    tc.start()
    assert tc.current() == TV and started == [1]


def test_start_is_a_no_op_on_a_dev_instance(tv, monkeypatch):
    monkeypatch.setattr(config, 'INTEGRATIONS', False)
    monkeypatch.setattr(tc, '_backend', None)
    monkeypatch.setattr(tc, '_Pychromecast', lambda: pytest.fail('discovery started'))
    tc.start()
    assert tc._backend is None


def test_start_without_pychromecast_keeps_going(tv, monkeypatch):
    def missing():
        raise ImportError('no pychromecast')
    monkeypatch.setattr(tc, '_backend', None)
    monkeypatch.setattr(tc, '_Pychromecast', missing)
    tc.start()
    assert tc._backend is None and tc.devices() == []


def test_garbled_saved_file_is_ignored(tv, tmp_path):
    (tmp_path / 'table_cast.json').write_text('{nope')
    assert tc._load() is None


# ── what the DM's Table block says ───────────────────────────────────────────

def test_status_ready_counts_video_devices(tv):
    assert tc.discovery_status() == {'state': 'ready', 'count': 1, 'others': [], 'detail': ''}


def test_status_searching_then_none_found(tv):
    tv.devs = []
    tv.extra = [('Kitchen speaker', 'audio')]
    tc._started_at = tv.clock.now
    assert tc.discovery_status()['state'] == 'searching'
    tv.clock.now += tc.SEARCH_S + 1
    st = tc.discovery_status()
    assert st['state'] == 'none' and st['others'] == ['Kitchen speaker']


def test_status_not_installed(tv, monkeypatch):
    monkeypatch.setattr(tc, '_backend', None)
    monkeypatch.setattr(tc, '_Pychromecast', lambda: (_ for _ in ()).throw(ImportError('x')))
    tc.start()
    assert tc.discovery_status()['state'] == 'missing'


def test_status_start_error_is_shown(tv, monkeypatch):
    monkeypatch.setattr(tc, '_backend', None)
    monkeypatch.setattr(tc, '_Pychromecast', lambda: (_ for _ in ()).throw(OSError('no multicast')))
    tc.start()
    assert tc.discovery_status() == {'state': 'error', 'count': 0, 'others': [], 'detail': 'no multicast'}


def test_status_off_on_a_dev_instance(tv, monkeypatch):
    monkeypatch.setattr(config, 'INTEGRATIONS', False)
    assert tc.discovery_status()['state'] == 'off'
