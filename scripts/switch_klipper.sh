#!/bin/bash
# Switch the FLSun T1 Pro, T1, S1 or V400 between FLSun's stock Klipper and upstream Klipper.
#
#   sudo ~/deltakit-klipper/scripts/switch_klipper.sh upstream   ~/klipper-upstream, printer_upstream.cfg
#   sudo ~/deltakit-klipper/scripts/switch_klipper.sh stock      FLSun's ~/klipper, printer.cfg
#   ~/deltakit-klipper/scripts/switch_klipper.sh status          which one is set up, and its state
#
# Upstream is a systemd drop-in that overrides only the Python, the Klipper path and
# the config file. FLSun's klipper.service and klipper.env are never edited; "stock"
# removes the drop-in. Both refuse to switch during a print.
#
# FLSun's Klipper only talks to FLSun's mainboard firmware. "stock" refuses while the
# mainboard runs anything else (upstream Klipper records the version it reports, see
# extras/deltakit_mcu_version.py). After flashing FLSun's firmware back, "stock --force".
set -u
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOME_PI=/home/pi
DROPIN_DIR=/etc/systemd/system/klipper.service.d
DROPIN=$DROPIN_DIR/flsun_klipper_upstream.conf
ENV_UP=$HOME_PI/printer_data/systemd/klipper_upstream.env
LOG=$HOME_PI/printer_data/logs/klippy.log
MOONRAKER=http://127.0.0.1:7125
MCU_VERSION_FILE=$HOME_PI/printer_data/flsun_klipper_mcu_version
STOCK_MCU_VERSION=v0.10.0-439-gdfa5afdf   # T1 Pro
STOCK_T1_VERSION=v1.0.6.3                 # regular T1, as v1.0.6.3-18-g9d78b20

state() {
    curl -s -m 5 "$MOONRAKER/printer/objects/query?webhooks=state&print_stats=state" \
        | grep -oE '"state": ?"[a-z]+"' | cut -d'"' -f4 | paste -sd' '
}

refuse_if_printing() {
    case " $(state) " in
        *" printing "*|*" paused "*) echo "A print is running; not switching."; exit 1 ;;
    esac
}

wait_ready() {
    for _ in $(seq 1 45); do
        sleep 2
        case " $(state) " in *" ready "*) echo "Klipper is ready."; return 0 ;; esac
    done
    echo "Klipper isn't ready after 90 s (state: $(state)). Last lines of klippy.log:"
    tail -15 "$LOG"
    return 1
}

need_root() { [ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }; }

# The status page on the touchscreen while Klipper switches (DeltaKit
# Updater's screen_status.py; without it, the switch is the same).
SCREEN_STATUS=$HOME_PI/deltakit-updater/screen_status.py
screen_busy() {   # heading line
    [ -f "$SCREEN_STATUS" ] || return 0
    # --wait: the page is up before Klipper restarts and takes the CPU.
    /usr/bin/python3 "$SCREEN_STATUS" show --title Klipper --pid $$ --wait 15 \
        --heading "$1" --line "$2" >/dev/null 2>&1 || true
}
screen_end() {    # ok|error heading line
    [ -f "$SCREEN_STATUS" ] || return 0
    if [ "$1" = ok ]; then
        /usr/bin/python3 "$SCREEN_STATUS" show --title Klipper --tone ok --no-hold \
            --expires 10 --heading "$2" --line "$3" >/dev/null 2>&1 || true
    else
        /usr/bin/python3 "$SCREEN_STATUS" show --title Klipper --tone error --no-hold \
            --heading "$2" --line "$3" >/dev/null 2>&1 || true
    fi
}

# Restarts Klipper and waits for it, with the status page (screen_busy,
# before anything changes) up meanwhile.
restart_and_wait() {   # name
    systemctl daemon-reload
    systemctl restart klipper
    echo "Switched to $1."
    if wait_ready; then
        screen_end ok "Switched to $1" "Klipper is ready."
        return 0
    fi
    screen_end error "$1 isn't ready" "Klipper isn't ready after the switch: see klippy.log."
    return 1
}

# The mainboard firmware upstream Klipper last saw; empty if it never recorded one.
mcu_version() { cat "$MCU_VERSION_FILE" 2>/dev/null | tr -d '[:space:]'; }

# FLSun's own mainboard firmware, on the T1 Pro or the regular T1.
is_stock() {
    case "$1" in "$STOCK_MCU_VERSION"|"$STOCK_T1_VERSION"|"$STOCK_T1_VERSION"-*) return 0 ;; esac
    return 1
}

