"""One-click software update: git pull + pip install + app restart.

Driven from the Utilities page (DM-only). Flow:
  check_updates()  git fetch, compare HEAD to upstream -> {behind, commits}
  run_update()     safety backup -> git stash -> git pull --ff-only ->
                   then, in a NEW process running the pulled code, post_pull():
                   pip install -r requirements.txt -> (Linux) pending
                   system-setup scripts (nginx upload fix, Wi-Fi hotspot)
  run_setup_steps() the pending system-setup scripts; also retried at every
                   app start (start_boot_setup) and from the Utilities page
  restart_app()    exit this process; the Linux watchdog relaunches it with
                   the new code, on Windows a detached helper re-runs
                   startApp.bat. restarting.html covers the wait in the UI.

IMPORTANT: the app installs a process-wide SIGCHLD reaper (app.py) that
steals child exit statuses, so subprocess return codes are unreliable on
Linux. Success/failure here is judged on OUTPUT TEXT, never returncode.

ZIP installs (no .git directory) can't self-update — check_updates reports
that and the UI explains the re-download path instead.
"""

import os
import subprocess
import sys
import threading

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def is_git_install():
    return os.path.isdir(os.path.join(REPO_ROOT, '.git'))


def _run(cmd, timeout=180, input_text=None):
    """Run a command in the repo root; return (stdout, stderr) text.
    Never raises on failure — callers classify by output. input_text is
    fed to stdin (used to hand sudo -S its password).

    git is forced NON-INTERACTIVE: a remote that wants a login must FAIL with
    a readable message instead of prompting. Without this, git prompts for a
    username/password on the server's terminal (or a tty that isn't there)
    and the web request just hangs until the timeout — the useless
    'timed out after 30s: git fetch' failure mode."""
    env = None
    if cmd and cmd[0] == 'git':
        env = dict(os.environ,
                   GIT_TERMINAL_PROMPT='0',
                   GIT_SSH_COMMAND='ssh -oBatchMode=yes')
    try:
        p = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True,
                           text=True, timeout=timeout, input=input_text,
                           env=env)
        return (p.stdout or '').strip(), (p.stderr or '').strip()
    except subprocess.TimeoutExpired:
        return '', f'timed out after {timeout}s: {" ".join(cmd)}'
    except Exception as e:
        return '', f'failed to run {" ".join(cmd)}: {e}'


def _sudo_blocked(out, err):
    """True when sudo could not run because of a missing/wrong password.
    Both -n (fail instead of prompting) and -S (password from stdin) name
    the reason on stderr."""
    low = (err or '').lower()
    return any(m in low for m in ('password is required',
                                  'authentication is required',
                                  'a terminal is required',
                                  'no askpass program',
                                  'incorrect password',
                                  'no password was provided',
                                  'sorry, try again'))


def git_failed(out, err):
    """True when git output names a real failure (returncodes lie here)."""
    low = (err or '').lower()
    return any(m in low for m in ('fatal:', 'error:', 'conflict',
                                  'permission denied', 'not a git repository',
                                  'could not resolve', 'timed out', 'failed to run'))


def git_auth_needed(out, err):
    """True when git failed because this machine isn't logged in to the code
    server (missing/rejected credentials, no SSH key) — the messages git
    emits when GIT_TERMINAL_PROMPT=0 / BatchMode stop it from prompting."""
    low = ((out or '') + '\n' + (err or '')).lower()
    return any(m in low for m in (
        'could not read username',
        'could not read password',
        'terminal prompts disabled',
        'authentication failed',
        'invalid username or password',
        'permission denied (publickey',
        'host key verification failed',
        'support for password authentication was removed',
    ))


GIT_LOGIN_HELP = (
    'Update server login required — this computer is not signed in to the '
    'code server, so it cannot download the new version. Open a terminal in '
    'the ScenePlay folder and run "git pull" once to sign in (or set up an '
    'SSH key / credential helper), then run the update again.'
)


def pip_failed(out, err):
    """True when pip output names a real failure. pip prints WARNINGs and
    notices to stderr routinely — only ERROR lines mean the install failed."""
    combined = (out or '') + '\n' + (err or '')
    low = combined.lower()
    return ('error:' in low or 'timed out' in low.split('\n')[0]
            or 'failed to run' in low.split('\n')[0])


