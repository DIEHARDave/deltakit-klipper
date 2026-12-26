#!/usr/bin/env python3
"""The FLSUN V400's accelerometer board: DeltaKit Klipper's firmware onto it,
in place over its own USB cable.

    adxl_flash.py status [--json]   the board, its firmware, what it needs
    adxl_flash.py flash [--yes]     DeltaKit's firmware onto the board
    adxl_flash.py rollback [--yes]  FLSun's firmware back, from the backup

Run with upstream Klipper's Python (it needs klippy's serialhdl), as pi or
root:

    ~/klippy-env-upstream/bin/python ~/deltakit-klipper/mcu/adxl_flash.py flash

The V400's ADXL345 isn't on the mainboard. It sits on a small USB board that
runs Klipper too, FLSun's v0.10.0-455, and Klipper needs the same version on
every MCU, so upstream Klipper can't use the board until it runs the same
Klipper. The board is a GD32-type STM32F103 clone (Cortex-M4, 128 KB flash,
32 KB RAM) with read protection on and no bootloader: FLSun's firmware
starts at 0x08000000. The flash goes over the board's USB link with
Klipper's debug_read/debug_write while FLSun's firmware runs, as t1_flash.py
does on the regular T1:

1. Backup: the whole 128 KB to mcu_backup/adxl-<UID>/ in the config folder
   (30 s), so Mainsail and Fluidd can download it.
2. adxl/klipper.bin is written at 0x08007000 and read back. FLSun's
   firmware ends below 0x6000 and never reads past it.
3. Read protection write-locks the first 4 KB, so page 0 stays FLSun's. Its
   reset handler jumps straight to 0x08001538 (page 2, writable): a RAM
   flasher (adxl/ramflash.bin, in RAM FLSun's firmware doesn't use) erases
   page 2, writes a 16-byte jump to 0x08007000 there (adxl/shim.bin) and
   resets the board. If the erase is refused it writes nothing, and FLSun's
   firmware starts again.

A newer DeltaKit firmware later: the new image goes to 0x08013800 while the
old one runs, then the RAM flasher copies it over 0x08007000 (about 2 s).
Only a power cut during the RAM flasher's run needs an ST-Link afterwards.

The board comes back under the same /dev/serial/by-id name. At each start of
the klipper service, flsun_klipper_cfg.py includes adds the board's [mcu adxl],
[adxl345] and [resonance_tester] to flsun_klipper_includes.cfg when it runs
this firmware. The DELTAKIT_ADXL prompt in Mainsail, Fluidd and HelixScreen
(extras/deltakit_adxl.py) runs this and restarts Klipper.

Hardware-tested with Kiln OS's copy (kiln-flsun-adxl) on a V400: flash,
rollback, flash again. Standard library plus klippy; Python 3.7+.

This file may be distributed under the terms of the GNU GPLv3 license.
"""
import glob
import hashlib
import json
import logging
import os
import struct
import sys
import time

logging.basicConfig(level=logging.ERROR)

MCU_DIR = os.path.dirname(os.path.realpath(__file__))
ADXL_DIR = os.path.join(MCU_DIR, "adxl")
SHIPPED_BIN = os.path.join(ADXL_DIR, "klipper.bin")
SHIPPED_DICT = os.path.join(ADXL_DIR, "klipper.dict")
RAMFLASH_BIN = os.path.join(ADXL_DIR, "ramflash.bin")
SHIM_BIN = os.path.join(ADXL_DIR, "shim.bin")
KLIPPER_DIR = os.environ.get("FLSUN_KLIPPER_KLIPPER_DIR",
                             os.path.expanduser("~pi/klipper-upstream"))
CONFIG_DIR = os.environ.get("FLSUN_KLIPPER_CONFIG_DIR",
                            os.path.expanduser("~pi/printer_data/config"))
BACKUP_ROOT = os.path.join(CONFIG_DIR, "mcu_backup")
# The board: Klipper on an "stm32f103xe" over USB (the mainboard is a CH340)
DEVICE_GLOB = os.environ.get("DELTAKIT_ADXL_GLOB",
                             "/dev/serial/by-id/usb-Klipper_stm32f103*-if00")
STOCK_PREFIX = "v0.10.0-"

