#!/bin/bash
# Collects what DeltaKit needs to know about an FLSun S1 or S1 Pro before its
# first install. Run it as the pi user, with the printer on and idle:
#
#   bash ~/printer_data/config/s1_report.sh
#
# It only reads. It doesn't use sudo, stop Klipper, move or heat anything,
# install anything or send anything anywhere. The one file it writes is the
# report, ~/printer_data/config/s1_report.txt, which you can download from
# Mainsail's or Fluidd's config files. It does try to reach GitHub, to see
# whether an install could download its files.
#
# Passwords, keys, tokens, e-mail, MAC and IP addresses are blanked out where
# the script recognizes them. Please still read the report before you share it.
set -u
export LC_ALL=C
PATH="$PATH:/usr/sbin:/sbin"

HOME_DIR="${S1_REPORT_HOME:-/home/pi}"
API="${S1_REPORT_API:-http://127.0.0.1:7125}"
CONFIG_DIR="$HOME_DIR/printer_data/config"
QT_DIR="$HOME_DIR/qt/out_linux"
CA_BUNDLE="/etc/ssl/certs/ca-certificates.crt"
# What DeltaKit Klipper's s1.cfg expects (the T1's, not yet seen on an S1)
MCU_PORT="/dev/serial/by-path/platform-xhci-hcd.0.auto-usb-0:1:1.0-port0"

[ -d "$CONFIG_DIR" ] || { echo "$CONFIG_DIR not found: is this the printer?"; exit 1; }
OUT="$CONFIG_DIR/s1_report.txt"

case "$(curl -s -m 5 "$API/printer/objects/query?print_stats=state")" in
    *'"printing"'*|*'"paused"'*) echo "A print is running. Run this again when it has finished."; exit 1 ;;
esac

section() { printf '\n===== %s =====\n' "$*"; }
# Shows the command, then its output, and carries on if it fails.
run() { printf '$ %s\n' "$*"; timeout 20 "$@" 2>&1 < /dev/null || echo "(exit code $?)"; }
api() { printf '$ GET %s\n' "$1"; curl -s -g -m 10 "$API$1" 2>&1 || echo "(no answer)"; echo; }
show() {
    printf -- '--- %s\n' "$1"
    if [ -r "$1" ]; then cat "$1"; echo; else echo "(missing or not readable)"; fi
}

redact() {
    sed -E \
        -e 's/([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}/<mac>/g' \
        -e 's/[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}/<email>/g' \
        -e 's/(^|[^0-9.])127\.0\.0\.1([^0-9.]|$)/\1<localhost>\2/g' \
        -e 's/(^|[^0-9.v])(10|172|192|169|100)(\.[0-9]{1,3}){3}([^0-9.]|$)/\1<ip>\4/g' \
        -e 's#(://)[^/@[:space:]]+@#\1<login>@#g' \
        -e 's/^([[:space:]#]*[A-Za-z0-9_.-]*([Pp]assw(or)?d|[Pp]wd|[Tt]oken|[Ss]ecret|[Aa]pi_?[Kk]ey|[Uu]sername|[Ss]sid|SSID|[Pp]sk|[Ss]erial_?[Nn](o|um|umber)|[Dd]evice_?[Ii][Dd]|SN)[A-Za-z0-9_]*[[:space:]]*[:=]).*/\1 <removed>/'
}

