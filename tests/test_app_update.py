"""One-click updater: output-text classification (returncodes are unreliable
under the SIGCHLD reaper) and the check/run decision flow with subprocess
stubbed out — no network, no real git operations.
"""

import json

import pytest

from tests.conftest import fake_module

import ops.app_update as app_update


class TestClassifiers:
    def test_git_clean_pull(self):
        assert not app_update.git_failed('Updating 1a2b..3c4d\nFast-forward', '')
        assert not app_update.git_failed('Already up to date.', '')
        # git chats on stderr routinely (e.g. "From github.com:...")
        assert not app_update.git_failed('', 'From https://github.com/x\n   1a2b..3c4d  main -> origin/main')

    def test_git_real_failures(self):
        assert app_update.git_failed('', 'fatal: unable to access repo')
        assert app_update.git_failed('', 'error: Your local changes would be overwritten')
        assert app_update.git_failed('', 'CONFLICT (content): merge conflict in app.py')
        assert app_update.git_failed('', 'timed out after 30s: git fetch')

    def test_pip_warnings_are_not_failures(self):
        assert not app_update.pip_failed(
            'Successfully installed flask-3.0',
            'WARNING: You are using pip version 23; notice: newer available')

    def test_pip_real_failure(self):
        assert app_update.pip_failed(
            '', 'ERROR: Could not find a version that satisfies the requirement nosuchpkg')


class TestCheckUpdates:
    def test_zip_install(self, monkeypatch):
        monkeypatch.setattr(app_update, 'is_git_install', lambda: False)
        d = app_update.check_updates()
        assert d == {'git': False, 'behind': 0, 'commits': [], 'current': '', 'error': ''}

    def test_behind_with_commits(self, monkeypatch):
        monkeypatch.setattr(app_update, 'is_git_install', lambda: True)
        outputs = {
            ('git', 'fetch', '--quiet'): ('', ''),
            ('git', 'log', '-1', '--format=%h %s'): ('abc1234 current thing', ''),
            ('git', 'rev-list', '--count', 'HEAD..@{u}'): ('2', ''),
            ('git', 'log', '--format=%s', 'HEAD..@{u}'): ('Fix maps\nAdd dice', ''),
        }
        monkeypatch.setattr(app_update, '_run',
                            lambda cmd, timeout=180: outputs[tuple(cmd)])
        d = app_update.check_updates()
        assert d['behind'] == 2 and d['commits'] == ['Fix maps', 'Add dice']
        assert d['current'] == 'abc1234 current thing' and not d['error']

    def test_fetch_failure_reported(self, monkeypatch):
        monkeypatch.setattr(app_update, 'is_git_install', lambda: True)
        monkeypatch.setattr(app_update, '_run',
                            lambda cmd, timeout=180: ('', 'fatal: could not resolve host'))
        d = app_update.check_updates()
        assert d['git'] and d['error'] and d['behind'] == 0


