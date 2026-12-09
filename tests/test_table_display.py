"""Table display: token gate, DM-set view record, persistence rules."""
import json

import pytest

import routers.obs as obs
import routers.table as table
from conftest import auth
from core.db import db
from sql import appsettingGet, appsettingSet


def _mk_map(map_id, session_id, name, active):
    from models.ttrpg import tblBattleMaps
    bm = tblBattleMaps(map_id=map_id, session_id=session_id, name=name, grid_cols=10, grid_rows=8,
                       bg_image=f'{name}.png', is_active=1 if active else 0,
                       created_at='2026-01-01 00:00:00')
    db.session.add(bm)
    db.session.commit()
    return bm


@pytest.fixture()
def live_map(client):
    """An active session holding an active 10 x 8 battle map (ids 9101/9102)."""
    from models.ttrpg import tblBattleMaps, tblSessions
    prior = [(s.session_id, s.status) for s in tblSessions.query.filter_by(status='active').all()]
    tblSessions.query.filter_by(status='active').update({'status': 'ended'})
    db.session.add(tblSessions(session_id=9101, title='Table night', status='active',
                               created_at='2026-01-01 00:00:00'))
    db.session.commit()
    bm = _mk_map(9101, 9101, 'live', True)
    table._view = None
    appsettingSet('table_view', '')
    yield bm
    db.session.rollback()
    appsettingSet('table_view', '')
    tblBattleMaps.query.filter(tblBattleMaps.map_id.in_([9101, 9102])).delete(synchronize_session=False)
    tblSessions.query.filter_by(session_id=9101).delete(synchronize_session=False)
    for sid, st in prior:
        tblSessions.query.filter_by(session_id=sid).update({'status': st})
    db.session.commit()
    table._view = None


@pytest.fixture()
def other_map(live_map):
    return _mk_map(9102, 9101, 'other', False)


def _send(client, token, map_id, mode='rect', rect=(1, 1, 5, 4), follow=False):
    body = {'map_id': map_id, 'mode': mode, 'follow': follow}
    if rect is not None:
        body.update(x1=rect[0], y1=rect[1], x2=rect[2], y2=rect[3])
    return client.post('/ttrpg/table/view', content=json.dumps(body),
                       headers={**auth(token), 'Content-Type': 'application/json'})


def _read(client):
    return client.get(f'/ttrpg/table/view?t={table.table_token()}').json()


def _show(map_id=9101):
    """Put the table on the whole map (as a DM Send would), so /state is live."""
    table.set_view(map_id, 'whole', None, persist=False)


def test_page_and_view_need_the_token(client):
    assert client.get('/ttrpg/table').status_code == 403
    assert client.get('/ttrpg/table/view?t=wrong').status_code == 403
    assert client.get(f'/ttrpg/table?t={table.table_token()}').status_code == 200


def test_table_token_differs_from_the_obs_map_token():
    assert table.table_token() != obs._map_token()


def test_set_view_needs_a_dm(client, player_token, live_map):
    body = {'map_id': live_map.map_id, 'mode': 'whole'}
    assert client.post('/ttrpg/table/view', json=body, headers=auth(player_token)).status_code == 403
    assert client.post('/ttrpg/table/view', json=body).status_code == 401


def test_link_is_dm_only_and_carries_the_token(client, dm_token, player_token):
    assert client.get('/ttrpg/table/link', headers=auth(player_token)).status_code == 403
    r = client.get('/ttrpg/table/link', headers=auth(dm_token))
    assert r.json() == {'path': f'/ttrpg/table?t={table.table_token()}'}


def test_send_roundtrip_and_seq(client, dm_token, live_map):
    before = table.get_view()['seq']
    r = _send(client, dm_token, live_map.map_id)
    assert r.status_code == 200, r.text
    v = _read(client)
    assert (v['mode'], v['x1'], v['y1'], v['x2'], v['y2']) == ('rect', 1, 1, 5, 4)
    assert v['map_id'] == live_map.map_id
    assert v['seq'] == before + 1


def test_send_persists_follow_does_not(client, dm_token, live_map):
    _send(client, dm_token, live_map.map_id, rect=(1, 1, 5, 4))
    _send(client, dm_token, live_map.map_id, rect=(2, 2, 6, 6), follow=True)
    saved = json.loads(appsettingGet('table_view'))
    assert (saved['x1'], saved['y1'], saved['x2'], saved['y2']) == (1, 1, 5, 4)
    assert _read(client)['x1'] == 2


def test_restart_restores_only_the_sent_view(client, dm_token, live_map):
    _send(client, dm_token, live_map.map_id, rect=(1, 1, 5, 4))
    _send(client, dm_token, live_map.map_id, rect=(2, 2, 6, 6), follow=True)
    table._view = None
    v = table.get_view()
    assert (v['mode'], v['x1'], v['x2']) == ('rect', 1, 5)


def test_view_for_a_non_active_map_reads_blank(client, dm_token, live_map, other_map):
    from models.ttrpg import tblBattleMaps
    _send(client, dm_token, live_map.map_id)
    tblBattleMaps.query.filter_by(session_id=9101).update({'is_active': 0})
    tblBattleMaps.query.filter_by(map_id=other_map.map_id).update({'is_active': 1})
    db.session.commit()
    assert _read(client)['mode'] == 'blank'


def test_activating_a_map_shows_it_whole_on_the_table(client, dm_token, live_map, other_map):
    _send(client, dm_token, live_map.map_id)
    h = auth(dm_token)
    assert client.post(f'/ttrpg/battlemap/{other_map.map_id}/activate', headers=h).status_code == 200
    view = _read(client)
    assert (view['mode'], view['map_id']) == ('whole', other_map.map_id)
    assert client.post(f'/ttrpg/battlemap/{live_map.map_id}/activate', headers=h).status_code == 200
    view = _read(client)
    assert (view['mode'], view['map_id']) == ('whole', live_map.map_id)


def test_activating_a_map_keeps_auto(client, dm_token, live_map, other_map):
    table.set_view(live_map.map_id, 'auto', None, True)
    r = client.post(f'/ttrpg/battlemap/{other_map.map_id}/activate', headers=auth(dm_token))
    assert r.status_code == 200
    view = _read(client)
    assert (view['mode'], view['map_id']) == ('auto', other_map.map_id)


def test_activating_a_map_from_blank_shows_it(client, dm_token, live_map, other_map):
    table.clear_view()
    r = client.post(f'/ttrpg/battlemap/{other_map.map_id}/activate', headers=auth(dm_token))
    assert r.status_code == 200
    assert _read(client)['mode'] == 'whole'


