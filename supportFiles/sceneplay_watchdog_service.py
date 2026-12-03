#!/usr/bin/env python3
"""ScenePlay watchdog: restart the app when it stops answering /isAlive.

Runs as its own service on SYSTEM python3 (needs only `requests`).

A slow answer is not a dead app. A small box (a Pi Zero 2 W) can take well
over five seconds to answer while a download is being converted, and the app
needs a minute or two to start. Killing it then only makes things worse: the
download is cut off and the restart is the heaviest moment of all. So:

  * no ws.py process at all  -> start it now (nothing to wait for);
  * ws.py is there but quiet -> restart it only after FAILS_BEFORE_RESTART
    checks in a row have failed;
  * after every start it is left alone for STARTUP_GRACE seconds.
"""

import os
import signal
import subprocess
import time

import requests

# Configuration
URL = "http://localhost:8086/isAlive"
SCRIPT_PATH = os.path.expanduser("~/Desktop/ScenePlay.sh")
CHECK_INTERVAL = 30         # seconds between checks
REQUEST_TIMEOUT = 20        # seconds one check waits for an answer
FAILS_BEFORE_RESTART = 4    # checks in a row that must fail (about 2 to 3 minutes)
STARTUP_GRACE = 150         # seconds the app is left alone after a (re)start
FIRST_CHECK = 60            # seconds after boot before the first check

stored_pid = None
store_watch_manage = 1
fails = 0


def probe():
    """True when the app answered properly. Remembers its pid and switch."""
    global stored_pid, store_watch_manage
    try:
        response = requests.get(URL, timeout=REQUEST_TIMEOUT)
        if response.status_code != 200:
            return False
        data = response.json()
        if data.get("isAlive") == "true":
            stored_pid = data.get("pid")
            store_watch_manage = data.get("WatchManage")
        return True
    except (requests.RequestException, ValueError):
        return False


def app_running():
    """A ws.py process exists (answering or not). True when it cannot be told."""
    try:
        return subprocess.run(["pgrep", "-f", "ws.py"], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return True


def check_service():
    """One check. Returns the seconds to wait before the next one."""
    global fails
    if probe():
        fails = 0
        return CHECK_INTERVAL
    try:
        managed = int(store_watch_manage) == 1
    except (TypeError, ValueError):
        managed = True
    if not managed:
        fails = 0
        return CHECK_INTERVAL
    if not app_running():
        fails = 0
        print(f"ScenePlay is not running. Starting it at {time.strftime('%d/%m/%y   %H:%M:%S')}")
        start_application()
        return STARTUP_GRACE
    fails += 1
    if fails < FAILS_BEFORE_RESTART:
        print(f"No answer from ScenePlay ({fails} of {FAILS_BEFORE_RESTART}) at {time.strftime('%d/%m/%y   %H:%M:%S')}")
        return CHECK_INTERVAL
    fails = 0
    handle_failure()
    return STARTUP_GRACE


def handle_failure():
    global stored_pid
    if stored_pid:
        print(f"Service is down. Killing PID {stored_pid} and restarting... at {time.strftime('%d/%m/%y   %H:%M:%S')}")
        try:
            os.kill(stored_pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, TypeError, ValueError):
            print(f"PID {stored_pid} not found, it may have already stopped.")
        stored_pid = None
    start_application()


def start_application():
    print("Starting application...")
    subprocess.Popen(["bash", SCRIPT_PATH])


if __name__ == "__main__":
    time.sleep(FIRST_CHECK)
    while True:
        time.sleep(check_service())
