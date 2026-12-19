#!/bin/bash
# Offline check of deltakit-klipper's config with upstream Klipper, on any Linux PC
# (WSL works), without a printer. Klipper runs in batch mode against the stock
# T1 Pro mainboard's command dictionary (read from its flash), so a config that
# needs commands the stock mainboard firmware lacks fails here.
#
#   test/check_config.sh <upstream klipper checkout> <python with Klipper's packages> [<dict>]
#
# With a third argument, it checks against that dictionary instead, for example
# out/klipper.dict of a firmware build for a flashed mainboard (adxl.cfg included).
#
# It builds printer_upstream.cfg from FLSun's stock printer.cfg (test/printer.cfg)
# the way install.sh does, then runs test/commands.gcode.
#
# MODEL=s1 or MODEL=s1_pro checks the S1 instead: test/s1/printer.cfg (FLSun's S1
# printer.cfg), with FLSun's product.ini naming the model as on the printer, and
# test/s1/commands.gcode, whose _EXPECT lines (test/s1/expect.cfg) check the bed
# zones, the part fan and whether s1_adxl.cfg is included.
#
# MODEL=v400 checks the V400: test/v400/printer.cfg (FLSun's printer.cfg of Speeder
# Pad image V1.4) and test/v400/commands.gcode, whose _EXPECT lines
# (test/v400/expect.cfg) check ACCEL_TO_DECEL, M205 and that no ADXL345 is set up.
set -eu
TEST="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(dirname "$TEST")"
KLIPPER="$(cd "$1" && pwd)"; PY="$2"
DICT="${3:-$TEST/stock_mcu_v0.10.0-439-gdfa5afdf.dict}"
MODEL="${MODEL:-t1_pro}"
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
export FLSUN_KLIPPER_PRODUCT_INI="$WORK/product.ini"
case "$MODEL" in
    t1_pro) FIXTURE="$TEST" ;;
    s1)     FIXTURE="$TEST/s1"; printf '[Product]\nProductType=S1\n' > "$FLSUN_KLIPPER_PRODUCT_INI" ;;
    s1_pro) FIXTURE="$TEST/s1"; printf '[Product]\nProductType=S1Pro\n' > "$FLSUN_KLIPPER_PRODUCT_INI" ;;
    v400)   FIXTURE="$TEST/v400" ;;   # no product.ini: printer.cfg tells the model
    *) echo "MODEL must be t1_pro, s1, s1_pro or v400"; exit 2 ;;
esac
# The mainboard version extras/deltakit_mcu_version.py would have recorded.
export FLSUN_KLIPPER_MCU_VERSION_FILE="$WORK/flsun_klipper_mcu_version"
export FLSUN_KLIPPER_STOCK_SHAPER_FILE="$WORK/flsun_klipper_stock_shaper"
python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["version"])' "$DICT" > "$FLSUN_KLIPPER_MCU_VERSION_FILE"

cp "$FIXTURE/printer.cfg" "$WORK/printer.cfg"
: > "$WORK/timelapse.cfg"                 # included by FLSun's T1 printer.cfg
ln -s "$REPO/config" "$WORK/flsun_klipper"
FLSUN_KLIPPER_CONFIG_DIR="$WORK" python3 "$REPO/scripts/flsun_klipper_cfg.py" create
FLSUN_KLIPPER_CONFIG_DIR="$WORK" python3 "$REPO/scripts/flsun_klipper_cfg.py" includes
FLSUN_KLIPPER_KLIPPER_DIR="$KLIPPER" python3 "$REPO/scripts/flsun_klipper_cfg.py" extras
grep -q "^\[include flsun_klipper/$MODEL.cfg\]" "$WORK/printer_upstream.cfg" \
    || { echo "FAILED: printer_upstream.cfg doesn't include flsun_klipper/$MODEL.cfg"; exit 1; }
cp "$FIXTURE/commands.gcode" "$WORK/commands.gcode"
if [ "$MODEL" != t1_pro ]; then
    # The test macros, after the includes (so not in the SAVE_CONFIG block).
    sed -i "s|^\[include flsun_klipper_includes.cfg\]|&\n[include $FIXTURE/expect.cfg]|" \
        "$WORK/printer_upstream.cfg"
fi
if [ "$MODEL" = v400 ]; then
    echo "_EXPECT_CFG" >> "$WORK/commands.gcode"
elif [ "$MODEL" != t1_pro ]; then
    fan=0.9; [ "$MODEL" = s1_pro ] && fan=0.55
    adxl=0; grep -q s1_adxl.cfg "$WORK/flsun_klipper_includes.cfg" && adxl=1
    echo "_EXPECT_CFG FAN=$fan ADXL=$adxl" >> "$WORK/commands.gcode"
fi

set +e
"$PY" "$KLIPPER/klippy/klippy.py" "$WORK/printer_upstream.cfg" -i "$WORK/commands.gcode" \
    -o "$WORK/out.serial" -v -d "$DICT" \
    -l "$WORK/klippy.log"
rc=$?
set -e
problems=$(grep -E "Unknown command|Error|Traceback" "$WORK/klippy.log" \
    | grep -vE "action_raise_error|device-tree|dmi/id|chamber light" || true)
if [ $rc -ne 0 ] || [ -n "$problems" ]; then
    echo "FAILED (klippy exit $rc)"; echo "$problems"; tail -20 "$WORK/klippy.log"; exit 1
fi
echo "OK: $MODEL config loads and its commands.gcode runs against $(cat "$FLSUN_KLIPPER_MCU_VERSION_FILE")"
grep -oE "[a-z0-9_]*adxl.cfg" "$WORK/flsun_klipper_includes.cfg" | sed 's/.*/    (with &)/' || true

# A new input shaper calibration on FLSun's Klipper: SAVE_CONFIG rewrites
# printer.cfg's block, then switch_klipper.sh upstream runs "includes" before
# upstream Klipper starts. Upstream Klipper must then run with the new values.
sed -i -e 's/^#\*# shaper_type_x = .*/#*# shaper_type_x = ei/' \
       -e 's/^#\*# shaper_freq_x = .*/#*# shaper_freq_x = 52.6/' "$WORK/printer.cfg"
FLSUN_KLIPPER_CONFIG_DIR="$WORK" python3 "$REPO/scripts/flsun_klipper_cfg.py" includes
printf 'SET_INPUT_SHAPER\n' > "$WORK/shaper.gcode"
set +e
"$PY" "$KLIPPER/klippy/klippy.py" "$WORK/printer_upstream.cfg" -i "$WORK/shaper.gcode" \
    -o "$WORK/out2.serial" -v -d "$DICT" -l "$WORK/klippy2.log" > "$WORK/shaper.out" 2>&1
rc=$?
set -e
if [ $rc -ne 0 ] || ! grep -qE "shaper_type_x:ei .*shaper_freq_x:52\.6" "$WORK/klippy2.log" "$WORK/shaper.out"; then
    echo "FAILED: upstream Klipper didn't pick up the new input shaper (klippy exit $rc)"
    grep -hiE "shaper|error" "$WORK/klippy2.log" "$WORK/shaper.out" | tail -10; exit 1
fi
echo "OK: a new input shaper in printer.cfg reaches upstream Klipper ($(grep -hoE 'shaper_type_x:[^ ]+ shaper_freq_x:[^ ]+' "$WORK/klippy2.log" "$WORK/shaper.out" | tail -1))"
