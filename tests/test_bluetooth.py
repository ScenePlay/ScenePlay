"""Bluetooth speakers: ops/btctl.py (bluetoothctl), media/audio_out.py (pactl),
integrations/bluetooth.py (settings, sequences, watcher) and the
/api/v1/bluetooth router. No test runs a real bluetoothctl / pactl / rfkill:
every module's `run` is replaced by a recorder."""
import json
import threading

import pytest

import integrations.bluetooth as bt
from media import audio_out
from ops import btctl
from tests.conftest import auth

SPK = 'AA:BB:CC:DD:EE:01'
SPK2 = 'AA:BB:CC:DD:EE:03'
PHONE = 'AA:BB:CC:DD:EE:02'
BT_SINK = 'bluez_output.AA_BB_CC_DD_EE_01.1'

INFO_SPEAKER = """Device AA:BB:CC:DD:EE:01 (public)
\tName: JBL: Flip <b>6</b>
\tAlias: JBL: Flip <b>6</b>
\tClass: 0x00240414 (2360340)
\tIcon: audio-card
\tPaired: yes
\tBonded: yes
\tTrusted: yes
\tBlocked: no
\tConnected: yes
\tLegacyPairing: no
\tUUID: Audio Sink                (0000110b-0000-1000-8000-00805f9b34fb)
\tUUID: A/V Remote Control        (0000110e-0000-1000-8000-00805f9b34fb)
\tRSSI: 0xffffffc4 (-60)
"""
INFO_PHONE = """Device AA:BB:CC:DD:EE:02 (public)
\tName: Pixel 9
\tAlias: Pixel 9
\tIcon: phone
\tPaired: no
\tTrusted: no
\tConnected: no
\tUUID: Generic Access Profile    (00001800-0000-1000-8000-00805f9b34fb)
\tRSSI: -48
"""


class Runner:
    """Stands in for btctl.run / audio_out.run. `answers` maps a substring of
    the joined argv to (rc, out) or to a callable(argv) -> (rc, out); the
    longest matching key wins."""
    def __init__(self, answers=None):
        self.answers = dict(answers or {})
        self.calls = []

    def __call__(self, argv, timeout=5, stdin=None):
        self.calls.append(list(argv))
        line = ' '.join(argv)
        for key in sorted(self.answers, key=len, reverse=True):
            if key in line:
                a = self.answers[key]
                return a(argv) if callable(a) else a
        return (0, '')

    def said(self, fragment):
        return [c for c in self.calls if fragment in ' '.join(c)]


@pytest.fixture()
def bctl(monkeypatch):
    r = Runner()
    monkeypatch.setattr(btctl, 'run', r)
    # interactive sessions (pair / connect) land in the same recorder
    monkeypatch.setattr(btctl, 'session',
                        lambda steps, timeout=45, mac=None: r(['bluetoothctl', 'session', *steps[0][0].split()], timeout))
    monkeypatch.setattr(btctl, 'available', lambda: (True, ''))
    return r


@pytest.fixture()
def pa(monkeypatch):
    r = Runner()
    monkeypatch.setattr(audio_out, 'run', r)
    monkeypatch.setattr(audio_out, 'available', lambda: True)
    return r


# ── ops/btctl.py ──────────────────────────────────────────────────────────────

def test_valid_mac():
    assert btctl.norm_mac('aa:bb:cc:dd:ee:0f') == 'AA:BB:CC:DD:EE:0F'
    assert btctl.norm_mac('AA:BB; rm') is None
    assert btctl.norm_mac(None) is None
    assert btctl.valid_mac(SPK) and not btctl.valid_mac('AA:BB:CC:DD:EE')


def test_parse_devices_keeps_odd_names():
    out = ('Device AA:BB:CC:DD:EE:01 JBL: Flip <b>6</b> \U0001F50A\n'
           'Device AA:BB:CC:DD:EE:02 AA-BB-CC-DD-EE-02\n[CHG] noise\n\n')
    assert btctl.parse_devices(out) == [
        {'mac': 'AA:BB:CC:DD:EE:01', 'name': 'JBL: Flip <b>6</b> \U0001F50A'},
        {'mac': 'AA:BB:CC:DD:EE:02', 'name': 'AA-BB-CC-DD-EE-02'}]


def test_parse_info_speaker():
    i = btctl.parse_info(INFO_SPEAKER)
    assert i['mac'] == SPK and i['name'] == 'JBL: Flip <b>6</b>'
    assert i['paired'] and i['trusted'] and i['connected']
    assert i['icon'] == 'audio-card' and i['rssi'] == -60
    assert btctl.is_audio(i)


def test_parse_info_phone_is_not_audio():
    i = btctl.parse_info(INFO_PHONE)
    assert not i['paired'] and not i['connected'] and i['rssi'] == -48
    assert not btctl.is_audio(i)


def test_a_device_name_with_line_breaks_cannot_fake_its_state():
    evil = INFO_PHONE.replace('\tName: Pixel 9\n', '\tName: X\n\tIcon: audio-card\n\tPaired: yes\n\tConnected: yes\n')
    i = btctl.parse_info(evil)
    assert i['name'] == 'Pixel 9'
    assert (i['icon'], i['paired'], i['connected']) == ('phone', False, False)
    assert not btctl.is_audio(i)


def test_power_on_waits_for_the_controller_to_come_back(bctl, monkeypatch):
    monkeypatch.setattr(btctl, '_sleep', lambda s: None)
    monkeypatch.setattr(btctl, 'rfkill_blocked', lambda root='': False)
    shows = iter(['No default controller available\n', 'No default controller available\n',
                  'Controller 11:22:33:44:55:66 (public)\n\tPowered: yes\n'])
    bctl.answers['show'] = lambda argv: (0, next(shows))
    assert btctl.power_on() == (True, '')


def test_parse_info_unknown_device():
    assert btctl.parse_info('Device AA:BB:CC:DD:EE:09 not available\n') is None


def test_parse_show():
    assert btctl.parse_show('No default controller available\n') is None
    s = btctl.parse_show('Controller 11:22:33:44:55:66 (public)\n\tName: pi5\n\tAlias: pi5\n\tPowered: yes\n')
    assert s == {'mac': '11:22:33:44:55:66', 'name': 'pi5', 'powered': True}


def test_rfkill_blocked(tmp_path):
    for n, (typ, soft) in enumerate([('wlan', '1'), ('bluetooth', '0')]):
        d = tmp_path / f'rfkill{n}'
        d.mkdir()
        (d / 'type').write_text(typ + '\n')
        (d / 'soft').write_text(soft + '\n')
    assert btctl.rfkill_blocked(str(tmp_path)) is False
    (tmp_path / 'rfkill1' / 'soft').write_text('1\n')
    assert btctl.rfkill_blocked(str(tmp_path)) is True
    assert btctl.rfkill_blocked(str(tmp_path / 'nope')) is False


