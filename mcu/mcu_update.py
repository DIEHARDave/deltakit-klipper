#!/usr/bin/env python3
"""Guided mainboard (MCU) firmware update for the FLSun T1, T1 Pro, S1 and S1 Pro.

    sudo python3 ~/deltakit-klipper/mcu/mcu_update.py             next step
    sudo python3 ~/deltakit-klipper/mcu/mcu_update.py status      where it's at
    sudo python3 ~/deltakit-klipper/mcu/mcu_update.py rollback    back to the backup
    sudo python3 ~/deltakit-klipper/mcu/mcu_update.py screen      its page on the screen

One step at a time, each after you confirm: checks, backup of the whole
mainboard flash, rollback image onto the mainboard's microSD card, the new
firmware onto the card, power cycle, checks, PROBE_ACCURACY and
MEASURING_RESONANCES. It remembers where it is, so run it again after the
power cycle (or any interruption) and it carries on. See mcu/README.md.

On a T1 with DeltaKit Updater, the touchscreen shows where it is meanwhile
(DeltaKit Updater's screen_status.py): the step and its progress while one
runs, what to do at the printer (the power cycle), and, at every start until
the update is finished or rolled back, that it isn't finished. "screen" is
what deltakit-screen-boot.service runs at start-up for that; after the power
cycle it also checks which firmware the mainboard now runs.

Standard library only, and Python 3.7, so FLSun's system Python can run it.
"""

import glob
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

MCU_DIR = os.path.dirname(os.path.realpath(__file__))
REPO_DIR = os.path.dirname(MCU_DIR)
TOOLS = os.path.join(REPO_DIR, "tools")
FIRMWARE_DIR = os.path.join(MCU_DIR, "firmware")
STOCK_DIR = os.path.join(MCU_DIR, "stock")
HOME = "/home/pi"
KLIPPER_DIR = HOME + "/klipper-upstream"
KLIPPY_PY = HOME + "/klippy-env-upstream/bin/python"
DATA = HOME + "/printer_data"
STATE_FILE = DATA + "/flsun_klipper_mcu_update.json"
MCU_VERSION_FILE = DATA + "/flsun_klipper_mcu_version"
INCLUDES_CFG = DATA + "/config/flsun_klipper_includes.cfg"
UPSTREAM_CFG = DATA + "/config/printer_upstream.cfg"
# In the config folder, so Mainsail and Fluidd can download it.
BACKUP_ROOT = DATA + "/config/mcu_backup"
WORK = DATA + "/mcu_update_work"
DROPIN = "/etc/systemd/system/klipper.service.d/flsun_klipper_upstream.conf"
# The MCU is a CH341 USB-serial, and its /dev/serial/by-id name is NOT unique:
# a PN532 NFC reader (for lanetag_klipper) is a second CH341, so the by-id
# symlink can point at the reader instead of the mainboard. Prefer the
# mainboard's stable by-path per model; the by-id is only a fallback for a
# board on an unexpected USB port. Keep these by-paths in step with the
# [mcu] serial in config/<model>.cfg.
DEVICE_BYID = "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"
MCU_BYPATH = {
    "t1_pro": "/dev/serial/by-path/platform-xhci-hcd.0.auto-usb-0:1:1.0-port0",
    "s1": "/dev/serial/by-path/platform-xhci-hcd.0.auto-usb-0:1:1.0-port0",
    "s1_pro": "/dev/serial/by-path/platform-xhci-hcd.0.auto-usb-0:1:1.0-port0",
    "v400": "/dev/serial/by-path/platform-5200000.ehci1-controller-usb-0:1.4:1.0-port0",
}
MOONRAKER = "http://127.0.0.1:7125"

STOCK_VERSION = "v0.10.0-439-gdfa5afdf"
T1_NO_BOOTLOADER_VERSION_PREFIX = "v1.0.6.3"
# FLSun's MKS Robin Nano bootloader (0x08000000-0x08006FFF) on the T1 Pro this
# was developed on; the application starts at 0x08007000.
APP_START = 0x7000
FLASH_SIZE = 0x80000
FLASH_BASE = 0x08000000
T1_BOARD_TYPE = "t1-no-bootloader"
STOCK_BOOTLOADER_SHA256 = \
    "3142e1847cf4bfa70cdd73af831b047f9f8056b28ac19ea337dccc27379d7f11"
T1_FLASH_TOOL = os.path.join(MCU_DIR, "t1_flash.py")
CFG_SCRIPT = os.path.join(REPO_DIR, "scripts", "flsun_klipper_cfg.py")
# Option bytes RDP + complement with read protection off. The no-bootloader
# flasher rewrites page 0, which read protection write-protects.
RDP_OFF_HEX = "a55a"
# The mainboard layout FLSun's stock firmware dumps show: the S1's matches the
# T1 Pro's (MKS Robin Nano bootloader, v0.10.0-439), the S1 Pro's the regular
# T1's (no bootloader, v1.0.6.3). A T1 can be either.
EXPECTED_NO_BOOTLOADER = {"s1": False, "s1_pro": True, "v400": False}

STEPS = ["check", "backup", "card", "flash", "power_cycle", "verify",
         "probe", "resonances", "done"]
# The steps' names on the touchscreen.
STEP_NAMES = {
    "check": "Checks", "backup": "Back up the mainboard",
    "t1_backup": "Back up the mainboard",
    "card": "Rollback image onto the mainboard's card",
    "flash": "New firmware onto the card",
    "t1_install": "Install the new firmware",
    "power_cycle": "Switch the printer off and on",
    "verify": "Check the new firmware", "probe": "PROBE_ACCURACY",
    "resonances": "MEASURING_RESONANCES",
    "rollback_power_cycle": "Switch the printer off and on (rollback)",
}
# From these steps on, something on the printer has changed (or is staged),
# so the screen says the update isn't finished, at every start until it is.
UNFINISHED = ("card", "flash", "t1_install", "power_cycle", "verify", "probe",
              "resonances", "rollback_power_cycle")

# The status page on the touchscreen: DeltaKit Updater's screen_status.py.
SCREEN_STATUS = HOME + "/deltakit-updater/screen_status.py"
SCREEN_TITLE = "Mainboard firmware update"
SCREEN_HOOK = "mainboard-update"
# At start-up, how long the screen's check waits for Klipper (seconds) before
# it restarts Klipper once.
BOOT_WAIT = 300
READ_PROGRESS = re.compile(r"Read (\d+) of (\d+) bytes")


# --- Output and questions ------------------------------------------------------------

def say(msg=""):
    print(msg, flush=True)
    for line in str(msg).split("\n"):
        if line.strip():
            _screen.log(line)


def heading(n, title):
    global _heading
    _heading = "Step %d of %d: %s" % (n, len(STEPS) - 1, title)
    _screen.show(_heading)
    print("\n\033[1;36m== %s\033[0m" % _heading, flush=True)


def ok(msg):
    say("  \033[32mOK\033[0m   %s" % msg)


def bad(msg):
    _failed.append(msg)
    say("  \033[31mFAIL\033[0m %s" % msg)


