# Stand-ins for the mainboard transfer tools (mcu_read_flash.py, t1_sd_card.py
# and t1_spi_flash.py), for testing the mainboard update in the kiln-sim
# simulator with its mainboard transfers set to Simulated. Emulated, the
# transfers take hours there: the flash read goes over the emulated serial
# link and card files through the card's emulated SPI pins. Simulated, the
# simulator reads the emulated mainboard's flash and puts files on its card
# itself, in seconds, and leaves the card and the board as the real tools do
# (the card in SPI mode, the board reset). Everything around the transfers is
# the real thing: the steps, Klipper stopped and started, the touchscreen,
# and at the power cycle the mainboard's own bootloader flashing from the card.
#
# The simulator puts its URL in the device tree (/chosen/kiln-sim,media). A
# printer has no such property, so mcu_update.py never uses these on one.
#
#   sim_transfer.py mode                         prints simulated or emulated
#   sim_transfer.py read-flash <klippy dir> <out file> <start> <length>
#   sim_transfer.py card ls | put <name> <file> ... | get <name> <file> | rm <name>
#   sim_transfer.py spi-flash [-c] <device> <board> <klipper.bin>
#
# Each prints what the real tool prints, which mcu_update.py reads. They take a
# few seconds (SIM_TRANSFER_PACE, seconds per step, default 1), so the
# touchscreen's pages and the backup's progress bar can be watched.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import hashlib, json, os, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request

DT_MEDIA = "/proc/device-tree/chosen/kiln-sim,media"
# As the real flash reader: a progress line every 32 KiB.
PROGRESS_EVERY = 32768
FIRMWARE_NAMES = ('robin_nano.bin', 'robin_nano35.bin')
BOARDS = ('flsun-t1-pro',)


class Fail(Exception):
    pass


def pace():
    try:
        return max(0., float(os.environ.get("SIM_TRANSFER_PACE", "1")))
    except ValueError:
        return 1.


def media_url():
    """The simulator's URL from the device tree, or None (not in it)."""
    try:
        with open(DT_MEDIA, "rb") as f:
            url = f.read().rstrip(b"\0").decode()
    except (OSError, UnicodeDecodeError):
        return None
    return url if url.startswith("http://") else None


def call(method, path, data=None, timeout=60):
    url = media_url()
    if not url:
        raise Fail("not in the kiln-sim simulator")
    req = urllib.request.Request(url.rstrip("/") + "/mainboard" + path,
                                 data=data, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode()).get("error")
        except (ValueError, AttributeError):
            msg = None
        raise Fail(msg or "the simulator answered %d" % e.code)
    except (urllib.error.URLError, OSError) as e:
        raise Fail("the simulator can't be reached: %s" % (e,))


def mode():
    """'simulated' when the simulator does the mainboard's transfers;
    'emulated' outside it, and when it can't be asked."""
    if not media_url():
        return "emulated"
    try:
        return json.loads(call("GET", "/transfers", timeout=5).decode()).get(
            "mode", "emulated")
    except (Fail, ValueError, AttributeError):
        return "emulated"


def simulated():
    return mode() == "simulated"


def card_path(name):
    return "/card/" + urllib.parse.quote(name, safe="")


def say(msg):
    print(msg, flush=True)


# --- read-flash: as mcu_read_flash.py ------------------------------------------

def read_flash(args):
    if len(args) != 5:
        sys.exit("usage: sim_transfer.py read-flash <klippy dir> <out file> "
                 "<start> <length>")
    out, start, length = args[2], int(args[3], 0), int(args[4], 0)
    t0 = time.time()
    say("Simulated transfer: the simulator reads the mainboard's memory itself")
    data = call("GET", "/memory?addr=%d&len=%d" % (start, length))
    if len(data) != length:
        raise Fail("got %d of %d bytes" % (len(data), length))
    for done in range(PROGRESS_EVERY, length, PROGRESS_EVERY):
        time.sleep(pace())
        say('Read %d of %d bytes' % (done, length))
    with open(out, 'wb') as f:
        f.write(data)
    say('Read %d bytes in %.0f s' % (length, time.time() - t0))


# --- card: as t1_sd_card.py ----------------------------------------------------

def sha256(data):
    return hashlib.sha256(data).hexdigest()