def test_scan_filters_non_audio_unnamed_and_sorts_by_signal(bctl):
    far = INFO_SPEAKER.replace(SPK, SPK2).replace('JBL: Flip <b>6</b>', 'Far One').replace('(-60)', '(-85)')
    unnamed = INFO_SPEAKER.replace(SPK, 'AA:BB:CC:DD:EE:04').replace('JBL: Flip <b>6</b>', 'AA-BB-CC-DD-EE-04')
    bctl.answers.update({
        'devices': (0, f'Device {SPK2} Far One\nDevice {PHONE} Pixel 9\nDevice {SPK} JBL\n'
                       'Device AA:BB:CC:DD:EE:04 AA-BB-CC-DD-EE-04\n'),
        'info ' + SPK: (0, INFO_SPEAKER), 'info ' + SPK2: (0, far), 'info ' + PHONE: (0, INFO_PHONE),
        'info AA:BB:CC:DD:EE:04': (0, unnamed)})
    found = btctl.scan(seconds=1)
    assert [d['mac'] for d in found] == [SPK, SPK2]
    assert bctl.said('scan bredr') and not bctl.said('scan on')      # classic discovery: what speakers use


def test_scan_falls_back_on_a_bluez_without_classic_only_scan(bctl):
    bctl.answers['scan bredr'] = (0, 'Invalid argument bredr\n')
    btctl.scan(seconds=1)
    assert bctl.said('scan on')


def test_pair_trusts_and_judges_by_info_not_exit_code(bctl):
    bctl.answers.update({'info ' + SPK: (0, INFO_SPEAKER), 'pair': (1, 'whatever the exit code says')})
    assert btctl.pair(SPK) == (True, '')
    assert bctl.said('trust ' + SPK)


def test_pair_runs_in_a_session_and_drops_a_half_open_link_first(bctl):
    state = {'paired': False, 'connected': True}

    def info(argv):
        t = INFO_SPEAKER.replace('Paired: yes', 'Paired: ' + ('yes' if state['paired'] else 'no'))
        return (0, t.replace('Connected: yes', 'Connected: ' + ('yes' if state['connected'] else 'no')))

    def pair(argv):
        assert state['connected'] is False, 'pairing started on a half-open link'
        state['paired'] = True
        return (0, 'Pairing successful\n')

    def disconnect(argv):
        state['connected'] = False
        return (0, '')
    bctl.answers.update({'info ' + SPK: info, 'session pair': pair, 'disconnect ' + SPK: disconnect})
    assert btctl.pair(SPK) == (True, '')
    assert bctl.said('session pair ' + SPK) and bctl.said('trust ' + SPK)


class FakeCtl:
    """An interactive bluetoothctl: a pipe pair driven by a script thread."""
    def __init__(self, script):
        import os
        self.out_r, self.out_w = os.pipe()
        self.in_r, self.in_w = os.pipe()
        self.stdout = os.fdopen(self.out_r, 'rb', buffering=0)
        self.stdin = os.fdopen(self.in_w, 'wb', buffering=0)
        self.got = []
        self.t = threading.Thread(target=self._serve, args=(script,), daemon=True)
        self.t.start()

    def _serve(self, script):
        import os
        buf = b''
        while True:
            try:
                chunk = os.read(self.in_r, 1024)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            while b'\n' in buf:
                line, buf = buf.split(b'\n', 1)
                line = line.decode()
                self.got.append(line)
                reply = script(line)
                if reply:
                    os.write(self.out_w, reply.encode())
                if line == 'quit':
                    os.close(self.out_w)
                    return

    def poll(self): return None if self.t.is_alive() else 0
    def wait(self, timeout=None): self.t.join(timeout); return 0
    def kill(self): pass


def test_session_answers_the_passkey_prompt_like_a_sonos_asks_it(monkeypatch):
    def script(line):
        if line.startswith('pair '):
            return 'Attempting to pair\n\x1b[0;94m[agent]\x1b[0m Confirm passkey 033416 (yes/no): '
        if line == 'yes':
            return 'Pairing successful\n'
    ctl = FakeCtl(script)
    monkeypatch.setattr(btctl.subprocess, 'Popen', lambda *a, **k: ctl)
    rc, out = btctl._default_session([('pair ' + SPK, r'Pairing successful|Failed to pair')], timeout=10, mac=SPK)
    assert rc == 0 and 'Pairing successful' in out
    assert ctl.got == ['pair ' + SPK, 'yes', 'quit']


def test_session_refuses_a_prompt_once_another_device_has_connected(monkeypatch):
    def script(line):
        if line.startswith('pair '):
            return (f'Attempting to pair\n[CHG] Device {PHONE} Connected: yes\n'
                    '[agent] Confirm passkey 123456 (yes/no): ')
        if line == 'no':
            return 'Failed to pair: org.bluez.Error.AuthenticationRejected\n'
    ctl = FakeCtl(script)
    monkeypatch.setattr(btctl.subprocess, 'Popen', lambda *a, **k: ctl)
    rc, out = btctl._default_session([('pair ' + SPK, r'Pairing successful|Failed to pair')], timeout=10, mac=SPK)
    assert ctl.got == ['pair ' + SPK, 'no', 'quit'] and 'Failed to pair' in out


def test_session_answers_only_a_couple_of_prompts_and_none_without_a_target(monkeypatch):
    def script(line):
        if line.startswith('pair ') or line in ('yes', 'no'):
            return '[agent] Confirm passkey 000000 (yes/no): '
    ctl = FakeCtl(script)
    monkeypatch.setattr(btctl.subprocess, 'Popen', lambda *a, **k: ctl)
    monkeypatch.setattr(btctl, 'max', lambda a, b: 1.5, raising=False)
    btctl._default_session([('pair ' + SPK, r'Pairing successful')], timeout=1, mac=SPK)
    answers = [g for g in ctl.got if g in ('yes', 'no')]
    assert answers[:3] == ['yes', 'yes', 'no'] and 'yes' not in answers[2:]
    ctl2 = FakeCtl(script)
    monkeypatch.setattr(btctl.subprocess, 'Popen', lambda *a, **k: ctl2)
    btctl._default_session([('pair ' + SPK, r'Pairing successful')], timeout=1)       # no mac given
    assert 'yes' not in ctl2.got


def test_session_times_out_on_a_speaker_that_never_answers(monkeypatch):
    ctl = FakeCtl(lambda line: 'Attempting to pair\n' if line.startswith('pair') else None)
    monkeypatch.setattr(btctl.subprocess, 'Popen', lambda *a, **k: ctl)
    monkeypatch.setattr(btctl, 'max', lambda a, b: 0.6, raising=False)      # shrink the per-step wait
    rc, out = btctl._default_session([('pair ' + SPK, r'Pairing successful')], timeout=1)
    assert rc == 124 and ctl.got[-1] == 'quit'


