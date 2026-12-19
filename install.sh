#!/bin/bash
# Runs upstream Klipper on the FLSun T1 Pro (and T1, S1, S1 Pro, V400), beside FLSun's own.
# Run as the pi user from the cloned repo: ~/deltakit-klipper/install.sh
#
#   0. on the V400 (FLSun's older ~/klipper_config layout), makes ~/printer_data
#      from links into FLSun's folders (scripts/legacy_layout.sh; nothing moved),
#   1. clones upstream Klipper into ~/klipper-upstream, with its own Python
#      environment in ~/klippy-env-upstream (Python 3.10 or newer; 3.8 on the
#      V400's Ubuntu 20.04),
#   2. links this repo's config into ~/printer_data/config/flsun_klipper and
#      writes printer_upstream.cfg from printer.cfg ([probe] and calibration),
#      for the printer model flsun_klipper_cfg.py finds (FLSUN_KLIPPER_MODEL=
#      t1_pro, s1, s1_pro or v400 sets it on a first install),
#   3. points the klipper service at upstream Klipper with a systemd drop-in.
#      If it doesn't come up ready, the service is switched back to FLSun's
#      Klipper and the install fails.
#
# FLSun's ~/klipper, ~/klippy-env, printer.cfg and klipper.service are never
# changed, and the mainboard isn't flashed: upstream Klipper talks to FLSun's
# mainboard firmware. uninstall.sh switches back.
#
# Safe to re-run. Klipper stays at whatever version the update manager last
# installed; KLIPPER_REF=<commit, tag or branch> switches it.

# The upstream Klipper this release was tested with on a T1 Pro.
TESTED_KLIPPER_REF="c9559fa04ec6b11fb1a9a1610903546319fcf310"   # v0.14.0

set -e
trap 'printf "\033[1;31mERROR:\033[0m \"%s\" failed at line %s\n" "$BASH_COMMAND" "$LINENO" >&2' ERR

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KLIPPER_REPO="https://github.com/Klipper3d/klipper.git"
KLIPPER_DIR="${HOME}/klipper-upstream"
KLIPPY_ENV="${HOME}/klippy-env-upstream"
CONFIG_DIR="${HOME}/printer_data/config"
ASKED_REF="${KLIPPER_REF:-}"

# Prebuilt wheels for the compiled Python packages (numpy, greenlet, cffi,
# markupsafe), so a printer need not compile them. Published as release assets
# named for the Python tag; only the V400's cp38 build exists so far. install.sh
# fetches the one that matches klippy-env's Python, checks its hash, and uses it
# as a pip --find-links. Anything not in it compiles as before, and FROM_SOURCE=1
# skips the fetch. Built by tools/build-prebuilt.sh.
PREBUILT_URL="https://github.com/DIEHARDave/deltakit-klipper/releases/download/prebuilt-1"
# The V400's stock Python 3.8 mis-reports aarch64 to sysconfig, but its userland
# and the wheels its pip will install are 32-bit armv7l, so the prebuilt is
# tagged armv7l (see the arch note below and tools/build-prebuilt.sh).
PREBUILT_WHEELS_CP38="klipper-wheels-cp38-armv7l-ubuntu2004.tar"
PREBUILT_WHEELS_CP38_SHA256="abed2e32277f99273b1442ad1e6dc99c44ee314e8b5ece85a76ee6188e92c59c"
CA_BUNDLE="/etc/ssl/certs/ca-certificates.crt"
WHEEL_CACHE="${HOME}/.cache/flsun_klipper"

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || die "run as the pi user, not root (sudo is used where needed)"
# The V400 keeps FLSun's older layout (~/klipper_config/printer_1, ~/klipper_logs,
# ~/gcode_files): ~/printer_data is made from links into it. Nothing else changes.
bash "${REPO_DIR}/scripts/legacy_layout.sh" setup klipper
[ -f "${CONFIG_DIR}/printer.cfg" ] || die "${CONFIG_DIR}/printer.cfg not found"

# For unattended runs: SUDO_ASKPASS=<script that prints pi's password>.
if [ -n "${SUDO_ASKPASS:-}" ]; then
    sudo() { command sudo -A "$@"; }
fi

case "$(curl -s --max-time 5 "http://127.0.0.1:7125/printer/objects/query?print_stats=state")" in
    *'"printing"'*|*'"paused"'*) die "a print is running; run this again when it has finished" ;;
esac

# --- Python and compiler -------------------------------------------------------------
# FLSun's T1/S1 image has Python 3.7 and no compiler. FLSUN_moonraker installs
# Python 3.13 into /usr/local and puts the compiler back. The V400's Ubuntu 20.04
# has Python 3.8 and a compiler; upstream Klipper still runs on 3.8.
PY=""
for v in 3.13 3.12 3.11 3.10 3.9 3.8; do
    if command -v "python$v" > /dev/null; then PY="$(command -v "python$v")"; break; fi
