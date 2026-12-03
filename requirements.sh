#!/bin/bash
#if xhost >& /dev/null ; then echo "Display exists"
sudo apt-get update
sudo apt-get -y upgrade
sudo apt-get -y install mpg123
sudo apt-get -y install python3-pip
sudo apt-get -y install python3-venv
sudo apt-get -y install mpv
# ffmpeg: yt-dlp extract/merge + relay_audio_stream encoding (ws.py warns at
# boot if it's missing; mpv does NOT provide the ffmpeg CLI)
sudo apt-get -y install ffmpeg
sudo apt-get -y install sqlite3
# git: ScenePlay keeps yt-dlp current from its git repository
sudo apt-get -y install git
# socat is no longer needed (mpv IPC is written by Python since 2.0)
# pactl: relay_audio_stream's pulse backend (works against pipewire-pulse too;
# desktop images ship it, Lite/server images don't)
sudo apt-get -y install pulseaudio-utils
# Bluetooth speakers (Utilities -> Bluetooth Speakers): bluez for pairing, and
# the Bluetooth plugin of whichever sound service this box ALREADY runs. A
# sound service is never installed here: on a Lite image mpv plays straight to
# ALSA, adding one would change how HDMI audio behaves, and the card simply
# reports "not available" there.
sudo apt-get -y install bluez
if dpkg -s pipewire >/dev/null 2>&1; then
    sudo apt-get -y install libspa-0.2-bluetooth
elif dpkg -s pulseaudio >/dev/null 2>&1; then
    sudo apt-get -y install pulseaudio-module-bluetooth
else
    printf "No PipeWire / PulseAudio on this box: Bluetooth speakers will show as not available.\n"
fi
sudo usermod -aG bluetooth "$USER" || true
sudo rfkill unblock bluetooth 2>/dev/null || true
# requests for SYSTEM python3: sceneplay_watchdog_service.py runs outside the
# venv (systemd user service), and Lite images don't ship python3-requests
sudo apt-get -y install python3-requests

# Password-less sudo for the account that runs ScenePlay. The app calls sudo
# from a background service with no terminal (LED worker start/stop, Restart
# Computer, cron reboot, the nginx upload-size fix in Update): a password
# prompt there just fails silently and the LED strip never starts. One
# drop-in file, validated by visudo and removed again if it does not parse.
SUDOERS_FILE=/etc/sudoers.d/010_sceneplay
if [ ! -f "$SUDOERS_FILE" ]; then
    printf "Granting %s password-less sudo (%s)\n" "$USER" "$SUDOERS_FILE"
    echo "$USER ALL=(ALL) NOPASSWD:ALL" | sudo tee "$SUDOERS_FILE" >/dev/null
    sudo chmod 440 "$SUDOERS_FILE"
    if ! sudo visudo -c -f "$SUDOERS_FILE" >/dev/null; then
        sudo rm -f "$SUDOERS_FILE"
        printf "WARNING: sudoers rule rejected and removed — LED support needs password-less sudo (see README Step 2)\n"
    fi
fi

is_raspberry_pi() {
    local CPUINFO_PATH="/proc/cpuinfo"
    if [[ ! -e "$CPUINFO_PATH" ]]; then
        return 1
    fi
    # The Raspberry Pi's architecture is armv6l or aarch64 (for newer models).
    # The uname -m command returns the architecture of the system.
    # The case statement checks if the result is either armv6l or aarch64.
    # If it is, the function returns 0 (true), meaning this is a Raspberry Pi.
    # If it is not, the function returns 1 (false), meaning this is not a Raspberry Pi.
    case "$(uname -m)" in
        armv6l|aarch64) return 0 ;;
        *) return 1 ;;
    esac
}

python3 -m venv ~/ScenePlay
source ~/ScenePlay/bin/activate
BREAK_SYSTEM_PACKAGES=""
if is_raspberry_pi; then
    BREAK_SYSTEM_PACKAGES="--break-system-packages"
fi
pip3 install -r ~/ScenePlay/requirements.txt $BREAK_SYSTEM_PACKAGES