class TestRunUpdate:
    def _patch(self, monkeypatch, tmp_path, pull=('Updating 1..2\nFast-forward', ''),
               pip=('Successfully installed', ''), script_out=('done', ''),
               new_code_reports=True):
        """Stub every command. The `--post-pull` call (the new process that
        runs the pulled code) is simulated by running post_pull() here."""
        import json, types
        monkeypatch.setattr(app_update, 'is_git_install', lambda: True)
        monkeypatch.setattr(app_update, '_setup_stamp_path',
                            lambda: str(tmp_path / 'system_setup.json'))
        fake_module(monkeypatch, 'ops.backup_restore',
                    types.SimpleNamespace(create_backup=lambda label: '/x/sceneplay-pre.zip'))
        calls = []

        def fake_run(cmd, timeout=180, input_text=None):
            calls.append((cmd, input_text))
            if cmd[:2] == ['git', 'stash']:
                return 'No local changes to save', ''
            if cmd[:2] == ['git', 'pull']:
                return pull
            if cmd[-1] == '--post-pull':
                if not new_code_reports:
                    return '', 'Traceback: SyntaxError in the new code'
                pw = (input_text or '').rstrip('\n') or None
                return ('pip chatter\n' + app_update.POST_PULL_MARK
                        + json.dumps(app_update.post_pull(pw))), ''
            if 'pip' in cmd:
                return pip
            if cmd[0] == 'sudo':
                return script_out
            return '', ''
        monkeypatch.setattr(app_update, '_run', fake_run)
        return calls

    @staticmethod
    def _cmds(calls):
        return [c for c, _ in calls]

    def test_happy_path(self, monkeypatch, tmp_path):
        calls = self._patch(monkeypatch, tmp_path)
        r = app_update.run_update()
        assert r['ok'] is True
        assert any(c[:2] == ['git', 'pull'] for c in self._cmds(calls))
        assert any('pip' in c for c in self._cmds(calls))

    def test_post_pull_runs_in_the_new_code(self, monkeypatch, tmp_path):
        """pip and the setup scripts run from a fresh process started AFTER
        the pull — the running process holds the old app_update.py."""
        import sys as _sys
        calls = self._patch(monkeypatch, tmp_path)
        app_update.run_update(sudo_password='hunter2')
        cmds = self._cmds(calls)
        pull_i = next(i for i, c in enumerate(cmds) if c[:2] == ['git', 'pull'])
        post_i = next(i for i, c in enumerate(cmds) if c[-1] == '--post-pull')
        assert post_i > pull_i
        assert cmds[post_i] == [_sys.executable, '-m', 'ops.app_update', '--post-pull']
        # the password goes on stdin, never on a command line
        assert calls[post_i][1] == 'hunter2\n'
        assert not any('hunter2' in ' '.join(c) for c in cmds)

    def test_new_code_not_reporting_blocks_restart(self, monkeypatch, tmp_path):
        self._patch(monkeypatch, tmp_path, new_code_reports=False)
        r = app_update.run_update()
        assert r['ok'] is False
        assert any('SyntaxError' in line for line in r['log'])

    def test_pull_failure_stops_before_pip(self, monkeypatch, tmp_path):
        calls = self._patch(monkeypatch, tmp_path, pull=('', 'fatal: not possible to fast-forward'))
        r = app_update.run_update()
        assert r['ok'] is False
        assert not any('pip' in c or c[-1] == '--post-pull' for c in self._cmds(calls))

    def test_pip_failure_blocks_restart_flag(self, monkeypatch, tmp_path):
        self._patch(monkeypatch, tmp_path, pip=('', 'ERROR: No matching distribution'))
        r = app_update.run_update()
        assert r['ok'] is False

    def test_backup_failure_stops_everything(self, monkeypatch):
        import types

        def boom(label):
            raise RuntimeError('disk full')
        monkeypatch.setattr(app_update, 'is_git_install', lambda: True)
        fake_module(monkeypatch, 'ops.backup_restore', types.SimpleNamespace(create_backup=boom))
        calls = []
        monkeypatch.setattr(app_update, '_run',
                            lambda cmd, timeout=180: calls.append(cmd) or ('', ''))
        r = app_update.run_update()
        assert r['ok'] is False and calls == []     # no git ops at all