def note(msg):
    say("  \033[33m!\033[0m    %s" % msg)


def ask(question):
    _screen.show(_heading or SCREEN_TITLE,
                 big=["Waiting for your answer on the computer"],
                 lines=[" ".join(question.split()) + " [y/N]"],
                 tone="wait", hold=False, log=True)
    try:
        answer = input("\n%s [y/N] " % question).strip().lower()
    except EOFError:
        answer = ""
    yes = answer in ("y", "yes")
    if yes:
        _screen.show(_heading or SCREEN_TITLE, log=True)
    return yes


def stop(msg):
    global _stop_message
    _stop_message = msg
    say("\n\033[31m%s\033[0m" % msg)
    sys.exit(1)


# --- The touchscreen -----------------------------------------------------------------

class _NoScreen:
    """Stands in for screen_status.Status where there is none."""
    def show(self, *args, **kwargs):
        pass

    def log(self, line):
        pass

    def progress(self, value):
        pass

    def flush(self):
        pass

    def clear(self):
        pass


_screen = _NoScreen()
_screen_module = None
_heading = ""
_stop_message = None
# This run's failed checks (bad()), for the screen.
_failed = []


def open_screen():
    """The status page on the touchscreen, where DeltaKit Updater has one
    (screen_status.py, which decides whether this printer shows it). Without
    it the update runs the same."""
    global _screen, _screen_module
    if os.geteuid() != 0 or not os.path.exists(SCREEN_STATUS):
        return
    try:
        spec = importlib.util.spec_from_file_location(
            "deltakit_screen_status", SCREEN_STATUS)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _screen, _screen_module = module.Status(SCREEN_TITLE), module
    except Exception as e:
        print("(The touchscreen won't show this: %s)" % e, flush=True)


def screen_hook(on):
    """While the update isn't finished, deltakit-screen-boot.service runs
    "screen" at every start."""
    if _screen_module is None:
        return
    if on:
        _screen_module.add_boot_hook(SCREEN_HOOK, [
            sys.executable or "/usr/bin/python3", os.path.realpath(__file__),
            "screen"])
    else:
        _screen_module.remove_boot_hook(SCREEN_HOOK)


def short_version(version):
    """v0.14.0-0-gc9559fa04 is the release v0.14.0."""
    m = re.match(r"^(v[\d.]+)-0-g[0-9a-f]+$", version or "")
    return m.group(1) if m else (version or "unknown")


def next_step_lines(state):
    step = state.get("step")
    me = os.path.realpath(__file__)
    lines = ["Next: %s." % STEP_NAMES.get(step, step)]
    if step == "rollback_power_cycle":
        lines.append("To carry on, run over SSH: sudo python3 %s rollback"
                     % me)
    else:
        lines.append("To carry on, run over SSH: sudo python3 %s" % me)
    if state.get("backup") and step != "rollback_power_cycle":
        lines.append("To undo it: sudo python3 %s rollback" % me)
    return lines


def power_cycle_page(rollback):
    what = "FLSun's firmware (rollback)" if rollback else "New firmware"
    _screen.show(
        "%s is on the mainboard's card" % what,
        big=["Switch the printer OFF,", "wait 10 seconds,",
             "switch it back ON."],
        lines=["A restart isn't enough: the mainboard installs it only when "
               "the power comes on. After that, this screen checks it."],
        tone="action", hold=True, keep=True)


def screen_finish(state, error=None):
    """The page this run leaves on the screen when it ends, and the boot hook
    that puts it back at the next start while the update isn't finished."""
    step = state.get("step")
    unfinished = step in UNFINISHED
    screen_hook(unfinished)
    # Some of these pages say to switch the printer off.
    os.sync()
    if error:
        _screen.show("Stopped: %s" % (_heading or SCREEN_TITLE),
                     lines=[error] + (next_step_lines(state) if unfinished
                                      else []),
                     tone="error", hold=False, keep=True, log=True)
    elif step == "power_cycle":
        power_cycle_page(False)
    elif step == "rollback_power_cycle":
        power_cycle_page(True)
    elif step == "done":
        _screen.show("Mainboard update finished",
                     lines=["The mainboard runs Klipper %s."
                            % short_version(firmware_version()),
                            "Keep the backup folder on your computer."],
                     tone="ok", hold=False, keep=True, expires=60)
    elif step == "check" and time.time() - state.get("rolled_back_at", 0) < 600:
        _screen.show("Rolled back to the old mainboard firmware",
                     lines=["The mainboard runs %s again." % mcu_version()],
                     tone="ok", hold=False, keep=True, expires=60)
    elif unfinished and _failed:
        _screen.show("Not finished: %s" % ("a check failed" if len(_failed) == 1
                                           else "%d checks failed"
                                           % len(_failed)),
                     lines=["Failed: %s" % f for f in _failed[:3]]
                     + next_step_lines(state),
                     tone="error", hold=False, keep=True)
    elif unfinished:
        _screen.show("Mainboard update not finished",
                     lines=next_step_lines(state),
                     tone="wait", hold=False, keep=True)
    else:
        _screen.clear()


def boot_screen(state):
    """At start-up (deltakit-screen-boot.service): puts an unfinished update
    back on the touchscreen. After the power cycle it checks which firmware
    the mainboard runs now, and moves on to the checks if it's the new one."""
    step = state.get("step")
    if step not in UNFINISHED:
        screen_hook(False)
        return
    me = os.path.realpath(__file__)
    if step == "power_cycle":
        _screen.show("Checking the mainboard firmware",
                     lines=["Waiting for Klipper to start (up to 5 minutes)."])
        if not wait_ready(BOOT_WAIT):
            restart_klipper()
        target, current = firmware_version(), mcu_version()
        if current == target:
            state["step"] = "verify"
            save_state(state)
            _screen.show(
                "New mainboard firmware installed: %s" % short_version(target),
                lines=["To finish (checks, probe test, resonance test), run "
                       "over SSH:", "sudo python3 %s" % me],
                tone="wait", hold=False, keep=True)
        elif current:
            _screen.show(
                "The new firmware didn't install",
                big=["Switch the printer OFF,", "wait 10 seconds, ON again."],
                lines=["The mainboard still runs %s. A restart isn't enough; "
                       "if a real power cycle doesn't do it either, run "
                       "sudo python3 %s over SSH." % (current, me)],
                tone="action", hold=False, keep=True)
        else:
            _screen.show(
                "Klipper isn't ready",
                lines=["Can't tell which firmware the mainboard runs: %s"
                       % " ".join(str(x) for x in klipper_state() if x),
                       "Run sudo python3 %s over SSH." % me],
                tone="error", hold=False, keep=True)
        return
    if step == "rollback_power_cycle":
        _screen.show("Checking the mainboard firmware",
                     lines=["Waiting for Klipper to start (up to 5 minutes)."])
        # The first start on the old firmware stops with "MCU Protocol error"
        # (the ADXL345 commands) after dropping adxl.cfg; a restart then works.
        if not wait_ready(BOOT_WAIT):
            restart_klipper()
        current = mcu_version()
        if current and current != firmware_version():
            state.update(step="check", rolled_back_at=time.time())
            save_state(state)
            screen_hook(False)
            _screen.show("Rolled back to the old mainboard firmware",
                         lines=["The mainboard runs %s again." % current],
                         tone="ok", hold=False, keep=True, expires=120)
        else:
            _screen.show(
                "The old firmware didn't install",
                big=["Switch the printer OFF,", "wait 10 seconds, ON again."],
                lines=["The mainboard still reports %s." % current],
                tone="action", hold=False, keep=True)
        return
    _screen.show("Mainboard update not finished", lines=next_step_lines(state),
                 tone="wait", hold=False, keep=True)


