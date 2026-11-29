"""Bluetooth Speakers API (/api/v1/bluetooth/*) behind the Utilities card.

Pair a speaker and pick the box's audio output. The work is in
integrations/bluetooth.py (sequences, settings, watcher), ops/btctl.py
(BlueZ) and media/audio_out.py (the sound server); this router only gates
and translates.

Access: status / outputs need a login, every change is DM-only. Writes are
refused on instances started with SP_INTEGRATIONS=0 (make dev, tests) and on
Windows: a dev server must never pair with, or re-route the sound of, the
live box.
"""
from fastapi import APIRouter, Depends

import integrations.bluetooth as bluetooth
from media import audio_out
from ops import btctl
from routers._util import json_body
from security.deps import ApiError, require_dm, require_user

router = APIRouter()


def _need_writes():
    if not bluetooth.writes_allowed():
        raise ApiError(409, 'Bluetooth control is off on this instance.', code='bluetooth_disabled')


def _mac(data):
    mac = btctl.norm_mac(data.get('mac')) if isinstance(data.get('mac'), str) else None
    if not mac:
        raise ApiError(400, 'Pick a speaker first.', code='bad_request')
    return mac


def _done(result):
    ok, err = result
    if not ok:
        if err == bluetooth.BUSY:
            raise ApiError(409, err, code='busy')
        raise ApiError(400, err or 'Bluetooth could not do that.', code='bad_request')
    return {'ok': True}


@router.get('/api/v1/bluetooth/status')
def api_status(user=Depends(require_user)):
    return bluetooth.status()


@router.get('/api/v1/bluetooth/outputs')
def api_outputs(user=Depends(require_user)):
    if not bluetooth.writes_allowed():
        return {'outputs': []}
    try:
        return {'outputs': audio_out.outputs()}
    except Exception:
        return {'outputs': []}


@router.post('/api/v1/bluetooth/power')
def api_power(user=Depends(require_dm)):
    _need_writes()
    return _done(bluetooth.power_on())


@router.post('/api/v1/bluetooth/scan')
def api_scan(user=Depends(require_dm)):
    _need_writes()
    devices, err = bluetooth.scan()
    if devices is None:
        _done((False, err))
    return {'devices': devices}


@router.post('/api/v1/bluetooth/pair')
def api_pair(data: dict = Depends(json_body), user=Depends(require_dm)):
    _need_writes()
    return _done(bluetooth.pair_speaker(_mac(data)))


@router.post('/api/v1/bluetooth/connect')
def api_connect(data: dict = Depends(json_body), user=Depends(require_dm)):
    _need_writes()
    return _done(bluetooth.use_speaker(_mac(data)))


@router.post('/api/v1/bluetooth/disconnect')
def api_disconnect(data: dict = Depends(json_body), user=Depends(require_dm)):
    _need_writes()
    return _done(bluetooth.disconnect(_mac(data)))


@router.post('/api/v1/bluetooth/forget')
def api_forget(data: dict = Depends(json_body), user=Depends(require_dm)):
    _need_writes()
    return _done(bluetooth.forget(_mac(data)))


@router.post('/api/v1/bluetooth/output')
def api_output(data: dict = Depends(json_body), user=Depends(require_dm)):
    _need_writes()
    name = data.get('name')
    if not isinstance(name, str) or not name:
        raise ApiError(400, 'Pick an output first.', code='bad_request')
    return _done(bluetooth.set_output(name))


@router.post('/api/v1/bluetooth/settings')
def api_settings(data: dict = Depends(json_body), user=Depends(require_dm)):
    _need_writes()
    if 'auto_reconnect' in data:
        _done(bluetooth.set_auto_reconnect(data['auto_reconnect']))     # under the lock: no lost update
    return {'auto_reconnect': bluetooth.load_settings()['auto_reconnect']}
