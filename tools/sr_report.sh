#!/bin/bash
# Collects what DeltaKit needs to know about an FLSun Super Racer (SR) with
# FLSun's Speeder Pad. DeltaKit doesn't support the SR yet; this report is the
# first step. A Super Racer without the pad runs Marlin and can't use it.
#
# With the printer on and idle:
#
#   1. In Mainsail or Fluidd, upload this file next to printer.cfg.
#   2. Log in to the pad with SSH as the pi user (FLSun's password is usually
#      flsun or flsun_123) and run:
#
#        bash "$(find ~ -name sr_report.sh | head -1)"
#
# It only reads. It doesn't stop Klipper, move or heat anything, install
# anything or send anything anywhere. It checks whether sudo asks for a
# password, but changes nothing with it. The one file it writes is the report,
# sr_report.txt next to printer.cfg, which you can download from Mainsail or
# Fluidd. It does try to reach GitHub, to see whether an install could download
# its files.
#
# Passwords, keys, tokens, e-mail, MAC and IP addresses are blanked out where
# the script recognizes them. Please still read the report before you share it.
set -u
export LC_ALL=C
PATH="$PATH:/usr/sbin:/sbin"

if [ -n "${SR_REPORT_HOME:-}" ]; then HOME_DIR="$SR_REPORT_HOME"
elif [ -d /home/pi ]; then HOME_DIR=/home/pi
else HOME_DIR="$HOME"; fi
CA_BUNDLE="/etc/ssl/certs/ca-certificates.crt"

# The pad can run several printers, each with its own Moonraker port.
API="${SR_REPORT_API:-}"
if [ -z "$API" ]; then
    API="http://127.0.0.1:7125"
    for port in 7125 7126 7127; do
        if curl -s -m 5 "http://127.0.0.1:$port/server/info" | grep -q klippy; then
            API="http://127.0.0.1:$port"
            break
        fi
    done
fi

# Klipper knows which printer.cfg and log it uses. Without an answer, look where
# FLSun's image and newer installs keep them.
INFO="$(curl -s -m 5 "$API/printer/info")"
info_path() { printf '%s' "$INFO" | grep -o "\"$1\": *\"[^\"]*\"" | head -1 | sed 's/.*: *"//; s/"$//'; }
CONFIG="$(info_path config_file)"
LOG="$(info_path log_file)"
if [ ! -f "$CONFIG" ]; then
    CONFIG=""
    for dir in klipper_config/printer_1 printer_data/config klipper_config; do
        if [ -f "$HOME_DIR/$dir/printer.cfg" ]; then CONFIG="$HOME_DIR/$dir/printer.cfg"; break; fi
    done
fi
if [ -z "$CONFIG" ]; then
    echo "No printer.cfg found under $HOME_DIR. Is this the Speeder Pad?"
    exit 1
fi
if [ ! -f "$LOG" ]; then
    LOG=""
    for file in klipper_logs/klippy-1.log printer_data/logs/klippy.log klipper_logs/klippy.log; do
        if [ -f "$HOME_DIR/$file" ]; then LOG="$HOME_DIR/$file"; break; fi
    done
fi
CONFIG_DIR="$(dirname "$CONFIG")"
OUT="$CONFIG_DIR/sr_report.txt"

case "$(curl -s -m 5 "$API/printer/objects/query?print_stats=state")" in
    *'"printing"'*|*'"paused"'*) echo "A print is running. Run this again when it has finished."; exit 1 ;;
esac

section() { printf '\n===== %s =====\n' "$*"; }
# Shows the command, then its output, and carries on if it fails.
run() { printf '$ %s\n' "$*"; timeout 20 "$@" 2>&1 < /dev/null || echo "(exit code $?)"; }
api() { printf '$ GET %s\n' "$1"; curl -s -g -m 10 "$API$1" 2>&1 || echo "(no answer)"; echo; }
show() {
    printf -- '--- %s\n' "$1"
    if [ ! -r "$1" ]; then echo "(missing or not readable)"
    elif [ "$(wc -c < "$1")" -gt 200000 ]; then echo "(left out: very large)"
    else cat "$1"; echo; fi
}
# A setting's value in printer.cfg, without its comment
setting() { sed -nE "s/^$1[[:space:]]*[:=][[:space:]]*([^#[:space:]]+).*/\1/p" "$CONFIG" | head -1; }

