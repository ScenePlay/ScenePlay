"""Table display: a token-gated page for a screen lying flat on the table, plus
the DM-set "view record" (which part of the active battle map it shows).

The record lives in this module (`_view`; None = not loaded yet) and in the
`table_view` appsetting, but only for a normal Send: a live "follow" update
(persist=False) is never written, so a restart restores the last Send."""
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import threading
from urllib.parse import urlsplit

import requests
from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

import core.config as config
from version import __version__
from integrations import table_cast, table_display
from routers._util import json_body
from security.deps import ApiError, require_dm
from sql import appsettingGet, appsettingSet

router = APIRouter(prefix='/ttrpg/table')
log = logging.getLogger(__name__)

NO_STORE = 'no-store, no-cache, must-revalidate, max-age=0'
MODES = ('blank', 'whole', 'rect', 'auto', '3d')
POSE_KEYS = ('x', 'y', 'z', 'yaw', 'pitch')   # the DM's 3D camera, as BM3D.getPose() gives it
REMOTE_TIMEOUT = 4
TABLE_ROLLS = 5      # newest dice rolls sent with every /state
_TOKEN_RE = re.compile(r'[0-9a-f]{32}')

_lock = threading.Lock()
_view = None        # in-memory view record; None = read the appsetting on next use
_open_lock = threading.Lock()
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


def _coerce(saved):
    """A stored record as a clean one, or None if any field does not coerce."""
    if not isinstance(saved, dict) or saved.get('mode') not in MODES:
        return None
    try:
        rec = {'mode': saved['mode'], 'seq': int(saved.get('seq', 0))}
        mid = saved.get('map_id')
        rec['map_id'] = None if mid is None else int(mid)
        for k in ('x1', 'y1', 'x2', 'y2'):
            v = float(saved.get(k, 0.0))
            if not math.isfinite(v):
                return None
            rec[k] = v
    except (TypeError, ValueError, OverflowError):
        return None
    if rec['mode'] != 'blank' and rec['map_id'] is None:
        return None
    if rec['mode'] == '3d':
        pose = _pose_of(saved.get('pose'))
        if pose is None:
            return None
        rec['pose'] = pose
    return rec


def _pose_of(raw):
    """Five finite numbers as a clean pose dict, or None."""
    if not isinstance(raw, dict):
        return None
    try:
        pose = {k: float(raw.get(k)) for k in POSE_KEYS}
    except (TypeError, ValueError, OverflowError):
        return None
    return pose if all(math.isfinite(v) for v in pose.values()) else None


def _load():
    """The record, reading the appsetting once after a (simulated) restart.
    Anything stored that does not coerce to a clean record loads as blank."""
    global _view
    if _view is None:
        try:
            saved = json.loads(appsettingGet('table_view') or '')
        except (TypeError, ValueError):
            saved = None
        _view = {**_blank(), **(_coerce(saved) or {})}
    return _view


def get_view():
    """The view record. A non-blank record for a map that is not the active map
    of the active session is cleared (memory and appsetting), so switching
    session or map away and back can never bring an old view back."""
    global _view
    with _lock:
        rec = dict(_load())
    if rec['mode'] == 'blank':
        return rec
    bm = _active_map()
    if bm is not None and bm.map_id == rec['map_id']:
        return rec
    with _lock:
        if _view == rec:        # else a Send landed meanwhile: judge that one instead
            blank = _blank(rec['seq'])
            try:
                appsettingSet('table_view', json.dumps(blank))
                _view = blank
            except Exception:   # reads blank anyway; the next read tries again
                log.warning('table display: could not clear a stale view', exc_info=True)
        cur = dict(_view)
    if cur['mode'] != 'blank' and (bm is None or cur['map_id'] != bm.map_id):
        return _blank(cur['seq'])
    return cur


def set_view(map_id, mode, rect, persist, pose=None):
    global _view
    x1, y1, x2, y2 = rect if rect else (0.0, 0.0, 0.0, 0.0)
    with _lock:
        seq = _load()['seq'] + 1
        _view = {'map_id': int(map_id), 'mode': mode, 'x1': float(x1), 'y1': float(y1),
                 'x2': float(x2), 'y2': float(y2), 'seq': seq}
        if mode == '3d':
            _view['pose'] = dict(pose)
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


def show_map(map_id):
    """A map was just made the live one: put it on the table, as the OBS map
    does. Whole map, or Auto when the table was already following in Auto. A
    rectangle from the old map would mean nothing on the new one."""
    mode = 'auto' if _load().get('mode') == 'auto' else 'whole'
    return set_view(map_id, mode, None, True)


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


