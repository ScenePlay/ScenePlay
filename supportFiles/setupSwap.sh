#!/usr/bin/env bash
# Give a Raspberry Pi at least 1 GB of zram swap, so it cannot run out of swap
# and reset itself.
#
# What was seen on a Pi Zero 2 W (Dec 2026): Raspberry Pi OS sizes its zram swap
# at 1 x RAM (415 MB there), and ScenePlay plus the desktop fill most of that
# within minutes of boot. The desktop's daily "Checking for updates" then needs
# about 480 MB in all; once swap reads 0 while an LED pattern is animating, the
# whole box resets (hardware watchdog) with the LEDs frozen on their last frame.
# With a 1 GB cap the same check leaves over 550 MB free. The data compresses
# about 4:1, so the larger cap costs little real memory.
#
# Runs on every install and only ever raises the cap:
#   - under 1 GB of RAM (Pi Zero, Pi 3): cap set to 1 GB, live at next restart
#   - 1 GB of RAM or more: the OS default is already 1 GB or more — left alone
#   - no rpi-swap (older Raspberry Pi OS, other Linux): left alone
# Idempotent — safe to re-run.
#
# Usage: sudo bash supportFiles/setupSwap.sh
set -u

SWAP_MIB=1024
DROPIN=/etc/rpi/swap.conf.d/50-sceneplay.conf

if [[ $EUID -ne 0 ]]; then
    echo "Run as root: sudo bash $0" >&2
    exit 1
fi

# Only where Raspberry Pi OS's rpi-swap manages swap (Trixie and newer).
if [[ ! -f /etc/rpi/swap.conf && ! -d /usr/lib/rpi-swap ]]; then
    echo "rpi-swap is not managing swap here — swap left alone."
    exit 0
fi

RAM_MIB=$(( $(awk '/^MemTotal:/ {print $2}' /proc/meminfo) / 1024 ))
if (( RAM_MIB >= SWAP_MIB )); then
    echo "This box has ${RAM_MIB} MB of RAM: its default swap is already ${SWAP_MIB} MB or more — left alone."
    exit 0
fi

WANT="# ScenePlay (supportFiles/setupSwap.sh): the default zram swap cap (1 x RAM,
# ${RAM_MIB} MB here) fills up and the box resets; the data compresses about 4:1,
# so a larger cap costs little real memory.
[Zram]
FixedSizeMiB=$SWAP_MIB"
if [[ -f "$DROPIN" && "$(cat "$DROPIN")" == "$WANT" ]]; then
    echo "Swap cap already set to ${SWAP_MIB} MB."
else
    mkdir -p "$(dirname "$DROPIN")"
    printf '%s\n' "$WANT" > "$DROPIN"
    echo "Swap cap set to ${SWAP_MIB} MB — takes effect the next time this box restarts."
fi