# --- State ---------------------------------------------------------------------------

def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"step": "check"}


def save_state(state):
    """On the disk when this returns: the update goes on from it after the
    power switch, which cuts the power at once."""
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE_FILE)
    os.chown(STATE_FILE, *pi_ids())
    fd = os.open(os.path.dirname(STATE_FILE) or ".", os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def ready_for_power_off():
    """Before anything tells the user to switch the printer off: the boot
    hook in place and everything this run wrote (the state, the backup, the
    work files) on the disk. The power switch cuts the power at once; in the
    kiln-sim simulator a power cycle a few seconds after step 4 left the
    newly written boot hook empty."""
    screen_hook(True)
    os.sync()


def pi_ids():
    st = os.stat(HOME)
    return st.st_uid, st.st_gid


def chown_tree(path):
    uid, gid = pi_ids()
    for root, dirs, files in os.walk(path):
        for name in [root] + [os.path.join(root, n) for n in dirs + files]:
            os.chown(name, uid, gid)


# --- Files ---------------------------------------------------------------------------

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 16), b""):
            h.update(block)
    return h.hexdigest()


def check_sums(folder):
    """Checks a folder's SHA256SUMS; returns the files that don't match."""
    wrong = []
    with open(os.path.join(folder, "SHA256SUMS")) as f:
        for line in f:
            if line.strip():
                want, name = line.split(None, 1)
                path = os.path.join(folder, name.strip().lstrip("*"))
                if not os.path.exists(path) or sha256_file(path) != want:
                    wrong.append(path)
    return wrong


def is_t1_no_bootloader_version(version):
    return (isinstance(version, str)
            and (version == T1_NO_BOOTLOADER_VERSION_PREFIX
                 or version.startswith(T1_NO_BOOTLOADER_VERSION_PREFIX + "-")))


def is_t1_no_bootloader_backup(dump):
    if len(dump) != FLASH_SIZE or dump[APP_START:] != b"\xff" * (
            FLASH_SIZE - APP_START):
        return False
    sp, reset = int.from_bytes(dump[:4], "little"), int.from_bytes(
        dump[4:8], "little")
    reset_address = reset & ~1
    return (0x20000000 < sp <= 0x20010000 and sp % 4 == 0
            and reset & 1
            and FLASH_BASE <= reset_address < FLASH_BASE + APP_START)


def write_backup_checksums(folder):
    with open(os.path.join(folder, "SHA256SUMS"), "w") as stream:
        for name in sorted(os.listdir(folder)):
            if name != "SHA256SUMS":
                path = os.path.join(folder, name)
                stream.write("%s  %s\n" % (sha256_file(path), name))


def write_t1_backup_metadata(backup_path, dump):
    folder = os.path.dirname(backup_path)
    with open(os.path.join(folder, "mcu_id.bin"), "rb") as stream:
        mcu_id = stream.read()
    with open(os.path.join(folder, "mcu_optionbytes.bin"), "rb") as stream:
        option_bytes = stream.read()
    if len(mcu_id) != 0x14 or len(option_bytes) != 0x10:
        raise ValueError("the MCU ID or option-byte backup has an unexpected size")
    metadata = {
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "flash_size": FLASH_SIZE,
        "mcu_uid": mcu_id[8:20].hex(),
        "option_bytes": option_bytes.hex(),
        "sha256": hashlib.sha256(dump).hexdigest(),
    }
    with open(backup_path + ".json", "w") as stream:
        json.dump(metadata, stream, indent=2, sort_keys=True)
        stream.write("\n")


def find_t1_no_bootloader_backup():
    pattern = os.path.join(BACKUP_ROOT, "**", "*.bin")
    for backup in sorted(glob.glob(pattern, recursive=True), reverse=True):
        try:
            if os.path.getsize(backup) != FLASH_SIZE:
                continue
            with open(backup, "rb") as stream:
                dump = stream.read()
        except OSError:
            continue
        if is_t1_no_bootloader_backup(dump):
            return backup, dump
    return None, None


def firmware_version():
    with open(os.path.join(FIRMWARE_DIR, "klipper.dict")) as f:
        return json.load(f)["version"]


_cfg = None


def cfg_module():
    """scripts/flsun_klipper_cfg.py, which knows the printer model."""
    global _cfg
    if _cfg is None:
        spec = importlib.util.spec_from_file_location("flsun_klipper_cfg",
                                                      CFG_SCRIPT)
        _cfg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_cfg)
    return _cfg


def printer_model():
    """(model, where it came from): t1_pro (also the regular T1), s1, s1_pro
    or v400, as flsun_klipper_cfg.py sets the config up."""
    try:
        return cfg_module().printer_model()
    except (Exception, SystemExit) as e:
        return "t1_pro", "a guess (%s)" % e


def model_of(state):
    return state.get("model") or printer_model()[0]


def mcu_device():
    """The MCU's serial port: the model's stable mainboard by-path when that
    node is present, else the (non-unique) by-id as a fallback. On the V400
    the port may be another one, found at Klipper's last start."""
    model = printer_model()[0]
    bypath = MCU_BYPATH.get(model)
    if model == "v400":
        bypath = cfg_module().written_mcu_port() or bypath
    if bypath and os.path.exists(bypath):
        return bypath
    return DEVICE_BYID


def board_label(state, no_bootloader):
    model = model_of(state)
    if model == "s1":
        return "S1"
    if model == "s1_pro":
        return "S1 Pro"
    if model == "v400":
        return "V400"
    return "regular T1" if no_bootloader else "T1 Pro"


def adxl_file(state):
    """The ADXL345 config file includes adds once the mainboard is flashed;
    None on the V400, whose ADXL345 is on its own USB board."""
    try:
        return cfg_module().MODELS[model_of(state)][2]
    except (Exception, SystemExit):
        return "adxl.cfg"


# --- Moonraker and Klipper ------------------------------------------------------------

def api(path, data=None, timeout=10):
    req = urllib.request.Request(MOONRAKER + path,
                                 data=b"" if data is not None else None)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)["result"]


def query(objects):
    try:
        return api("/printer/objects/query?" + objects)["status"]
    except Exception:
        return {}


def klipper_state():
    try:
        info = api("/printer/info")
        return info.get("state"), info.get("state_message", "")
    except Exception as e:
        return None, str(e)


def print_state():
    return query("print_stats=state").get("print_stats", {}).get("state")