done
[ -n "$PY" ] || die "Python 3.8 or newer not found. Install DeltaKit Moonraker first (https://github.com/DIEHARDave/deltakit-moonraker); it adds Python 3.13 and the compiler."
echo 'int main(void){return 0;}' > /tmp/flsun_klipper_cc.c
gcc -o /tmp/flsun_klipper_cc /tmp/flsun_klipper_cc.c 2> /dev/null \
    || die "the C compiler doesn't work. Install DeltaKit Moonraker first; it puts the compiler back."
rm -f /tmp/flsun_klipper_cc /tmp/flsun_klipper_cc.c
msg "Using $PY"

# --- Upstream Klipper ----------------------------------------------------------------
# Clone upstream Klipper, retrying on the flaky links some V400s have, where a
# plain clone can die with "early EOF / index-pack failed". A clone isn't
# resumable, so each try starts over; the slow-link tolerance and a few tries
# get it through. Never leave a half-clone behind.
clone_klipper() {
    local i
    for i in 1 2 3; do
        rm -rf "$KLIPPER_DIR"
        git -c http.postBuffer=524288000 -c http.lowSpeedLimit=1000 \
            -c http.lowSpeedTime=60 clone -q "$KLIPPER_REPO" "$KLIPPER_DIR" && return 0
        msg "Clone attempt ${i} of 3 failed; retrying"
    done
    return 1
}
if [ ! -d "${KLIPPER_DIR}/.git" ]; then
    msg "Cloning upstream Klipper into ${KLIPPER_DIR}"
    clone_klipper || die "couldn't clone upstream Klipper (network?); re-run to retry"
    REF="${ASKED_REF:-$TESTED_KLIPPER_REF}"
elif [ -n "$ASKED_REF" ]; then
    git -C "$KLIPPER_DIR" fetch -q --tags origin
    REF="$ASKED_REF"
else
    REF=""
    msg "Keeping upstream Klipper at $(git -C "$KLIPPER_DIR" describe --tags --always)"
fi
# A detached or shallow clone (e.g. a hand-made `git clone --depth 1` to dodge a
# flaky link) shows up as an error in Software Updates: the update manager needs
# a branch that tracks origin/master, with enough history not to look diverged.
# Repair that even when keeping the existing checkout.
if [ -z "$REF" ] \
   && { [ "$(git -C "$KLIPPER_DIR" rev-parse --abbrev-ref HEAD)" != master ] \
        || [ -f "${KLIPPER_DIR}/.git/shallow" ] \
        || ! git -C "$KLIPPER_DIR" rev-parse --abbrev-ref master@{u} > /dev/null 2>&1; }; then
    REF="$(git -C "$KLIPPER_DIR" rev-parse HEAD)"
    msg "Repairing the Klipper checkout for the update manager"
fi
if [ -n "$REF" ]; then
    msg "Checking out Klipper ${REF}"
    if [ -f "${KLIPPER_DIR}/.git/shallow" ]; then
        # Deepen so the pinned commit is an ancestor of origin/master; a shallow
        # boundary makes the update manager call the repo diverged.
        git -C "$KLIPPER_DIR" remote set-branches origin master 2> /dev/null || true
        git -C "$KLIPPER_DIR" fetch -q --unshallow origin master 2> /dev/null \
            || git -C "$KLIPPER_DIR" fetch -q --depth 1000 origin master 2> /dev/null || true
    fi
    # A branch that tracks origin/master, so the update manager accepts the repo.
    git -C "$KLIPPER_DIR" checkout -q -B master "$REF"
    git -C "$KLIPPER_DIR" branch -q -u origin/master 2> /dev/null || true
fi

REQS="${KLIPPER_DIR}/scripts/klippy-requirements.txt"
STAMP="${KLIPPY_ENV}/.flsun_klipper_requirements"
if [ ! -x "${KLIPPY_ENV}/bin/python" ]; then
    msg "Creating ${KLIPPY_ENV}"
    # The V400's Python 3.8 has no ensurepip (python3-venv isn't installed), but
    # FLSun's image has virtualenv, which brings its own pip.
    if ! "$PY" -m venv "$KLIPPY_ENV" 2> /dev/null; then
        rm -rf "$KLIPPY_ENV"
        command -v virtualenv > /dev/null \
            || die "$PY can't make a virtual environment (no ensurepip) and virtualenv isn't installed"
        virtualenv -q -p "$PY" "$KLIPPY_ENV"
    fi