@pytest.mark.parametrize('rect', [(3, 3, 3, 6), (5, 5, 2, 2), (float('nan'), 0, 4, 4), (20, 20, 30, 30)])
def test_bad_rect_is_refused_and_view_unchanged(client, dm_token, live_map, rect):
    _send(client, dm_token, live_map.map_id, rect=(1, 1, 5, 4))
    before = _read(client)
    assert _send(client, dm_token, live_map.map_id, rect=rect).status_code == 400
    assert _read(client) == before


def test_rect_partly_off_the_map_is_clamped(client, dm_token, live_map):
    assert _send(client, dm_token, live_map.map_id, rect=(-2, -1, 6, 5)).status_code == 200
    v = _read(client)
    assert (v['x1'], v['y1'], v['x2'], v['y2']) == (0, 0, 6, 5)


def test_unknown_mode_is_refused(client, dm_token, live_map):
    assert _send(client, dm_token, live_map.map_id, mode='spin', rect=None).status_code == 400


def test_a_non_active_map_id_is_refused(client, dm_token, live_map, other_map):
    assert _send(client, dm_token, other_map.map_id, mode='whole', rect=None).status_code == 400


# ── state + floorplan feed ───────────────────────────────────────────────────

@pytest.fixture()
def live_map_with_fog(live_map, client):
    """Player tokens 9201 at (3,3) (inside the fog cloud 2..6) and 9202 at (8,6)."""
    from models.ttrpg import tblBattleMapEffects, tblBattleMapTokens, tblCharacters
    for cid, (c, r) in ((9201, (3, 3)), (9202, (8, 6))):
        db.session.add(tblCharacters(character_id=cid, user_id=1, name=f'Hero{cid}', level=1,
                                     hp_current=1, hp_max=1, created_at='2026-01-01 00:00:00'))
        db.session.add(tblBattleMapTokens(map_id=9101, entity_type='player', entity_id=cid,
                                          col=c, row=r, updated_at='2026-01-01 00:00:00'))
    db.session.add(tblBattleMapEffects(map_id=9101, shape='cloud', anchor_x=2, anchor_y=2, size_ft=20,
                                       created_at='2026-01-01 00:00:00'))
    db.session.commit()
    _show()
    yield live_map
    db.session.rollback()
    tblBattleMapTokens.query.filter_by(map_id=9101).delete()
    tblBattleMapEffects.query.filter_by(map_id=9101).delete()
    tblCharacters.query.filter(tblCharacters.character_id.in_([9201, 9202])).delete(synchronize_session=False)
    db.session.commit()


@pytest.fixture()
def live_map_with_plan(live_map):
    from models.ttrpg import tblBattleMapFloorplans
    plan = {'walls': [{'x1': 0, 'y1': 0, 'x2': 4, 'y2': 0, 'show': True}], 'doors': [], 'props': [],
            'zones': [{'name': 'secret vault'}], 'lights': [{'x': 1, 'y': 1}]}
    db.session.add(tblBattleMapFloorplans(map_id=9101, json_data=json.dumps(plan), version=3,
                                          updated_at='2026-01-01 00:00:00'))
    db.session.commit()
    _show()
    yield live_map
    db.session.rollback()
    tblBattleMapFloorplans.query.filter_by(map_id=9101).delete()
    db.session.commit()


@pytest.fixture()
def live_map_mp4(live_map):
    from models.ttrpg import tblBattleMaps
    tblBattleMaps.query.filter_by(map_id=9101).update({'bg_image': 'clip.mp4'})
    db.session.commit()
    _show()
    return live_map


def _state(client):
    return client.get(f'/ttrpg/table/state?t={table.table_token()}')


def test_state_without_a_live_map_is_the_title_card(client):
    from models.ttrpg import tblSessions
    prior = [s.session_id for s in tblSessions.query.filter_by(status='active').all()]
    tblSessions.query.filter_by(status='active').update({'status': 'ended'})
    db.session.commit()
    try:
        body = _state(client).json()
    finally:
        for sid in prior:
            tblSessions.query.filter_by(session_id=sid).update({'status': 'active'})
        db.session.commit()
    assert body['live'] is False and 'title' in body


def test_state_drops_tokens_inside_fog(client, live_map_with_fog):
    body = _state(client).json()
    assert body['live'] is True
    assert [t['entity_id'] for t in body['tokens']] == [9202]
    assert body['fog'] == [{'x1': 2, 'y1': 2, 'x2': 6, 'y2': 6}]


def test_state_has_no_obs_only_or_dm_fields(client, live_map):
    _show()
    body = _state(client).json()
    for k in ('through', 'look_at', 'obs', 'roller_sig', 'zoom', 'three_d_ready'):
        assert k not in body
    for k in ('map_id', 'bg_url', 'is_video', 'cols', 'rows', 'tokens', 'effects', 'fog',
              'floorplan_version', 'doors', 'collapse', 'view'):
        assert k in body


def test_auto_mode_adds_the_camera_fields(client, dm_token, live_map):
    assert _send(client, dm_token, live_map.map_id, mode='auto', rect=None).status_code == 200
    body = _state(client).json()
    assert body['view']['mode'] == 'auto'
    assert set(body['zoom']) == {'on', 'max', 'hold_s'}
    assert 'through_token_id' in body and 'focus_token_id' in body


def test_state_works_with_obs_disabled(client, live_map):
    from sql import appsettingSet
    appsettingSet('obs_enabled', '0')
    _show()
    assert _state(client).json()['live'] is True


def test_floorplan_route_filters(client, live_map_with_plan):
    r = client.get(f'/ttrpg/table/floorplan?t={table.table_token()}&map_id=9101').json()
    assert r['version'] == 3
    assert set(r['floorplan']) == {'walls', 'doors', 'props'}
    assert len(r['floorplan']['walls']) == 1
    none = client.get(f'/ttrpg/table/floorplan?t={table.table_token()}&map_id=1').json()
    assert none == {'ok': True, 'version': None, 'floorplan': None}


@pytest.fixture()
def plan_env(live_map, other_map):
    """Helpers to put plans, doors and fog on the live (9101) / other (9102) maps."""
    from models.ttrpg import tblBattleMapDoors, tblBattleMapEffects, tblBattleMapFloorplans

    def put_plan(map_id, plan, version=1, doors=()):
        tblBattleMapFloorplans.query.filter_by(map_id=map_id).delete()
        tblBattleMapDoors.query.filter_by(map_id=map_id).delete()
        db.session.add(tblBattleMapFloorplans(map_id=map_id, json_data=json.dumps(plan), version=version,
                                              updated_at='2026-01-01 00:00:00'))
        for key in doors:
            db.session.add(tblBattleMapDoors(map_id=map_id, door_key=key, is_open=1,
                                             updated_at='2026-01-01 00:00:00'))
        db.session.commit()

    def put_fog(map_id, anchor_x, anchor_y, size_ft=10):
        db.session.add(tblBattleMapEffects(map_id=map_id, shape='cloud', anchor_x=anchor_x,
                                           anchor_y=anchor_y, size_ft=size_ft,
                                           created_at='2026-01-01 00:00:00'))
        db.session.commit()

    _show()
    yield type('Env', (), {'plan': staticmethod(put_plan), 'fog': staticmethod(put_fog)})
    db.session.rollback()
    for m in (tblBattleMapDoors, tblBattleMapEffects, tblBattleMapFloorplans):
        m.query.filter(m.map_id.in_([9101, 9102])).delete(synchronize_session=False)
    db.session.commit()