def check_updates():
    """Fetch and report how far behind upstream we are. Read-only and safe.
    Returns {git, behind, commits, current, error}."""
    if not is_git_install():
        return {'git': False, 'behind': 0, 'commits': [],
                'current': '', 'error': ''}
    out, err = _run(['git', 'fetch', '--quiet'], timeout=30)
    if git_failed(out, err):
        if git_auth_needed(out, err):
            return {'git': True, 'behind': 0, 'commits': [], 'current': '',
                    'error': GIT_LOGIN_HELP}
        return {'git': True, 'behind': 0, 'commits': [], 'current': '',
                'error': f'Could not check for updates: {err or out}'}
    current, _ = _run(['git', 'log', '-1', '--format=%h %s'])
    count, err2 = _run(['git', 'rev-list', '--count', 'HEAD..@{u}'])
    if git_failed(count, err2) or not count.isdigit():
        return {'git': True, 'behind': 0, 'commits': [], 'current': current,
                'error': f'Could not compare with the update server: {err2 or count}'}
    commits, _ = _run(['git', 'log', '--format=%s', 'HEAD..@{u}'])
    return {'git': True, 'behind': int(count),
            'commits': [c for c in commits.split('\n') if c][:20],
            'current': current, 'error': ''}


def run_update(sudo_password=None):
    """Execute the update. Returns {ok, log} — log is a list of step lines.
    Stops at the first real failure and never restarts into a broken state.
    sudo_password (optional, from the web page) unlocks the sudo step; it is
    passed to sudo -S on stdin and never logged."""
    log = []

    def step(title, text=''):
        log.append(f'== {title}')
        if text:
            log.append(text)

    if not is_git_install():
        return {'ok': False, 'log': ['This copy was installed from a ZIP '
                                     '(no .git folder) — download the new ZIP '
                                     'and re-run the installer instead.']}

    # 1. safety backup (existing light-archive system: DB + uploaded images)
    try:
        import ops.backup_restore as backup_restore
        path = backup_restore.create_backup(label='pre-update')
        step('Safety backup created', os.path.basename(path))
    except Exception as e:
        step('Safety backup FAILED', str(e))
        log.append('Stopping — refusing to update without a safety backup.')
        return {'ok': False, 'log': log}

    # 2. stash local edits to tracked files (keeps tinkered configs safe;
    #    untracked files — ScenePlay.db, instance/, media — are never touched)
    out, err = _run(['git', 'stash'])
    step('Protecting local changes (git stash)', out or err)
    if git_failed(out, err):
        return {'ok': False, 'log': log}

    # 3. pull, fast-forward only: a diverged history should stop with a clear
    #    message, never auto-merge on a game box
    out, err = _run(['git', 'pull', '--ff-only'], timeout=300)
    step('Downloading update (git pull)', out or err)
    if git_failed(out, err):
        if git_auth_needed(out, err):
            log.append(GIT_LOGIN_HELP)
        else:
            log.append('Update aborted — the app was NOT changed. '
                       '(If this says "diverging", the local copy has been '
                       'modified; resolve it in a terminal.)')
        return {'ok': False, 'log': log}

    # 4+. Everything after the pull runs from the code that was JUST pulled,
    #     in a fresh Python process. This process still holds the OLD
    #     app_update.py in memory, so a setup step that ships in the same
    #     update as its feature (setupNetwatch.sh did) would otherwise be
    #     downloaded and never run.
    r = _post_pull_in_new_code(sudo_password)
    log.extend(r.get('log') or [])
    if not r.get('ok'):
        return {'ok': False, 'log': log}

    log.append('Update complete — restarting ScenePlay…')
    return {'ok': True, 'log': log}


# ── after the pull: runs inside the NEW code ─────────────────────────────────

POST_PULL_MARK = 'SP_POST_PULL_RESULT '


def _post_pull_in_new_code(sudo_password):
    """Run post_pull() from the freshly pulled files as `python -m
    ops.app_update --post-pull`. The password travels on stdin (never argv,
    never logged); the result comes back as one marked JSON line, because
    returncodes are unreliable here."""
    import json
    out, err = _run([sys.executable, '-m', 'ops.app_update', '--post-pull'],
                    timeout=1200, input_text=(sudo_password or '') + '\n')
    for line in reversed((out or '').splitlines()):
        if line.startswith(POST_PULL_MARK):
            try:
                return json.loads(line[len(POST_PULL_MARK):])
            except ValueError:
                break
    tail = ((out or '') + '\n' + (err or '')).strip()[-2000:]
    return {'ok': False, 'log': [
        '== Finishing the update FAILED',
        tail or 'The new code did not report back.',
        'The new files are downloaded but ScenePlay was NOT restarted. '
        'Run the update again; if it keeps failing, restore the safety backup.']}