report() {
    echo "DeltaKit S1 report, version 1"
    run date -u

    section "Printer model and FLSun version"
    show "$QT_DIR/product.ini"
    run ls -l "$QT_DIR"
    run sha256sum "$QT_DIR/startboot.sh"

    section "Linux board"
    run uname -a
    show /etc/os-release
    echo "board: $(tr '\0' ' ' < /proc/device-tree/model 2> /dev/null)"
    echo "compatible: $(tr '\0' ' ' < /proc/device-tree/compatible 2> /dev/null)"
    # Bytes 2 and 3 name the chip (11 09 or 11 26). The rest is unique to the
    # board and stays out of the report.
    echo "chip: $(od -An -tx1 -j2 -N2 /sys/bus/nvmem/devices/rockchip-otp0/nvmem 2> /dev/null || echo 'not readable')"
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
    run python3 --version
    run "$HOME_DIR/klippy-env/bin/python" --version
    # Compiles to nowhere
    if echo 'int main(void){return 0;}' | gcc -x c - -o /dev/null 2> /dev/null; then
        echo "compiler: works"
    else
        echo "compiler: doesn't work"
    fi
    if [ -x /usr/lib/git-core/git-remote-https ]; then echo "git https: present"; else echo "git https: missing"; fi
    if ls /etc/ssl/certs/*.0 > /dev/null 2>&1; then echo "certificate links: present"; else echo "certificate links: missing"; fi
    # Without certificate checks only for the clock: a wrong clock fails them.
    echo "printer clock: $(date -u '+%a, %d %b %Y %H:%M:%S GMT')"
    echo "GitHub clock:  $(curl -skI -m 15 https://github.com | tr -d '\r' | sed -n 's/^[Dd]ate: //p')"
    run curl -sS -m 15 --cacert "$CA_BUNDLE" -o /dev/null -w 'GitHub: HTTP %{http_code}\n' https://github.com
    run curl -sS -m 15 --cacert "$CA_BUNDLE" -o /dev/null -w 'Debian archive: HTTP %{http_code}\n' https://archive.debian.org/debian/

    section "Folders and services"
    run ls -la "$HOME_DIR" "$HOME_DIR/printer_data" "$CONFIG_DIR"
    run systemctl --no-pager --no-legend list-unit-files --type=service --state=enabled
    run systemctl --no-pager --no-legend list-units --type=service --state=running
    run systemctl --no-pager cat klipper.service moonraker.service monitor.service
    for repo in klipper moonraker; do
        echo "$repo: $(git -C "$HOME_DIR/$repo" log -1 --format='%h %cd' 2>&1 | head -1)"
    done
    run ls "$HOME_DIR/moonraker/moonraker/components/update_manager"

    section "Mainboard connection"
    if [ -e "$MCU_PORT" ]; then
        echo "expected port: FOUND, $(readlink -f "$MCU_PORT")"
    else
        echo "expected port: NOT FOUND ($MCU_PORT)"
    fi
    run ls -l /dev/serial/by-path /dev/serial/by-id
    run lsusb

    section "Klipper, live"
    api /printer/info
    api /server/info
    api /printer/objects/list
    # power_loss tells the resting level of the power-loss pin (PD3)
    api "/printer/objects/query?mcu&print_stats=state&webhooks"
    api "/printer/objects/query?filament_switch_sensor%20power_loss&filament_switch_sensor%20filament_sensor&filament_motion_sensor%20my_sensor"
    api "/printer/objects/query?extruder=temperature,target&heater_bed=temperature,target&heater_generic%20HotBed1=temperature,target&temperature_sensor%20Armv7%20mcu&temperature_sensor%20mcu_temp"
    api "/printer/objects/query?gcode_button%20motor_a&gcode_button%20motor_b&gcode_button%20motor_c"
    api /printer/query_endstops/status

    section "Screen and touch"
    for f in /sys/class/graphics/fb*/{name,modes,virtual_size,bits_per_pixel,rotate} /sys/class/drm/*/modes; do
        [ -r "$f" ] && echo "$f: $(tr '\n' ' ' < "$f")"
    done
    grep -E '^(N|H):' /proc/bus/input/devices 2> /dev/null
    run ls -l /dev/input /dev/fb0 /dev/dri

    section "Klipper log, chosen lines only"
    grep -hE "^(Loaded MCU|MCU '|Configured MCU|Git version|mcu '|MCU error|Klipper state: Shutdown)|shutdown:|Unable to|[Tt]imeout with MCU" \
        "$HOME_DIR/printer_data/logs/klippy.log" 2> /dev/null | sort | uniq -c | sort -rn | cut -c1-600 | head -40

    section "Config files"
    show "$CONFIG_DIR/printer.cfg"
    show "$CONFIG_DIR/flsun_func.cfg"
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
echo "Download s1_report.txt from Mainsail's or Fluidd's config files, read it"
echo "through for anything private, and send it back."