def _fp(client, map_id):
    return client.get(f'/ttrpg/table/floorplan?t={table.table_token()}&map_id={map_id}').json()


PLAN2 = {'walls': [{'x1': 0, 'y1': 5, 'x2': 8, 'y2': 5, 'show': True}], 'doors': [], 'props': []}


def test_floorplan_of_a_non_active_map_is_not_served(client, plan_env):
    plan_env.plan(9102, PLAN2, version=4)
    assert _fp(client, 9102) == {'ok': True, 'version': None, 'floorplan': None}


def test_floorplan_route_applies_fog(client, plan_env):
    plan_env.plan(9101, PLAN2)
    plan_env.fog(9101, 2, 4, size_ft=10)    # covers x 2..4, y 4..6
    walls = _fp(client, 9101)['floorplan']['walls']
    assert [(w['x1'], w['x2']) for w in walls] == [(0, 2), (4, 8)]


def test_floorplan_key_tracks_map_version_and_fog(client, plan_env):
    plan_env.plan(9101, PLAN2, version=1)
    plan_env.plan(9102, PLAN2, version=1)
    k1 = _state(client).json()['floorplan_key']
    assert k1 and _state(client).json()['floorplan_key'] == k1
    plan_env.fog(9101, 2, 4)
    k_fog = _state(client).json()['floorplan_key']
    assert k_fog != k1
    plan_env.plan(9101, PLAN2, version=2)
    assert _state(client).json()['floorplan_key'] != k_fog
    from models.ttrpg import tblBattleMaps
    tblBattleMaps.query.update({'is_active': 0})
    tblBattleMaps.query.filter_by(map_id=9102).update({'is_active': 1})
    db.session.commit()
    _show(9102)
    plan_env.plan(9101, PLAN2, version=1)
    k_other = _state(client).json()['floorplan_key']
    assert k_other != k1       # same version, no fog on either, different map


def test_floorplan_key_is_none_without_a_plan(client, live_map):
    _show()
    assert _state(client).json()['floorplan_key'] is None


def test_state_doors_list_only_what_the_player_view_shows(client, plan_env):
    plan = {'walls': [], 'show_walls_2d': True, 'props': [],
            'doors': [{'id': 'front', 'x1': 0, 'y1': 1, 'x2': 1, 'y2': 1},
                      {'id': 'secret', 'x1': 3, 'y1': 5, 'x2': 4, 'y2': 5}]}
    plan_env.plan(9101, plan, doors=('front', 'secret'))
    assert set(_state(client).json()['doors']) == {'front', 'secret'}
    plan_env.fog(9101, 2, 4)                   # covers 'secret' completely
    assert set(_state(client).json()['doors']) == {'front'}
    plan_env.plan(9101, {**plan, 'show_walls_2d': False}, doors=('front', 'secret'))
    assert _state(client).json()['doors'] == {}


def test_state_and_floorplan_need_the_token(client):
    assert client.get('/ttrpg/table/state').status_code == 403
    assert client.get('/ttrpg/table/state?t=x').status_code == 403
    assert client.get('/ttrpg/table/floorplan?t=x&map_id=1').status_code == 403


def test_video_background_is_flagged(client, live_map_mp4):
    assert _state(client).json()['is_video'] is True


def test_follow_is_strictly_true(client, dm_token, live_map):
    _send(client, dm_token, live_map.map_id, rect=(1, 1, 5, 4))
    body = {'map_id': live_map.map_id, 'mode': 'rect', 'x1': 2, 'y1': 2, 'x2': 6, 'y2': 6, 'follow': 'false'}
    assert client.post('/ttrpg/table/view', json=body, headers=auth(dm_token)).status_code == 200
    assert json.loads(appsettingGet('table_view'))['x1'] == 2


# --- open / close here or on another box ---

import requests as _requests

import core.config as _config
from integrations import table_display as _td


class _Resp:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = {'ok': True} if body is None else body

    def json(self):
        return self._body


@pytest.fixture()
def launcher_stub(monkeypatch):
    calls = {'open': [], 'close': 0}
    state = {'open': False}

    def op(url):
        calls['open'].append(url)
        state['open'] = True
        return {'ok': True, 'pid': 1}

    def cl():
        calls['close'] += 1
        state['open'] = False
        return {'ok': True}

    monkeypatch.setattr(_td, 'open_display', op)
    monkeypatch.setattr(_td, 'close_display', cl)
    monkeypatch.setattr(_td, 'status', lambda: {'open': state['open'], 'url': None})
    monkeypatch.setattr(_config, 'INTEGRATIONS', True)
    table._open_on = None
    calls['state'] = state
    yield calls
    table._open_on = None


@pytest.fixture()
def remote_box(client, monkeypatch):
    from models.serverIP import tblserversip as IP
    from models.serverRole import tblserverrole as Role
    role = Role(ID=9901, name='Remote', active=1, orderBy=99)
    db.session.add(role)
    db.session.add(IP(ServerIP_ID=9901, serverName='Table Pi', ipAddress='192.168.9.50', ports='8086',
                      active=1, serverroleid=9901))
    db.session.add(IP(ServerIP_ID=9902, serverName='', ipAddress='192.168.9.51', ports='8086',
                      active=1, serverroleid=9901))
    db.session.add(IP(ServerIP_ID=9903, serverName='Off', ipAddress='192.168.9.52', ports='8086',
                      active=0, serverroleid=9901))
    db.session.commit()
    posts = []
    box = {'resp': _Resp(), 'exc': None, 'posts': posts}

    def post(url, json=None, timeout=None):
        posts.append((url, json, timeout))
        if box['exc']:
            raise box['exc']
        return box['resp']

    monkeypatch.setattr(_requests, 'post', post)
    yield box
    db.session.rollback()
    IP.query.filter(IP.ServerIP_ID.in_([9901, 9902, 9903])).delete(synchronize_session=False)
    Role.query.filter_by(ID=9901).delete(synchronize_session=False)
    db.session.commit()


def _post(client, path, body, token=None):
    headers = {'Content-Type': 'application/json'}
    if token:
        headers.update(auth(token))
    return client.post(path, content=json.dumps(body), headers=headers)