def _clean_pose(data, bm):
    """The DM's 3D camera for a '3d' view, kept within sight of the map."""
    pose = _pose_of(data.get('pose'))
    if pose is None:
        raise ApiError(400, 'pose needs x, y, z, yaw and pitch as numbers', code='bad_pose')
    import routers.obs as obs
    if not obs._map_floorplan_version(bm.map_id):
        raise ApiError(400, 'This map has no 3D floor plan yet.', code='no_3d')
    far = 4.0 * max(bm.grid_cols, bm.grid_rows)
    pose['x'] = min(max(pose['x'], -far), bm.grid_cols + far)
    pose['z'] = min(max(pose['z'], -far), bm.grid_rows + far)
    pose['y'] = min(max(pose['y'], -far), far)
    pose['pitch'] = min(max(pose['pitch'], -math.pi / 2), math.pi / 2)
    pose['yaw'] = math.atan2(math.sin(pose['yaw']), math.cos(pose['yaw']))
    return pose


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
    pose = _clean_pose(data, bm) if mode == '3d' else None
    return set_view(map_id, mode, rect, persist=data.get('follow') is not True, pose=pose)


@router.get('/link')
def view_link(user=Depends(require_dm)):
    return {'path': f'/ttrpg/table?t={table_token()}'}


_COVER_STEPS = 16     # sample grid per effect for the "fully under fog" test
_COVER_EPS = 1e-6
_CONE_HALF_DEG = 26.57   # must match CONE_HALF_RAD in web/obs/map_draw.js


def _effect_points(e):
    """Sample points (cells) over the area web/obs/map_draw.js draws for this
    effect, edges included. None for a shape the page does not draw."""
    ax, ay = float(e.get('anchor_x') or 0), float(e.get('anchor_y') or 0)
    dim = float(e.get('size_ft') or 0) / 5.0
    th = math.radians(float(e.get('angle') or 0))
    n = _COVER_STEPS
    shape = e.get('shape')
    if shape == 'circle':
        pts = [(ax, ay)]
        for i in range(1, n + 1):
            r = dim * i / n
            pts += [(ax + r * math.cos(2 * math.pi * k / 32), ay + r * math.sin(2 * math.pi * k / 32))
                    for k in range(32)]
        return pts
    if shape == 'cone':       # a pie slice: the tip, then arcs out to the full length
        half = math.radians(_CONE_HALF_DEG)
        pts = [(ax, ay)]
        for i in range(1, n + 1):
            r = dim * i / n
            pts += [(ax + r * math.cos(th - half + 2 * half * k / n),
                     ay + r * math.sin(th - half + 2 * half * k / n)) for k in range(n + 1)]
        return pts
    if shape == 'square':
        return [(ax - dim + 2 * dim * i / n, ay - dim + 2 * dim * j / n)
                for i in range(n + 1) for j in range(n + 1)]
    if shape == 'line':       # dim long, one cell wide, turned about the anchor
        c, s = math.cos(th), math.sin(th)
        return [(ax + u * c - v * s, ay + u * s + v * c)
                for u in (dim * i / n for i in range(n + 1))
                for v in (-0.5 + j / n for j in range(n + 1))]
    return None


def _fully_under_fog(e, fog):
    """True when every part of the effect lies under the fog clouds taken
    together. A partly covered effect is not hidden: the page paints the fog
    over it, as on the OBS map."""
    if not fog:
        return False
    pts = _effect_points(e)
    if pts is None:
        return False
    eps = _COVER_EPS
    return all(any(x1 - eps <= x <= x2 + eps and y1 - eps <= y <= y2 + eps
                   for x1, y1, x2, y2 in fog) for x, y in pts)


def _table_effects(effects, fog):
    """Effects for the table: no fog clouds, none that lie wholly under fog,
    and never the DM's label."""
    out = []
    for e in effects:
        if e.get('shape') == 'cloud' or _fully_under_fog(e, fog):
            continue
        out.append({k: v for k, v in e.items() if k != 'label'})
    return out


def _table_title(sess):
    """The title card for the table. The picture is shown only when the live
    session has title art of its own: the shared default belongs to whichever
    campaign set it, and must not appear on another campaign's table."""
    import routers.obs as obs
    title = dict(obs._title_payload(sess))
    own = ''
    if sess is not None:
        own = (appsettingGet(f'obs_title_image:s{sess.session_id}', '') or '').strip()
    if not own:
        title['image_url'] = ''
    return title


@router.get('/state')
def table_state(request: Request, t: str = ''):
    """What the table screen draws: the OBS map state minus everything OBS-only
    or DM-only, with fog-hidden tokens already dropped. `version` is the app
    version: an open page reloads itself when it changes (after an update)."""
    check_table_token(t)
    # A cast TV's page proves it is still alive by asking here (table_cast watcher).
    table_cast.saw_page(request.client.host if request.client else None)
    out = _table_state()
    out['version'] = __version__
    return out


