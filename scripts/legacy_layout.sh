#!/bin/bash
# The ~/printer_data folder that DeltaKit expects, on a printer that keeps FLSun's
# older layout (the FLSun V400's Speeder Pad image: ~/klipper_config/printer_1,
# ~/klipper_logs, ~/gcode_files).
#
#   legacy_layout.sh setup <user>    make ~/printer_data, add <user> (klipper, ...)
#   legacy_layout.sh remove <user>   drop <user>; the last one out takes it away
#   legacy_layout.sh status          what is set up
#
# Nothing of FLSun's is moved or changed. ~/printer_data holds symlinks into the
# old folders, plus folders FLSun's software never uses:
#
#   ~/printer_data/config  -> ~/klipper_config/printer_1
#   ~/printer_data/logs    -> ~/klipper_logs
#   ~/printer_data/gcodes  -> ~/gcode_files
#   ~/printer_data/comms, ~/printer_data/systemd   (new, real folders)
#
# So FLSun's Klipper, Moonraker, KlipperScreen and its printer-switch and factory
# reset scripts (which hardcode the old paths) keep working, and removing
# ~/printer_data puts the pad back exactly as it was. The marker file lists the
# DeltaKit parts using the layout; "remove" only takes it away when none is left.
#
# Run as the pi user. Does nothing on a printer that has its own ~/printer_data.
#
# setup is the first thing each installer runs, so it also refuses, before
# anything is changed, the printers DeltaKit would take for a T1 Pro but has no
# config for: FLSun's Super Racer and the Speeder Pad's other printers.
# FLSUN_KLIPPER_MODEL=v400 skips that, for a V400 it doesn't recognize.
#
# Shared, unchanged, by deltakit-klipper (scripts/legacy_layout.sh),
# deltakit-moonraker and deltakit-updater (legacy_layout.sh): keep the copies
# the same.
set -eu

DATA="${HOME}/printer_data"
MARKER="${DATA}/.deltakit_legacy_layout"
LINKS="config:klipper_config/printer_1 logs:klipper_logs gcodes:gcode_files"
DIRS="comms systemd"

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

is_legacy() { [ -f "${HOME}/klipper_config/printer_1/printer.cfg" ]; }
users() { grep -v '^#' "$MARKER" 2>/dev/null | sed '/^$/d' || true; }