@pytest.mark.skipif(__import__('os').name == 'nt', reason='setup scripts are Linux only')
class TestSetupSteps:
    """A setup step is pending until it has run once with the current version
    of its script; sudo refusing it leaves it pending for the next try."""

    def _patch(self, monkeypatch, tmp_path, sudo_out=('done', ''),
               pip_out=('Requirement already satisfied: fastapi', ''), packages_done=True):
        monkeypatch.setattr(app_update, '_setup_stamp_path',
                            lambda: str(tmp_path / 'system_setup.json'))
        if packages_done:
            app_update._save_setup_stamp(
                {'requirements.txt': app_update._script_hash(app_update._requirements_path())})
        calls = []

        def fake_run(cmd, timeout=180, input_text=None):
            calls.append(cmd)
            return pip_out if 'pip' in cmd else sudo_out
        monkeypatch.setattr(app_update, '_run', fake_run)
        return calls

    def test_fresh_box_has_every_step_pending(self, monkeypatch, tmp_path):
        self._patch(monkeypatch, tmp_path, packages_done=False)
        names = [n for n, _ in app_update.pending_setup()]
        assert names == ['requirements.txt'] + [n for n, _ in app_update.SETUP_STEPS]
        assert 'setupNetwatch.sh' in names
        assert 'setupSwap.sh' in names

    def test_ran_steps_are_recorded_and_not_rerun(self, monkeypatch, tmp_path):
        calls = self._patch(monkeypatch, tmp_path)
        r = app_update.run_setup_steps()
        assert r['pending'] == [] and r['restart'] is False
        assert len(calls) == len(app_update.SETUP_STEPS)
        assert all(c[:2] == ['sudo', '-n'] for c in calls)
        calls.clear()
        app_update.run_setup_steps()
        assert calls == []                          # nothing left to do

    def test_changed_script_runs_again(self, monkeypatch, tmp_path):
        self._patch(monkeypatch, tmp_path)
        app_update.run_setup_steps()
        real = app_update._script_hash
        monkeypatch.setattr(app_update, '_script_hash',
                            lambda p: 'new' if p.endswith('setupNetwatch.sh') else real(p))
        assert [n for n, _ in app_update.pending_setup()] == ['setupNetwatch.sh']

    def test_unfinished_package_install_is_finished_and_asks_for_a_restart(self, monkeypatch, tmp_path):
        """An update the DM broke out of: code pulled, packages never installed."""
        calls = self._patch(monkeypatch, tmp_path, packages_done=False,
                            pip_out=('Successfully installed PyChromecast-14.1.1', ''))
        r = app_update.run_setup_steps()
        assert any('pip' in c for c in calls)
        assert r['restart'] is True and 'Python packages' not in r['pending']
        assert not app_update.packages_pending()

    def test_already_installed_packages_need_no_restart(self, monkeypatch, tmp_path):
        self._patch(monkeypatch, tmp_path, packages_done=False)
        r = app_update.run_setup_steps()
        assert r['restart'] is False and not app_update.packages_pending()

    def test_failed_package_install_stays_pending_and_never_restarts(self, monkeypatch, tmp_path):
        self._patch(monkeypatch, tmp_path, packages_done=False,
                    pip_out=('', 'ERROR: Could not build wheels for zeroconf'))
        r = app_update.run_setup_steps()
        assert 'Python packages' in r['pending'] and r['restart'] is False
        assert any('FAILED' in line for line in r['log'])

    def test_changed_requirements_make_packages_pending_again(self, monkeypatch, tmp_path):
        self._patch(monkeypatch, tmp_path)
        assert not app_update.packages_pending()
        real = app_update._script_hash
        monkeypatch.setattr(app_update, '_script_hash',
                            lambda p: 'new' if p.endswith('requirements.txt') else real(p))
        assert app_update.packages_pending()

    def test_sudo_refusal_stays_pending(self, monkeypatch, tmp_path):
        self._patch(monkeypatch, tmp_path, sudo_out=('', 'sudo: a password is required'))
        r = app_update.run_setup_steps()
        assert len(r['pending']) == len(app_update.SETUP_STEPS)
        assert any('SKIPPED' in line for line in r['log'])
        recorded = json.loads((tmp_path / 'system_setup.json').read_text())
        assert set(recorded) == {'requirements.txt'}      # no script recorded

    def test_password_goes_to_sudo_stdin(self, monkeypatch, tmp_path):
        seen = []
        self._patch(monkeypatch, tmp_path)
        monkeypatch.setattr(app_update, '_run',
                            lambda cmd, timeout=180, input_text=None:
                            seen.append((cmd, input_text)) or ('done', ''))
        app_update.run_setup_steps('pw')
        assert all(c[:3] == ['sudo', '-S', '-p'] and i == 'pw\n' for c, i in seen)