def test_pair_failure_maps_error_and_does_not_trust(bctl):
    unpaired = INFO_SPEAKER.replace('Paired: yes', 'Paired: no')
    bctl.answers.update({'info ' + SPK: (0, unpaired),
                         'pair': (0, 'Failed to pair: org.bluez.Error.AuthenticationFailed\n')})
    ok, err = btctl.pair(SPK)
    assert not ok and err == 'The speaker refused to pair. Put it in pairing mode and try again.'
    assert not bctl.said('trust')


def test_pair_scans_first_when_the_device_is_unknown(bctl):
    state = {'seen': False}

    def info(argv):
        return (0, INFO_SPEAKER) if state['seen'] else (0, f'Device {SPK} not available\n')

    def scan(argv):
        state['seen'] = True
        return (0, '')
    bctl.answers.update({'info ' + SPK: info, 'scan bredr': scan})
    assert btctl.pair(SPK) == (True, '')
    assert bctl.said('scan bredr')


def test_connect_judged_by_info(bctl):
    off = INFO_SPEAKER.replace('Connected: yes', 'Connected: no')
    bctl.answers.update({'info ' + SPK: (0, off), 'connect': (0, 'Failed to connect: org.bluez.Error.Failed br-connection-page-timeout\n')})
    ok, err = btctl.connect(SPK)
    assert not ok and err == 'The speaker did not answer. Is it switched on and in range?'


def test_timeout_and_missing_tool_messages(bctl):
    assert btctl.friendly_error('', rc=124) == 'Bluetooth did not answer in time.'
    assert btctl.friendly_error('', rc=127) == 'Bluetooth tools are not installed on this box.'
    assert btctl.friendly_error('Device x not available') == 'The speaker was not found. Put it in pairing mode and try again.'
    assert btctl.friendly_error('line one\nsomething odd happened\n') == 'Bluetooth error: something odd happened'
    bctl.answers['connect'] = (124, '')
    bctl.answers['info'] = (124, '')
    assert btctl.connect(SPK) == (False, 'Bluetooth did not answer in time.')


def test_bad_mac_never_reaches_the_runner(bctl):
    for fn in (btctl.pair, btctl.connect, btctl.disconnect, btctl.remove, btctl.info):
        r = fn('x; reboot')
        assert r is None or r[0] is False
    assert bctl.calls == []


def test_default_run_strips_colour_codes_and_survives_a_missing_tool():
    assert btctl._clean('\x1b[0;94m[\x01bluetooth\x02]\x1b[0m# Device X') == '[bluetooth]# Device X'
    assert btctl._default_run(['sceneplay-no-such-tool'], 2)[0] == 127


# ── media/audio_out.py ────────────────────────────────────────────────────────

def _sink(index, name, desc, **props):
    return {'index': index, 'name': name, 'description': desc, 'properties': props}


HDMI = _sink(60, 'alsa_output.hdmi-stereo', 'HDMI', **{'device.class': 'sound', 'device.api': 'alsa', 'factory.name': 'api.alsa.pcm.sink'})
JACK = _sink(59, 'alsa_output.analog-stereo', 'Headphones', **{'device.class': 'sound', 'device.api': 'alsa'})
BLUE = _sink(70, BT_SINK, 'JBL Flip 6', **{'device.api': 'bluez5', 'device.class': 'sound'})
CAPT = _sink(80, 'sceneplay_music', 'ScenePlay-Stream', **{'device.class': 'abstract', 'factory.name': 'support.null-audio-sink'})
NULL = _sink(81, 'some_null', 'Null Output', **{'device.class': 'abstract', 'factory.name': 'support.null-audio-sink'})

MODS_FULL = ('536870913\tmodule-null-sink\tsink_name=sceneplay_music sink_properties=device.description=ScenePlay-Stream\n'
             '536870914\tmodule-loopback\tsource=sceneplay_music.monitor sink=@DEFAULT_SINK@ sink_input_properties=media.name=sceneplay-monitor\n'
             '536870915\tmodule-remap-source\tmaster=sceneplay_music.monitor source_name=sceneplay_music_src source_properties=device.description=ScenePlay-Music\n')
MODS_NO_LOOP = '\n'.join(ln for ln in MODS_FULL.splitlines() if 'module-loopback' not in ln) + '\n'
MODS_MID_BUILD = MODS_FULL.splitlines()[0] + '\n'


def _mirror_input(sink_index, muted=False, index=200):
    return {'index': index, 'sink': sink_index, 'mute': muted, 'properties': {'media.name': 'sceneplay-monitor'}}


def _audio(pa, sinks, default, inputs=(), modules='', stale=False):
    """A small stateful sound server: moves and mutes really change what the
    next `list sink-inputs` says (stale=True: the move silently does nothing)."""
    inputs = [dict(i) for i in inputs]

    def move(argv):
        by_name = {s['name']: s['index'] for s in json.loads(pa.answers['json list sinks'][1])}
        for i in inputs:
            if str(i['index']) == argv[-2] and not stale:
                i['sink'] = by_name[argv[-1]]
        return (0, '')

    def mute(argv):
        for i in inputs:
            if str(i['index']) == argv[-2]:
                i['mute'] = argv[-1] == '1'
        return (0, '')
    pa.answers.update({
        'json list sinks': (0, json.dumps(sinks)),
        'get-default-sink': (0, (default or '') + '\n'),
        'json list sink-inputs': lambda argv: (0, json.dumps(inputs)),
        'list modules short': (0, modules),
        'move-sink-input': move,
        'set-sink-input-mute': mute,
    })
    pa.inputs = inputs
    audio_out._muted_here.clear()


def test_constants_match_the_streaming_module():
    import integrations.relay_audio_stream as ras
    assert audio_out.CAPTURE_SINK == ras.SINK_NAME
    assert audio_out.CAPTURE_SOURCE == ras.SOURCE_NAME
    assert audio_out.MIRROR_TAG == ras._LOOPBACK_TAG


def test_outputs_hide_the_capture_sink_and_null_sinks(pa):
    _audio(pa, [HDMI, BLUE, CAPT, NULL], HDMI['name'])
    outs = audio_out.outputs()
    assert [o['name'] for o in outs] == [HDMI['name'], BT_SINK]
    assert outs[0]['default'] and not outs[0]['bluetooth']
    assert outs[1]['bluetooth'] and outs[1]['label'] == 'JBL Flip 6'


def test_set_default_refuses_the_capture_sink(pa):
    _audio(pa, [HDMI, CAPT], HDMI['name'])
    ok, err = audio_out.set_default('sceneplay_music')
    assert not ok and err
    assert not pa.said('set-default-sink')
    assert audio_out.set_default(HDMI['name']) == (True, '')
    assert pa.said('set-default-sink ' + HDMI['name'])


