"""Table display: a token-gated page for a screen lying flat on the table, plus
the DM-set "view record" (which part of the active battle map it shows).

The record lives in this module (`_view`; None = not loaded yet) and in the
`table_view` appsetting, but only for a normal Send: a live "follow" update
(persist=False) is never written, so a restart restores the last Send."""
import hashlib
import hmac
import json
import math
import os
import re
import threading

import requests
from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

import core.config as config
from integrations import table_display
from routers._util import json_body
from security.deps import ApiError, require_dm
from sql import appsettingGet, appsettingSet

router = APIRouter(prefix='/ttrpg/table')

NO_STORE = 'no-store, no-cache, must-revalidate, max-age=0'
MODES = ('blank', 'whole', 'rect', 'auto')
REMOTE_TIMEOUT = 4
_TOKEN_RE = re.compile(r'[0-9a-f]{32}')

_lock = threading.Lock()
_view = None        # in-memory view record; None = read the appsetting on next use
_open_on = None     # 'local' | '<ip>' | None: where the DM last opened the display


def table_token():
    key = (config.SECRET_KEY or '').encode() or b'sceneplay'
    return hmac.new(key, b'table-display', hashlib.sha256).hexdigest()[:32]


def check_table_token(t):
    from routers.obs import token_ok
    if not token_ok(t, table_token()):
        raise ApiError(403, 'forbidden', code='forbidden')


def _blank(seq=0):
    return {'map_id': None, 'mode': 'blank', 'x1': 0.0, 'y1': 0.0, 'x2': 0.0, 'y2': 0.0, 'seq': seq}


def _active_map():
    from models.ttrpg import tblBattleMaps, tblSessions
    sess = tblSessions.query.filter_by(status='active').first()
    if sess is None:
        return None
    return tblBattleMaps.query.filter_by(session_id=sess.session_id, is_active=1).first()


def _load():
    """The record, reading the appsetting once after a (simulated) restart."""
    global _view
    if _view is None:
        rec = _blank()
        try:
            saved = json.loads(appsettingGet('table_view') or '')
            if isinstance(saved, dict) and saved.get('mode') in MODES:
                rec = {**rec, **{k: saved[k] for k in rec if k in saved}}
        except (TypeError, ValueError):
            pass
        _view = rec
    return _view


def get_view():
    with _lock:
        rec = dict(_load())
    bm = _active_map()
    if rec['mode'] != 'blank' and (bm is None or bm.map_id != rec['map_id']):
        return _blank(rec['seq'])
    return rec


def set_view(map_id, mode, rect, persist):
    global _view
    x1, y1, x2, y2 = rect if rect else (0.0, 0.0, 0.0, 0.0)
    with _lock:
        seq = _load()['seq'] + 1
        _view = {'map_id': int(map_id), 'mode': mode, 'x1': float(x1), 'y1': float(y1),
                 'x2': float(x2), 'y2': float(y2), 'seq': seq}
        rec = dict(_view)
        if persist:
            appsettingSet('table_view', json.dumps(rec))
    return rec


def clear_view():
    global _view
    with _lock:
        _view = _blank(_load()['seq'] + 1)
        rec = dict(_view)
        appsettingSet('table_view', json.dumps(rec))


def _clean_rect(data, bm):
    try:
        x1, y1, x2, y2 = (float(data.get(k)) for k in ('x1', 'y1', 'x2', 'y2'))
    except (TypeError, ValueError):
        raise ApiError(400, 'rect needs four numbers', code='bad_rect')
    if not all(math.isfinite(v) for v in (x1, y1, x2, y2)):
        raise ApiError(400, 'rect needs four finite numbers', code='bad_rect')
    if x2 <= x1 or y2 <= y1:
        raise ApiError(400, 'rect must have a positive size', code='bad_rect')
    cols, rows = bm.grid_cols, bm.grid_rows
    if x2 <= 0 or y2 <= 0 or x1 >= cols or y1 >= rows:
        raise ApiError(400, 'rect is off the map', code='bad_rect')
    return max(0.0, x1), max(0.0, y1), min(float(cols), x2), min(float(rows), y2)