# The V400: TMC2209 drivers and a print radius of 145 mm or more, the same test as
# is_v400() in deltakit-klipper's flsun_klipper_cfg.py. Succeeds for a printer to
# refuse: one with TMC2209 drivers (the T1s have TMC5160, the S1s none) or FLSun's
# Speeder Pad layout that isn't a V400. The Super Racer's radius is 132 mm.
unsupported() {
    local cfg="${DATA}/config/printer.cfg" upstream
    [ -f "$cfg" ] || cfg="${HOME}/klipper_config/printer_1/printer.cfg"
    [ -f "$cfg" ] || return 1
    [ "${FLSUN_KLIPPER_MODEL:-}" != v400 ] || return 1
    # Set up before: that file says which printer it is.
    upstream="$(dirname "$cfg")/printer_upstream.cfg"
    if grep -qsE '^\[include flsun_klipper/(v400|s1|s1_pro|t1_pro)\.cfg\]' "$upstream"; then return 1; fi
    awk -v pad="$(is_legacy && echo 1 || echo 0)" '
        /^#\*#/ { exit }
        { sub(/\r$/, ""); sub(/[#;].*/, ""); sub(/[ \t]+$/, "") }
        /^\[/ { section = $0; if (section ~ /^\[tmc2209[ \t]+stepper_a\]$/) tmc = 1 }
        section == "[printer]" && /^print_radius[ \t]*[:=]/ { split($0, part, /[:=]/); radius = part[2] + 0 }
        END { v400 = tmc && radius >= 145; exit !((tmc || pad) && !v400) }
    ' "$cfg"
}

cmd_setup() {
    local user="$1" name target
    if unsupported; then
        die "DeltaKit doesn't support this printer yet: it looks like FLSun's Super Racer, or another Speeder Pad printer that isn't a V400. Nothing was changed. (If it is a V400, set FLSUN_KLIPPER_MODEL=v400 and run the installer again.)"
    fi
    if [ -f "${DATA}/config/printer.cfg" ] && [ ! -f "$MARKER" ]; then
        return 0    # the printer's own ~/printer_data: nothing to do
    fi
    is_legacy || die "neither ${DATA}/config/printer.cfg nor ${HOME}/klipper_config/printer_1/printer.cfg found"
    if [ ! -f "$MARKER" ]; then
        if [ -e "$DATA" ] && [ -n "$(ls -A "$DATA" 2> /dev/null)" ]; then
            die "${DATA} exists but has no printer.cfg in config/; move it out of the way first"
        fi
        msg "FLSun's older folder layout: making ${DATA} from links into it (nothing is moved)"
        mkdir -p "$DATA"
        printf '# Written by DeltaKit (legacy_layout.sh). The DeltaKit parts using\n# this ~/printer_data, one per line. Remove them with legacy_layout.sh remove.\n' > "$MARKER"
    fi
    for pair in $LINKS; do
        name="${pair%%:*}"; target="${HOME}/${pair#*:}"
        mkdir -p "$target"
        if [ -L "${DATA}/${name}" ]; then
            [ "$(readlink "${DATA}/${name}")" = "$target" ] || die "${DATA}/${name} links elsewhere: $(readlink "${DATA}/${name}")"
        elif [ -e "${DATA}/${name}" ]; then
            die "${DATA}/${name} exists and isn't DeltaKit's link"
        else
            ln -s "$target" "${DATA}/${name}"
        fi
    done
    for name in $DIRS; do mkdir -p "${DATA}/${name}"; done
    users | grep -qx "$user" || echo "$user" >> "$MARKER"
}

cmd_remove() {
    local user="$1" left pair name
    [ -f "$MARKER" ] || return 0
    left="$(users | grep -vx "$user" || true)"
    { printf '# Written by DeltaKit (legacy_layout.sh). The DeltaKit parts using\n# this ~/printer_data, one per line. Remove them with legacy_layout.sh remove.\n'
      [ -z "$left" ] || printf '%s\n' "$left"; } > "${MARKER}.tmp"
    mv "${MARKER}.tmp" "$MARKER"
    if [ -n "$left" ]; then
        msg "${DATA} stays: still used by $(echo $left)"
        return 0
    fi
    msg "Removing ${DATA} (the links into FLSun's folders; FLSun's files stay)"
    for pair in $LINKS; do
        name="${pair%%:*}"
        if [ -L "${DATA}/${name}" ]; then rm -f "${DATA}/${name}"; fi
    done
    rm -f "$MARKER"
    # comms holds only sockets; systemd only DeltaKit's env files; the
    # flsun_klipper_* state files belong to deltakit-klipper.
    rm -rf "${DATA}/comms"
    rm -f "${DATA}"/flsun_klipper_*
    rm -f "${DATA}"/systemd/*_upstream.env
    rmdir "${DATA}/systemd" 2> /dev/null || true
    if ! rmdir "$DATA" 2> /dev/null; then
        msg "Kept ${DATA}: it still holds $(ls -A "$DATA" | paste -sd' ')"
    fi
}

cmd_status() {
    if [ ! -f "$MARKER" ]; then
        if is_legacy && [ ! -f "${DATA}/config/printer.cfg" ]; then
            echo "FLSun's older layout; ${DATA} not set up"
        else
            echo "the printer's own ${DATA}"
        fi
        return 0
    fi
    echo "${DATA} links into FLSun's older layout; used by: $(users | paste -sd' ')"
    for pair in $LINKS; do
        name="${pair%%:*}"
        echo "  ${name} -> $(readlink "${DATA}/${name}" 2> /dev/null || echo missing)"
    done
}

[ "$(id -u)" -ne 0 ] || die "run as the pi user, not root"
case "${1:-status}" in
    setup)  [ -n "${2:-}" ] || die "usage: legacy_layout.sh setup <user>"; cmd_setup "$2" ;;
    remove) [ -n "${2:-}" ] || die "usage: legacy_layout.sh remove <user>"; cmd_remove "$2" ;;
    status) cmd_status ;;
    *) die "usage: legacy_layout.sh setup|remove <user> | status" ;;
esac
