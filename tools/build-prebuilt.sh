#!/bin/bash
# Packs the prebuilt Python wheels install.sh downloads, from a printer that
# deltakit-klipper is already installed on (so ~/klippy-env-upstream exists). Run
# as pi:
#   ~/deltakit-klipper/tools/build-prebuilt.sh
# Writes ~/prebuilt/klipper-wheels-<pytag>-armv7l-<os>.tar: a wheel for every
# package in Klipper's klippy-requirements.txt plus numpy, built for this
# printer's Python and OS so no printer has to compile them. The compiled ones
# (numpy, greenlet, cffi, markupsafe) take a while; numpy alone is ~35 minutes.
#
# The assets are named for the Python tag and OS: a cp38 build on the V400's
# Ubuntu 20.04 and a cp313 build on the T1 family's Debian 10 can't share a tar
# (different interpreter ABI, glibc and linked libraries), so build one on each.
# Upload the tar to the release PREBUILT_URL points at and set its hash in
# install.sh (PREBUILT_WHEELS_<pytag>_SHA256); the hash is printed at the end.
set -e

ENV_DIR="${HOME}/klippy-env-upstream"
KLIPPER_DIR="${HOME}/klipper-upstream"
OUT="${HOME}/prebuilt"
REQS="${KLIPPER_DIR}/scripts/klippy-requirements.txt"

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

[ -x "${ENV_DIR}/bin/pip" ] || die "${ENV_DIR} not found; run deltakit-klipper/install.sh first"
[ -f "$REQS" ] || die "$REQS not found; run deltakit-klipper/install.sh first"

# The Python tag (cp38, cp313), the wheel arch tag and the OS tag that name the
# asset. The arch is the interpreter's own (sysconfig.get_platform()), not the
# kernel's. The V400's stock Python 3.8 reports aarch64, but its userland is
# 32-bit (dpkg armhf) and that same env can only install armv7l wheels, so on
# armhf force the arch to armv7l and tell pip to tag the wheels armv7l too
# (_PYTHON_HOST_PLATFORM overrides sysconfig.get_platform() during the build).
# A Python built in the 32-bit userland already reports armv7l, so this is a
# no-op there.
PYTAG="cp$("${ENV_DIR}/bin/python" -c 'import sys; print("%d%d" % sys.version_info[:2])')"
ARCHTAG="$("${ENV_DIR}/bin/python" -c 'import sysconfig; print(sysconfig.get_platform().split("-")[-1])')"
if [ "$(dpkg --print-architecture 2> /dev/null)" = armhf ]; then
    ARCHTAG=armv7l
    export _PYTHON_HOST_PLATFORM=linux-armv7l
fi
OS_TAG="buster"
if [ -r /etc/os-release ]; then
    . /etc/os-release
    [ "$ID" = ubuntu ] && OS_TAG="ubuntu${VERSION_ID//./}"
fi

mkdir -p "$OUT"
rm -rf "${OUT}/wheelhouse"
mkdir -p "${OUT}/wheelhouse"

# pip evaluates the requirements' environment markers for this Python, so
# packages excluded here (msgspec and setuptools on 3.8, say) aren't built.
# Building reuses any wheels already in wheels_cache, so a prior build's
# compiled wheels (numpy especially) are not rebuilt.
WHEELS_CACHE="${HOME}/klip-wheels"
links=()
[ -d "$WHEELS_CACHE" ] && links=(--find-links "$WHEELS_CACHE")

msg "Building wheels for Klipper's requirements (${PYTAG}, ${ARCHTAG}, ${OS_TAG})"
"${ENV_DIR}/bin/pip" wheel "${links[@]}" -w "${OUT}/wheelhouse" -r "$REQS"
msg "Building the numpy wheel (SHAPER_CALIBRATE)"
"${ENV_DIR}/bin/pip" wheel "${links[@]}" -w "${OUT}/wheelhouse" numpy

tar_path="${OUT}/klipper-wheels-${PYTAG}-${ARCHTAG}-${OS_TAG}.tar"
tar -C "$OUT" -cf "$tar_path" wheelhouse
rm -rf "${OUT}/wheelhouse"

msg "Done:"
sha256sum "$tar_path"
