"""BlueZ control for the Bluetooth Speakers card: a thin, stateless wrapper over
`bluetoothctl` in its non-interactive form

    bluetoothctl [--agent <capability>] [--timeout <seconds>] <command> [args]

(BlueZ 5.6x+; checked against 5.85). No settings and no audio in here — see
integrations/bluetooth.py for the sequences and media/audio_out.py for sinks.

Success is judged by asking BlueZ afterwards (`info`: Paired / Connected),
never by the exit code: bluetoothctl's codes are unreliable and the server's
SIGCHLD reaper can swallow them anyway. Every call has a timeout, and a MAC
is validated before it gets anywhere near a command line.
"""
import os
import re
import shutil
import subprocess
import time

_sleep = time.sleep
MAC_RE = re.compile(r'^[0-9A-F]{2}(:[0-9A-F]{2}){5}$')
_ANSI = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]|[\x01\x02\r]')
_DEVICE = re.compile(r'^Device ([0-9A-F]{2}(?::[0-9A-F]{2}){5}) (.*)$')
_A2DP_SINK = '0000110b'
BAD_MAC = 'Pick a speaker first.'


def valid_mac(s):
    return isinstance(s, str) and bool(MAC_RE.match(s))


def norm_mac(s):
    s = str(s or '').strip().upper()
    return s if MAC_RE.match(s) else None


def _clean(text):
    return _ANSI.sub('', text or '')


def tool_env():
    """English, dot-decimal output whatever the box's language: the parsers
    (and `pactl subscribe` matching, and pactl's JSON) depend on it."""
    return dict(os.environ, LC_ALL='C', LANGUAGE='C')


def _default_run(argv, timeout, stdin=None, stderr=True):
    """(rc, output). rc 124 = timed out, 127 = the tool is not installed.
    stderr=False returns stdout alone (for output that is parsed as data)."""
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, input=stdin,
                           errors='replace', env=tool_env())
    except subprocess.TimeoutExpired:
        return 124, ''
    except (FileNotFoundError, PermissionError):
        return 127, ''
    except OSError:
        return 1, ''
    return p.returncode, _clean((p.stdout or '') + ((p.stderr or '') if stderr else ''))


run = _default_run      # tests replace this


_OTHER_LINK = re.compile(r'Device ([0-9A-F]{2}(?::[0-9A-F]{2}){5}) Connected: yes')
MAX_YES = 2     # prompts answered per session: one passkey confirmation, one service authorisation


def _default_session(steps, timeout=45, mac=None):
    """Drive ONE interactive bluetoothctl through `steps` = [(command, done_regex)]
    and return everything it printed.

    Pairing needs this: bluetoothctl's one-shot form has no working agent, and
    many speakers (Sonos among them) ask the host to confirm a passkey. A
    speaker has no screen to compare it with, so its "(yes/no)" prompt is
    answered yes — the same trust level as "just works" pairing.

    bluetoothctl's prompt does not say WHICH device is asking, so the answer
    is yes only while nothing suggests it could be another one: at most
    MAX_YES prompts per session, and never once any device other than `mac`
    has connected during it. Anything else is answered no. The agent is
    registered for this session only and is never made the default agent, so
    it is not offered pairing requests that other devices start.

    Each step waits for its done_regex (or its share of the timeout) before
    the next command is sent. Linux only."""
    import select
    try:
        proc = subprocess.Popen(['bluetoothctl', '--agent', 'NoInputNoOutput'], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=tool_env())
    except (FileNotFoundError, PermissionError):
        return 127, ''
    except OSError:
        return 1, ''
    out, rc = '', 0
    fd = proc.stdout.fileno()
    guard = {'yes': 0, 'foreign': False}

    def send(line):
        try:
            proc.stdin.write((line + '\n').encode())
            proc.stdin.flush()
        except OSError:
            pass

    def pump(until, seconds):
        """Read until `until` matches the new output; answer prompts on the way."""
        nonlocal out
        seen, end = '', time.monotonic() + seconds
        while time.monotonic() < end:
            ready, _, _ = select.select([fd], [], [], 0.25)
            if not ready:
                if proc.poll() is not None:
                    return False
                continue
            chunk = os.read(fd, 4096)
            if not chunk:
                return False
            text = _clean(chunk.decode('utf-8', 'replace'))
            out += text
            seen += text
            if any(m != mac for m in _OTHER_LINK.findall(text)):
                guard['foreign'] = True
            if '(yes/no)' in seen:
                ok = bool(mac) and not guard['foreign'] and guard['yes'] < MAX_YES
                guard['yes'] += 1
                send('yes' if ok else 'no')
                seen = seen.replace('(yes/no)', '')
            if until is not None and re.search(until, seen):
                return True
        return until is None
    try:
        pump(None, 1.0)                                # let it attach and register its agent
        share = max(5.0, float(timeout) / max(1, len(steps)))
        for command, done in steps:
            send(command)
            if not pump(done, share):
                rc = 124
                break
        send('quit')
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
    return rc, out