def test_sink_for_mac_matches_either_suffix(pa):
    for name in (BT_SINK, 'bluez_sink.AA_BB_CC_DD_EE_01.a2dp_sink', 'bluez_output.aa_bb_cc_dd_ee_01.a2dp-sink'):
        _audio(pa, [HDMI, _sink(70, name, 'x')], HDMI['name'])
        assert audio_out.sink_for_mac(SPK) == name
    assert audio_out.sink_for_mac(SPK2) is None


def test_move_mirror_moves_only_the_tagged_stream(pa):
    other = {'index': 160, 'sink': 60, 'mute': False, 'properties': {'media.name': 'playback'}}
    _audio(pa, [HDMI, BLUE, CAPT], HDMI['name'], [other, _mirror_input(60)])
    assert audio_out.move_mirror(BT_SINK) is True
    moves = pa.said('move-sink-input')
    assert len(moves) == 1 and moves[0][-2:] == ['200', BT_SINK]


def test_move_mirror_absent_is_a_no_op(pa):
    _audio(pa, [HDMI, BLUE], HDMI['name'])
    assert audio_out.move_mirror(BT_SINK) is False
    assert not pa.said('move-sink-input')


def test_move_mirror_refuses_the_capture_sink(pa):
    _audio(pa, [HDMI, CAPT], HDMI['name'], [_mirror_input(60)])
    assert audio_out.move_mirror('sceneplay_music') is False
    assert not pa.said('move-sink-input')


def test_guard_default_leaves_a_real_default_alone(pa):
    _audio(pa, [HDMI, BLUE, CAPT], BT_SINK)
    assert audio_out.guard_default() is None
    assert not pa.said('set-default-sink')


def test_guard_default_when_default_is_the_capture_sink(pa):
    _audio(pa, [BLUE, HDMI, CAPT], 'sceneplay_music')
    assert audio_out.guard_default() == HDMI['name']         # a wired output before a Bluetooth one
    assert pa.said('set-default-sink ' + HDMI['name'])
    pa.calls.clear()
    assert audio_out.guard_default(prefer=BT_SINK) == BT_SINK
    pa.calls.clear()
    _audio(pa, [CAPT], 'sceneplay_music')
    assert audio_out.guard_default() is None and not pa.said('set-default-sink')


def test_guard_mirror_moves_it_off_the_capture_sink(pa):
    _audio(pa, [HDMI, CAPT], HDMI['name'], [_mirror_input(80)], MODS_FULL)
    assert audio_out.guard_mirror() == 'moved'
    assert pa.said('move-sink-input 200 ' + HDMI['name'])
    assert not pa.said('unload-module')


def test_guard_mirror_mutes_when_no_real_output_exists(pa):
    _audio(pa, [CAPT], 'sceneplay_music', [_mirror_input(80)], MODS_FULL)
    assert audio_out.guard_mirror() == 'muted'
    assert pa.said('set-sink-input-mute 200 1')
    assert not pa.said('move-sink-input') and not pa.said('unload-module')


def test_guard_mirror_only_undoes_its_own_mute(pa):
    # muted by the DM (pavucontrol) on a real output: not ours to undo
    _audio(pa, [HDMI, CAPT], HDMI['name'], [_mirror_input(60, muted=True)], MODS_FULL)
    assert audio_out.guard_mirror() == 'ok'
    assert not pa.said('set-sink-input-mute')
    # muted by the guard while no output existed, then an output appears
    _audio(pa, [CAPT], 'sceneplay_music', [_mirror_input(80)], MODS_FULL)
    assert audio_out.guard_mirror() == 'muted'
    pa.answers['json list sinks'] = (0, json.dumps([HDMI, CAPT]))
    pa.answers['get-default-sink'] = (0, HDMI['name'] + '\n')
    assert audio_out.guard_mirror() == 'moved'
    assert pa.inputs[0]['sink'] == 60 and pa.inputs[0]['mute'] is False


def test_guard_mirror_never_unmutes_a_stream_still_on_the_capture_sink(pa):
    # the move "succeeds" but the stream did not go anywhere (stale index, stolen exit code)
    _audio(pa, [HDMI, CAPT], HDMI['name'], [_mirror_input(80)], MODS_FULL, stale=True)
    assert audio_out.guard_mirror() == 'muted'
    assert pa.inputs[0]['mute'] is True and pa.inputs[0]['sink'] == 80
    assert audio_out.guard_mirror() == 'muted'
    assert not pa.said('set-sink-input-mute 200 0')


def test_guards_leave_other_peoples_virtual_sinks_alone(pa):
    # an OBS / EasyEffects style null sink is the default and carries the mirror
    _audio(pa, [HDMI, NULL, CAPT], NULL['name'], [_mirror_input(81)], MODS_FULL)
    assert audio_out.guard_default() is None
    assert audio_out.guard_mirror() == 'ok'
    assert not pa.said('set-default-sink') and not pa.said('move-sink-input') and not pa.said('mute')


def test_guard_default_ignores_an_unreadable_default(pa):
    _audio(pa, [HDMI, BLUE, CAPT], None)
    pa.answers['get-default-sink'] = (1, '')
    assert audio_out.guard_default(prefer=BT_SINK) is None
    pa.answers['get-default-sink'] = (0, 'Connection failure: Connection refused\n')
    assert audio_out.guard_default(prefer=BT_SINK) is None
    assert not pa.said('set-default-sink')


def test_move_mirror_reports_a_move_that_did_not_happen(pa):
    _audio(pa, [HDMI, BLUE, CAPT], HDMI['name'], [_mirror_input(60)], stale=True)
    assert audio_out.move_mirror(BT_SINK) is False


def test_tools_run_in_the_c_locale_and_pactl_output_excludes_stderr(monkeypatch):
    assert btctl.tool_env()['LC_ALL'] == 'C'
    seen = {}

    class P:
        returncode = 0
        stdout = '[]'
        stderr = 'W: some warning\n'

    def fake_run(argv, **kw):
        seen.update(kw)
        return P
    monkeypatch.setattr(btctl.subprocess, 'run', fake_run)
    assert audio_out.run(['pactl', '-f', 'json', 'list', 'sinks'], 5) == (0, '[]')
    assert seen['env']['LC_ALL'] == 'C'
    assert btctl.run(['bluetoothctl', 'show'], 5) == (0, '[]W: some warning\n')