def test_displays_lists_this_machine_and_active_remotes(client, dm_token, remote_box, launcher_stub):
    body = client.get('/ttrpg/table/displays', headers=auth(dm_token)).json()
    assert body['open_on'] is None
    assert body['displays'] == [{'id': 'local', 'label': 'This machine'},
                                {'id': '192.168.9.50', 'label': 'Table Pi'},
                                {'id': '192.168.9.51', 'label': '192.168.9.51'}]


def test_open_and_close_need_a_dm(client, player_token, launcher_stub):
    assert client.get('/ttrpg/table/displays', headers=auth(player_token)).status_code == 403
    for act in ('open', 'close'):
        assert _post(client, f'/ttrpg/table/display/{act}', {'target': 'local'}, player_token).status_code == 403
        assert _post(client, f'/ttrpg/table/display/{act}', {'target': 'local'}).status_code in (401, 403)
    assert launcher_stub['open'] == [] and launcher_stub['close'] == 0


def test_open_local_passes_the_loopback_url(client, dm_token, launcher_stub):
    r = _post(client, '/ttrpg/table/display/open', {'target': 'local'}, dm_token)
    assert r.json() == {'ok': True, 'open_on': 'local'}
    assert launcher_stub['open'] == [f'http://127.0.0.1:{_config.PORT}/ttrpg/table?t={table.table_token()}']
    r = _post(client, '/ttrpg/table/display/close', {'target': 'local'}, dm_token)
    assert r.json() == {'ok': True, 'open_on': None}
    assert launcher_stub['close'] == 1


def test_open_on_a_remote_posts_port_and_token_with_a_4s_timeout(client, dm_token, remote_box, launcher_stub):
    r = _post(client, '/ttrpg/table/display/open', {'target': '192.168.9.50'}, dm_token)
    assert r.json() == {'ok': True, 'open_on': '192.168.9.50'}
    assert remote_box['posts'] == [(f'http://192.168.9.50:{_config.PORT}/ttrpg/table/display/receive',
                                    {'action': 'open', 'port': _config.PORT, 'token': table.table_token()}, 4)]
    assert launcher_stub['open'] == []
    body = client.get('/ttrpg/table/displays', headers=auth(dm_token)).json()
    assert body['open_on'] == '192.168.9.50'
    _post(client, '/ttrpg/table/display/close', {'target': '192.168.9.50'}, dm_token)
    assert remote_box['posts'][-1][1]['action'] == 'close'


def test_open_on_an_unlisted_ip_is_refused(client, dm_token, remote_box, launcher_stub):
    for t in ('10.1.2.3', '192.168.9.52', '', None):
        assert _post(client, '/ttrpg/table/display/open', {'target': t}, dm_token).status_code == 400
    assert remote_box['posts'] == []


@pytest.mark.parametrize('exc', [_requests.ConnectionError('x'), _requests.Timeout('x')])
def test_remote_that_does_not_answer_gives_a_clear_message(client, dm_token, remote_box, launcher_stub, exc):
    remote_box['exc'] = exc
    r = _post(client, '/ttrpg/table/display/open', {'target': '192.168.9.50'}, dm_token)
    assert r.status_code == 502
    assert 'Table Pi did not answer. Is it switched on?' in r.text
    assert table._open_on is None


def test_remote_on_an_old_version_gives_a_clear_message(client, dm_token, remote_box, launcher_stub):
    remote_box['resp'] = _Resp(404, {})
    r = _post(client, '/ttrpg/table/display/open', {'target': '192.168.9.50'}, dm_token)
    assert r.status_code == 502
    assert 'Table Pi runs an older ScenePlay without the table display.' in r.text


@pytest.fixture()
def known_callers(client):
    from models.serverIP import tblserversip as IP
    for i, ip in ((9911, '192.168.9.60'), (9912, '192.168.9.61'), (9913, '::1'), (9914, '10.9.9.9')):
        db.session.add(IP(ServerIP_ID=i, serverName='n', ipAddress=ip, ports='8086',
                          active=0 if ip == '10.9.9.9' else 1, serverroleid=1))
    db.session.add(IP(ServerIP_ID=9915, serverName='v6', ipAddress='fd00::5', ports='8086',
                      active=1, serverroleid=1))
    db.session.commit()
    yield
    db.session.rollback()
    IP.query.filter(IP.ServerIP_ID.in_(range(9911, 9916))).delete(synchronize_session=False)
    db.session.commit()


def _from(client, host):
    from starlette.testclient import TestClient
    return TestClient(client.app, client=(host, 50000))


def _recv(c, action='open', port=8086, token='a' * 32, **extra):
    return _post(c, '/ttrpg/table/display/receive', {'action': action, 'port': port, 'token': token, **extra})


def test_receive_builds_the_url_from_the_callers_address(client, launcher_stub, known_callers):
    r = _recv(_from(client, '192.168.9.60'))
    assert r.json() == {'ok': True, 'pid': 1}
    assert launcher_stub['open'] == ['http://192.168.9.60:8086/ttrpg/table?t=' + 'a' * 32]


def test_receive_brackets_an_ipv6_caller(client, launcher_stub, known_callers):
    _recv(_from(client, 'fd00::5'))
    assert launcher_stub['open'] == ['http://[fd00::5]:8086/ttrpg/table?t=' + 'a' * 32]


@pytest.mark.parametrize('host', ['evil.example#', 'testclient', '192.168.9.60/x'])
def test_receive_refuses_a_caller_that_is_not_an_ip(client, launcher_stub, known_callers, host):
    assert _recv(_from(client, host)).status_code == 400
    assert launcher_stub['open'] == []


@pytest.mark.parametrize('host', ['127.0.0.1', '::1'])
def test_receive_refuses_a_loopback_caller(client, launcher_stub, known_callers, host):
    assert _recv(_from(client, host)).status_code == 403
    assert launcher_stub['open'] == [] and launcher_stub['close'] == 0


def test_receive_refuses_unknown_callers_for_open_and_close(client, launcher_stub, known_callers):
    for host in ('192.168.9.99', '10.9.9.9'):   # not listed / listed but inactive
        for act in ('open', 'close'):
            r = _recv(_from(client, host), action=act)
            assert r.status_code == 403 and r.json()['code'] == 'unknown_caller'
            assert 'Run a device scan here first.' in r.text
    assert launcher_stub['open'] == [] and launcher_stub['close'] == 0


def test_receive_close_only_by_the_opener(client, launcher_stub, known_callers, monkeypatch):
    opener, other = _from(client, '192.168.9.60'), _from(client, '192.168.9.61')
    assert _recv(other, action='close').json() == {'ok': True}      # nothing open: harmless
    assert launcher_stub['close'] == 0
    url = 'http://192.168.9.60:8086/ttrpg/table?t=' + 'a' * 32
    monkeypatch.setattr(_td, 'status', lambda: {'open': True, 'url': url})
    r = _recv(other, action='close')
    assert r.status_code == 403 and launcher_stub['close'] == 0
    assert _recv(opener, action='close').json() == {'ok': True}
    assert launcher_stub['close'] == 1