FLASH_BASE = 0x08000000
FLASH_SIZE = 0x20000
PAGE = 0x800
APP = 0x08007000
STAGE2 = 0x08013800             # a newer image while the old one runs
SHIM_ADDR = 0x08001538          # FLSun's reset_handler_stage_two
SHIM_PAGE = 0x08001000
STOCK_END = 0x6000
# FLSun's reset handler at 0x080000bc: cpsid i; sp = 0x20005000;
# bx 0x08001539
STOCK_RESET = bytes.fromhex("72b6024b024a9d461047704700500020"
                            "39150008")
RAM_VECTORS = 0x20005000        # above the firmware's RAM (0x5000)
RAMFLASH = 0x20005200
RAMFLASH_OPS = 0xD0             # `ops` in ramflash.bin
RAM_SOURCE = 0x20005800
RAM_TOP = 0x20008000
VECTOR_COUNT = 76
KEYR, SR, CR, AR = 0x40022004, 0x4002200C, 0x40022010, 0x40022014
SCB_VTOR = 0xE000ED08
UID_ADDR = 0x1FFFF7E8
OPTION_BYTES = 0x1FFFF800
DENSITY = 0x1FFFF7E0


class Fail(Exception):
    pass


def say(msg):
    print(msg, flush=True)


# --- the files --------------------------------------------------------------
def check_sums():
    """adxl/SHA256SUMS against the files; raises on a mismatch."""
    with open(os.path.join(ADXL_DIR, "SHA256SUMS")) as f:
        for line in f:
            want, _, name = line.strip().partition("  ")
            with open(os.path.join(ADXL_DIR, name), "rb") as g:
                if hashlib.sha256(g.read()).hexdigest() != want:
                    raise Fail("adxl/%s doesn't match SHA256SUMS" % name)


def load(path):
    with open(path, "rb") as f:
        return f.read()


def shipped_version():
    try:
        with open(SHIPPED_DICT) as f:
            return json.load(f).get("version")
    except (OSError, ValueError):
        return None


# --- finding the board ------------------------------------------------------
def find_device():
    devs = sorted(glob.glob(DEVICE_GLOB))
    return devs[0] if devs else None


def held(dev):
    """The pid holding the board's tty open (Klipper), or None."""
    target = os.path.realpath(dev)
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            for fd in os.listdir("/proc/%s/fd" % pid):
                if os.path.realpath("/proc/%s/fd/%s" % (pid, fd)) == target:
                    return int(pid)
        except OSError:
            continue
    return None


# --- the link ---------------------------------------------------------------
class Link:
    def __init__(self, dev):
        sys.path.insert(0, os.path.join(KLIPPER_DIR, "klippy"))
        import reactor
        import serialhdl
        self.dev = dev
        self.r = reactor.Reactor()
        self.ser = serialhdl.SerialReader(self.r)

    def run(self, fn):
        """Runs fn(self) connected; returns its result or raises."""
        box = {}

        def cb(eventtime):
            try:
                self.ser.connect_uart(self.dev, 250000)
                box["result"] = fn(self)
            except BaseException as e:  # re-raised below
                box["error"] = e
            finally:
                self.r.end()
        self.r.register_callback(cb)
        self.r.run()
        try:
            self.ser.disconnect()
        except Exception:
            pass
        if "error" in box:
            raise box["error"]
        return box.get("result")

    def rd(self, a):
        return self.ser.send_with_response(
            "debug_read order=2 addr=%d" % a,
            "debug_result")["val"] & 0xffffffff

    def w32(self, a, v):
        self.ser.send("debug_write order=2 addr=%d val=%d" % (a, v))

    def w16(self, a, v):
        self.ser.send("debug_write order=1 addr=%d val=%d" % (a, v))

    def read(self, a, n):
        return b"".join(struct.pack("<I", self.rd(a + i))
                        for i in range(0, n, 4))

    def write_ram(self, a, data):
        data += b"\0" * (-len(data) % 4)
        for i in range(0, len(data), 4):
            self.w32(a + i, struct.unpack_from("<I", data, i)[0])

    def version(self):
        return self.ser.get_msgparser().get_version_info()[0]

    def commands(self):
        mp = self.ser.get_msgparser()
        return set(getattr(mp, "messages_by_name", {}).keys())

    # the flash controller (the STM32F1 sequence; the clone takes it)
    def unlock(self):
        self.w32(KEYR, 0x45670123)
        self.w32(KEYR, 0xCDEF89AB)
        if self.rd(CR) & 0x80:
            raise Fail("the flash controller did not unlock")
        self.w32(SR, 0x34)

    def lock(self):
        self.w32(CR, 0)
        self.w32(CR, 0x80)
        self.rd(CR)

    def wait(self):
        t = time.time()
        while self.rd(SR) & 1:
            if time.time() - t > 3:
                raise Fail("the flash stayed busy")
        s = self.rd(SR)
        if s & 0x14:
            raise Fail("flash error (SR 0x%08x)" % s)
        self.w32(SR, 0x34)

    def erase(self, a):
        self.w32(CR, 0x02)
        self.w32(AR, a)
        self.w32(CR, 0x42)
        self.wait()
        self.w32(CR, 0)
        if self.read(a, PAGE) != b"\xff" * PAGE:
            raise Fail("page 0x%08x is not blank after the erase" % a)

    def program(self, addr, data):
        """data at addr (pages already blank), then read back."""
        data += b"\xff" * (-len(data) % 4)
        self.w32(CR, 0x01)
        n = 0
        for off in range(0, len(data), 2):
            hw = data[off:off + 2]
            if hw != b"\xff\xff":
                self.w16(addr + off, struct.unpack("<H", hw)[0])
                n += 1
                if n % 64 == 0:
                    self.wait()
        self.wait()
        self.w32(CR, 0)
        if self.read(addr, len(data)) != data:
            raise Fail("read-back at 0x%08x does not match" % addr)

    def erase_range(self, start, length):
        end = start + length
        for a in range(start, end + (-end % PAGE), PAGE):
            if self.read(a, PAGE) != b"\xff" * PAGE:
                self.erase(a)