fi
# Prebuilt wheels that match klippy-env's Python, so greenlet, cffi, markupsafe
# and numpy install without compiling. Missing, or FROM_SOURCE=1: the packages
# below compile and cmd_numpy falls back to the in-repo wheel.
WHEELS=()
WHEELHOUSE=""
PYTAG="cp$("${KLIPPY_ENV}/bin/python" -c 'import sys; print("%d%d" % sys.version_info[:2])')"
# The wheel arch this env can actually install. The V400's stock Python 3.8
# reports aarch64 to sysconfig, but its userland is 32-bit (dpkg armhf) and the
# only wheels its pip will install are tagged armv7l, so trust dpkg over
# sysconfig and match the prebuilt's armv7l tag.
ARCHTAG="$("${KLIPPY_ENV}/bin/python" -c 'import sysconfig; print(sysconfig.get_platform().split("-")[-1])')"
[ "$(dpkg --print-architecture 2> /dev/null)" = armhf ] && ARCHTAG=armv7l
asset=""
if [ "$PYTAG" = cp38 ] && [ "$ARCHTAG" = armv7l ]; then
    asset="$PREBUILT_WHEELS_CP38"; asset_sha="$PREBUILT_WHEELS_CP38_SHA256"
fi
if [ -z "${FROM_SOURCE:-}" ] && [ -n "$asset" ] && [ "$asset_sha" != "PLACEHOLDER_CP38_SHA256" ]; then
    mkdir -p "$WHEEL_CACHE"
    tar_path="${WHEEL_CACHE}/${asset}"
    if ! echo "${asset_sha}  ${tar_path}" | sha256sum -c --status 2> /dev/null; then
        if ! { curl -fsSL --cacert "$CA_BUNDLE" -o "$tar_path" "${PREBUILT_URL}/${asset}" \
                && echo "${asset_sha}  ${tar_path}" | sha256sum -c --status; }; then
            msg "Couldn't fetch ${asset}; Klipper's packages will be compiled"
            rm -f "$tar_path"
        fi
    fi
    if [ -s "$tar_path" ]; then
        rm -rf "${WHEEL_CACHE}/wheelhouse"
        tar -xf "$tar_path" -C "$WHEEL_CACHE"
        WHEELHOUSE="${WHEEL_CACHE}/wheelhouse"
        WHEELS=(--find-links "$WHEELHOUSE")
        msg "Using prebuilt wheels for ${PYTAG} (no compiling)"
    fi
fi

if ! cmp -s "$REQS" "$STAMP"; then
    msg "Installing Klipper's Python packages (any not prebuilt compile; about 5 minutes)"
    "${KLIPPY_ENV}/bin/pip" install -q --upgrade pip
    "${KLIPPY_ENV}/bin/pip" install -q "${WHEELS[@]}" -r "$REQS"
    cp "$REQS" "$STAMP"
fi
# numpy for SHAPER_CALIBRATE (ADXL345 on a flashed mainboard). The repo carries
# a cp313 wheel (T1 family); the V400's cp38 numpy comes from the fetched
# wheelhouse. pip picks the wheel that matches klippy-env's Python.
FLSUN_KLIPPER_WHEELHOUSE="$WHEELHOUSE" python3 "${REPO_DIR}/scripts/flsun_klipper_cfg.py" numpy
msg "Building Klipper's C helper"
( cd "${KLIPPER_DIR}/klippy" && "${KLIPPY_ENV}/bin/python" -c "import chelper; chelper.get_ffi()" )

# --- Config --------------------------------------------------------------------------
msg "Linking the config into ${CONFIG_DIR}/flsun_klipper"
ln -sfn "${REPO_DIR}/config" "${CONFIG_DIR}/flsun_klipper"
msg "Printer: $(python3 "${REPO_DIR}/scripts/flsun_klipper_cfg.py" model)"
python3 "${REPO_DIR}/scripts/flsun_klipper_cfg.py" create
python3 "${REPO_DIR}/scripts/flsun_klipper_cfg.py" includes
# This repo's Klipper modules, linked into upstream Klipper. The klipper
# service does this again before each start, so updates bring new ones.
python3 "${REPO_DIR}/scripts/flsun_klipper_cfg.py" extras

# --- Switch --------------------------------------------------------------------------
msg "Switching the klipper service to upstream Klipper"
if ! sudo bash "${REPO_DIR}/scripts/switch_klipper.sh" upstream; then
    msg "Upstream Klipper didn't start; switching back to FLSun's Klipper"
    # Refused (and upstream kept) if the mainboard no longer runs FLSun's firmware.
    sudo bash "${REPO_DIR}/scripts/switch_klipper.sh" stock || true
    die "upstream Klipper didn't come up ready; see the klippy.log lines above"
fi

msg "Done. Upstream Klipper is running with printer_upstream.cfg."