def mcu_version():
    return query("mcu=mcu_version").get("mcu", {}).get("mcu_version")


# What the bundled image must agree on with the running mainboard firmware.
# Klipper takes its pins from the host, so a board (T1 or T1 Pro) with the
# same chip, clock, serial port and baud rate runs the same image.
HARDWARE_KEYS = ("MCU", "CLOCK_FREQ", "SERIAL_BAUD", "RESERVE_PINS_serial")


def hardware_mismatches():
    """Returns (key, mainboard value, image value) for each difference, or
    None if the mainboard's constants can't be read."""
    live = query("mcu=mcu_constants").get("mcu", {}).get("mcu_constants")
    if not live:
        return None
    with open(os.path.join(FIRMWARE_DIR, "klipper.dict")) as f:
        image = json.load(f)["config"]
    return [(k, live.get(k), image.get(k)) for k in HARDWARE_KEYS
            if str(live.get(k)) != str(image.get(k))]


def wait_ready(timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        state, _ = klipper_state()
        if state == "ready":
            return True
        time.sleep(2)
    return False


def gcode(script, timeout=60):
    """Runs G-code through Moonraker; returns (ok, error message)."""
    try:
        api("/printer/gcode/script?script=" + urllib.parse.quote(script),
            data=True, timeout=timeout)
        return True, ""
    except urllib.error.HTTPError as e:
        try:
            return False, json.load(e)["error"]["message"]
        except Exception:
            return False, str(e)
    except Exception as e:
        return False, str(e)


def console_since(t0):
    """Klipper's console output since t0 (Moonraker's G-code store)."""
    try:
        store = api("/server/gcode_store?count=1000")["gcode_store"]
    except Exception:
        return []
    return [g["message"] for g in store
            if g["time"] >= t0 and g["type"] == "response"]


def restart_klipper():
    """Klipper's RESTART, through Moonraker so it also works when Klipper
    stopped with an error (as after the firmware changed). FIRMWARE_RESTART
    when the mainboard has shut down: a RESTART doesn't clear that."""
    path = ("/printer/firmware_restart" if klipper_state()[0] == "shutdown"
            else "/printer/restart")
    try:
        api(path, data=True)
    except Exception as e:
        note("restart request: %s" % e)
    time.sleep(5)
    return wait_ready()


def refuse_if_printing():
    if print_state() in ("printing", "paused"):
        stop("A print is running. Run this again when it has finished.")


class KlipperStopped:
    """Stops Klipper for the with-block and always starts it again."""
    def __enter__(self):
        refuse_if_printing()
        # The T1 boots with a wrong clock and then sets it, so systemd can see
        # the unit files as changed and warns on every systemctl.
        reload = subprocess.run(
            ["systemctl", "show", "klipper", "-p", "NeedDaemonReload"],
            stdout=subprocess.PIPE, universal_newlines=True).stdout
        if "=yes" in reload:
            subprocess.call(["systemctl", "daemon-reload"])
        say("  Stopping Klipper")
        subprocess.call(["systemctl", "stop", "klipper"])
        time.sleep(2)

    def __exit__(self, *exc):
        say("  Starting Klipper")
        subprocess.call(["systemctl", "start", "klipper"])
        if not wait_ready():
            note("Klipper isn't ready yet: %s" % (klipper_state(),))
        return False


def run(cmd, cwd=None):
    """Runs cmd with its output shown here and on the touchscreen; the flash
    reader's "Read N of M bytes" lines move the screen's progress bar."""
    say("  $ %s" % " ".join(cmd))
    p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, universal_newlines=True)
    for line in p.stdout:
        line = line.rstrip("\n")
        m = READ_PROGRESS.search(line)
        if m:
            _screen.progress(int(m.group(1)) / int(m.group(2)))
        say(line)
    return p.wait()


def run_capture(cmd, cwd=None):
    p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, universal_newlines=True)
    say("\n".join("  | " + l for l in p.stdout.rstrip().split("\n")))
    return p.returncode, p.stdout


_said_simulated = []


def transfers_simulated():
    """True only in the kiln-sim simulator with its mainboard transfers set to
    Simulated (tools/sim_transfer.py); on a printer, at once False."""
    spec = importlib.util.spec_from_file_location(
        "sim_transfer", os.path.join(TOOLS, "sim_transfer.py"))
    sim = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(sim)
    except (OSError, SyntaxError):
        return False
    if not sim.simulated():
        return False
    if not _said_simulated:
        _said_simulated.append(True)
        note("Simulator: the mainboard's transfers are simulated. The simulator "
             "reads its flash\n       and puts files on its card itself; "
             "everything else runs as on a printer.")
    return True


def transfer_tool(tool, simulated_as):
    """The command for a mainboard transfer tool: tools/<tool>, or in the
    simulator with simulated transfers, sim_transfer.py <simulated_as>."""
    if transfers_simulated():
        return [KLIPPY_PY, os.path.join(TOOLS, "sim_transfer.py"), simulated_as]
    return [KLIPPY_PY, os.path.join(TOOLS, tool)]


def card(*args):
    return run_capture(transfer_tool("t1_sd_card.py", "card") + list(args),
                       cwd=KLIPPER_DIR)


def flash_image(image):
    """Writes a plain (unconverted) Klipper image to the card as
    Robin_nano35.bin. A copy in WORK, because spi_flash writes the converted
    file next to its input."""
    os.makedirs(WORK, exist_ok=True)
    work_bin = os.path.join(WORK, "klipper.bin")
    shutil.copyfile(image, work_bin)
    for old in glob.glob(os.path.join(WORK, "Robin_nano*.bin")):
        os.remove(old)
    rc, out = run_capture(transfer_tool("t1_spi_flash.py", "spi-flash")
                          + [mcu_device(), "flsun-t1-pro", work_bin], cwd=KLIPPER_DIR)
    chown_tree(WORK)
    return rc == 0 and "Firmware Upload Complete" in out


# --- Steps ---------------------------------------------------------------------------

def note_no_bootloader(state):
    model = model_of(state)
    if EXPECTED_NO_BOOTLOADER.get(model) is False:
        note("The S1 mainboards seen so far have the T1 Pro's bootloader; "
             "this one has none.\n       Carrying on with the no-bootloader "
             "updater, which checks the layout itself.")
    if model == "v400":
        note("The V400's stock mainboard has the T1 Pro's bootloader; this one "
             "has none.\n       Carrying on with the no-bootloader updater, "
             "which checks the layout itself.")
    if model == "s1_pro":
        note("Not tried on an S1 Pro yet: its stock firmware is the regular "
             "T1's (same layout),\n       so the same flasher applies. It "
             "stops before writing if the chip's read\n       protection is "
             "on. FLSun's firmware holds the part fan pin (PC7) low from "
             "power-on;\n       Klipper's leaves it alone until Klipper "
             "connects, so the part fan may run for a\n       few seconds "
             "after power-on.")