def _table_state():
    from models.ttrpg import tblSessions
    import routers.obs as obs
    sess = tblSessions.query.filter_by(status='active').first()
    bm = _active_map()
    # Dice are not map data: the newest few go out in every answer, and the
    # page pops up the ones it has not seen (same rolls the OBS feed shows).
    rolls = obs._recent_rolls(TABLE_ROLLS)
    if bm is None or not bm.bg_image:
        return {'live': False, 'title': _table_title(sess), 'rolls': rolls}
    view = get_view()
    if view['mode'] == 'blank':
        # Nothing about the map leaves while the table shows the title card.
        return {'live': False, 'title': _table_title(sess), 'view': view, 'rolls': rolls}
    from routers.battlemap import _collapse_state
    tokens, effects = obs._map_payload(bm)
    fog = obs._fog_rects(effects)
    visible = [tk for tk in tokens if not obs._hidden_by_fog(tk, fog)]
    from models.ttrpg import tblBattleMapFloorplans
    fp = tblBattleMapFloorplans.query.filter_by(map_id=bm.map_id).first()
    doors, fp_key = {}, None
    if fp:
        from ttrpg.floorplan import player_2d_view, player_3d_view
        # 3D builds every door the fog does not hide; 2D only the ones switched on.
        pick = player_3d_view if view['mode'] == '3d' else player_2d_view
        shown = {d.get('id') for d in pick(json.loads(fp.json_data), fog)['doors']}
        doors = {k: v for k, v in obs._map_door_states(bm.map_id).items() if k in shown}
        fp_key = _fp_key(bm.map_id, fp.version, fog)
    out = {
        'live': True,
        'title': _table_title(sess),
        'map_id': bm.map_id,
        'bg_url': obs.static_url(f'uploads/battlemaps/{bm.bg_image}'),
        'is_video': bm.bg_image.rsplit('.', 1)[-1].lower() in ('mp4', 'webm', 'ogv'),
        'cols': bm.grid_cols, 'rows': bm.grid_rows,
        'tokens': visible,
        'effects': _table_effects(effects, fog),
        'fog': [{'x1': r[0], 'y1': r[1], 'x2': r[2], 'y2': r[3]} for r in fog],
        'floorplan_version': obs._map_floorplan_version(bm.map_id),
        'floorplan_key': fp_key,
        'doors': doors,
        'collapse': _collapse_state(bm),
        'view': view,
        'rolls': rolls,
    }
    if view['mode'] == 'auto':
        through, pinned = obs._pick_through(bm, visible)
        out['zoom'] = obs._zoom_cfg()
        out['through_token_id'] = (through or {}).get('token_id')
        out['focus_token_id'] = (through or {}).get('token_id') if pinned is not None and through else None
    return out


def _fp_key(map_id, version, fog):
    raw = json.dumps([map_id, version, sorted(tuple(r) for r in fog)])
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _live_plan(map_id):
    """(plan dict, version, fog rects) for the live map, or None. Only the live
    map's plan is ever served: the others are unrevealed."""
    from models.ttrpg import tblBattleMapFloorplans
    import routers.obs as obs
    bm = _active_map()
    if bm is None or not bm.bg_image or bm.map_id != map_id or get_view()['mode'] == 'blank':
        return None
    fp = tblBattleMapFloorplans.query.filter_by(map_id=map_id).first()
    if not fp:
        return None
    _, effects = obs._map_payload(bm)
    return json.loads(fp.json_data), fp.version, obs._fog_rects(effects)


@router.get('/floorplan')
def table_floorplan(t: str = '', map_id: int = 0):
    check_table_token(t)
    from ttrpg.floorplan import player_2d_view
    got = _live_plan(map_id)
    if got is None:
        return {'ok': True, 'version': None, 'floorplan': None}
    plan, version, fog = got
    return {'ok': True, 'version': version, 'floorplan': player_2d_view(plan, fog)}


@router.get('/floorplan3d')
def table_floorplan3d(t: str = '', map_id: int = 0):
    """The plan the table's 3D viewer builds, in the shape BM3D's floorplanUrl
    expects. `version` is the floorplan_key, so a fog change refetches it."""
    check_table_token(t)
    from ttrpg.floorplan import player_3d_view
    got = _live_plan(map_id)
    if got is None:
        return {'ok': True, 'version': None, 'floorplan': None}
    plan, version, fog = got
    return {'ok': True, 'version': _fp_key(map_id, version, fog),
            'floorplan': player_3d_view(plan, fog)}


@router.get('/textures')
def table_textures(t: str = ''):
    """Texture-library manifest for the table's 3D viewer (the page has no login)."""
    check_table_token(t)
    from routers.textures import texture_manifest
    return {'ok': True, 'textures': texture_manifest()}


# --- open / close the full-screen display, here or on another ScenePlay box ---

def _local_url():
    return f'http://127.0.0.1:{config.PORT}/ttrpg/table?t={table_token()}'