redact() {
    sed -E \
        -e 's/([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}/<mac>/g' \
        -e 's/enx[0-9a-f]{12}/enx<mac>/g' \
        -e 's/(usb-Klipper_[A-Za-z0-9]+_)[0-9A-Za-z]+/\1<serial>/g' \
        -e 's/[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}/<email>/g' \
        -e 's/(^|[^0-9.])127\.0\.0\.1([^0-9.]|$)/\1<localhost>\2/g' \
        -e 's/(^|[^0-9.v])(10|172|192|169|100)(\.[0-9]{1,3}){3}([^0-9.]|$)/\1<ip>\4/g' \
        -e 's#(://)[^/@[:space:]]+@#\1<login>@#g' \
        -e 's/^([[:space:]#]*url[[:space:]]*[:=]).*/\1 <removed>/' \
        -e 's/^([[:space:]#]*[A-Za-z0-9_.-]*([Pp]assw(or)?d|[Pp]wd|[Tt]oken|[Ss]ecret|[Aa]pi_?[Kk]ey|[Uu]sername|[Ss]sid|SSID|[Pp]sk|[Ss]erial_?[Nn](o|um|umber)|[Dd]evice_?[Ii][Dd]|SN)[A-Za-z0-9_]*[[:space:]]*[:=]).*/\1 <removed>/'
}

# The mainboard's chip, from Klipper or else from its log
mcu_chip() {
    local chip
    chip="$(curl -s -m 5 "$API/printer/objects/query?mcu" | grep -oE '"MCU": *"[^"]+"' | head -1 | sed 's/.*: *"//; s/"$//')"
    if [ -z "$chip" ] && [ -n "$LOG" ]; then
        chip="$(grep -a "^MCU 'mcu' config:" "$LOG" | tail -1 | grep -oE ' MCU=[^ ]+' | cut -d= -f2)"
    fi
    echo "$chip"
}

summary() {
    local chip radius
    chip="$(mcu_chip)"
    case "$chip" in
        stm32f407*) echo "mainboard: $chip, as on the MKS Robin Nano V3" ;;
        lpc176*)    echo "mainboard: $chip, as on the BTT SKR 1.3" ;;
        '')         echo "mainboard: unknown (Klipper isn't connected to it)" ;;
        *)          echo "mainboard: $chip, not one FLSun shipped in the SR" ;;
    esac
    radius="$(setting print_radius)"
    case "$radius" in
        132|132.0) echo "print radius: $radius, as in FLSun's SR config" ;;
        *)         echo "print radius: ${radius:-not in printer.cfg} (FLSun's SR config has 132)" ;;
    esac
    echo "printer.cfg: $CONFIG"
    echo "Klipper log: ${LOG:-not found}"
    echo "Moonraker: $API"
}

