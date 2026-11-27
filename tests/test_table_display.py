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
