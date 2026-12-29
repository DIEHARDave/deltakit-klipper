#!/bin/bash
# Tests scripts/legacy_layout.sh (the V400's ~/printer_data made from links into
# FLSun's older layout) and switch_klipper.sh's lookup of Klipper's socket, in a
# throwaway HOME. Any Linux (WSL works), as a normal user:
#
#   bash test/test_legacy_layout.sh
set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LAYOUT="$REPO/scripts/legacy_layout.sh"
fails=0
check() {   # check <description> <command...>
    local what="$1"; shift
    if "$@"; then echo "ok   $what"; else echo "FAIL $what"; fails=$((fails + 1)); fi
}
new_home() {
    export HOME; HOME="$(mktemp -d)"
}
v400_home() {   # FLSun's V400 layout, as on Speeder Pad image V1.4
    new_home
    mkdir -p "$HOME/klipper_config/printer_1" "$HOME/klipper_logs" "$HOME/gcode_files/USB-Disk"
    cp "$REPO/test/v400/printer.cfg" "$HOME/klipper_config/printer_1/printer.cfg"
    echo '"Flsun-V400"' > "$HOME/klipper_config/printer_1/printername.cfg"
    echo "a.gcode" > "$HOME/gcode_files/a.gcode"
}
snapshot() { (cd "$HOME" && find klipper_config klipper_logs gcode_files | sort; cat klipper_config/printer_1/*); }

# --- V400: setup, again, use through the links, remove ------------------------------
v400_home
before="$(snapshot)"
bash "$LAYOUT" setup klipper > /dev/null
check "config links to klipper_config/printer_1" [ "$(readlink "$HOME/printer_data/config")" = "$HOME/klipper_config/printer_1" ]
check "logs links to klipper_logs" [ "$(readlink "$HOME/printer_data/logs")" = "$HOME/klipper_logs" ]
check "gcodes links to gcode_files" [ "$(readlink "$HOME/printer_data/gcodes")" = "$HOME/gcode_files" ]
check "comms and systemd are real folders" [ -d "$HOME/printer_data/comms" -a ! -L "$HOME/printer_data/comms" -a -d "$HOME/printer_data/systemd" ]
check "printer.cfg reachable as ~/printer_data/config/printer.cfg" [ -f "$HOME/printer_data/config/printer.cfg" ]
check "FLSun's folders unchanged by setup" [ "$(snapshot)" = "$before" ]
bash "$LAYOUT" setup klipper > /dev/null
bash "$LAYOUT" setup moonraker > /dev/null
check "setup twice lists each user once" [ "$(grep -cx klipper "$HOME/printer_data/.deltakit_legacy_layout")" = 1 ]
bash "$LAYOUT" status | grep -q "used by: klipper moonraker"
check "status names both users" [ $? = 0 ]
# What deltakit-klipper writes while installed.
echo "[include flsun_klipper/v400.cfg]" > "$HOME/printer_data/config/printer_upstream.cfg"
echo "v0.10.0-439-gdfa5afdf" > "$HOME/printer_data/flsun_klipper_mcu_version"
echo 'KLIPPER_ARGS=""' > "$HOME/printer_data/systemd/klipper_upstream.env"
check "printer_upstream.cfg lands in FLSun's printer_1" [ -f "$HOME/klipper_config/printer_1/printer_upstream.cfg" ]
bash "$LAYOUT" remove klipper > /dev/null
check "still there while moonraker uses it" [ -L "$HOME/printer_data/config" ]
bash "$LAYOUT" remove moonraker > /dev/null
check "printer_data gone after the last user" [ ! -e "$HOME/printer_data" ]
check "printer_upstream.cfg kept in FLSun's folder" [ -f "$HOME/klipper_config/printer_1/printer_upstream.cfg" ]
rm "$HOME/klipper_config/printer_1/printer_upstream.cfg"
check "FLSun's folders exactly as before" [ "$(snapshot)" = "$before" ]
bash "$LAYOUT" remove klipper > /dev/null
check "remove without a layout does nothing" [ $? = 0 -a ! -e "$HOME/printer_data" ]
rm -rf "$HOME"

# --- A printer with its own printer_data (T1, or a V400 after Guilouz's guide) -----
new_home
mkdir -p "$HOME/printer_data/config"; echo "[mcu]" > "$HOME/printer_data/config/printer.cfg"
bash "$LAYOUT" setup klipper > /dev/null
check "own printer_data: setup leaves it alone" [ ! -L "$HOME/printer_data/config" -a ! -e "$HOME/printer_data/.deltakit_legacy_layout" ]
bash "$LAYOUT" remove klipper > /dev/null
check "own printer_data: remove leaves it alone" [ -f "$HOME/printer_data/config/printer.cfg" ]
rm -rf "$HOME"

# --- Refusals -----------------------------------------------------------------------
v400_home
mkdir -p "$HOME/printer_data"; echo x > "$HOME/printer_data/something"
bash "$LAYOUT" setup klipper > /dev/null 2>&1
check "refuses a foreign non-empty printer_data" [ $? != 0 -a ! -e "$HOME/printer_data/config" ]
rm -rf "$HOME"
new_home
bash "$LAYOUT" setup klipper > /dev/null 2>&1
check "refuses when there's no printer.cfg anywhere" [ $? != 0 ]
rm -rf "$HOME"

# --- Printers DeltaKit has no config for: refused before anything changes -----------
refused() {   # refused <description>: setup fails, names the printer, changes nothing
    local before out rc
    before="$(cd "$HOME" && find . | sort)"
    out="$(bash "$LAYOUT" setup klipper 2>&1)"; rc=$?
    check "$1" [ $rc != 0 -a "${out#*Super Racer}" != "$out" -a "$(cd "$HOME" && find . | sort)" = "$before" ]
}
SR="$REPO/test/sr/printer.cfg"
v400_home; P="$HOME/klipper_config/printer_1/printer.cfg"
cp "$SR" "$P"
refused "Super Racer on FLSun's layout: refused"
sed 's/$/\r/' "$SR" > "$P"
refused "Super Racer with Windows line ends: refused"
sed 's/tmc2209 /tmc_none /' "$SR" > "$P"
refused "Super Racer without its TMC2209 sections: refused"
sed 's/^print_radius: 132/print_radius: 132 # was 150/' "$SR" > "$P"
refused "a comment after print_radius doesn't count"
cp "$SR" "$P"
FLSUN_KLIPPER_MODEL=v400 bash "$LAYOUT" setup klipper > /dev/null 2>&1
check "FLSUN_KLIPPER_MODEL=v400 skips the refusal" [ $? = 0 ]
bash "$LAYOUT" remove klipper > /dev/null
check "remove works on any printer" [ $? = 0 -a ! -e "$HOME/printer_data" ]
echo "[include flsun_klipper/v400.cfg]" > "$HOME/klipper_config/printer_1/printer_upstream.cfg"
bash "$LAYOUT" setup klipper > /dev/null 2>&1
check "a printer already set up as a V400 isn't refused" [ $? = 0 ]
rm -rf "$HOME"
new_home; mkdir -p "$HOME/printer_data/config"
cp "$SR" "$HOME/printer_data/config/printer.cfg"
refused "Super Racer with its own printer_data: refused"
for model in . s1 v400; do
    cp "$REPO/test/$model/printer.cfg" "$HOME/printer_data/config/printer.cfg"
    bash "$LAYOUT" setup klipper > /dev/null 2>&1
    check "test/$model/printer.cfg: not refused" [ $? = 0 ]
done
rm -rf "$HOME"

# --- switch_klipper.sh: Klipper's socket from Moonraker's config --------------------
new_home
MR_CONF="$HOME/moonraker.conf"
eval "$(sed -n '/^service_env()/,/^}/p; /^klippy_socket()/,/^}/p; /^klippy_pty()/,/^}/p' "$REPO/scripts/switch_klipper.sh")"
HOME_PI=/home/pi
# Stand-in for systemctl show: FLSun's V400 services.
systemctl() {
    case "$2" in
        moonraker) echo "MOONRAKER_CONF=$MR_CONF MOONRAKER_LOG=/home/pi/klipper_logs/moonraker-1.log" ;;
        klipper) echo "KLIPPER_CONFIG=/home/pi/klipper_config/printer_1/printer.cfg KLIPPER_SOCKET=/tmp/klippy_uds-1 KLIPPER_PRINTER=/tmp/printer-1" ;;
    esac
}
printf '[server]\nhost: 0.0.0.0\nklippy_uds_address: /tmp/klippy_uds-1\n' > "$MR_CONF"
check "V400: socket from MOONRAKER_CONF" [ "$(klippy_socket)" = /tmp/klippy_uds-1 ]
check "V400: pty from KLIPPER_PRINTER" [ "$(klippy_pty)" = /tmp/printer-1 ]
printf '[server]\nklippy_uds_address = ~/printer_data/comms/klippy.sock  # comment\n' > "$MR_CONF"
check "~ and comments in klippy_uds_address" [ "$(klippy_socket)" = /home/pi/printer_data/comms/klippy.sock ]
printf '[server]\nhost: 0.0.0.0\n' > "$MR_CONF"
check "no klippy_uds_address: Moonraker's default" [ "$(klippy_socket)" = /home/pi/printer_data/comms/klippy.sock ]
systemctl() { :; }   # the T1: nothing inline, moonraker.conf in printer_data
check "T1: pty in printer_data/comms" [ "$(klippy_pty)" = /home/pi/printer_data/comms/klippy.serial ]
check "T1: socket default without a readable moonraker.conf" [ "$(klippy_socket)" = /home/pi/printer_data/comms/klippy.sock ]
rm -rf "$HOME"

[ $fails = 0 ] && echo "All passed" || { echo "$fails failed"; exit 1; }
