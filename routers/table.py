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
import threading

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse

import core.config as config
from routers._util import json_body
from security.deps import ApiError, require_dm
from sql import appsettingGet, appsettingSet

router = APIRouter(prefix='/ttrpg/table')

NO_STORE = 'no-store, no-cache, must-revalidate, max-age=0'
MODES = ('blank', 'whole', 'rect', 'auto')

_lock = threading.Lock()
_view = None        # in-memory view record; None = read the appsetting on next use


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
    return set_view(map_id, mode, rect, persist=not data.get('follow'))


@router.get('/link')
def view_link(user=Depends(require_dm)):
    return {'path': f'/ttrpg/table?t={table_token()}'}