class TestAuthDetection:
    """'Not signed in to the code server' must produce the friendly login
    alert, not raw git-speak or a 30s hang-then-timeout."""

    @pytest.mark.parametrize('err', [
        "fatal: could not read Username for 'https://github.com': "
        "terminal prompts disabled",
        "fatal: could not read Password for 'https://x@github.com': "
        "No such device or address",
        "remote: Support for password authentication was removed on "
        "August 13, 2021.\nfatal: Authentication failed for 'https://...'",
        "git@github.com: Permission denied (publickey).\n"
        "fatal: Could not read from remote repository.",
        "Host key verification failed.\nfatal: Could not read from remote",
    ])
    def test_auth_failures_recognized(self, err):
        assert app_update.git_auth_needed('', err)
        assert app_update.git_failed('', err)      # still a failure overall

    def test_non_auth_failures_not_flagged(self):
        assert not app_update.git_auth_needed('', 'fatal: could not resolve host')
        assert not app_update.git_auth_needed('Already up to date.', '')

    def test_check_updates_gives_login_alert(self, monkeypatch):
        monkeypatch.setattr(app_update, 'is_git_install', lambda: True)
        monkeypatch.setattr(
            app_update, '_run',
            lambda cmd, timeout=180: ('', "fatal: could not read Username for "
                                          "'https://github.com': terminal prompts disabled"))
        d = app_update.check_updates()
        assert d['error'] == app_update.GIT_LOGIN_HELP

    def test_run_update_gives_login_alert_on_pull(self, monkeypatch):
        monkeypatch.setattr(app_update, 'is_git_install', lambda: True)

        class FakeBackup:
            @staticmethod
            def create_backup(label=''):
                return '/tmp/x.zip'
        import sys as _sys
        fake_module(monkeypatch, 'ops.backup_restore', FakeBackup)

        def fake_run(cmd, timeout=180, input_text=None):
            if cmd[:2] == ['git', 'stash']:
                return ('No local changes to save', '')
            if cmd[:2] == ['git', 'pull']:
                return ('', 'git@github.com: Permission denied (publickey).\n'
                            'fatal: Could not read from remote repository.')
            return ('', '')
        monkeypatch.setattr(app_update, '_run', fake_run)
        d = app_update.run_update()
        assert d['ok'] is False
        assert app_update.GIT_LOGIN_HELP in d['log']


class TestEndpoints:
    """The box restarts itself after a good update: a DM who closed the page
    during a slow update must not leave old code running on new files."""

    def _post(self, client, path, token):
        from conftest import auth
        return client.post(path, json={}, headers=auth(token))

    def test_good_update_restarts_without_the_page(self, client, dm_token, monkeypatch):
        restarts = []
        monkeypatch.setattr(app_update, 'run_update', lambda sudo_password=None: {'ok': True, 'log': []})
        monkeypatch.setattr(app_update, 'restart_app', lambda delay=3.0: restarts.append(delay))
        assert self._post(client, '/api/update/run', dm_token).json()['ok'] is True
        assert restarts == [5.0]

    def test_failed_update_does_not_restart(self, client, dm_token, monkeypatch):
        restarts = []
        monkeypatch.setattr(app_update, 'run_update', lambda sudo_password=None: {'ok': False, 'log': []})
        monkeypatch.setattr(app_update, 'restart_app', lambda delay=3.0: restarts.append(delay))
        self._post(client, '/api/update/run', dm_token)
        assert restarts == []

    def test_finish_setup_restarts_only_after_new_packages(self, client, dm_token, monkeypatch):
        import core.config as config
        restarts = []
        monkeypatch.setattr(config, 'INTEGRATIONS', True)
        monkeypatch.setattr(app_update, 'restart_app', lambda delay=3.0: restarts.append(delay))
        for flag in (False, True):
            monkeypatch.setattr(app_update, 'run_setup_steps',
                                lambda sudo_password=None, f=flag: {'log': [], 'pending': [], 'restart': f})
            self._post(client, '/api/update/setup', dm_token)
        assert restarts == [5.0]