session = _default_session      # tests replace this


def _ctl(*args, timeout=5, opts=()):
    return run(['bluetoothctl', *opts, *args], timeout)


def available():
    if os.name == 'nt':
        return False, ('Pair the speaker in Windows Settings and pick it as the Windows output. '
                       'ScenePlay follows it.')
    if not shutil.which('bluetoothctl'):
        return False, 'Bluetooth tools (bluez) are not installed on this box.'
    return True, ''


def friendly_error(text, rc=0):
    if rc == 124:
        return 'Bluetooth did not answer in time.'
    if rc == 127:
        return 'Bluetooth tools are not installed on this box.'
    t = text or ''
    low = t.lower()
    if 'not available' in low:
        return 'The speaker was not found. Put it in pairing mode and try again.'
    if any(k in t for k in ('AuthenticationFailed', 'AuthenticationCanceled', 'AuthenticationRejected')):
        return 'The speaker refused to pair. Put it in pairing mode and try again.'
    if any(k in low for k in ('br-connection', 'host is down', 'page-timeout')):
        return 'The speaker did not answer. Is it switched on and in range?'
    lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
    return 'Bluetooth error: ' + (lines[-1][:120] if lines else 'no answer from the speaker')


# ── adapter ───────────────────────────────────────────────────────────────────

def parse_show(text):
    m = re.search(r'^Controller ([0-9A-F:]{17})', text or '', re.M)
    if not m:
        return None
    name = re.search(r'^\s*Alias: (.*)$', text, re.M) or re.search(r'^\s*Name: (.*)$', text, re.M)
    return {'mac': m.group(1), 'name': name.group(1).strip() if name else '',
            'powered': bool(re.search(r'^\s*Powered: yes', text, re.M))}


def rfkill_blocked(root='/sys/class/rfkill'):
    """True when a Bluetooth radio is soft-blocked (the 'airplane' switch)."""
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return False
    for e in entries:
        try:
            with open(os.path.join(root, e, 'type'), encoding='ascii') as f:
                if f.read().strip() != 'bluetooth':
                    continue
            with open(os.path.join(root, e, 'soft'), encoding='ascii') as f:
                if f.read().strip() == '1':
                    return True
        except OSError:
            continue
    return False


def has_radio(root='/sys/class/rfkill'):
    try:
        for e in os.listdir(root):
            with open(os.path.join(root, e, 'type'), encoding='ascii') as f:
                if f.read().strip() == 'bluetooth':
                    return True
    except OSError:
        pass
    return False


def adapter():
    """{'mac','name','powered','blocked'}; None when this box has no adapter.
    A blocked radio hides the controller from BlueZ, so it is still reported
    (powered False, blocked True) as long as the kernel lists a radio."""
    blocked = rfkill_blocked()
    rc, out = _ctl('show')
    a = parse_show(out) if rc == 0 else None
    if a is None:
        return {'mac': '', 'name': '', 'powered': False, 'blocked': True} if blocked and has_radio() else None
    a['blocked'] = blocked
    return a


def power_on():
    if rfkill_blocked():
        rc, _ = run(['rfkill', 'unblock', 'bluetooth'], 5)
        if rc != 0 or rfkill_blocked():
            run(['sudo', '-n', 'rfkill', 'unblock', 'bluetooth'], 8)
        if rfkill_blocked():
            return False, 'Could not switch the Bluetooth radio on (it is blocked by the system).'
    rc, out, a = 0, '', None
    for _ in range(8):                 # the controller takes a moment to reappear after an unblock
        rc, out = _ctl('power', 'on', timeout=10)
        a = adapter()
        if a and a['powered']:
            return True, ''
        _sleep(0.5)
    if a is None:
        return False, 'This box has no Bluetooth adapter.'
    return False, friendly_error(out, rc)


# ── devices ───────────────────────────────────────────────────────────────────

def parse_devices(text):
    found = []
    for line in (text or '').splitlines():
        m = _DEVICE.match(line.strip('\n'))
        if m:
            found.append({'mac': m.group(1), 'name': m.group(2)})
    return found