def _remote_boxes():
    """Active Remote-role devices as {ip: label}."""
    from integrations.remotes import remote_boxes
    return {str(r.ipAddress): (r.serverName or '').strip() or str(r.ipAddress) for r in remote_boxes()}


def _known_ips():
    """Addresses of every active device this box knows (any role)."""
    from models.serverIP import tblserversip as IP
    out = set()
    for r in IP.query.filter_by(active=1).all():
        try:
            out.add(ipaddress.ip_address((r.ipAddress or '').strip()))
        except ValueError:
            pass
    return out


@router.get('/displays')
def displays(user=Depends(require_dm)):
    global _open_on
    st = table_display.status()
    with _open_lock:
        if _open_on == 'local' and not st['open']:
            _open_on = None
        elif _open_on is None and st['open'] and st['url'] == _local_url():
            _open_on = 'local'      # opened here before a restart lost _open_on
        cast = table_cast.current()
        if _open_on and _open_on.startswith(table_cast.PREFIX) and _open_on != cast:
            _open_on = None
        elif _open_on is None and cast:
            _open_on = cast         # cast before a restart lost _open_on
        current = _open_on
    out = [{'id': 'local', 'label': 'This machine'}]
    out += [{'id': ip, 'label': label} for ip, label in _remote_boxes().items()]
    out += table_cast.devices()
    return {'displays': out, 'open_on': current, 'cast': table_cast.discovery_status()}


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
    if not isinstance(body, dict):
        raise ApiError(502, f'{label} gave an unexpected answer.', code='bad_answer')
    if resp.status_code == 403 and body.get('code') == 'unknown_caller':
        raise ApiError(502, f'{label} does not know this ScenePlay yet. Run a device scan on {label} first.',
                       code='unknown_caller')
    if resp.status_code >= 400 or not body.get('ok'):
        text = body.get('error') or body.get('detail') or 'The display refused.'
        raise ApiError(502, f'{label}: {text}', code='display_refused')
    return body


def _act(action, target):
    if target.startswith(table_cast.PREFIX):
        res = table_cast.open_cast(target) if action == 'open' else table_cast.close_cast(target)
        if not res.get('ok'):
            raise ApiError(502, res.get('error') or 'The Chromecast refused.', code='display_refused')
    elif target == 'local':
        if action == 'open':
            res = table_display.open_display(_local_url())
        else:
            res = table_display.close_display()
        if not res.get('ok'):
            raise ApiError(502, res.get('error') or 'The display refused.', code='display_refused')
    else:
        _remote_call(target, action)


def _run(action, data):
    global _open_on
    target = data.get('target')
    if not isinstance(target, str) or not target:
        raise ApiError(400, 'target is required', code='bad_target')
    if action == 'open':
        with _open_lock:
            prev = _open_on
        if prev and prev != target:
            try:
                _act('close', prev)
            except ApiError:
                pass
    _act(action, target)
    with _open_lock:
        if action == 'open':
            _open_on = target
        elif _open_on == target:
            _open_on = None
        current = _open_on
    return {'ok': True, 'open_on': current}


@router.post('/display/open')
def display_open(data: dict = Depends(json_body), user=Depends(require_dm)):
    return _run('open', data)


@router.post('/display/close')
def display_close(data: dict = Depends(json_body), user=Depends(require_dm)):
    return _run('close', data)


@router.post('/display/receive')
def display_receive(request: Request, data: dict = Depends(json_body)):
    """Session-less, called by another ScenePlay box. The address is the caller's
    own, parsed as an IP (never a URL from the body); only port and token are taken.
    Only devices this box knows may call it, and only the opener may close."""
    action, port, token = data.get('action'), data.get('port'), data.get('token')
    if action not in ('open', 'close'):
        raise ApiError(400, 'unknown action', code='bad_action')
    if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
        raise ApiError(400, 'bad token', code='bad_token')
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ApiError(400, 'bad port', code='bad_port')
    try:
        caller = ipaddress.ip_address(request.client.host if request.client else '')
    except ValueError:
        raise ApiError(400, 'bad caller address', code='bad_caller')
    if caller.is_loopback:
        raise ApiError(403, 'forbidden', code='forbidden')
    if caller not in _known_ips():
        raise ApiError(403, 'This ScenePlay does not know that device. Run a device scan here first.',
                       code='unknown_caller')
    if action == 'close':
        cur = table_display.status()
        if not cur['open']:
            return {'ok': True}
        try:
            opener = ipaddress.ip_address(urlsplit(cur['url'] or '').hostname or '')
        except ValueError:
            opener = None
        if opener != caller:
            raise ApiError(403, 'forbidden', code='forbidden')
        return table_display.close_display()
    host = f'[{caller}]' if caller.version == 6 else str(caller)
    return table_display.open_display(f'http://{host}:{port}/ttrpg/table?t={token}')