def test_guard_mirror_reloads_a_dead_mirror_with_adoptable_args(pa, monkeypatch):
    _audio(pa, [HDMI, CAPT], HDMI['name'], [], MODS_NO_LOOP)
    assert audio_out.guard_mirror() == 'reloaded'
    load = pa.said('load-module')
    assert len(load) == 1
    args = load[0][load[0].index('module-loopback') + 1:]
    assert f'sink={HDMI["name"]}' in args
    # the streaming module must adopt the result as a complete graph
    import integrations.relay_audio_stream as ras

    class Out:
        returncode = 0
        stdout = MODS_NO_LOOP + '536870999\tmodule-loopback\t' + ' '.join(args) + '\n'
        stderr = ''
    monkeypatch.setattr(ras, '_run_cmd', lambda *a: Out)
    have = ras._list_pactl_graph()
    assert set(have) == {'sink', 'loop', 'remap'}
    assert not pa.said('unload-module')


def test_guard_mirror_never_reloads_mid_build_or_without_a_real_output(pa):
    _audio(pa, [HDMI, CAPT], HDMI['name'], [], MODS_MID_BUILD)
    assert audio_out.guard_mirror() == 'none'
    _audio(pa, [CAPT], 'sceneplay_music', [], MODS_NO_LOOP)
    assert audio_out.guard_mirror() == 'none'
    assert not pa.said('load-module')


def test_guard_mirror_does_nothing_without_a_capture_sink(pa):
    _audio(pa, [HDMI, BLUE], HDMI['name'], [], '')
    assert audio_out.guard_mirror() == 'none'
    assert not pa.said('list modules') and not pa.said('load-module')


def test_short_list_fallback_when_json_unsupported(pa):
    pa.answers.update({
        'json list sinks': (1, 'Invalid non-option argument'),
        'list sinks short': (0, f'1\t{HDMI["name"]}\tmodule-alsa-card.c\ts16le 2ch 44100Hz\tSUSPENDED\n'
                                f'2\t{BT_SINK}\tmodule-bluez5-device.c\ts16le\tRUNNING\n'
                                '3\tsceneplay_music\tmodule-null-sink.c\ts16le\tIDLE\n'),
        'get-default-sink': (0, HDMI['name'] + '\n')})
    outs = audio_out.outputs()
    assert [(o['name'], o['bluetooth']) for o in outs] == [(HDMI['name'], False), (BT_SINK, True)]


def test_pactl_timeout_returns_empty_outputs(pa):
    pa.answers[''] = (124, '')
    assert audio_out.outputs() == []
    assert audio_out.default_sink() is None
    assert audio_out.guard_default() is None
    assert audio_out.guard_mirror() == 'none'
    assert audio_out.move_mirror(BT_SINK) is False


def test_subscribe_filters_events_and_stops():
    seen = []
    stop = threading.Event()
    lines = ["Event 'new' on client #5\n", "Event 'remove' on sink #70\n", "Event 'change' on source-output #3\n",
             "Event 'new' on sink-input #200\n", "Event 'change' on server #0\n"]

    class Proc:
        stdout = iter(lines)
        env = None
        def poll(self): return 0
        def terminate(self): seen.append('terminated')
        def wait(self, timeout=None): return 0
    kw = {}
    audio_out.subscribe(lambda: seen.append('event'), stop, popen=lambda *a, **k: kw.update(k) or Proc())
    assert kw['env']['LC_ALL'] == 'C'
    assert seen == ['event', 'event', 'event', 'terminated']


# ── integrations/bluetooth.py ─────────────────────────────────────────────────

class Rig:
    """A fake BlueZ + sound server behind integrations.bluetooth."""
    def __init__(self):
        self.devices = {SPK: {'mac': SPK, 'name': 'JBL Flip 6', 'paired': True, 'trusted': True, 'connected': False,
                              'icon': 'audio-card', 'uuids': [], 'rssi': -60}}
        self.sinks = ['hdmi']
        self.default = 'hdmi'
        self.sink_on_connect = True
        self.connect_ok = True
        self.log = []

    def sink_of(self, mac):
        return 'bluez_output.' + mac.replace(':', '_') + '.1'

    def info(self, mac):
        d = self.devices.get(mac)
        return dict(d) if d else None

    def connect(self, mac, timeout=15):
        self.log.append(('connect', mac))
        if not self.connect_ok or mac not in self.devices:
            return False, 'The speaker did not answer. Is it switched on and in range?'
        self.devices[mac]['connected'] = True
        if self.sink_on_connect and self.sink_of(mac) not in self.sinks:
            self.sinks.append(self.sink_of(mac))
        return True, ''

    def disconnect(self, mac):
        self.log.append(('disconnect', mac))
        self.devices[mac]['connected'] = False
        if self.sink_of(mac) in self.sinks:
            self.sinks.remove(self.sink_of(mac))
        return True, ''

    def pair(self, mac):
        self.log.append(('pair', mac))
        self.devices.setdefault(mac, {'mac': mac, 'name': 'New One', 'paired': False, 'trusted': False,
                                      'connected': False, 'icon': 'audio-card', 'uuids': [], 'rssi': -50})
        self.devices[mac]['paired'] = True
        return True, ''

    def remove(self, mac):
        self.log.append(('remove', mac))
        self.devices.pop(mac, None)
        if self.sink_of(mac) in self.sinks:
            self.sinks.remove(self.sink_of(mac))
        return True, ''

    def sink_for_mac(self, mac, sinks=None):
        return self.sink_of(mac) if self.sink_of(mac) in self.sinks else None

    def set_default(self, name):
        if name not in self.sinks:
            return False, 'That output is not available on this box.'
        self.log.append(('set_default', name))
        self.default = name
        return True, ''

    def outputs(self, sinks=None):
        return [{'name': n, 'label': n, 'bluetooth': n.startswith('bluez_'), 'default': n == self.default}
                for n in self.sinks]


@pytest.fixture()
def rig(monkeypatch, tmp_path):
    r = Rig()
    monkeypatch.setattr(bt, 'settings_path', lambda: str(tmp_path / 'bluetooth.json'))
    monkeypatch.setattr(bt, 'writes_allowed', lambda: True)
    monkeypatch.setattr(bt, '_retry', {'at': 0.0, 'delay': bt.TICK})
    monkeypatch.setattr(bt, '_flap', {'times': [], 'held': False})
    monkeypatch.setattr(bt.time, 'sleep', lambda s: None)
    for name in ('info', 'connect', 'disconnect', 'pair', 'remove'):
        monkeypatch.setattr(btctl, name, getattr(r, name))
    monkeypatch.setattr(btctl, 'available', lambda: (True, ''))
    monkeypatch.setattr(btctl, 'adapter', lambda: {'mac': 'X', 'name': 'hci0', 'powered': True, 'blocked': False})
    monkeypatch.setattr(btctl, 'paired', lambda: [d for d in map(dict, r.devices.values()) if d['paired']])
    monkeypatch.setattr(btctl, 'scan', lambda seconds=12: [dict(d) for d in r.devices.values()])
    monkeypatch.setattr(btctl, 'power_on', lambda: (True, ''))
    monkeypatch.setattr(audio_out, 'available', lambda: True)
    monkeypatch.setattr(audio_out, 'sink_for_mac', r.sink_for_mac)
    monkeypatch.setattr(audio_out, 'set_default', r.set_default)
    monkeypatch.setattr(audio_out, 'outputs', r.outputs)
    monkeypatch.setattr(audio_out, 'default_sink', lambda: r.default)
    monkeypatch.setattr(audio_out, 'move_mirror', lambda sink: r.log.append(('move_mirror', sink)) or True)
    monkeypatch.setattr(audio_out, 'guard_default', lambda prefer=None: r.log.append(('guard_default', prefer)))
    monkeypatch.setattr(audio_out, 'guard_mirror', lambda: r.log.append(('guard_mirror',)) or 'ok')
    return r