def step_check(state):
    heading(1, "Checks (nothing is changed)")
    problems = 0
    if os.geteuid() != 0:
        stop("Run it with sudo: sudo python3 %s" % os.path.realpath(__file__))
    try:
        cfg_module().refuse_unsupported()
    except SystemExit as e:
        stop("%s. Its mainboard may have another chip: this firmware must not go "
             "on it." % e)
    model, source = printer_model()
    state["model"] = model
    ok("printer: %s (%s, from %s)" % (board_label(state, False).replace(
        "T1 Pro", "T1 or T1 Pro"), model, source))
    wrong = check_sums(FIRMWARE_DIR)
    if wrong:
        bad("checksum mismatch: %s" % ", ".join(wrong))
        problems += 1
    target = firmware_version()
    ok("firmware image %s, checksums match" % target)
    for path in (KLIPPY_PY, KLIPPER_DIR + "/klippy", DROPIN, mcu_device(),
                 T1_FLASH_TOOL):
        if os.path.exists(path):
            ok("found %s" % path)
        else:
            bad("missing %s (is DeltaKit Klipper installed and upstream Klipper "
                "switched on?)" % path)
            problems += 1
    state_now, msg = klipper_state()
    if state_now == "ready":
        ok("Klipper is ready")
    else:
        bad("Klipper isn't ready (%s: %s)" % (state_now, msg))
        problems += 1
    if print_state() in ("printing", "paused"):
        bad("a print is running")
        problems += 1
    current = mcu_version()
    say("  Mainboard firmware now: %s" % current)
    diff = hardware_mismatches()
    if diff is None:
        bad("can't read the mainboard's chip details from Klipper")
        problems += 1
    elif diff:
        for key, live, image in diff:
            bad("%s: the mainboard has %s, the image is built for %s"
                % (key, live, image))
        stop("This mainboard isn't the one the image was built for. Nothing "
             "was changed.")
    else:
        ok("chip, clock, serial port and baud rate match the image (%s)"
           % ", ".join(HARDWARE_KEYS))
    if problems:
        stop("Fix the problems above, then run this again.")
    if is_t1_no_bootloader_version(current):
        note("FLSun's no-bootloader firmware %s (%s mainboard): the SD-card "
             "updater, for boards\n       with a bootloader, doesn't apply."
             % (current, board_label(state, True)))
        note_no_bootloader(state)
        state.update(step="t1_backup", from_version=current,
                     board_type=T1_BOARD_TYPE)
        return True
    if current == target:
        note("The mainboard already runs %s." % target)
        if ask("Skip to the checks after flashing (verify, PROBE_ACCURACY, "
               "MEASURING_RESONANCES)?"):
            state["step"] = "verify"
            return True
        return False
    backup, dump = find_t1_no_bootloader_backup()
    if backup:
        note("A saved full-flash backup shows the no-bootloader layout (%s); "
             "using the no-bootloader updater." % board_label(state, True))
        note_no_bootloader(state)
        if not os.path.exists(backup + ".json"):
            try:
                write_t1_backup_metadata(backup, dump)
            except (OSError, ValueError) as exc:
                note("That backup lacks usable MCU identity files (%s); "
                     "taking a fresh T1 backup instead." % exc)
                state.update(step="t1_backup", from_version=current,
                             board_type=T1_BOARD_TYPE)
                return True
        state.update(step="t1_install", from_version=current,
                     board_type=T1_BOARD_TYPE, backup=backup)
        return True
    if current != STOCK_VERSION:
        note("That isn't FLSun's %s. The update still works; the rollback "
             "image will be whatever is on the mainboard now." % STOCK_VERSION)
    if EXPECTED_NO_BOOTLOADER.get(model):
        note("The S1 Pro mainboards seen so far have no bootloader; this one "
             "runs %s, so it's\n       taken as one with a bootloader, like "
             "the T1 Pro. The backup step shows which." % current)
    if model == "s1":
        note("The S1 mainboard has the T1 Pro's bootloader and stock firmware "
             "(same checksums),\n       so the same card route applies, but "
             "it hasn't been tried on an S1 yet. The card\n       check below "
             "only reads; it shows whether the mainboard has a card slot "
             "with a card in it.")
    for path in (KLIPPER_DIR + "/scripts/update_mks_robin.py",):
        if os.path.exists(path):
            ok("found %s" % path)
        else:
            bad("missing %s (is upstream Klipper installed?)" % path)
            problems += 1
    wrong = check_sums(STOCK_DIR)
    if wrong:
        bad("checksum mismatch: %s" % ", ".join(wrong))
        problems += 1
    if problems:
        stop("Fix the problems above, then run this again.")
    say("\nNext, the microSD card in the mainboard's slot is checked. That "
        "stops Klipper for about 30 seconds.")
    if not ask("Check the card?"):
        return False
    with KlipperStopped():
        rc, out = card("ls")
    if rc != 0:
        stop("The card can't be read. Is a FAT32 microSD card in the "
             "mainboard's slot (not the Linux board's)?")
    ok("the mainboard's card can be read")
    names = [l.split()[1].lower() for l in out.split("\n")
             if l.startswith("  | ") and len(l.split()) > 1]
    pending = [n for n in names if n in ("robin_nano35.bin", "robin_nano.bin")]
    if pending:
        note("The card holds %s, which the bootloader would flash at the "
             "next power-on." % ", ".join(pending))
        if not ask("Remove it?"):
            stop("Remove it from the card before continuing.")
        with KlipperStopped():
            for n in pending:
                card("rm", n)
    state["step"] = "backup"
    state["from_version"] = current
    return True