def card(args):
    a = args[1:]
    if a == ['ls']:
        say("Simulated transfer: the simulator reads the mainboard's card itself")
        files = json.loads(call("GET", "/card").decode())["files"]
        for f in files:
            is_dir = f.get("size") is None
            say("%-28s %10s  %s" % (f["name"] + ("/" if is_dir else ""),
                                    "" if is_dir else f["size"],
                                    f.get("modified", "")))
    elif a[:1] == ['put'] and len(a) >= 3 and len(a) % 2 == 1:
        pairs = list(zip(a[1::2], a[2::2]))
        for name, local in pairs:
            if name.lower() in FIRMWARE_NAMES:
                sys.exit("%s is flashed by the bootloader at power-on; use "
                         "t1_spi_flash.py for firmware" % (name,))
            if not os.path.isfile(local):
                sys.exit("No file %s" % (local,))
        say("Simulated transfer: the simulator puts the files on the "
            "mainboard's card itself")
        for name, local in pairs:
            with open(local, 'rb') as f:
                data = f.read()
            call("PUT", card_path(name), data)
            time.sleep(pace())
            back = call("GET", card_path(name))
            if sha256(back) != sha256(data):
                raise Fail("%s on the card doesn't match %s" % (name, local))
            say("Wrote %s (%d bytes, sha256 %s), read back OK"
                % (name, len(data), sha256(data)))
    elif a[:1] == ['get'] and len(a) == 3:
        say("Simulated transfer: the simulator reads the mainboard's card itself")
        data = call("GET", card_path(a[1]))
        with open(a[2], 'wb') as f:
            f.write(data)
        say("Read %s (%d bytes, sha256 %s)" % (a[1], len(data), sha256(data)))
    elif a[:1] == ['rm'] and len(a) == 2:
        say("Simulated transfer: the simulator changes the mainboard's card itself")
        call("DELETE", card_path(a[1]))
        say("Removed %s" % (a[1],))
    else:
        sys.exit("usage: sim_transfer.py card ls | put <name> <file> ... "
                 "| get <name> <file> | rm <name>")
    # t1_sd_card.py resets the mainboard when it's done.
    call("POST", "/reset")


# --- spi-flash: as t1_spi_flash.py (upstream spi_flash.py) ----------------------

def board_config():
    """t1_spi_flash.py's board definition and Klipper tree (it imports
    upstream's spi_flash, so this runs with Klipper's Python, as it does)."""
    import t1_spi_flash
    return t1_spi_flash.BOARD, t1_spi_flash.KLIPPER_DIR


def spi_flash(args):
    a = args[1:]
    check = a[:1] == ['-c']
    if check:
        a = a[1:]
    if len(a) != 3:
        sys.exit("usage: sim_transfer.py spi-flash [-c] <device> <board> "
                 "<klipper.bin>")
    _device, board, klipper_bin = a
    if board not in BOARDS:
        sys.exit("Board %s isn't simulated (only %s)" % (board, ", ".join(BOARDS)))
    if not os.path.isfile(klipper_bin):
        sys.exit("No file %s" % (klipper_bin,))
    config, klipper_dir = board_config()
    say("Simulated transfer: the simulator puts the firmware on the "
        "mainboard's card itself")
    if check:
        # Upstream's -c only shows that the card can be read.
        call("GET", "/card")
        call("POST", "/reset")
        say("SD Card check passed")
        return
    # As upstream: the converted file next to the input, then onto the card.
    fw_path = config.get('firmware_path', "firmware.bin")
    dest = klipper_bin
    conv = config.get('conversion_script')
    if conv:
        dest = os.path.join(os.path.dirname(klipper_bin), os.path.basename(fw_path))
        say("Converting Klipper binary to custom format...")
        rc = subprocess.call([sys.executable, os.path.join(klipper_dir, conv),
                              klipper_bin, dest])
        if rc != 0 or not os.path.isfile(dest):
            raise Fail("the conversion (%s) failed" % (conv,))
        say("Done")
    with open(dest, 'rb') as f:
        data = f.read()
    say("Uploading Klipper Firmware to SD Card...")
    call("PUT", card_path(fw_path), data)
    time.sleep(pace())
    say("Done")
    say("Validating Upload...")
    back = call("GET", card_path(fw_path))
    if hashlib.sha1(back).digest() != hashlib.sha1(data).digest():
        raise Fail("Checksum Mismatch on %s" % (fw_path,))
    say("Done")
    say("Firmware Upload Complete: %s, Size: %d, Checksum (SHA1): %s"
        % (fw_path, len(back), hashlib.sha1(back).hexdigest().upper()))
    # spi_flash resets the mainboard after the upload; the bootloader doesn't
    # see the card until a power cycle, so nothing is flashed yet.
    call("POST", "/reset")


def main():
    args = sys.argv[1:]
    cmds = {"read-flash": read_flash, "card": card, "spi-flash": spi_flash}
    if args == ["mode"]:
        say(mode())
        return
    if not args or args[0] not in cmds:
        sys.exit("usage: sim_transfer.py mode | read-flash ... | card ... "
                 "| spi-flash ...")
    try:
        cmds[args[0]](args)
    except Fail as e:
        sys.exit("ERROR: %s" % (e,))


if __name__ == '__main__':
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
    main()