def post_pull(sudo_password=None):
    """pip install, pending system-setup steps, chmod. Always called in a
    process started from the new code (see _post_pull_in_new_code)."""
    log = []

    def step(title, text=''):
        log.append(f'== {title}')
        if text:
            log.append(text)

    ok, text, _ = _pip_install()
    step('Installing Python packages (pip)', text)
    if not ok:
        log.append('Package install failed — NOT restarting. The previous '
                   'code is still running; fix the error above and retry. '
                   'If the update is no longer offered, Utilities -> Software '
                   'Update shows "Finish Setup" for the packages.')
        return {'ok': False, 'log': log}

    if os.name != 'nt':
        r = run_setup_steps(sudo_password)
        log.extend(r['log'])
        # new shell scripts must stay executable — every folder that holds
        # one (media/mpv.sh is the video player; a non-executable copy means
        # video starts with no mpv at all)
        _run(['bash', '-c', 'chmod +x *.sh media/*.sh ops/*.sh scripts/*.sh '
                            'supportFiles/*.sh processMedia/*.sh 2>/dev/null'])
    return {'ok': True, 'log': log}


# ── Python packages: the same confirmation as the setup steps ────────────────
# A pip install that finished is recorded (hash of requirements.txt) in the
# same file as the setup steps. An update the DM broke out of, or a box that
# restarted mid-install, leaves new code with its packages missing — and the
# Update button is gone, because the code is already pulled. The record makes
# the packages a pending step: retried at app start (no sudo needed) and from
# Finish Setup, followed by a restart so the app loads them.

PIP_STEP = ('requirements.txt', 'Python packages')


def _requirements_path():
    return os.path.join(REPO_ROOT, 'requirements.txt')


def packages_pending():
    path = _requirements_path()
    return os.path.isfile(path) and _load_setup_stamp().get(PIP_STEP[0]) != _script_hash(path)


def _pip_install():
    """pip install -r requirements.txt with this venv's python. Returns
    (ok, log text, installed_something). A success is recorded."""
    out, err = _run([sys.executable, '-m', 'pip', 'install', '-r',
                     'requirements.txt'], timeout=1200)
    text = (out + '\n' + err).strip()[-2000:]
    if pip_failed(out, err):
        return False, text, False
    stamp = _load_setup_stamp()
    stamp[PIP_STEP[0]] = _script_hash(_requirements_path())
    _save_setup_stamp(stamp)
    return True, text, 'successfully installed' in (out or '').lower()


# ── system-setup steps (root scripts) ────────────────────────────────────────
# Idempotent server-setup scripts that pull-only boxes would otherwise never
# get. Each one that has run is recorded in instance/system_setup.json with a
# hash of the script, so a step is "pending" until it has run once AND again
# whenever the script changes. Pending steps are retried by the updater, at
# every app start (sudo -n: works on a Pi's default password-less sudo) and
# from Utilities -> Software Update (with the system password) — no terminal
# needed. A step counts as done once it ran at all: the scripts skip
# themselves where they don't apply (no nginx, not a Pi, no NetworkManager).

SETUP_STEPS = (
    ('fixNginxUploadSize.sh', 'nginx upload-size fix'),
    ('setupNetwatch.sh', 'Wi-Fi fallback hotspot setup'),
    ('setupSwap.sh', 'swap size setup (at least 1 GB on a Raspberry Pi)'),
)

_setup_lock = threading.Lock()


def _setup_stamp_path():
    try:
        import core.config as config
        base = config.INSTANCE_DIR
    except Exception:
        base = os.path.join(REPO_ROOT, 'instance')
    return os.path.join(base, 'system_setup.json')