# --- reading the board ------------------------------------------------------
def probe(link):
    dens = link.rd(DENSITY)
    return {
        "version": link.version(),
        "uid": link.read(UID_ADDR, 12).hex(),
        "option_bytes": link.read(OPTION_BYTES, 16).hex(),
        "density": "%08x" % dens,
        "flash_kb": dens & 0xffff,
        "ram_kb": (dens >> 16) if (dens >> 16) != 0xffff else None,
        "debug_write": any(c.startswith("debug_write")
                           for c in link.commands()),
        "reset_stub": link.read(0x080000bc, len(STOCK_RESET)).hex(),
        "shim": link.read(SHIM_ADDR, 16).hex(),
    }


def classify(info, shipped):
    """current (this firmware), stock (FLSun's), old (an earlier one put
    there in place, Kiln OS's too) or unknown."""
    v = info.get("version")
    if v == shipped:
        return "current"
    if v and v.startswith(STOCK_PREFIX):
        return "stock"
    if info.get("shim") == load(SHIM_BIN).hex():
        return "old"
    return "unknown"


def check_flashable(info):
    if not info["debug_write"]:
        raise Fail("the board's firmware has no debug_write")
    if info["flash_kb"] != 128 or (info["ram_kb"] or 0) < 32:
        raise Fail("not the board this was made for (%s KB flash, %s KB RAM)"
                   % (info["flash_kb"], info["ram_kb"]))


def backup_dir(uid):
    return os.path.join(BACKUP_ROOT, "adxl-%s" % uid[:8])


def make_backup(link, info):
    d = backup_dir(info["uid"])
    path = os.path.join(d, "adxl_flash_128k.bin")
    meta = os.path.join(d, "info.json")
    if os.path.exists(path) and os.path.exists(meta):
        with open(meta) as f:
            m = json.load(f)
        data = load(path)
        if m.get("uid") == info["uid"] and \
                hashlib.sha256(data).hexdigest() == m.get("sha256"):
            say("Backup: %s (from %s)" % (path, m.get("version")))
            return data
    if not info["version"].startswith(STOCK_PREFIX):
        # put there in place by another system (Kiln OS, DeltaKit): its
        # backup of FLSun's firmware is on that system
        say("No backup of FLSun's firmware for this board here (made by the "
            "system that flashed it first); going on without one")
        return None
    say("Backing up the board's flash (128 KB, about 30 s)")
    data = link.read(FLASH_BASE, FLASH_SIZE)
    os.makedirs(d, exist_ok=True)
    with open(path + ".tmp", "wb") as f:
        f.write(data)
    os.rename(path + ".tmp", path)
    m = dict(info, sha256=hashlib.sha256(data).hexdigest(),
             date=time.strftime("%Y-%m-%d %H:%M:%S"))
    with open(meta, "w") as f:
        json.dump(m, f, indent=1)
    say("Backup: %s. Keep a copy off the printer too." % path)
    return data