def step_backup(state):
    heading(2, "Back up the whole mainboard flash")
    say("Reads the mainboard's 512 KB flash (bootloader and firmware) and its "
        "option bytes and chip ID through Klipper. Klipper is stopped for "
        "about 12 minutes.")
    if not ask("Start the backup?"):
        return False
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = os.path.join(BACKUP_ROOT, stamp)
    os.makedirs(out)
    read = transfer_tool("mcu_read_flash.py", "read-flash") + [KLIPPER_DIR + "/klippy"]
    full = os.path.join(out, "mcu_flash_full_512k.bin")
    with KlipperStopped():
        rcs = [run(read + [full, "0x08000000", "0x80000"]),
               run(read + [os.path.join(out, "mcu_optionbytes.bin"),
                           "0x1FFFF800", "0x10"]),
               run(read + [os.path.join(out, "mcu_id.bin"),
                           "0x1FFFF7E0", "0x14"])]
    if any(rcs) or os.path.getsize(full) != FLASH_SIZE:
        stop("The backup failed; nothing was changed. See the messages above.")
    with open(full, "rb") as f:
        dump = f.read()
    if is_t1_no_bootloader_backup(dump):
        note("The backup shows FLSun firmware at page 0 and erased flash after "
             "0x08007000: no bootloader is present.")
        try:
            write_t1_backup_metadata(full, dump)
        except (OSError, ValueError) as exc:
            stop("Cannot prepare the board-bound T1 backup metadata: %s" % exc)
        write_backup_checksums(out)
        chown_tree(BACKUP_ROOT)
        say("\nSaved the full T1 backup in %s:" % out)
        for name in sorted(os.listdir(out)):
            say("  %s" % name)
        say("\nDownload this folder before installing; the full backup and "
            "its JSON sidecar are required for rollback.")
        state.update(backup=full, step="t1_install", board_type=T1_BOARD_TYPE)
        return True
    app = dump[APP_START:].rstrip(b"\xff")
    app += b"\xff" * (-len(app) % 4)
    app_file = os.path.join(out, "mcu_app_%s.bin" % state.get("from_version"))
    with open(app_file, "wb") as f:
        f.write(app)
    with open(os.path.join(out, "mcu_bootloader.bin"), "wb") as f:
        f.write(dump[:APP_START])
    ok("read %d bytes; firmware %d bytes from 0x08007000" % (len(dump), len(app)))
    boot_sha = hashlib.sha256(dump[:APP_START]).hexdigest()
    if boot_sha == STOCK_BOOTLOADER_SHA256:
        ok("bootloader identical to FLSun's on the T1 Pro this was tested on "
           "(the S1's is the same)")
    else:
        note("the bootloader differs from the tested T1 Pro's (sha256 %s). "
             "The backup is saved either way." % boot_sha[:16])
        state["bootloader_differs"] = boot_sha
    stock_sha = sha256_file(os.path.join(STOCK_DIR, "stock_klipper_app.bin"))
    if hashlib.sha256(app).hexdigest() == stock_sha:
        ok("firmware identical to FLSun's stock %s (mcu/stock)" % STOCK_VERSION)
    else:
        note("the firmware differs from FLSun's stock image; the rollback "
             "uses your own backup")
    # A Cortex-M vector table: initial stack pointer in RAM, reset handler in
    # the application's flash.
    sp = int.from_bytes(app[0:4], "little")
    reset = int.from_bytes(app[4:8], "little") & ~1
    if not (0x20000000 < sp <= 0x20010000
            and 0x08000000 + APP_START <= reset < 0x08000000 + FLASH_SIZE):
        stop("The firmware part of the backup doesn't look like firmware; "
             "stopping.")
    write_backup_checksums(out)
    chown_tree(BACKUP_ROOT)
    say("\nSaved in %s:" % out)
    for name in sorted(os.listdir(out)):
        say("  %s" % name)
    say("\n\033[1mDownload this folder to your computer now\033[0m: in Mainsail "
        "or Fluidd, open the\nconfig files, folder mcu_backup/%s. It's the "
        "only copy of your mainboard's\nbootloader and firmware." % stamp)
    state["backup"] = out
    state["rollback_image"] = app_file
    state["step"] = "card"
    return True


def step_t1_backup(state):
    heading(2, "Back up the %s mainboard" % board_label(state, True))
    say("This uses t1_flash.py to save the full 512 KB flash, MCU unique ID "
        "and option bytes before any firmware is staged.")
    if not ask("Start the backup?"):
        return False
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = os.path.join(BACKUP_ROOT, stamp)
    os.makedirs(out)
    backup = os.path.join(out, "mcu_flash_full_512k.bin")
    rc = subprocess.call([KLIPPY_PY, T1_FLASH_TOOL, "backup", backup])
    if rc:
        bad("The backup failed; nothing was changed.")
        return False
    write_backup_checksums(out)
    protected = backup_read_protected(backup)
    chown_tree(BACKUP_ROOT)
    say("\nSaved in %s:" % out)
    for name in sorted(os.listdir(out)):
        say("  %s" % name)
    if protected:
        state.update(backup=backup, board_type=T1_BOARD_TYPE)
        stop("The chip's read protection is on (option bytes %s). It "
             "write-protects the first\n4 KB of flash, so the no-bootloader "
             "flasher can't install here, and removing it\nerases the chip. "
             "The backup above is kept; nothing was changed." % protected)
    state.update(backup=backup, step="t1_install", board_type=T1_BOARD_TYPE)
    return True


def backup_read_protected(backup):
    """The RDP option bytes (hex) if the backup's metadata shows read
    protection on, else None."""
    try:
        with open(backup + ".json") as f:
            options = json.load(f).get("option_bytes", "")
    except (OSError, ValueError):
        return None
    rdp = options[:4].lower()
    return rdp if len(rdp) == 4 and rdp != RDP_OFF_HEX else None


def step_t1_install(state):
    heading(4, "Install firmware with the no-bootloader flasher")
    say("(Steps 3 and 5, the card and the power cycle, are only for boards "
        "with a bootloader:\nT1 Pro, S1.)")
    backup = state.get("backup")
    if not backup:
        stop("The T1 backup path is missing from updater state.")
    say("Backup and MCU identity files:\n  %s\n  %s.json" %
        (backup, backup))
    say("Download both files to another computer before continuing. "
        "Rollback needs them.")
    if not ask("Have you downloaded the backup files? Stage and install "
               "the firmware?"):
        return False
    _screen.show(_heading, lines=[
        "The flasher asks its own questions on the computer. Don't switch "
        "the printer off until it has finished."], log=True)
    rc = subprocess.call([
        KLIPPY_PY, T1_FLASH_TOOL, "install",
        "--backup", backup,
        "--image", os.path.join(FIRMWARE_DIR, "klipper.bin"),
    ])
    if rc:
        bad("The flasher did not complete. The backup is preserved; "
            "read its error above before retrying.")
        return False
    ok("flashed; checking the new firmware")
    # The same checks as on the T1 Pro: the RESTART that loads the ADXL345, the
    # firmware version, PROBE_ACCURACY and MEASURING_RESONANCES. Moving on
    # also keeps a rerun from flashing again.
    state["step"] = "verify"
    return True


def step_card(state):
    heading(3, "Rollback image onto the mainboard's card")
    say("Writes to the card in the mainboard's slot, beside nothing the "
        "bootloader would flash:\n"
        "  ROLLBACK.BIN  your current firmware, converted for the bootloader\n"
        "  MCUFULL.BIN   the whole 512 KB backup\n"
        "  ROLLBACK.TXT  how to use them\n"
        "To go back by hand later, rename ROLLBACK.BIN to Robin_nano35.bin on "
        "a computer\nand power the printer on with the card in the mainboard.")
    if not ask("Write them to the card?"):
        return False
    os.makedirs(WORK, exist_ok=True)
    rollback = os.path.join(WORK, "ROLLBACK.BIN")
    if run([KLIPPY_PY, KLIPPER_DIR + "/scripts/update_mks_robin.py",
            state["rollback_image"], rollback]) != 0:
        stop("Couldn't convert the rollback image.")
    txt = os.path.join(WORK, "ROLLBACK.TXT")
    with open(txt, "w") as f:
        f.write(
            "FLSun %s mainboard backup, made by deltakit-klipper's mcu_update.py\n"
            "on %s, before flashing %s.\r\n\r\n"
            "ROLLBACK.BIN: the firmware the mainboard had (%s), converted for\r\n"
            "the MKS Robin Nano bootloader. To put it back by hand: on a computer,\r\n"
            "rename it to Robin_nano35.bin, put the card back in the MAINBOARD's\r\n"
            "slot and switch the printer on. The bootloader flashes it and renames\r\n"
            "it ROBIN_NANO35.CUR. Or run: sudo python3 ~/deltakit-klipper/mcu/"
            "mcu_update.py rollback\r\n\r\n"
            "MCUFULL.BIN: the whole 512 KB flash (bootloader at 0x08000000,\r\n"
            "firmware at 0x08007000). Only for an ST-Link restore after removing\r\n"
            "the read protection, which erases the chip.\r\n"
            % (board_label(state, False), time.strftime("%Y-%m-%d %H:%M"),
               firmware_version(), state.get("from_version")))
    with KlipperStopped():
        rc, _ = card("put", "ROLLBACK.BIN", rollback,
                     "MCUFULL.BIN", os.path.join(state["backup"],
                                                 "mcu_flash_full_512k.bin"),
                     "ROLLBACK.TXT", txt)
        if rc == 0:
            card("ls")
    chown_tree(WORK)
    if rc != 0:
        stop("Writing to the card failed; nothing was flashed.")
    ok("rollback image and backup are on the card, read back and checked")
    state["step"] = "flash"
    return True