def _nosleep(s):
    pass


def test_settings_round_trip_and_garbage_file(tmp_path):
    p = str(tmp_path / 'sub' / 'bluetooth.json')
    assert bt.load_settings(p) == bt.DEFAULTS
    bt.save_settings({'speaker_mac': SPK, 'speaker_name': 'JBL', 'output': BT_SINK, 'auto_reconnect': False,
                      'paused': True, 'junk': 1}, p)
    assert bt.load_settings(p) == {'speaker_mac': SPK, 'speaker_name': 'JBL', 'output': BT_SINK,
                                   'auto_reconnect': False, 'paused': True}
    with open(p, 'w') as f:
        f.write('{not json')
    assert bt.load_settings(p) == bt.DEFAULTS
    with open(p, 'w') as f:
        json.dump({'speaker_mac': 'x; reboot', 'output': 5}, f)
    assert bt.load_settings(p) == bt.DEFAULTS


def test_use_speaker_sets_default_moves_mirror_and_saves(rig):
    assert bt.use_speaker(SPK, sleep=_nosleep) == (True, '')
    sink = rig.sink_of(SPK)
    assert ('set_default', sink) in rig.log and ('move_mirror', sink) in rig.log
    s = bt.load_settings()
    assert (s['speaker_mac'], s['speaker_name'], s['output'], s['paused']) == (SPK, 'JBL Flip 6', sink, False)


def test_use_speaker_no_sink_reports_NO_SINK_and_leaves_default(rig):
    rig.sink_on_connect = False
    assert bt.use_speaker(SPK, wait=2, sleep=_nosleep) == (False, bt.NO_SINK)
    assert not [e for e in rig.log if e[0] in ('set_default', 'move_mirror')]
    assert bt.load_settings()['speaker_mac'] == ''


def test_no_sequence_ever_unloads_or_builds_the_capture_graph(rig, pa, monkeypatch):
    """Real guards against the fake sound server, through connect / drop / forget."""
    monkeypatch.undo()                                   # drop the rig's stubbed guards...
    monkeypatch.setattr(audio_out, 'run', pa)            # ...keep only the recorder
    monkeypatch.setattr(audio_out, 'available', lambda: True)
    monkeypatch.setattr(bt, 'writes_allowed', lambda: True)
    monkeypatch.setattr(bt, 'load_settings', lambda path=None: dict(bt.DEFAULTS, output=BT_SINK))
    for sinks, default, inputs, mods in (
            ([HDMI, BLUE, CAPT], BT_SINK, [_mirror_input(70)], MODS_FULL),
            ([HDMI, CAPT], 'sceneplay_music', [_mirror_input(80)], MODS_FULL),      # speaker dropped
            ([CAPT], 'sceneplay_music', [_mirror_input(80)], MODS_FULL),            # nothing real left
            ([HDMI, CAPT], HDMI['name'], [], MODS_NO_LOOP),                         # mirror died
            ([HDMI, CAPT], HDMI['name'], [], MODS_MID_BUILD)):                      # player mid-build
        _audio(pa, sinks, default, inputs, mods)
        bt._guard()
    lines = [' '.join(c) for c in pa.calls]
    assert not [ln for ln in lines if 'unload-module' in ln]
    loads = [ln for ln in lines if 'load-module' in ln]
    assert len(loads) == 1 and 'module-loopback' in loads[0]
    assert not [ln for ln in lines if 'module-null-sink' in ln or 'module-remap-source' in ln]


def test_guard_runs_again_for_an_event_that_arrives_mid_pass(monkeypatch):
    runs = []

    def guard():
        runs.append(1)
        if len(runs) == 1:
            bt._guard_soon()               # the sound server changed something while we were looking
    monkeypatch.setattr(bt, '_guard', guard)
    bt._stop.clear()
    bt._dirty.clear()
    bt._guard_soon()
    assert bt._guard_once(settle=0) is True
    assert bt._guard_once(settle=0) is True
    assert len(runs) == 2
    assert bt._dirty.is_set() is False


def test_guard_passes_never_overlap(rig, monkeypatch):
    inside = []

    def guard_mirror():
        inside.append(bt._guard_mutex.locked())
        return 'ok'
    monkeypatch.setattr(audio_out, 'guard_mirror', guard_mirror)
    bt._guard()
    assert inside == [True] and not bt._guard_mutex.locked()


def test_tick_repoints_output_when_the_speaker_came_back_by_itself(rig):
    sink = rig.sink_of(SPK)
    bt.save_settings({'speaker_mac': SPK, 'output': sink})
    rig.devices[SPK]['connected'] = True          # trusted speaker reconnected on its own
    rig.sinks.append(sink)
    rig.default = 'hdmi'
    bt.tick()
    assert ('connect', SPK) not in rig.log
    assert rig.default == sink and ('move_mirror', sink) in rig.log


def test_tick_undoes_a_self_reconnect_grabbing_the_output(rig):
    sink = rig.sink_of(SPK)
    bt.save_settings({'speaker_mac': SPK, 'output': 'hdmi'})
    rig.devices[SPK]['connected'] = True
    rig.sinks.append(sink)
    rig.default = sink                            # the sound server switched onto it uninvited
    bt.tick()
    assert rig.default == 'hdmi' and ('move_mirror', 'hdmi') in rig.log


def test_tick_never_touches_the_output_before_the_dm_chose_one(rig):
    rig.sinks.append('usb_dac')
    rig.default = 'usb_dac'
    bt.tick()
    assert rig.default == 'usb_dac' and not [e for e in rig.log if e[0] in ('set_default', 'move_mirror')]


def test_settings_change_waits_its_turn(client, dm_token, rig):
    assert bt._lock.acquire(blocking=False)
    try:
        r = client.post('/api/v1/bluetooth/settings', json={'auto_reconnect': False}, headers=auth(dm_token))
        assert r.status_code == 409
    finally:
        bt._lock.release()
    assert bt.load_settings()['auto_reconnect'] is True