# Where Moonraker looks for Klipper: klippy_uds_address in Moonraker's config (FLSun's
# V400 Moonraker: /tmp/klippy_uds-1), else Moonraker's default in printer_data/comms.
# The config is MOONRAKER_CONF of moonraker.service (the V400's), else the usual one.
service_env() {
    systemctl show "$1" -p Environment --value 2>/dev/null | tr ' ' '\n' | sed -n "s/^$2=//p" | head -1
}
klippy_socket() {
    local conf s
    conf=$(service_env moonraker MOONRAKER_CONF)
    [ -n "$conf" ] || conf=$HOME_PI/printer_data/config/moonraker.conf
    s=$(sed -n 's/^[[:space:]]*klippy_uds_address[[:space:]]*[:=][[:space:]]*\([^#[:space:]]*\).*/\1/p' "$conf" 2>/dev/null | head -1)
    s=${s/#\~/$HOME_PI}
    echo "${s:-$HOME_PI/printer_data/comms/klippy.sock}"
}
# The serial pseudo-terminal: where FLSun's service put it (the V400's KLIPPER_PRINTER),
# else printer_data/comms.
klippy_pty() {
    local p
    p=$(service_env klipper KLIPPER_PRINTER)
    echo "${p:-$HOME_PI/printer_data/comms/klippy.serial}"
}

refuse_if_flashed() {
    local v; v=$(mcu_version)
    [ -n "$v" ] && ! is_stock "$v" || return 0
    echo "The mainboard runs firmware $v, not FLSun's ($STOCK_MCU_VERSION, or $STOCK_T1_VERSION on the regular T1)."
    echo "FLSun's Klipper can't talk to it, so the service stays on upstream Klipper."
    echo "Upstream Klipper runs MEASURING_RESONANCES / SHAPER_CALIBRATE on this firmware itself."
    echo "To go back anyway, flash FLSun's firmware back first:"
    echo "  T1 Pro:      sudo python3 $REPO_DIR/mcu/mcu_update.py rollback"
    echo "  regular T1:  sudo $HOME_PI/klippy-env-upstream/bin/python $REPO_DIR/mcu/t1_flash.py rollback --backup <your backup .bin>"
    echo "then run: switch_klipper.sh stock --force"
    exit 1
}

case "${1:-status}" in
upstream)
    need_root
    for f in $HOME_PI/klipper-upstream/klippy/klippy.py \
             $HOME_PI/klippy-env-upstream/bin/python \
             $HOME_PI/printer_data/config/printer_upstream.cfg \
             "$REPO_DIR/scripts/flsun_klipper_cfg.py"; do
        [ -e "$f" ] || { echo "Missing $f; run install.sh first."; exit 1; }
    done
    refuse_if_printing
    screen_busy "Switching to DeltaKit Klipper" "Klipper restarts; this takes about a minute."
    cat > "$ENV_UP" <<EOF
KLIPPER_ARGS="$HOME_PI/klipper-upstream/klippy/klippy.py $HOME_PI/printer_data/config/printer_upstream.cfg -I $(klippy_pty) -l $LOG -a $(klippy_socket)"
EOF
    chown pi:pi "$ENV_UP"
    mkdir -p "$DROPIN_DIR"
    cat > "$DROPIN" <<EOF
# Written by deltakit-klipper (switch_klipper.sh). Delete it, or run
# "sudo $REPO_DIR/scripts/switch_klipper.sh stock", to go back to FLSun's Klipper.
[Service]
WorkingDirectory=$HOME_PI/klipper-upstream
EnvironmentFile=
EnvironmentFile=$ENV_UP
ExecStartPre=-/usr/bin/python3 $REPO_DIR/scripts/flsun_klipper_cfg.py includes
ExecStart=
ExecStart=$HOME_PI/klippy-env-upstream/bin/python \$KLIPPER_ARGS
EOF
    restart_and_wait "DeltaKit Klipper"
    ;;
stock)
    need_root
    [ "${2:-}" = --force ] || refuse_if_flashed
    refuse_if_printing
    screen_busy "Switching to FLSun's stock Klipper" "Klipper restarts; this takes about a minute."
    rm -f "$DROPIN"
    rmdir "$DROPIN_DIR" 2>/dev/null
    restart_and_wait "FLSun's stock Klipper"
    ;;
status)
    if [ -f "$DROPIN" ]; then echo "Set up: upstream Klipper"; else echo "Set up: FLSun's stock Klipper"; fi
    echo "Klipper: $(state)"
    echo "Mainboard firmware: $(mcu_version || true)"
    ;;
*)
    echo "usage: switch_klipper.sh upstream|stock [--force]|status"; exit 1 ;;
esac