@pytest.mark.parametrize('token,port', [
    ('zz', 8086), ('a' * 31 + '/', 8086), ('a' * 32 + '\n', 8086), ('A' * 32, 8086), (None, 8086),
    ('a' * 32, 0), ('a' * 32, 65536), ('a' * 32, 'x'), ('a' * 32, True), ('a' * 32, 80.5),
])
def test_receive_rejects_a_bad_token_or_port(client, launcher_stub, known_callers, token, port):
    assert _recv(_from(client, '192.168.9.60'), port=port, token=token).status_code == 400
    assert launcher_stub['open'] == []


def test_receive_rejects_an_unknown_action(client, launcher_stub, known_callers):
    assert _recv(_from(client, '192.168.9.60'), action='x').status_code == 400


def test_receive_ignores_any_url_field(client, launcher_stub, known_callers):
    _recv(_from(client, '192.168.9.60'), token='b' * 32, url='http://evil', host='evil')
    assert launcher_stub['open'] == ['http://192.168.9.60:8086/ttrpg/table?t=' + 'b' * 32]


def test_dm_side_message_when_the_box_does_not_know_us(client, dm_token, remote_box, launcher_stub):
    remote_box['resp'] = _Resp(403, {'error': 'x', 'code': 'unknown_caller', 'detail': 'x'})
    r = _post(client, '/ttrpg/table/display/open', {'target': '192.168.9.50'}, dm_token)
    assert r.status_code == 502
    assert 'Table Pi does not know this ScenePlay yet. Run a device scan on Table Pi first.' in r.text


def test_remote_error_envelope_and_non_json_reply(client, dm_token, remote_box, launcher_stub):
    remote_box['resp'] = _Resp(500, {'error': 'boom', 'code': 'x', 'detail': 'boom'})
    r = _post(client, '/ttrpg/table/display/open', {'target': '192.168.9.50'}, dm_token)
    assert 'Table Pi: boom' in r.text

    class Bad(_Resp):
        def json(self):
            raise ValueError('no json')
    remote_box['resp'] = Bad(200)
    r = _post(client, '/ttrpg/table/display/open', {'target': '192.168.9.50'}, dm_token)
    assert 'Table Pi gave an unexpected answer.' in r.text


def test_remote_launcher_refusal_is_prefixed_with_the_label(client, dm_token, remote_box, launcher_stub):
    remote_box['resp'] = _Resp(200, {'ok': False, 'error': 'Chromium is not installed on this machine.'})
    r = _post(client, '/ttrpg/table/display/open', {'target': '192.168.9.50'}, dm_token)
    assert 'Table Pi: Chromium is not installed on this machine.' in r.text


def test_switching_target_closes_the_old_window_first(client, dm_token, remote_box, launcher_stub):
    _post(client, '/ttrpg/table/display/open', {'target': 'local'}, dm_token)
    r = _post(client, '/ttrpg/table/display/open', {'target': '192.168.9.50'}, dm_token)
    assert r.json()['open_on'] == '192.168.9.50'
    assert launcher_stub['close'] == 1
    r = _post(client, '/ttrpg/table/display/open', {'target': 'local'}, dm_token)
    assert remote_box['posts'][-1][1]['action'] == 'close'
    assert r.json()['open_on'] == 'local'


def test_closing_another_target_keeps_open_on(client, dm_token, remote_box, launcher_stub):
    _post(client, '/ttrpg/table/display/open', {'target': '192.168.9.50'}, dm_token)
    r = _post(client, '/ttrpg/table/display/close', {'target': 'local'}, dm_token)
    assert r.json() == {'ok': True, 'open_on': '192.168.9.50'}


def test_local_open_then_closed_by_hand_reads_not_open(client, dm_token, launcher_stub):
    _post(client, '/ttrpg/table/display/open', {'target': 'local'}, dm_token)
    assert client.get('/ttrpg/table/displays', headers=auth(dm_token)).json()['open_on'] == 'local'
    launcher_stub['state']['open'] = False
    assert client.get('/ttrpg/table/displays', headers=auth(dm_token)).json()['open_on'] is None


def test_remote_target_refused_on_a_dev_instance(client, dm_token, remote_box, launcher_stub, monkeypatch):
    monkeypatch.setattr(_config, 'INTEGRATIONS', False)
    r = _post(client, '/ttrpg/table/display/open', {'target': '192.168.9.50'}, dm_token)
    assert r.status_code == 400 and 'Table display is off on a dev instance.' in r.text
    assert remote_box['posts'] == []


def test_live_state_carries_the_title(client, live_map):
    from models.ttrpg import tblSessions
    sess = tblSessions.query.filter_by(status='active').first()
    assert _state(client).json()['title'] == table._table_title(sess)


# --- final fix wave ---

@pytest.fixture()
def second_session(live_map):
    """Session 9102 (ended) holding map 9103, which is not the live session's."""
    from models.ttrpg import tblBattleMaps, tblSessions
    db.session.add(tblSessions(session_id=9102, title='Other night', status='ended',
                               created_at='2026-01-01 00:00:00'))
    db.session.commit()
    bm = _mk_map(9103, 9102, 'elsewhere', False)
    yield bm
    db.session.rollback()
    tblBattleMaps.query.filter_by(map_id=9103).delete(synchronize_session=False)
    tblSessions.query.filter_by(session_id=9102).delete(synchronize_session=False)
    db.session.commit()


def test_activate_completes_when_the_table_update_fails(client, dm_token, live_map, other_map, monkeypatch):
    import routers.battlemap as battlemap
    pushed = []

    def boom(map_id):
        raise RuntimeError('database is locked')

    monkeypatch.setattr(table, 'show_map', boom)
    monkeypatch.setattr(battlemap, '_push_map_state', lambda bm: pushed.append(bm.map_id))
    r = client.post(f'/ttrpg/battlemap/{other_map.map_id}/activate', headers=auth(dm_token))
    assert r.status_code == 200, r.text
    assert pushed == [other_map.map_id]


def test_stored_view_with_a_bad_seq_loads_blank_and_send_still_works(client, dm_token, live_map):
    appsettingSet('table_view', json.dumps({'map_id': 9101, 'mode': 'rect', 'x1': 1, 'y1': 1,
                                            'x2': 5, 'y2': 4, 'seq': 'x'}))
    table._view = None
    v = table.get_view()
    assert v['mode'] == 'blank' and v['seq'] == 0
    assert _send(client, dm_token, live_map.map_id).status_code == 200
    assert _read(client)['mode'] == 'rect' and _read(client)['seq'] == 1