# yt-dlp: fetch it and do its one-time setup NOW rather than on the first
# import. On a small box (Pi Zero 2 W) that setup compiles about 1,000 files;
# doing it while the app is also downloading a song is what hangs the machine.
# A failure here is not fatal: ScenePlay fetches it later, when idle.
printf "Preparing yt-dlp (a few minutes on a Pi Zero)\n"
(cd ~/ScenePlay && python3 -m media.ytdlp_source) || printf "Note: yt-dlp was not prepared; ScenePlay will do it when it runs.\n"

# LED support: led_Run.py runs via `sudo python3` (system Python, not the
# venv), so its libraries must be installed with sudo — but only on a Pi.
if is_raspberry_pi; then
    # The Pi LED stack pulls in lgpio. Newer Pi OS / Python releases have no prebuilt
    # wheel for it, so pip compiles it from source — which needs swig, the
    # lgpio headers and the Python headers ("command 'swig' failed: No such
    # file or directory" otherwise). python3-lgpio gives system Python a
    # ready-made copy so pip usually doesn't have to build it at all.
    sudo apt-get -y install swig liblgpio-dev python3-dev python3-lgpio
    # Plain install, never --force-reinstall: with --break-system-packages
    # that made pip tear out apt-managed modules (lgpio, RPi.GPIO, pyserial,
    # typing_extensions ...) and die half-way with "uninstall-no-record-file".
    sudo pip3 install rpi_ws281x adafruit-circuitpython-neopixel adafruit-blinka $BREAK_SYSTEM_PACKAGES
    # Blinka 10 stopped pulling its Pi backends in as install dependencies: it
    # checks for them when `board` is imported and, on a console, stops at
    # "Blinka detected missing or outdated platform dependencies ... [Y/n]".
    # The PWM backend is the one nothing above brings in. The strip does not
    # use it, so a failed install is not fatal (led_Run.py skips that check).
    # gpiod is left to this package's own dependency so pip keeps the
    # apt-managed python3-libgpiod instead of trying to replace it.
    sudo pip3 install "adafruit-blinka-raspberry-pi-pwm>=1.0.2" $BREAK_SYSTEM_PACKAGES \
        || printf "Note: adafruit-blinka-raspberry-pi-pwm did not install; NeoPixel LEDs do not need it.\n"
    # Raspberry Pi 5: its RP1 chip broke the rpi_ws281x (PWM/DMA) path, so the
    # strip is driven through the RP1 PIO block instead — Adafruit's Blinka
    # Pi 5 driver plugs into the same neopixel.NeoPixel() call led_Run.py
    # already makes. The Raspberry Pi OS kernel's rp1-pio driver exposes PIO as
    # /dev/pio0; ScenePlay refuses to drive LEDs on a Pi 5 until it exists.
    if grep -q "Raspberry Pi 5" /proc/cpuinfo 2>/dev/null; then
        sudo pip3 install --pre adafruit-blinka-raspberry-pi5-neopixel $BREAK_SYSTEM_PACKAGES
        if [ -e /dev/pio0 ]; then
            printf "Raspberry Pi 5: PIO device /dev/pio0 present — LED output enabled.\n"
        else
            printf "\nRaspberry Pi 5: /dev/pio0 is MISSING, so LEDs stay off until the kernel is current.\n"
            printf "  (The RP1 PIO driver ships with the Raspberry Pi OS kernel; apt full-upgrade brings it in.)\n"
            printf "  Run:  sudo apt update && sudo apt full-upgrade -y && sudo reboot\n"
            printf "  then check:  ls -l /dev/pio0   (kernel: uname -r)\n\n"
        fi
    fi
fi
deactivate

# Every shell script the app or the DM runs — git on Windows/exFAT checkouts
# and the zip download drop the executable bit. media/mpv.sh is the video
# player: without +x the video worker cannot start mpv at all.
chmod +x ~/ScenePlay/*.sh ~/ScenePlay/media/*.sh ~/ScenePlay/ops/*.sh ~/ScenePlay/scripts/*.sh \
         ~/ScenePlay/supportFiles/*.sh ~/ScenePlay/processMedia/*.sh 2>/dev/null

printf "Setup AutoStart\n"
cd ~/ScenePlay/supportFiles
source ~/ScenePlay/supportFiles/setupAutoStart.sh