def run_ramflash(link, ops, source):
    code = bytearray(load(RAMFLASH_BIN))
    blob = b"".join(struct.pack("<IIII", *r) for r in list(ops) + [(0,) * 4])
    code[RAMFLASH_OPS:RAMFLASH_OPS + len(blob)] = blob
    if RAMFLASH + len(code) > RAM_SOURCE or \
            RAM_SOURCE + len(source) > RAM_TOP:
        raise Fail("the RAM flasher doesn't fit")
    code = bytes(code) + b"\0" * (-len(code) % 4)
    source = source + b"\0" * (-len(source) % 4)
    h = RAMFLASH + 1
    vec = struct.pack("<%dI" % VECTOR_COUNT, RAM_TOP,
                      *([h] * (VECTOR_COUNT - 1)))
    link.write_ram(RAMFLASH, code)
    if source:
        link.write_ram(RAM_SOURCE, source)
    link.write_ram(RAM_VECTORS, vec)
    if link.read(RAMFLASH, len(code)) != code or \
            (source and link.read(RAM_SOURCE, len(source)) != source) or \
            link.read(RAM_VECTORS, len(vec)) != vec:
        raise Fail("RAM read-back failed")
    # VTOR to the RAM table: the next interrupt runs the flasher, which
    # resets the board at the end (the USB link drops)
    link.w32(SCB_VTOR, RAM_VECTORS)
    time.sleep(0.5)


def wait_for_board(timeout=30):
    t = time.time()
    time.sleep(2)
    while time.time() - t < timeout:
        dev = find_device()
        if dev:
            try:
                return Link(dev).run(lambda link: link.version())
            except Exception:
                pass
        time.sleep(1)
    raise Fail("the board didn't come back on USB")


def status():
    st = {"present": False, "shipped": shipped_version()}
    dev = find_device()
    if not dev:
        return st
    st.update(present=True, device=dev)
    pid = held(dev)
    if pid:
        st.update(held_by=pid, state="held")
        return st
    try:
        info = Link(dev).run(probe)
    except Exception as e:
        st.update(state="unknown", error=str(e))
        return st
    st.update(info)
    st["state"] = classify(info, st["shipped"])
    return st


# --- commands ---------------------------------------------------------------
def confirm(args, phrase):
    if "--yes" in args:
        return
    if input("Type %r to continue: " % phrase) != phrase:
        raise Fail("not confirmed")


def cmd_status(args):
    st = status()
    if "--json" in args:
        print(json.dumps(st))
        return 0
    if not st["present"]:
        say("No accelerometer board on USB.")
        return 0
    say("Board: %s" % st["device"])
    if st.get("held_by"):
        say("Klipper (pid %d) is connected to it: it runs DeltaKit's "
            "firmware." % st["held_by"])
    else:
        say("Firmware: %s (%s); DeltaKit ships %s"
            % (st.get("version"), st.get("state"), st["shipped"]))
    if st.get("error"):
        say("No answer: %s" % st["error"])
    return 0