@pytest.mark.parametrize('bad', [{'map_id': 'nine', 'mode': 'whole', 'seq': 1},
                                 {'map_id': 9101, 'mode': 'rect', 'x1': 'a', 'seq': 1},
                                 {'map_id': None, 'mode': 'whole', 'seq': 1}])
def test_stored_view_that_does_not_coerce_loads_blank(client, live_map, bad):
    appsettingSet('table_view', json.dumps(bad))
    table._view = None
    assert table.get_view()['mode'] == 'blank'


def test_activating_a_map_of_another_session_leaves_the_view(client, dm_token, live_map, second_session):
    _send(client, dm_token, live_map.map_id)
    before = _read(client)
    r = client.post(f'/ttrpg/battlemap/{second_session.map_id}/activate', headers=auth(dm_token))
    assert r.status_code == 200
    assert _read(client) == before


@pytest.fixture()
def fog_with_effects(live_map_with_fog):
    """Adds a labelled effect wholly under the fog (4,4: it spans 2..6, the
    cloud exactly) and one in the open (8,1)."""
    from models.ttrpg import tblBattleMapEffects
    for x, y, label in ((4, 4, 'Hidden trap'), (8, 1, 'Fireball')):
        db.session.add(tblBattleMapEffects(map_id=9101, shape='circle', label=label, anchor_x=x,
                                           anchor_y=y, size_ft=10, created_at='2026-01-01 00:00:00'))
    db.session.commit()
    return live_map_with_fog


def test_table_effects_drop_fogged_ones_and_every_label(client, fog_with_effects):
    effects = _state(client).json()['effects']
    assert [(e['anchor_x'], e['anchor_y']) for e in effects] == [(8, 1)]
    assert 'label' not in effects[0]


FOG = [(2, 2, 6, 6)]


def _fx(shape, x, y, size_ft, angle=0):
    return {'shape': shape, 'label': 'DM note', 'anchor_x': x, 'anchor_y': y,
            'size_ft': size_ft, 'angle': angle}


@pytest.mark.parametrize('effect, sent', [
    (_fx('circle', 4, 4, 5), False),            # wholly under the cloud
    (_fx('circle', 4, 4, 35), True),            # small fog in the middle of a big circle
    (_fx('circle', 5.5, 4, 5), True),           # centre under fog, rim sticks out
    (_fx('circle', 6.5, 4, 5), True),           # centre outside, part under fog
    (_fx('square', 4, 4, 10), False),           # same size as the cloud
    (_fx('square', 4, 4, 15), True),
    (_fx('cone', 3, 4, 10, 0), False),          # tip and both far corners inside
    (_fx('cone', 3, 4, 25, 0), True),           # reaches out of the cloud
    (_fx('line', 2.5, 4, 15, 0), False),
    (_fx('line', 2.5, 4, 15, 90), True),        # turned: runs out of the bottom
    (_fx('circle', 10, 10, 5), True),           # nowhere near fog
])
def test_effect_is_dropped_only_when_wholly_under_fog(effect, sent):
    out = table._table_effects([effect], FOG)
    assert (len(out) == 1) is sent
    assert all('label' not in e for e in out)


def test_touching_clouds_count_together():
    two = [(2, 2, 4, 6), (4, 2, 6, 6)]
    assert table._table_effects([_fx('circle', 4, 4, 5)], two) == []
    assert len(table._table_effects([_fx('circle', 4, 4, 5)], two[:1])) == 1


def test_no_fog_sends_every_effect_and_never_a_cloud():
    out = table._table_effects([_fx('circle', 4, 4, 5), _fx('cloud', 0, 0, 20)], [])
    assert [e['shape'] for e in out] == ['circle']


def test_obs_map_state_still_carries_effect_labels(client, fog_with_effects):
    body = client.get(f'/ttrpg/obs/map/state?t={obs._map_token()}').json()
    assert {e.get('label') for e in body['effects']} == {'Hidden trap', 'Fireball'}


def test_blank_view_sends_nothing_about_the_map(client, dm_token, live_map):
    body = _state(client).json()
    assert body['live'] is False
    assert 'title' in body and body['view']['mode'] == 'blank'
    for k in ('tokens', 'bg_url', 'effects', 'fog', 'map_id', 'doors'):
        assert k not in body
    assert _send(client, dm_token, live_map.map_id, mode='whole', rect=None).status_code == 200
    assert _state(client).json()['live'] is True
    assert _send(client, dm_token, live_map.map_id, mode='blank', rect=None).status_code == 200
    assert _state(client).json()['live'] is False


def test_floorplan_is_empty_while_blank(client, dm_token, live_map_with_plan):
    assert _fp(client, 9101)['version'] == 3
    assert _send(client, dm_token, 9101, mode='blank', rect=None).status_code == 200
    assert _fp(client, 9101) == {'ok': True, 'version': None, 'floorplan': None}


def test_session_switch_away_and_back_never_brings_the_view_back(client, dm_token, live_map, second_session):
    from models.ttrpg import tblSessions
    _send(client, dm_token, live_map.map_id)
    tblSessions.query.filter_by(session_id=9101).update({'status': 'ended'})
    tblSessions.query.filter_by(session_id=9102).update({'status': 'active'})
    db.session.commit()
    assert table.get_view()['mode'] == 'blank'
    assert json.loads(appsettingGet('table_view'))['mode'] == 'blank'
    tblSessions.query.filter_by(session_id=9102).update({'status': 'ended'})
    tblSessions.query.filter_by(session_id=9101).update({'status': 'active'})
    db.session.commit()
    assert table.get_view()['mode'] == 'blank'
    table._view = None                          # and after a restart too
    assert table.get_view()['mode'] == 'blank'


def test_stale_view_that_cannot_be_written_reads_blank_and_retries(client, dm_token, live_map, other_map,
                                                                   monkeypatch):
    from models.ttrpg import tblBattleMaps
    _send(client, dm_token, live_map.map_id)
    tblBattleMaps.query.filter_by(map_id=9101).update({'is_active': 0})
    tblBattleMaps.query.filter_by(map_id=9102).update({'is_active': 1})
    db.session.commit()

    def locked(*a):
        raise RuntimeError('database is locked')

    monkeypatch.setattr(table, 'appsettingSet', locked)
    assert table.get_view()['mode'] == 'blank'
    assert table._view['mode'] == 'rect'        # not cleared in memory only
    monkeypatch.undo()
    assert table.get_view()['mode'] == 'blank'
    assert table._view['mode'] == 'blank'
    assert json.loads(appsettingGet('table_view'))['mode'] == 'blank'


def test_blank_view_reads_without_a_db_write(client, live_map, monkeypatch):
    table.get_view()
    monkeypatch.setattr(table, 'appsettingSet', lambda *a: pytest.fail('no write expected'))
    assert table.get_view()['mode'] == 'blank'