def step_flash(state):
    heading(4, "New firmware onto the card")
    target = firmware_version()
    say("Writes Klipper %s to the card as Robin_nano35.bin. Nothing changes "
        "until the\nprinter is switched off and on: then the bootloader "
        "flashes it." % target)
    if state.get("bootloader_differs"):
        note("Your bootloader isn't the one on the T1 Pro this was tested on "
             "(seen in the backup step).\n       The image needs an MKS Robin "
             "Nano bootloader that reads Robin_nano35.bin and\n       starts "
             "firmware at 0x08007000. Your backup and ROLLBACK.BIN are the "
             "way back.")
        if not ask("Your bootloader differs from the tested one. Flash "
                   "anyway?"):
            return False
    if not ask("Write the new firmware to the card?"):
        return False
    with KlipperStopped():
        done = flash_image(os.path.join(FIRMWARE_DIR, "klipper.bin"))
    if not done:
        stop("Writing the firmware failed. The mainboard still runs its old "
             "firmware; run this again to retry.")
    ok("Robin_nano35.bin is on the card")
    state["step"] = "power_cycle"
    state["flashed_at"] = time.time()
    save_state(state)
    ready_for_power_off()
    say("\n\033[1mNow switch the printer OFF with its power switch, wait 10 "
        "seconds, and switch it\nback ON.\033[0m A reboot or restart isn't "
        "enough: the bootloader only flashes at power-on.\nGive it about 2 "
        "minutes, connect again and run:\n\n"
        "  sudo python3 %s\n" % os.path.realpath(__file__))
    return False


def step_power_cycle(state):
    heading(5, "After the power cycle")
    target = firmware_version()
    if not wait_ready(60):
        state_now, msg = klipper_state()
        note("Klipper isn't ready: %s %s" % (state_now, msg))
    current = mcu_version()
    if current == target:
        ok("the mainboard runs %s" % target)
        state["step"] = "verify"
        return True
    bad("the mainboard still reports %s" % current)
    say("Checking the card (Klipper stops for about 30 seconds)")
    with KlipperStopped():
        _, out = card("ls")
    if "ROBIN_NANO35.CUR" in out.upper() and "ROBIN_NANO35.BIN" not in out.upper():
        note("The bootloader took the file (ROBIN_NANO35.CUR) but the "
             "mainboard reports %s." % current)
    elif "ROBIN_NANO35.BIN" in out.upper():
        say("Robin_nano35.bin is still on the card, so the bootloader didn't "
            "flash it. Switch\nthe printer fully off and on again (not a "
            "reboot). If that doesn't work, use a\nFAT32 card of 32 GB or less.")
    else:
        note("Robin_nano35.bin isn't on the card any more.")
    say("\nRun this again after the next power cycle, or roll back with "
        "'rollback'.")
    return False


def step_verify(state):
    heading(6, "Check the new firmware")
    target = firmware_version()
    # First start on new firmware: deltakit_mcu_version rewrote the includes for the
    # ADXL345 and asks for a RESTART.
    warnings = query("configfile=warnings").get("configfile", {}).get(
        "warnings", [])
    if any("firmware changed" in w.get("message", "") for w in warnings) \
            or klipper_state()[0] != "ready":
        say("  Restarting Klipper to load the config for the new firmware")
        if not restart_klipper():
            bad("Klipper isn't ready: %s" % (klipper_state(),))
            return False
    failures = 0
    current = mcu_version()
    if current == target:
        ok("mainboard firmware %s" % current)
    else:
        bad("mainboard firmware %s, expected %s" % (current, target))
        failures += 1
    warnings = query("configfile=warnings").get("configfile", {}).get(
        "warnings", [])
    mcu_warnings = [w for w in warnings if w.get("type") == "deprecated_mcu_code"]
    if mcu_warnings:
        bad("firmware warnings: %s" % "; ".join(w["message"] for w in mcu_warnings))
        failures += 1
    else:
        ok("no 'deprecated code' firmware warnings")
    try:
        recorded = open(MCU_VERSION_FILE).read().strip()
    except OSError:
        recorded = None
    if recorded == target:
        ok("recorded firmware %s (switching to FLSun's Klipper is now blocked)"
           % recorded)
    else:
        bad("recorded firmware is %s" % recorded)
        failures += 1
    adxl_cfg = adxl_file(state)
    try:
        adxl = ("[include flsun_klipper/%s]" % adxl_cfg) in open(INCLUDES_CFG).read()
    except OSError:
        adxl = False
    if not adxl_cfg:
        say("  The ADXL345 is on its own board (V400): not checked here.")
    elif adxl:
        ok("%s is included" % adxl_cfg)
    else:
        bad("%s isn't included in %s" % (adxl_cfg, INCLUDES_CFG))
        failures += 1
    if subprocess.call([KLIPPY_PY, "-c", "import numpy"],
                       stderr=subprocess.DEVNULL) != 0:
        say("  Installing numpy")
        run(["su", "pi", "-s", "/bin/sh", "-c",
             "python3 %s/scripts/flsun_klipper_cfg.py numpy" % REPO_DIR])
    if subprocess.call([KLIPPY_PY, "-c", "import numpy"],
                       stderr=subprocess.DEVNULL) == 0:
        ok("numpy is installed (for SHAPER_CALIBRATE)")
    else:
        bad("numpy isn't installed")
        failures += 1
    t0 = time.time()
    done, err = gcode("ACCELEROMETER_QUERY") if adxl_cfg else (True, None)
    values = [m for m in console_since(t0) if "accelerometer values" in m]
    if not adxl_cfg:
        pass
    elif done and values:
        ok("ADXL345 answers: %s" % values[-1].lstrip("/ "))
    else:
        bad("ACCELEROMETER_QUERY failed: %s" % (err or "no answer"))
        failures += 1
    if failures:
        say("\nSome checks failed. The rollback is: sudo python3 %s rollback"
            % os.path.realpath(__file__))
        return False
    state["step"] = "probe"
    return True


