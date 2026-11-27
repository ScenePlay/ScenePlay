"""Table display: token gate, DM-set view record, persistence rules."""
import json

import pytest

import routers.obs as obs
import routers.table as table
from conftest import auth
from core.db import db
from sql import appsettingGet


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
    yield bm
    db.session.rollback()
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


def test_activating_a_map_clears_the_view(client, dm_token, live_map, other_map):
    _send(client, dm_token, live_map.map_id)
    h = auth(dm_token)
    assert client.post(f'/ttrpg/battlemap/{other_map.map_id}/activate', headers=h).status_code == 200
    assert client.post(f'/ttrpg/battlemap/{live_map.map_id}/activate', headers=h).status_code == 200
    assert _read(client)['mode'] == 'blank'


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
    yield live_map
    db.session.rollback()
    tblBattleMapFloorplans.query.filter_by(map_id=9101).delete()
    db.session.commit()


@pytest.fixture()
def live_map_mp4(live_map):
    from models.ttrpg import tblBattleMaps
    tblBattleMaps.query.filter_by(map_id=9101).update({'bg_image': 'clip.mp4'})
    db.session.commit()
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
    assert _state(client).json()['live'] is True


def test_floorplan_route_filters(client, live_map_with_plan):
    r = client.get(f'/ttrpg/table/floorplan?t={table.table_token()}&map_id=9101').json()
    assert r['version'] == 3
    assert set(r['floorplan']) == {'walls', 'doors', 'props'}
    assert len(r['floorplan']['walls']) == 1
    none = client.get(f'/ttrpg/table/floorplan?t={table.table_token()}&map_id=1').json()
    assert none == {'ok': True, 'version': None, 'floorplan': None}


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