def test_restore_replace_clears_the_view(client, dm_token, live_map, monkeypatch):
    import core.db as core_db
    import ops.backup_restore as backup_restore
    _send(client, dm_token, live_map.map_id)
    assert json.loads(appsettingGet('table_view'))['mode'] == 'rect'
    summary = {'from': 'b.zip', 'created_at': 'x', 'uploads_restored': 0, 'requeued_downloads': 0,
               'safety_backup': 's.zip'}
    monkeypatch.setattr(backup_restore, 'restore_replace', lambda path, include_uploads=True: summary)
    monkeypatch.setattr(core_db, 'engine', type('E', (), {'dispose': lambda self: None})())
    r = client.post('/backup/import', data={'mode': 'replace'}, files={'backupFile': ('b.zip', b'zip')},
                    headers=auth(dm_token))
    assert r.status_code == 200, r.text
    assert table._view['mode'] == 'blank'
    assert json.loads(appsettingGet('table_view'))['mode'] == 'blank'


def test_displays_reports_a_local_window_that_survived_a_restart(client, dm_token, launcher_stub, monkeypatch):
    monkeypatch.setattr(_td, 'status', lambda: {'open': True, 'url': table._local_url()})
    table._open_on = None
    assert client.get('/ttrpg/table/displays', headers=auth(dm_token)).json()['open_on'] == 'local'
    r = _post(client, '/ttrpg/table/display/close', {'target': 'local'}, dm_token)
    assert r.json() == {'ok': True, 'open_on': None} and launcher_stub['close'] == 1


def test_displays_does_not_claim_a_window_another_box_opened(client, dm_token, launcher_stub, monkeypatch):
    monkeypatch.setattr(_td, 'status', lambda: {'open': True, 'url': 'http://192.168.9.60:8086/ttrpg/table?t=a'})
    assert client.get('/ttrpg/table/displays', headers=auth(dm_token)).json()['open_on'] is None


def test_title_card_shows_only_the_sessions_own_art(client, live_map, monkeypatch):
    from models.ttrpg import tblSessions
    sess = tblSessions.query.filter_by(status='active').first()
    saved = {'obs_title_image': 'shared.jpg'}
    monkeypatch.setattr(table, 'appsettingGet', lambda k, d=None: saved.get(k, d))
    monkeypatch.setattr(obs, '_title_payload', lambda s: {'image_url': '/x/art.jpg', 'campaign': 'C', 'session': 'S'})
    assert table._table_title(sess) == {'image_url': '', 'campaign': 'C', 'session': 'S'}
    saved[f'obs_title_image:s{sess.session_id}'] = 'own.jpg'
    assert table._table_title(sess)['image_url'] == '/x/art.jpg'
    assert table._table_title(None)['image_url'] == ''


# --- 3D: the DM's camera on the table -----------------------------------------------------

POSE = {'x': 5.0, 'y': 3.0, 'z': 6.0, 'yaw': 0.5, 'pitch': -0.3}


def _send3d(client, token, map_id=9101, pose=POSE, follow=False):
    body = {'map_id': map_id, 'mode': '3d', 'pose': pose, 'follow': follow}
    return client.post('/ttrpg/table/view', content=json.dumps(body),
                       headers={**auth(token), 'Content-Type': 'application/json'})


def test_3d_view_is_stored_with_its_pose(client, dm_token, live_map_with_plan):
    r = _send3d(client, dm_token)
    assert r.status_code == 200, r.text
    view = _read(client)
    assert view['mode'] == '3d' and view['pose'] == POSE
    table._view = None                                   # a restart reads it back
    assert _read(client)['pose'] == POSE


def test_3d_follow_is_not_persisted(client, dm_token, live_map_with_plan):
    assert _send3d(client, dm_token, follow=True).status_code == 200
    assert json.loads(appsettingGet('table_view') or '{}').get('mode') != '3d'


@pytest.mark.parametrize('pose', [None, {}, {'x': 1, 'y': 1, 'z': 1, 'yaw': 0}, 'here',
                                  {'x': 'a', 'y': 1, 'z': 1, 'yaw': 0, 'pitch': 0},
                                  {'x': float('inf'), 'y': 1, 'z': 1, 'yaw': 0, 'pitch': 0}])
def test_3d_bad_pose_is_refused(client, dm_token, live_map_with_plan, pose):
    before = _read(client)
    r = _send3d(client, dm_token, pose=pose)
    assert r.status_code == 400 and r.json()['code'] == 'bad_pose'
    assert _read(client) == before


def test_3d_needs_a_floor_plan(client, dm_token, live_map):
    r = _send3d(client, dm_token)
    assert r.status_code == 400 and r.json()['code'] == 'no_3d'


def test_3d_pose_is_kept_near_the_map(client, dm_token, live_map_with_plan):
    far = {'x': 1e9, 'y': -1e9, 'z': -1e9, 'yaw': 7.0, 'pitch': 9.0}
    pose = _send3d(client, dm_token, pose=far).json()['pose']
    assert abs(pose['x']) < 1000 and abs(pose['y']) < 1000 and abs(pose['z']) < 1000
    assert -3.15 < pose['yaw'] < 3.15 and pose['pitch'] <= 1.5708


def test_a_stored_3d_view_without_a_pose_loads_blank(client, live_map_with_plan):
    appsettingSet('table_view', json.dumps({'map_id': 9101, 'mode': '3d', 'seq': 4}))
    table._view = None
    assert _read(client)['mode'] == 'blank'


def test_activating_a_map_leaves_3d_for_the_whole_map(client, dm_token, live_map_with_plan, other_map):
    _send3d(client, dm_token)
    r = client.post(f'/ttrpg/battlemap/{other_map.map_id}/activate', headers=auth(dm_token))
    assert r.status_code == 200
    view = _read(client)
    assert view['mode'] == 'whole' and 'pose' not in view


def test_floorplan3d_keeps_the_plan_but_clips_at_fog(client, dm_token, plan_env):
    plan = {'default_wall_height_ft': 12, 'elevations': [{'x1': 0, 'y1': 0, 'x2': 1, 'y2': 1, 'floor_ft': 5}],
            'walls': [{'x1': 0, 'y1': 5, 'x2': 8, 'y2': 5}],      # no `show`: 3D builds every wall
            'doors': [{'x1': 2.5, 'y1': 4.5, 'x2': 3.5, 'y2': 4.5, 'id': 'hidden'},
                      {'x1': 6, 'y1': 1, 'x2': 7, 'y2': 1, 'id': 'seen'}]}
    plan_env.plan(9101, plan, version=2, doors=('hidden', 'seen'))
    plan_env.fog(9101, 2, 4, size_ft=10)                          # covers x 2..4, y 4..6
    assert _send3d(client, dm_token).status_code == 200
    state = _state(client).json()
    body = client.get(f'/ttrpg/table/floorplan3d?t={table.table_token()}&map_id=9101').json()
    assert body['version'] == state['floorplan_key']
    fp3 = body['floorplan']
    assert [(w['x1'], w['x2']) for w in fp3['walls']] == [(0, 2), (4, 8)]
    assert [d['id'] for d in fp3['doors']] == ['seen']
    assert fp3['default_wall_height_ft'] == 12 and fp3['elevations'] == plan['elevations']
    assert set(state['doors']) == {'seen'}                        # 3D: every door fog does not hide