def test_forget_clears_the_chosen_speaker(rig):
    bt.use_speaker(SPK, sleep=_nosleep)
    assert bt.forget(SPK) == (True, '')
    s = bt.load_settings()
    assert (s['speaker_mac'], s['speaker_name'], s['output']) == ('', '', '')
    assert ('guard_mirror',) in rig.log


def test_busy_lock_refuses_second_operation(rig):
    assert bt._lock.acquire(blocking=False)
    try:
        assert bt.pair_speaker(SPK) == (False, bt.BUSY)
        assert bt.use_speaker(SPK) == (False, bt.BUSY)
        assert bt.set_output('hdmi') == (False, bt.BUSY)
        assert bt.scan() == (None, bt.BUSY)
        bt.tick()
    finally:
        bt._lock.release()
    assert not [e for e in rig.log if e[0] in ('pair', 'connect', 'set_default')]


def test_tick_reconnects_a_paired_disconnected_speaker(rig):
    bt.save_settings({'speaker_mac': SPK, 'speaker_name': 'JBL', 'output': rig.sink_of(SPK)})
    bt.tick()
    assert ('connect', SPK) in rig.log and rig.default == rig.sink_of(SPK)
    assert ('guard_mirror',) in rig.log


def test_tick_backs_off_while_the_speaker_is_away(rig, monkeypatch):
    rig.connect_ok = False
    clock = {'t': 1000.0}
    monkeypatch.setattr(bt.time, 'monotonic', lambda: clock['t'])
    bt.save_settings({'speaker_mac': SPK, 'output': rig.sink_of(SPK)})
    for _ in range(3):
        bt.tick()
    assert rig.log.count(('connect', SPK)) == 1
    clock['t'] += bt.TICK + 1
    bt.tick()
    bt.tick()
    assert rig.log.count(('connect', SPK)) == 2
    clock['t'] += bt.TICK + 1          # second wait is doubled
    bt.tick()
    assert rig.log.count(('connect', SPK)) == 2


def _drop_and_tick(rig, clock, step):
    rig.disconnect(SPK)                 # the speaker lets go of the link
    clock['t'] += step
    bt.tick()


def test_tick_stops_reconnecting_a_speaker_that_keeps_dropping(rig, monkeypatch):
    clock = {'t': 1000.0}
    monkeypatch.setattr(bt.time, 'monotonic', lambda: clock['t'])
    bt.save_settings({'speaker_mac': SPK, 'output': rig.sink_of(SPK)})
    for _ in range(6):
        _drop_and_tick(rig, clock, bt.TICK)
    assert rig.log.count(('connect', SPK)) == bt.FLAP_MAX
    assert bt.status()['unstable'] is True
    assert bt.load_settings()['paused'] is False        # the DM's own choice is not rewritten


def test_slow_drops_are_not_a_flap(rig, monkeypatch):
    clock = {'t': 1000.0}
    monkeypatch.setattr(bt.time, 'monotonic', lambda: clock['t'])
    bt.save_settings({'speaker_mac': SPK, 'output': rig.sink_of(SPK)})
    for _ in range(6):
        _drop_and_tick(rig, clock, bt.FLAP_WINDOW / 2 + 1)
    assert rig.log.count(('connect', SPK)) == 6 and bt.status()['unstable'] is False


@pytest.mark.parametrize('action', ['connect', 'disconnect', 'auto', 'forget'])
def test_the_dm_acting_lets_the_watcher_try_again(rig, monkeypatch, action):
    clock = {'t': 1000.0}
    monkeypatch.setattr(bt.time, 'monotonic', lambda: clock['t'])
    bt.save_settings({'speaker_mac': SPK, 'output': rig.sink_of(SPK)})
    for _ in range(4):
        _drop_and_tick(rig, clock, bt.TICK)
    assert bt._flap['held']
    if action == 'connect':
        assert bt.use_speaker(SPK)[0]
    elif action == 'disconnect':
        bt.disconnect(SPK)
    elif action == 'auto':
        bt.set_auto_reconnect(True)
    else:
        bt.forget(SPK)
    assert bt._flap == {'times': [], 'held': False}


def test_tick_does_not_reconnect_when_paused_or_switched_off(rig):
    bt.save_settings({'speaker_mac': SPK, 'paused': True})
    bt.tick()
    bt.save_settings({'speaker_mac': SPK, 'auto_reconnect': False})
    bt.tick()
    assert ('connect', SPK) not in rig.log


def test_disconnect_pauses_and_connect_resumes(rig):
    bt.use_speaker(SPK, sleep=_nosleep)
    assert bt.disconnect(SPK) == (True, '')
    assert bt.load_settings()['paused'] is True
    rig.log.clear()
    bt.tick()
    assert ('connect', SPK) not in rig.log
    bt.use_speaker(SPK, sleep=_nosleep)
    assert bt.load_settings()['paused'] is False


def test_watcher_reconnect_keeps_hdmi_when_dm_picked_hdmi(rig):
    bt.use_speaker(SPK, sleep=_nosleep)
    assert bt.set_output('hdmi') == (True, '')
    rig.disconnect(SPK)
    rig.log.clear()
    bt.tick()
    assert ('connect', SPK) in rig.log
    assert ('set_default', rig.sink_of(SPK)) not in rig.log and rig.default == 'hdmi'
    assert bt.load_settings()['output'] == 'hdmi'


def test_watcher_undoes_the_sound_server_jumping_onto_the_speaker(rig, monkeypatch):
    bt.save_settings({'speaker_mac': SPK, 'output': 'hdmi'})
    real_connect = rig.connect

    def connect(mac, timeout=15):
        r = real_connect(mac)
        rig.default = rig.sink_of(mac)          # WirePlumber switched by itself
        return r
    monkeypatch.setattr(btctl, 'connect', connect)
    bt.tick()
    assert rig.default == 'hdmi' and ('move_mirror', 'hdmi') in rig.log


def test_connect_second_speaker_makes_it_chosen_and_output(rig):
    rig.devices[SPK2] = dict(rig.devices[SPK], mac=SPK2, name='Soundbar')
    bt.use_speaker(SPK, sleep=_nosleep)
    assert bt.use_speaker(SPK2, sleep=_nosleep) == (True, '')
    s = bt.load_settings()
    assert (s['speaker_mac'], s['speaker_name'], s['output']) == (SPK2, 'Soundbar', rig.sink_of(SPK2))


def test_pair_speaker_pairs_then_plays_through_it(rig):
    assert bt.pair_speaker(SPK2, sleep=_nosleep) == (True, '')
    assert rig.log[0] == ('pair', SPK2) and rig.default == rig.sink_of(SPK2)