report() {
    echo "DeltaKit Super Racer report, version 1"
    run date -u

    section "Summary"
    summary

    section "Speeder Pad"
    run uname -srvm
    show /etc/os-release
    echo "board: $(tr '\0' ' ' 2> /dev/null < /proc/device-tree/model)"
    echo "compatible: $(tr '\0' ' ' 2> /dev/null < /proc/device-tree/compatible)"
    run dpkg --print-architecture
    run getconf GNU_LIBC_VERSION
    run nproc
    run free -m
    run df -h
    run lsblk
    run uptime

    section "What the installers need"
    run id
    if sudo -n true 2> /dev/null; then echo "sudo: no password asked"; else echo "sudo: asks for a password"; fi
    for tool in python3 git curl wget gcc make virtualenv ntpdate dpkg apt-get; do
        echo "$tool: $(command -v "$tool" || echo missing)"
    done
    # Decides which prebuilt packages fit
    for python in python3 "$HOME_DIR/klippy-env/bin/python" "$HOME_DIR/moonraker-env/bin/python"; do
        run "$python" -c 'import sys, sysconfig; print("%s, %s, %s-bit" % (sys.version.split()[0], sysconfig.get_platform(), 64 if sys.maxsize > 2**32 else 32))'
    done
    if python3 -c 'import ensurepip' 2> /dev/null; then echo "python3 ensurepip: present"; else echo "python3 ensurepip: missing"; fi
    # Compiles to nowhere
    if echo 'int main(void){return 0;}' | gcc -x c - -o /dev/null 2> /dev/null; then
        echo "compiler: works"
    else
        echo "compiler: doesn't work"
    fi
    # Without certificate checks only for the clock: a wrong clock fails them.
    echo "pad clock:    $(date -u '+%a, %d %b %Y %H:%M:%S GMT')"
    echo "GitHub clock: $(curl -skI -m 15 https://github.com | tr -d '\r' | sed -n 's/^[Dd]ate: //p')"
    run curl -sS -m 15 --cacert "$CA_BUNDLE" -o /dev/null -w 'GitHub: HTTP %{http_code}\n' https://github.com

    section "Folders and services"
    run ls -la "$HOME_DIR" "$CONFIG_DIR"
    for dir in klipper_config klipper_logs printer_data; do
        [ -d "$HOME_DIR/$dir" ] && run ls -la "$HOME_DIR/$dir"
    done
    run systemctl --no-pager --no-legend list-unit-files --type=service --state=enabled
    run systemctl --no-pager --no-legend list-units --type=service --state=running
    run systemctl --no-pager cat klipper.service moonraker.service KlipperScreen.service
    for repo in klipper moonraker KlipperScreen; do
        echo "$repo: $(git -c safe.directory='*' -C "$HOME_DIR/$repo" log -1 --format='%h %cd' 2>&1 | head -1)"
        echo "$repo origin: $(git -c safe.directory='*' -C "$HOME_DIR/$repo" config --get remote.origin.url 2>&1 | head -1)"
    done

    section "Mainboard connection"
    port="$(setting serial)"
    if [ -e "$port" ]; then
        echo "port in printer.cfg: FOUND, $port is $(readlink -f "$port")"
    else
        echo "port in printer.cfg: NOT FOUND (${port:-no serial setting})"
    fi
    run ls -l /dev/serial/by-path /dev/serial/by-id
    run lsusb
    run lsusb -t

    section "Klipper, live"
    api /printer/info
    api /server/info
    api /printer/objects/list
    api "/printer/objects/query?mcu&print_stats=state&webhooks"
    api "/printer/objects/query?toolhead&extruder=temperature,target&heater_bed=temperature,target"
    api "/printer/objects/query?filament_switch_sensor%20filament_sensor"
    api /printer/query_endstops/status

    section "Screen, touch and network adapters"
    for f in /sys/class/graphics/fb*/{name,modes,virtual_size,bits_per_pixel,rotate}; do
        [ -r "$f" ] && echo "$f: $(tr '\n' ' ' < "$f")"
    done
    grep -E '^(N|H):' /proc/bus/input/devices 2> /dev/null
    for f in /sys/class/net/*; do
        [ -e "$f/device/driver" ] && echo "$(basename "$f"): $(basename "$(readlink -f "$f/device/driver")"), $(cat "$f/operstate")"
    done

    section "Klipper log, chosen lines only"
    if [ -n "$LOG" ]; then
        grep -ahE "^(Loaded MCU|MCU '|Configured MCU|Git version|mcu '|MCU error|Klipper state: Shutdown)|shutdown:|Unable to|[Tt]imeout with MCU" \
            "$LOG" | sort | uniq -c | sort -rn | cut -c1-600 | head -40
    fi

    section "Config files"
    show "$CONFIG"
    # The other config files, without Klipper's dated backups of printer.cfg
    find -L "$CONFIG_DIR" -maxdepth 2 -type f -name '*.cfg' ! -path "$CONFIG" \
        ! -name 'printer-[0-9]*' 2> /dev/null | sort | head -30 |
        while IFS= read -r file; do show "$file"; done
    show "$CONFIG_DIR/moonraker.conf"

    section "End of report"
}

echo "Collecting (about a minute). Nothing on the printer is changed."
report 2>&1 | tr -d '\000\r' | redact > "$OUT"
if ! grep -q '^===== End of report =====$' "$OUT"; then
    echo "The report is incomplete. Please send it anyway: $OUT"
    exit 1
fi
echo "Done: $OUT"
echo
sed -n '/^===== Summary/,/^===== Speeder Pad/p' "$OUT" | grep -E '^(mainboard|print radius):'
echo
echo "Download sr_report.txt from Mainsail or Fluidd (it's next to printer.cfg),"
echo "read it through for anything private, and send it back with:"
echo "  - a photo of the mainboard that shows its name and version"
echo "  - what you changed on the printer (extruder, hotend, drivers, probe, ...)"