def test_floorplan3d_and_textures_need_the_token_and_the_live_map(client, dm_token, plan_env):
    assert client.get('/ttrpg/table/floorplan3d?t=nope&map_id=9101').status_code == 403
    assert client.get('/ttrpg/table/textures?t=nope').status_code == 403
    assert client.get(f'/ttrpg/table/textures?t={table.table_token()}').json()['ok'] is True
    plan_env.plan(9101, PLAN2)
    plan_env.plan(9102, PLAN2)
    assert _send3d(client, dm_token).status_code == 200
    live = client.get(f'/ttrpg/table/floorplan3d?t={table.table_token()}&map_id=9101').json()
    assert live['floorplan'] is not None
    other = client.get(f'/ttrpg/table/floorplan3d?t={table.table_token()}&map_id=9102').json()
    assert other['floorplan'] is None
    table.clear_view()
    blank = client.get(f'/ttrpg/table/floorplan3d?t={table.table_token()}&map_id=9101').json()
    assert blank['floorplan'] is None


# --- dice rolls ------------------------------------------------------------------------

@pytest.fixture()
def some_rolls(client):
    from models.ttrpg import tblDiceRolls
    for i in range(7):
        db.session.add(tblDiceRolls(char_name=f'Hero{i}', expression='1d20+5', label='Attack',
                                    dice_json=json.dumps([20 if i == 6 else 3]), modifier=5,
                                    total=25 if i == 6 else 8, rolled_at='2026-01-01 00:00:00'))
    db.session.commit()
    yield
    db.session.rollback()
    tblDiceRolls.query.filter(tblDiceRolls.char_name.like('Hero%')).delete(synchronize_session=False)
    db.session.commit()


def test_state_carries_the_newest_rolls_live_blank_and_idle(client, dm_token, live_map, some_rolls):
    _send(client, dm_token, live_map.map_id)
    live = _state(client).json()
    assert live['live'] is True
    assert [r['who'] for r in live['rolls']] == ['Hero2', 'Hero3', 'Hero4', 'Hero5', 'Hero6']
    newest = live['rolls'][-1]
    assert newest['total'] == 25 and newest['crit'] is True and newest['label'] == 'Attack'
    assert set(newest) == {'id', 'who', 'label', 'expression', 'total', 'crit', 'fumble'}
    table.clear_view()
    blank = _state(client).json()
    assert blank['live'] is False and blank['rolls'] == live['rolls']


# ── Chromecast targets (integrations/table_cast.py stubbed) ──────────────────

from integrations import table_cast as _tc  # noqa: E402

_CAST = 'cast:11111111-2222-3333-4444-555555555555'


@pytest.fixture()
def cast_stub(monkeypatch):
    calls = {'open': [], 'close': [], 'current': None, 'refuse': None}

    def op(target):
        calls['open'].append(target)
        if calls['refuse']:
            return {'ok': False, 'error': calls['refuse']}
        calls['current'] = target
        return {'ok': True}

    def cl(target):
        calls['close'].append(target)
        if calls['current'] == target:
            calls['current'] = None
        return {'ok': True}

    monkeypatch.setattr(_tc, 'devices', lambda: [{'id': _CAST, 'label': 'Living Room TV (Chromecast)'}])
    monkeypatch.setattr(_tc, 'open_cast', op)
    monkeypatch.setattr(_tc, 'close_cast', cl)
    monkeypatch.setattr(_tc, 'current', lambda: calls['current'])
    return calls


def test_displays_list_chromecasts_last(client, dm_token, launcher_stub, cast_stub, monkeypatch):
    status = {'state': 'ready', 'count': 1, 'others': [], 'detail': ''}
    monkeypatch.setattr(_tc, 'discovery_status', lambda: status)
    body = client.get('/ttrpg/table/displays', headers=auth(dm_token)).json()
    assert body['displays'][0] == {'id': 'local', 'label': 'This machine'}
    assert body['displays'][-1] == {'id': _CAST, 'label': 'Living Room TV (Chromecast)'}
    assert body['cast'] == status


def test_open_and_close_on_a_chromecast(client, dm_token, launcher_stub, cast_stub):
    r = _post(client, '/ttrpg/table/display/open', {'target': _CAST}, dm_token)
    assert r.json() == {'ok': True, 'open_on': _CAST}
    assert cast_stub['open'] == [_CAST] and launcher_stub['open'] == []
    r = _post(client, '/ttrpg/table/display/close', {'target': _CAST}, dm_token)
    assert r.json() == {'ok': True, 'open_on': None} and cast_stub['close'] == [_CAST]


def test_chromecast_refusal_is_shown_to_the_dm(client, dm_token, launcher_stub, cast_stub):
    cast_stub['refuse'] = 'That Chromecast is not on the network right now.'
    r = _post(client, '/ttrpg/table/display/open', {'target': _CAST}, dm_token)
    assert r.status_code == 502 and 'not on the network' in r.text


def test_switching_from_local_to_a_chromecast_closes_the_kiosk(client, dm_token, launcher_stub, cast_stub):
    _post(client, '/ttrpg/table/display/open', {'target': 'local'}, dm_token)
    r = _post(client, '/ttrpg/table/display/open', {'target': _CAST}, dm_token)
    assert r.json()['open_on'] == _CAST and launcher_stub['close'] == 1


def test_cast_from_before_a_restart_reads_open(client, dm_token, launcher_stub, cast_stub):
    cast_stub['current'] = _CAST            # table_cast resumed it from its saved file
    assert client.get('/ttrpg/table/displays', headers=auth(dm_token)).json()['open_on'] == _CAST
    cast_stub['current'] = None
    assert client.get('/ttrpg/table/displays', headers=auth(dm_token)).json()['open_on'] is None


def test_state_carries_the_app_version_and_reports_the_page_alive(client, monkeypatch):
    from version import __version__
    seen = []
    monkeypatch.setattr(_tc, 'saw_page', seen.append)
    body = client.get(f'/ttrpg/table/state?t={table.table_token()}').json()
    assert body['version'] == __version__
    assert seen and seen[0]                 # the caller's address


def test_state_with_a_bad_token_reports_nothing_alive(client, monkeypatch):
    seen = []
    monkeypatch.setattr(_tc, 'saw_page', seen.append)
    assert client.get('/ttrpg/table/state?t=x').status_code == 403
    assert seen == []