@router.get('')
def table_page(t: str = ''):
    check_table_token(t)
    return FileResponse(os.path.join(config.WEB_DIR, 'table', 'table.html'), media_type='text/html',
                        headers={'Cache-Control': NO_STORE, 'Pragma': 'no-cache'})


@router.get('/view')
def view_get(t: str = ''):
    check_table_token(t)
    return get_view()


@router.post('/view')
def view_set(data: dict = Depends(json_body), user=Depends(require_dm)):
    mode = data.get('mode')
    if mode not in MODES:
        raise ApiError(400, 'unknown mode', code='bad_mode')
    bm = _active_map()
    try:
        map_id = int(data.get('map_id'))
    except (TypeError, ValueError):
        map_id = None
    if bm is None or bm.map_id != map_id:
        raise ApiError(400, 'that is not the active map', code='not_active_map')
    rect = _clean_rect(data, bm) if mode == 'rect' else None
    return set_view(map_id, mode, rect, persist=data.get('follow') is not True)


@router.get('/link')
def view_link(user=Depends(require_dm)):
    return {'path': f'/ttrpg/table?t={table_token()}'}


@router.get('/state')
def table_state(t: str = ''):
    """What the table screen draws: the OBS map state minus everything OBS-only
    or DM-only, with fog-hidden tokens already dropped."""
    check_table_token(t)
    from models.ttrpg import tblSessions
    import routers.obs as obs
    sess = tblSessions.query.filter_by(status='active').first()
    bm = _active_map()
    if bm is None or not bm.bg_image:
        return {'live': False, 'title': obs._title_payload(sess)}
    from routers.battlemap import _collapse_state
    tokens, effects = obs._map_payload(bm)
    fog = obs._fog_rects(effects)
    visible = [tk for tk in tokens if not obs._hidden_by_fog(tk, fog)]
    view = get_view()
    from models.ttrpg import tblBattleMapFloorplans
    fp = tblBattleMapFloorplans.query.filter_by(map_id=bm.map_id).first()
    doors, fp_key = {}, None
    if fp:
        from ttrpg.floorplan import player_2d_view
        shown = {d.get('id') for d in player_2d_view(json.loads(fp.json_data), fog)['doors']}
        doors = {k: v for k, v in obs._map_door_states(bm.map_id).items() if k in shown}
        raw = json.dumps([bm.map_id, fp.version, sorted(tuple(r) for r in fog)])
        fp_key = hashlib.sha256(raw.encode()).hexdigest()[:16]
    out = {
        'live': True,
        'title': obs._title_payload(sess),
        'map_id': bm.map_id,
        'bg_url': obs.static_url(f'uploads/battlemaps/{bm.bg_image}'),
        'is_video': bm.bg_image.rsplit('.', 1)[-1].lower() in ('mp4', 'webm', 'ogv'),
        'cols': bm.grid_cols, 'rows': bm.grid_rows,
        'tokens': visible,
        'effects': [e for e in effects if e.get('shape') != 'cloud'],
        'fog': [{'x1': r[0], 'y1': r[1], 'x2': r[2], 'y2': r[3]} for r in fog],
        'floorplan_version': obs._map_floorplan_version(bm.map_id),
        'floorplan_key': fp_key,
        'doors': doors,
        'collapse': _collapse_state(bm),
        'view': view,
    }
    if view['mode'] == 'auto':
        through, pinned = obs._pick_through(bm, visible)
        out['zoom'] = obs._zoom_cfg()
        out['through_token_id'] = (through or {}).get('token_id')
        out['focus_token_id'] = (through or {}).get('token_id') if pinned is not None and through else None
    return out


@router.get('/floorplan')
def table_floorplan(t: str = '', map_id: int = 0):
    check_table_token(t)
    from models.ttrpg import tblBattleMapFloorplans
    from ttrpg.floorplan import player_2d_view
    import routers.obs as obs
    none = {'ok': True, 'version': None, 'floorplan': None}
    bm = _active_map()
    # Only the live map's plan is ever served: the others are unrevealed.
    if bm is None or not bm.bg_image or bm.map_id != map_id:
        return none
    fp = tblBattleMapFloorplans.query.filter_by(map_id=map_id).first()
    if not fp:
        return none
    _, effects = obs._map_payload(bm)
    fog = obs._fog_rects(effects)
    return {'ok': True, 'version': fp.version,
            'floorplan': player_2d_view(json.loads(fp.json_data), fog)}