def step_probe(state):
    heading(7, "PROBE_ACCURACY")
    say("Homes, then probes the middle of the bed 10 times. Make sure the bed "
        "is clear and\nthe nozzle is clean (no blob of filament). On the T1 "
        "the probe is a pressure sensor;\nthe first run after the printer has "
        "been idle can read low, so run it again until\nit's steady.")
    while True:
        if not ask("Run G28 and PROBE_ACCURACY now?"):
            return False
        refuse_if_printing()
        t0 = time.time()
        done, err = gcode("G28", timeout=180)
        if done:
            done, err = gcode("PROBE_ACCURACY", timeout=300)
        lines = [m.lstrip("/ ") for m in console_since(t0)
                 if "probe accuracy results" in m or "probe at" in m]
        for l in lines:
            say("  " + l)
        if not done:
            bad("failed: %s" % err)
        if done and ask("Do the results look right (range of a few hundredths "
                        "of a mm, as before\nthe update)? 'n' runs it again"):
            state["probe_accuracy"] = lines[-1] if lines else ""
            state["step"] = "resonances"
            return True


def step_resonances(state):
    heading(8, "MEASURING_RESONANCES")
    if not adxl_file(state):
        say("Skipped: the ADXL345 is on its own board (V400), not set up by "
            "deltakit-klipper.")
        return True
    say("Homes, shakes the printer at 20 mm above the bed center with the "
        "ADXL345 measuring,\nworks out the input shaper (about 1 minute on "
        "this board), saves it with\nSAVE_CONFIG and restarts Klipper. It's "
        "loud; that's normal.")
    if not ask("Run MEASURING_RESONANCES now?"):
        return False
    refuse_if_printing()
    t0 = time.time()
    done, err = gcode("MEASURING_RESONANCES", timeout=1800)
    # SAVE_CONFIG restarts Klipper, which can end the request early.
    time.sleep(5)
    wait_ready(180)
    results = [m.lstrip("/ ") for m in console_since(t0)
               if "Recommended shaper" in m or "Fitted shaper" in m]
    for l in results:
        say("  " + l)
    recommended = [l for l in results if l.startswith("Recommended")]
    if len(recommended) < 2:
        bad("no result (%s)" % (err or "see the console"))
        return False
    ok("input shaper measured and saved to printer_upstream.cfg")
    state["resonances"] = recommended
    state["step"] = "done"
    return True


def step_done(state):
    say("\n\033[1;36m== Done\033[0m")
    say("The mainboard runs Klipper %s.\n" % firmware_version())
    for key in ("backup", "probe_accuracy"):
        if state.get(key):
            say("  %s: %s" % (key, state[key]))
    for l in state.get("resonances", []):
        say("  %s" % l)
    say("\nKeep the backup folder on your computer. Rollback: sudo python3 %s "
        "rollback" % os.path.realpath(__file__))
    return False


STEP_FUNCS = {"check": step_check, "backup": step_backup,
              "t1_backup": step_t1_backup, "t1_install": step_t1_install,
              "card": step_card,
              "flash": step_flash, "power_cycle": step_power_cycle,
              "verify": step_verify, "probe": step_probe,
              "resonances": step_resonances, "done": step_done}


# --- Rollback ------------------------------------------------------------------------

def rollback(state):
    global _heading
    if os.geteuid() != 0:
        stop("Run it with sudo.")
    _heading = "Rollback to the old mainboard firmware"
    _screen.show(_heading)
    if (state.get("board_type") == T1_BOARD_TYPE
            or is_t1_no_bootloader_version(mcu_version())):
        backup = state.get("backup")
        say("This %s mainboard has no bootloader; the SD-card rollback "
            "does not apply." % board_label(state, True))
        if backup:
            say("Use the no-bootloader rollback:\n  sudo %s %s rollback "
                "--backup %s" % (KLIPPY_PY, T1_FLASH_TOOL, backup))
        else:
            say("No board-specific backup is recorded yet.")
        return
    if state.get("step") == "rollback_power_cycle":
        # The first start on the old firmware stops with "MCU Protocol error"
        # (the ADXL345 commands) after dropping adxl.cfg; a restart then works.
        if not wait_ready(60):
            restart_klipper()
        current = mcu_version()
        if current and current != firmware_version():
            ok("the mainboard runs %s" % current)
            say("Klipper: %s" % (klipper_state(),))
            state.update(step="check", rolled_back_at=time.time())
            save_state(state)
            say("Rolled back. Klipper's config drops adxl.cfg by itself; if "
                "Klipper reports an\n'MCU Protocol error', run RESTART once.")
            return
        bad("the mainboard still reports %s; switch the printer off and on "
            "again." % current)
        return
    image = state.get("rollback_image")
    if not image or not os.path.exists(image):
        backups = sorted(glob.glob(BACKUP_ROOT + "/*/mcu_app_*.bin"))
        image = backups[-1] if backups else os.path.join(
            STOCK_DIR, "stock_klipper_app.bin")
    say("Rollback image: %s" % image)
    if not ask("Write it to the mainboard's card as Robin_nano35.bin?"):
        return
    with KlipperStopped():
        done = flash_image(image)
    if not done:
        stop("Writing the rollback image failed.")
    state["step"] = "rollback_power_cycle"
    save_state(state)
    ready_for_power_off()
    say("\n\033[1mSwitch the printer OFF, wait 10 seconds, switch it ON\033[0m, "
        "then run:\n  sudo python3 %s rollback" % os.path.realpath(__file__))


def show_status(state):
    say("Step: %s" % state.get("step"))
    say("Mainboard firmware: %s (bundled: %s)" % (mcu_version(),
                                                  firmware_version()))
    say("Klipper: %s" % (klipper_state(),))
    for key in ("backup", "rollback_image", "probe_accuracy"):
        if state.get(key):
            say("%s: %s" % (key, state[key]))


def main():
    state = load_state()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "next"
    if cmd == "status":
        return show_status(state)
    if cmd not in ("next", "rollback", "screen"):
        sys.exit(__doc__)
    open_screen()
    if cmd == "screen":
        return boot_screen(state)
    error = None
    try:
        if cmd == "rollback":
            rollback(state)
        else:
            run_steps(state)
    except KeyboardInterrupt:
        error = "Interrupted (Ctrl+C)."
        raise
    except SystemExit as e:
        if e.code not in (None, 0):
            error = _stop_message or "Stopped with an error."
        raise
    except Exception as e:
        error = "Error: %s" % e
        raise
    finally:
        screen_finish(load_state(), error)


def run_steps(state):
    if state.get("step") not in STEP_FUNCS:
        state["step"] = "check"
    while True:
        step = state["step"]
        advanced = STEP_FUNCS[step](state)
        save_state(state)
        if state["step"] == step:
            if step != "done":
                say("\nStopped at step '%s'. Run this again to continue." % step)
            return
        if not advanced:
            # The step moved on but waits for something (the power cycle).
            return


if __name__ == "__main__":
    main()