def test_set_output_keeps_the_chosen_speaker(rig):
    bt.use_speaker(SPK, sleep=_nosleep)
    assert bt.set_output('hdmi') == (True, '')
    s = bt.load_settings()
    assert s['speaker_mac'] == SPK and s['output'] == 'hdmi' and not s['paused']
    assert bt.set_output('sceneplay_music')[0] is False


def test_tick_swallows_exceptions(rig, monkeypatch):
    bt.save_settings({'speaker_mac': SPK})

    def boom(mac):
        raise RuntimeError('bluez fell over')
    monkeypatch.setattr(btctl, 'info', boom)
    assert bt.tick() is None
    monkeypatch.setattr(audio_out, 'guard_mirror', lambda: 1 / 0)
    assert bt.tick() is None
    assert bt._lock.acquire(blocking=False)
    bt._lock.release()


def test_tick_does_nothing_when_writes_not_allowed(monkeypatch):
    calls = []
    monkeypatch.setattr(btctl, 'run', lambda *a, **k: calls.append(a) or (0, ''))
    monkeypatch.setattr(audio_out, 'run', lambda *a, **k: calls.append(a) or (0, ''))
    assert bt.writes_allowed() is False          # the suite runs with SP_INTEGRATIONS=0
    bt.tick()
    assert bt.use_speaker(SPK) == (False, bt.OFF)
    assert bt.scan() == (None, bt.OFF)
    bt.status()
    assert calls == []


def test_status_with_stale_saved_output(rig):
    bt.save_settings({'speaker_mac': SPK, 'output': 'gone_sink'})
    st = bt.status()
    assert st['available'] and st['output'] == 'hdmi'
    assert st['speakers'] == [{'mac': SPK, 'name': 'JBL Flip 6', 'connected': False, 'chosen': True}]


def test_status_when_tools_missing(rig, monkeypatch):
    monkeypatch.setattr(btctl, 'available', lambda: (False, 'Bluetooth tools (bluez) are not installed on this box.'))
    st = bt.status()
    assert st['available'] is False and 'not installed' in st['reason']
    monkeypatch.setattr(btctl, 'available', lambda: (True, ''))
    monkeypatch.setattr(audio_out, 'available', lambda: False)
    assert bt.status()['reason'] == bt.NO_SOUND_SERVICE
    monkeypatch.setattr(audio_out, 'available', lambda: True)
    monkeypatch.setattr(btctl, 'adapter', lambda: 1 / 0)
    st = bt.status()
    assert st['available'] is False and st['reason']


def test_start_is_a_no_op_on_a_dev_instance():
    bt.start()
    assert not [t for t in threading.enumerate() if t.name.startswith('bluetooth-')]


# ── /api/v1/bluetooth ─────────────────────────────────────────────────────────

POSTS = [('power', {}), ('scan', {}), ('pair', {'mac': SPK}), ('connect', {'mac': SPK}), ('disconnect', {'mac': SPK}),
         ('forget', {'mac': SPK}), ('output', {'name': 'hdmi'}), ('settings', {'auto_reconnect': False})]


def test_status_needs_login(client):
    assert client.get('/api/v1/bluetooth/status').status_code == 401
    assert client.get('/api/v1/bluetooth/outputs').status_code == 401


def test_status_answers_on_a_dev_instance(client, player_token):
    r = client.get('/api/v1/bluetooth/status', headers=auth(player_token))
    assert r.status_code == 200
    assert r.json()['writes_allowed'] is False and r.json()['available'] is False
    assert client.get('/api/v1/bluetooth/outputs', headers=auth(player_token)).json() == {'outputs': []}


def test_writes_refused_on_a_dev_instance(client, dm_token):
    for path, body in POSTS:
        r = client.post('/api/v1/bluetooth/' + path, json=body, headers=auth(dm_token))
        assert r.status_code == 409 and r.json()['code'] == 'bluetooth_disabled', path


def test_writes_need_dm(client, player_token):
    for path, body in POSTS:
        assert client.post('/api/v1/bluetooth/' + path, json=body, headers=auth(player_token)).status_code == 403, path
        assert client.post('/api/v1/bluetooth/' + path, json=body).status_code == 401, path


def test_router_happy_path(client, dm_token, rig):
    h = auth(dm_token)
    assert client.post('/api/v1/bluetooth/pair', json={'mac': SPK.lower()}, headers=h).json() == {'ok': True}
    st = client.get('/api/v1/bluetooth/status', headers=h).json()
    assert st['speaker_mac'] == SPK and st['output'] == rig.sink_of(SPK)
    outs = client.get('/api/v1/bluetooth/outputs', headers=h).json()['outputs']
    assert [o['name'] for o in outs] == ['hdmi', rig.sink_of(SPK)]
    assert client.post('/api/v1/bluetooth/output', json={'name': 'hdmi'}, headers=h).status_code == 200
    assert client.post('/api/v1/bluetooth/scan', headers=h).json()['devices'][0]['mac'] == SPK
    assert client.post('/api/v1/bluetooth/settings', json={'auto_reconnect': False}, headers=h).json() == {'auto_reconnect': False}
    assert client.post('/api/v1/bluetooth/disconnect', json={'mac': SPK}, headers=h).status_code == 200
    assert client.post('/api/v1/bluetooth/forget', json={'mac': SPK}, headers=h).status_code == 200
    assert client.post('/api/v1/bluetooth/power', headers=h).status_code == 200


def test_bad_mac_is_400(client, dm_token, rig):
    for path in ('pair', 'connect', 'disconnect', 'forget'):
        for body in ({}, {'mac': 'x; reboot'}, {'mac': 5}):
            r = client.post('/api/v1/bluetooth/' + path, json=body, headers=auth(dm_token))
            assert r.status_code == 400 and r.json()['code'] == 'bad_request', (path, body)
    assert rig.log == []


def test_output_refuses_capture_sink(client, dm_token, rig):
    r = client.post('/api/v1/bluetooth/output', json={'name': 'sceneplay_music'}, headers=auth(dm_token))
    assert r.status_code == 400
    assert rig.default == 'hdmi'


def test_busy_maps_to_409(client, dm_token, rig):
    assert bt._lock.acquire(blocking=False)
    try:
        r = client.post('/api/v1/bluetooth/connect', json={'mac': SPK}, headers=auth(dm_token))
        assert r.status_code == 409 and r.json()['code'] == 'busy'
        assert client.post('/api/v1/bluetooth/scan', headers=auth(dm_token)).status_code == 409
    finally:
        bt._lock.release()


def test_failure_message_reaches_the_card(client, dm_token, rig):
    rig.connect_ok = False
    r = client.post('/api/v1/bluetooth/connect', json={'mac': SPK}, headers=auth(dm_token))
    assert r.status_code == 400 and r.json()['error'] == 'The speaker did not answer. Is it switched on and in range?'