def cmd_flash(args):
    check_sums()
    shipped = shipped_version()
    image = load(SHIPPED_BIN)
    if APP + len(image) > STAGE2 or STAGE2 + len(image) > \
            FLASH_BASE + FLASH_SIZE:
        raise Fail("the image is too big for the board")
    dev = find_device()
    if not dev:
        raise Fail("no accelerometer board on USB")
    pid = held(dev)
    if pid:
        raise Fail("Klipper (pid %d) is connected to the board: it runs "
                   "DeltaKit's firmware already" % pid)

    def work(link):
        info = probe(link)
        state = classify(info, shipped)
        say("Board %s: firmware %s (%s), DeltaKit ships %s"
            % (dev, info["version"], state, shipped))
        if state == "current":
            return "current"
        if state == "unknown":
            raise Fail("unknown firmware on the board: not touched")
        check_flashable(info)
        backup = make_backup(link, info)
        if state == "stock":
            if info["reset_stub"] != STOCK_RESET.hex():
                raise Fail("FLSun's firmware isn't laid out as expected")
            if backup[STOCK_END:APP - FLASH_BASE].strip(b"\0\xff"):
                raise Fail("FLSun's firmware reaches past 0x%x"
                           % (FLASH_BASE + STOCK_END))
            if link.read(FLASH_BASE, STOCK_END) != backup[:STOCK_END]:
                raise Fail("the board's flash differs from its backup")
            confirm(args, "FLASH ADXL")
            say("Writing the firmware at 0x%08x (%d bytes)"
                % (APP, len(image)))
            link.unlock()
            try:
                link.erase_range(APP, len(image))
                link.program(APP, image)
            finally:
                link.lock()
            say("Written and read back. Switching the board over")
            shim = load(SHIM_BIN)
            run_ramflash(link, [(1, SHIM_PAGE, 1, 0),
                                (2, RAM_SOURCE, SHIM_ADDR, len(shim))], shim)
        else:   # "old": an earlier firmware put there in place
            if link.read(STAGE2 - PAGE, PAGE) != b"\xff" * PAGE:
                raise Fail("the running image reaches 0x%08x"
                           % (STAGE2 - PAGE))
            confirm(args, "FLASH ADXL")
            say("Writing the new firmware at 0x%08x (%d bytes)"
                % (STAGE2, len(image)))
            link.unlock()
            try:
                link.erase_range(STAGE2, FLASH_BASE + FLASH_SIZE - STAGE2)
                link.program(STAGE2, image)
            finally:
                link.lock()
            pages = (len(image) + PAGE - 1) // PAGE
            say("Written and read back. Copying it over the old one")
            run_ramflash(link, [(1, APP, pages, 0),
                                (2, STAGE2, APP, len(image))], b"")
        return "flashed"

    if Link(dev).run(work) == "flashed":
        v = wait_for_board()
        say("The board runs %s" % v)
        if v != shipped:
            raise Fail("the board runs %s, not %s" % (v, shipped))
    else:
        say("Nothing to do.")
    say("Klipper uses the board from its next start (the klipper service "
        "writes its config then).")
    return 0


def cmd_rollback(args):
    check_sums()
    dev = find_device()
    if not dev:
        raise Fail("no accelerometer board on USB")
    if held(dev):
        raise Fail("Klipper is connected to the board: stop the klipper "
                   "service first (sudo systemctl stop klipper)")

    def work(link):
        info = probe(link)
        if info["version"].startswith(STOCK_PREFIX):
            raise Fail("the board runs FLSun's firmware already")
        d = backup_dir(info["uid"])
        bk = load(os.path.join(d, "adxl_flash_128k.bin"))
        with open(os.path.join(d, "info.json")) as f:
            m = json.load(f)
        if hashlib.sha256(bk).hexdigest() != m.get("sha256") or \
                m.get("uid") != info["uid"]:
            raise Fail("the backup doesn't match this board")
        confirm(args, "ROLL BACK ADXL")
        # 0x1800-0x5fff hold no code of the running firmware (it runs from
        # 0x7000): written back while it runs; page 2 then from RAM
        link.unlock()
        try:
            for a in range(0x08001800, FLASH_BASE + STOCK_END, PAGE):
                link.erase(a)
            link.program(0x08001800, bk[0x1800:STOCK_END])
        finally:
            link.lock()
        say("FLSun's pages 0x08001800-0x%08x written back"
            % (FLASH_BASE + STOCK_END))
        run_ramflash(link, [(1, SHIM_PAGE, 1, 0),
                            (2, RAM_SOURCE, SHIM_PAGE, PAGE)],
                     bk[0x1000:0x1800])
    Link(dev).run(work)
    say("The board runs %s" % wait_for_board())
    return 0


def main(argv):
    cmds = {"status": cmd_status, "flash": cmd_flash,
            "rollback": cmd_rollback}
    if len(argv) < 2 or argv[1] not in cmds:
        sys.stderr.write(__doc__)
        return 2
    try:
        return cmds[argv[1]](argv[2:])
    except Fail as e:
        say("adxl_flash.py: %s" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