def _load_setup_stamp():
    import json
    try:
        with open(_setup_stamp_path(), encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_setup_stamp(stamp):
    import json
    path = _setup_stamp_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(stamp, f, indent=1, sort_keys=True)
    os.replace(tmp, path)


def _script_hash(path):
    import hashlib
    with open(path, 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()


def pending_setup():
    """[(name, title)] for steps that have not run with the current version of
    their script (Python packages first). Always empty on Windows."""
    if os.name == 'nt':
        return []
    stamp = _load_setup_stamp()
    pending = [PIP_STEP] if packages_pending() else []
    for name, title in SETUP_STEPS:
        script = os.path.join(REPO_ROOT, 'supportFiles', name)
        if os.path.isfile(script) and stamp.get(name) != _script_hash(script):
            pending.append((name, title))
    return pending


def run_setup_steps(sudo_password=None):
    """Run every pending setup step. sudo must NEVER prompt on the server's
    terminal (that leaves the web request hanging on an invisible password
    prompt): -S reads the password the web page supplied from stdin, -n fails
    fast instead of prompting when no password was given.
    Returns {log, pending, restart} — pending lists the titles still not done;
    restart is True when new Python packages went in (the app must restart to
    load them)."""
    log = []
    restart = False
    with _setup_lock:
        for name, title in pending_setup():
            if (name, title) == PIP_STEP:
                ok, text, installed = _pip_install()
                log.append(f'== {title}' + ('' if ok else ' FAILED'))
                if text:
                    log.append(text)
                restart = restart or (ok and installed)
                continue
            script = os.path.join(REPO_ROOT, 'supportFiles', name)
            if sudo_password:
                out, err = _run(['sudo', '-S', '-p', '', 'bash', script],
                                timeout=600, input_text=sudo_password + '\n')
            else:
                out, err = _run(['sudo', '-n', 'bash', script], timeout=600)
            if _sudo_blocked(out, err):
                log.append(f'== {title} SKIPPED — sudo needs your system password'
                           + (' (the one entered was not accepted)' if sudo_password else '')
                           + '.')
                log.append('Nothing else is affected. After the restart, Utilities -> '
                           'Software Update offers a "Finish Setup" button for it.')
                continue
            log.append(f'== {title}')
            if out or err:
                log.append((out or err)[-2000:])
            stamp = _load_setup_stamp()
            stamp[name] = _script_hash(script)
            _save_setup_stamp(stamp)
        pending = [t for _, t in pending_setup()]
    # Never restart while the packages still read pending: no restart loop.
    return {'log': log, 'pending': pending,
            'restart': restart and PIP_STEP[1] not in pending}


def start_boot_setup(delay=20.0):
    """At app start, quietly retry any pending setup step with sudo -n (a
    Raspberry Pi's default user needs no sudo password). Anything sudo
    refuses stays pending for the Utilities page. Linux only."""
    if os.name == 'nt' or not pending_setup():
        return

    def _go():
        try:
            r = run_setup_steps(None)
            for line in r['log']:
                print('system setup: ' + line)
            if r['pending']:
                print('system setup: still pending (Utilities -> Software '
                      'Update -> Finish Setup): ' + ', '.join(r['pending']))
            if r['restart']:
                print('system setup: new Python packages installed — restarting ScenePlay')
                restart_app(3.0)
        except Exception as exc:
            print('system setup: not run: %s' % exc)
    t = threading.Timer(delay, _go)
    t.daemon = True
    t.start()


def restart_app(delay=3.0):
    """Exit this process after `delay` seconds. Linux: the watchdog service
    relaunches it (≤ ~30 s). Windows: a detached helper console re-runs
    startApp.bat after the port frees up."""
    def _die():
        if os.name == 'nt':
            bat = os.path.join(REPO_ROOT, 'startApp.bat')
            DETACHED = 0x00000008 | 0x00000200   # DETACHED | NEW_PROCESS_GROUP
            try:
                subprocess.Popen(
                    ['cmd', '/c', f'timeout /t 6 /nobreak >nul & start "" "{bat}"'],
                    cwd=REPO_ROOT, creationflags=DETACHED)
            except Exception:
                pass
        os._exit(0)
    threading.Timer(delay, _die).start()


if __name__ == '__main__' and sys.argv[1:] == ['--post-pull']:
    import json as _json
    _pw = sys.stdin.readline().rstrip('\r\n') or None
    try:
        _res = post_pull(_pw)
    except Exception as _exc:
        _res = {'ok': False, 'log': ['== Finishing the update FAILED', repr(_exc)]}
    print(POST_PULL_MARK + _json.dumps(_res), flush=True)