def parse_info(text):
    """The `info <mac>` block as a dict, or None when BlueZ does not know it."""
    m = re.search(r'^Device ([0-9A-F]{2}(?::[0-9A-F]{2}){5})(?: \(|\s*$)', text or '', re.M)
    if not m:
        return None

    def field(key, last=True):
        # A device chooses its own name, and a name with a line break in it
        # could fake the fields printed after it. Name / Alias come first, so
        # they take the FIRST match; every state field takes the LAST one,
        # which is the line BlueZ itself printed.
        f = re.findall(r'^\s*' + key + r': (.*)$', text, re.M)
        return (f[-1] if last else f[0]).strip() if f else ''

    rssi = None
    r = field('RSSI')
    if r:
        paren = re.search(r'\((-?\d+)\)', r)
        try:
            rssi = int(paren.group(1)) if paren else int(r)
        except ValueError:
            rssi = None
    return {
        'mac': m.group(1),
        'name': field('Alias', last=False) or field('Name', last=False),
        'paired': field('Paired') == 'yes',
        'trusted': field('Trusted') == 'yes',
        'connected': field('Connected') == 'yes',
        'icon': field('Icon'),
        'uuids': [u.lower() for u in re.findall(r'^\s*UUID: .*\(([0-9a-fA-F-]{36})\)', text, re.M)],
        'rssi': rssi,
    }


def is_audio(info):
    return bool(info) and (info['icon'].startswith('audio-')
                           or any(u.startswith(_A2DP_SINK) for u in info['uuids']))


def _unnamed(info):
    name = (info.get('name') or '').strip()
    return not name or name.upper().replace('-', ':') == info['mac']


def info(mac):
    mac = norm_mac(mac)
    if not mac:
        return None
    rc, out = _ctl('info', mac)
    return parse_info(out) if rc == 0 else None


def _infos(macs):
    out = []
    for mac in macs:
        i = info(mac)
        if i:
            out.append(i)
    return out


def paired():
    """Paired audio devices. `devices Paired` is BlueZ 5.65+; older builds
    only have `paired-devices`."""
    rc, out = _ctl('devices', 'Paired')
    devs = parse_devices(out) if rc == 0 else []
    if not devs:
        rc, out = _ctl('paired-devices')
        devs = parse_devices(out) if rc == 0 else []
    return [i for i in _infos(d['mac'] for d in devs) if i['paired'] and is_audio(i)]


def _discover(seconds):
    """Classic (BR/EDR) discovery: that is the Bluetooth speakers play audio
    over. A mixed scan spends most of its time on low-energy beacons (every
    Sonos sends one for its app) and can miss a speaker in pairing mode."""
    opts = ('--timeout', str(int(seconds)))
    rc, out = _ctl('scan', 'bredr', timeout=seconds + 5, opts=opts)
    if 'Invalid' in out or 'Missing' in out:           # BlueZ too old for `scan bredr`
        _ctl('scan', 'on', timeout=seconds + 5, opts=opts)


def scan(seconds=12):
    """Audio devices in range that have a name, strongest signal first."""
    _discover(seconds)
    rc, out = _ctl('devices')
    if rc != 0:
        return []
    found = [i for i in _infos(d['mac'] for d in parse_devices(out)) if is_audio(i) and not _unnamed(i)]
    found.sort(key=lambda i: (i['rssi'] is None, -(i['rssi'] or 0), i['name'].lower()))
    return found


# ── actions ───────────────────────────────────────────────────────────────────

def pair(mac):
    mac = norm_mac(mac)
    if not mac:
        return False, BAD_MAC
    i = info(mac)
    if i is None:                      # BlueZ forgets unpaired devices ~30 s after a scan
        _discover(8)
        i = info(mac)
    if i is None:
        return False, friendly_error('not available')
    out, rc = '', 0
    if not i['paired']:
        if i['connected']:             # a half-open link from an earlier attempt blocks pairing
            _ctl('disconnect', mac, timeout=10)
        rc, out = session([('pair ' + mac, r'Pairing successful|Failed to pair|not available|AlreadyExists')],
                          timeout=40, mac=mac)
        i = info(mac)
    if not (i and i['paired']) and 'AlreadyExists' not in out:
        return False, friendly_error(out, rc)
    _ctl('trust', mac)
    return True, ''


def connect(mac, timeout=15):
    mac = norm_mac(mac)
    if not mac:
        return False, BAD_MAC
    # through a session: it returns the moment BlueZ answers (the one-shot form
    # sits out its whole --timeout) and can answer a speaker's authorisation prompt
    rc, out = session([('connect ' + mac, r'Connection successful|Failed to connect|not available')],
                      timeout=timeout, mac=mac)
    i = info(mac)
    if i and i['connected']:
        return True, ''
    return False, friendly_error(out, rc)


def disconnect(mac):
    mac = norm_mac(mac)
    if not mac:
        return False, BAD_MAC
    rc, out = _ctl('disconnect', mac, timeout=10)
    i = info(mac)
    if i is None or not i['connected']:
        return True, ''
    return False, friendly_error(out, rc)


def remove(mac):
    mac = norm_mac(mac)
    if not mac:
        return False, BAD_MAC
    rc, out = _ctl('remove', mac, timeout=10)
    i = info(mac)
    if i is None or not i['paired']:
        return True, ''
    return False, friendly_error(out, rc)