# --- open / close the full-screen display, here or on another ScenePlay box ---

def _remote_boxes():
    """Active Remote-role devices as {ip: label}."""
    from core.db import db
    from models.serverIP import tblserversip as IP
    from models.serverRole import tblserverrole as Role
    from sqlalchemy import select
    query = (select(IP, Role).where(Role.ID == IP.serverroleid)
             .where(Role.name == 'Remote').where(IP.active == 1))
    boxes = {}
    for row in db.session.execute(query).fetchall():
        ip = str(row[0].ipAddress)
        boxes[ip] = (row[0].serverName or '').strip() or ip
    return boxes


@router.get('/displays')
def displays(user=Depends(require_dm)):
    global _open_on
    if _open_on == 'local' and not table_display.status()['open']:
        _open_on = None
    out = [{'id': 'local', 'label': 'This machine'}]
    out += [{'id': ip, 'label': label} for ip, label in _remote_boxes().items()]
    return {'displays': out, 'open_on': _open_on}


def _remote_call(target, action):
    if not config.INTEGRATIONS:
        raise ApiError(400, 'Table display is off on a dev instance.', code='dev_instance')
    boxes = _remote_boxes()
    if target not in boxes:
        raise ApiError(400, 'That display is not a known Remote.', code='bad_target')
    label = boxes[target]
    try:
        resp = requests.post(f'http://{target}:{config.PORT}/ttrpg/table/display/receive',
                             json={'action': action, 'port': config.PORT, 'token': table_token()},
                             timeout=REMOTE_TIMEOUT)
    except requests.RequestException:
        raise ApiError(502, f'{label} did not answer. Is it switched on?', code='unreachable')
    if resp.status_code == 404:
        raise ApiError(502, f'{label} runs an older ScenePlay without the table display.', code='old_version')
    try:
        body = resp.json()
    except ValueError:
        body = None
    if resp.status_code >= 400 or not isinstance(body, dict):
        raise ApiError(502, f'{label} did not answer. Is it switched on?', code='unreachable')
    return body


def _run(action, data):
    global _open_on
    target = data.get('target')
    if not isinstance(target, str) or not target:
        raise ApiError(400, 'target is required', code='bad_target')
    if target == 'local':
        if action == 'open':
            res = table_display.open_display(f'http://127.0.0.1:{config.PORT}/ttrpg/table?t={table_token()}')
        else:
            res = table_display.close_display()
    else:
        res = _remote_call(target, action)
    if not res.get('ok'):
        raise ApiError(502, res.get('error') or 'The display refused.', code='display_refused')
    _open_on = target if action == 'open' else None
    return {'ok': True, 'open_on': _open_on}


@router.post('/display/open')
def display_open(data: dict = Depends(json_body), user=Depends(require_dm)):
    return _run('open', data)


@router.post('/display/close')
def display_close(data: dict = Depends(json_body), user=Depends(require_dm)):
    return _run('close', data)


@router.post('/display/receive')
def display_receive(request: Request, data: dict = Depends(json_body)):
    """Session-less, called by another ScenePlay box. The address is the caller's
    own (never a URL from the body); only the port and the token are taken."""
    action, port, token = data.get('action'), data.get('port'), data.get('token')
    if action not in ('open', 'close'):
        raise ApiError(400, 'unknown action', code='bad_action')
    if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
        raise ApiError(400, 'bad token', code='bad_token')
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ApiError(400, 'bad port', code='bad_port')
    if action == 'close':
        return table_display.close_display()
    host = request.client.host if request.client else None
    if not host:
        raise ApiError(400, 'unknown caller address', code='bad_caller')
    if ':' in host:
        host = f'[{host}]'
    return table_display.open_display(f'http://{host}:{port}/ttrpg/table?t={token}')
