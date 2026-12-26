#!/usr/bin/env python3
"""The V400's accelerometer board: its config in flsun_klipper_includes.cfg
only while it runs DeltaKit's firmware, and mcu/adxl_flash.py's flash,
update and rollback against a simulated board (flash controller, read
protection on the first 4 KB, the RAM flasher's operation list).

    python3 test/test_adxl.py
"""

import hashlib
import json
import os
import struct
import sys
import unittest
from unittest import mock

import test_model
from test_model import REPO, V400_CFG, load

DEV = "/dev/serial/by-id/usb-Klipper_stm32f103xe_45AF313336340F0036343231-if00"
STOCK_VERSION = "v0.10.0-455-ge002f0cf"
UID = bytes.fromhex("45af313336340f0036343231")


class Includes(unittest.TestCase):
    # test_model.Model's set-up and helpers, not its tests
    stock = test_model.Model.stock
    tearDown = test_model.Model.tearDown

    def setUp(self):
        test_model.Model.setUp(self)
        self.stock(V400_CFG)
        self.create()

    def create(self):
        with mock.patch("builtins.print"):
            self.cfg.cmd_create()

    def run_includes(self, status, written_before=None):
        if written_before is not None:
            with open(self.cfg.INCLUDES_CFG, "w") as f:
                f.write(written_before)
        numpy = mock.Mock()
        with mock.patch.object(self.cfg, "adxl_status", return_value=status), \
                mock.patch.object(self.cfg, "cmd_numpy", numpy), \
                mock.patch.object(self.cfg, "find_mcu_port", return_value=None), \
                mock.patch("builtins.print"):
            self.cfg.cmd_includes()
        with open(self.cfg.INCLUDES_CFG) as f:
            text = f.read()
        with open(os.environ["DELTAKIT_ADXL_STATE"]) as f:
            state = json.load(f)
        return text, state, numpy

    def test_no_board(self):
        text, state, _ = self.run_includes({"present": False})
        self.assertNotIn("[mcu adxl]", text)
        self.assertFalse(state["present"])

    def test_stock_board_is_left_out(self):
        text, state, numpy = self.run_includes(
            {"present": True, "device": DEV, "state": "stock",
             "version": STOCK_VERSION})
        self.assertNotIn("[mcu adxl]", text)
        self.assertEqual(state["state"], "stock")
        numpy.assert_not_called()

    def test_current_board_is_configured(self):
        text, _, _ = self.run_includes(
            {"present": True, "device": DEV, "state": "current"})
        self.assertIn("[mcu adxl]\nserial: %s\n" % DEV, text)
        self.assertIn("[adxl345]\ncs_pin: adxl:PA4\nspi_bus: spi1\n", text)
        self.assertIn("[resonance_tester]\naccel_chip: adxl345\n", text)

    def test_held_board_keeps_its_config(self):
        first, _, _ = self.run_includes(
            {"present": True, "device": DEV, "state": "current"})
        text, state, _ = self.run_includes(
            {"present": True, "device": DEV, "state": "held", "held_by": 1})
        self.assertEqual(text, first)
        self.assertEqual(state["state"], "current")

    def test_held_board_without_config_is_unknown(self):
        text, state, _ = self.run_includes(
            {"present": True, "device": DEV, "state": "held", "held_by": 1},
            written_before="")
        self.assertNotIn("[mcu adxl]", text)
        self.assertEqual(state["state"], "unknown")

    def test_own_adxl345_wins(self):
        with open(self.cfg.UPSTREAM_CFG) as f:
            config, saved = self.cfg.split_saved(f.read())
        with open(self.cfg.UPSTREAM_CFG, "w") as f:
            f.write(config + "\n[mcu adxl345Mcu]\nserial: /dev/x\n\n"
                    "[adxl345]\ncs_pin: adxl345Mcu:PA4\n\n" + saved)
        text, _, _ = self.run_includes(
            {"present": True, "device": DEV, "state": "current"})
        self.assertNotIn("[mcu adxl]", text)

    def test_other_models_never_ask(self):
        self.stock(test_model.T1_CFG)
        os.remove(self.cfg.UPSTREAM_CFG)
        self.create()
        status = mock.Mock()
        with mock.patch.object(self.cfg, "adxl_status", status), \
                mock.patch.object(self.cfg, "cmd_numpy"), \
                mock.patch("builtins.print"):
            self.cfg.cmd_includes()
        status.assert_not_called()


# --- a simulated board ------------------------------------------------------
class Board:
    """The flash, RAM and flash controller of the board, as the tool sees them
    through debug_read/debug_write, with FLSun's firmware on it."""

    def __init__(self, tool):
        self.t = tool
        self.flash = bytearray(b"\xff" * tool.FLASH_SIZE)
        # FLSun's firmware: its reset stub, code to 0x5fed, zeros to 0x8000
        stock = bytearray(os.urandom(0x5fee))
        stock[0xbc:0xbc + len(tool.STOCK_RESET)] = tool.STOCK_RESET
        self.flash[:len(stock)] = stock
        self.flash[0x6000:0x8000] = b"\0" * 0x2000
        self.stock_image = bytes(self.flash)
        self.ram = bytearray(0x8000)
        self.rdp = True
        self.locked = True
        self.cr = 0
        self.sr = 0
        self.ar = 0
        self.keys = []
        self.resets = 0
        self.shipped = tool.shipped_version()
        self.version = STOCK_VERSION
        self.shipped_image = None

    # memory
    def rd(self, a):
        t = self.t
        if t.FLASH_BASE <= a < t.FLASH_BASE + t.FLASH_SIZE:
            return struct.unpack_from("<I", self.flash, a - t.FLASH_BASE)[0]
        if 0x20000000 <= a < 0x20008000:
            return struct.unpack_from("<I", self.ram, a - 0x20000000)[0]
        if a == t.UID_ADDR:
            return struct.unpack_from("<I", UID, 0)[0]
        if t.UID_ADDR < a < t.UID_ADDR + 12:
            return struct.unpack_from("<I", UID, a - t.UID_ADDR)[0]
        if a == t.OPTION_BYTES:
            return 0xffff44bb if self.rdp else 0xffff5aa5
        if t.OPTION_BYTES < a < t.OPTION_BYTES + 16:
            return 0xffffffff
        if a == t.DENSITY:
            return 0x00200080
        if a == t.CR:
            return self.cr | (0x80 if self.locked else 0)
        if a == t.SR:
            return self.sr
        raise AssertionError("read of 0x%08x" % a)

    def w32(self, a, v):
        t = self.t
        if 0x20000000 <= a < 0x20008000:
            struct.pack_into("<I", self.ram, a - 0x20000000, v)
        elif a == t.KEYR:
            self.keys.append(v)
            if self.keys[-2:] == [0x45670123, 0xCDEF89AB]:
                self.locked = False
        elif a == t.SR:
            self.sr &= ~v
        elif a == t.AR:
            self.ar = v
        elif a == t.CR:
            if v & 0x80:
                self.locked = True
            self.cr = v & ~0x80
            if v & 0x42 == 0x42 and not self.locked:
                self.erase(self.ar)
        elif a == t.SCB_VTOR:
            assert v == t.RAM_VECTORS
            self.ramflash()
        else:
            raise AssertionError("write of 0x%08x" % a)

    def w16(self, a, v):
        t = self.t
        assert self.cr & 1 and not self.locked, "program without PG"
        off = a - t.FLASH_BASE
        if self.rdp and off < 0x1000:
            self.sr |= 0x10
            return
        old = struct.unpack_from("<H", self.flash, off)[0]
        if old != 0xffff:
            self.sr |= 0x04
            return
        struct.pack_into("<H", self.flash, off, v)

    def erase(self, a):
        off = a - self.t.FLASH_BASE
        assert off % self.t.PAGE == 0
        if self.rdp and off < 0x1000:
            self.sr |= 0x10
            return False
        self.flash[off:off + self.t.PAGE] = b"\xff" * self.t.PAGE
        return True

    def ramflash(self):
        """What ramflash.S does with the operation list, then the reset."""
        t = self.t
        base = t.RAMFLASH - 0x20000000 + t.RAMFLASH_OPS
        while True:
            op, a, b, c = struct.unpack_from("<IIII", self.ram, base)
            base += 16
            if op == 1:
                ok = True
                for i in range(b):
                    p = a + i * t.PAGE - t.FLASH_BASE
                    if not self.erase(a + i * t.PAGE) or \
                            self.flash[p:p + t.PAGE] != b"\xff" * t.PAGE:
                        ok = False
                        break
                if not ok:
                    break
            elif op == 2:
                for i in range(0, c, 2):
                    src = a + i
                    if 0x20000000 <= src < 0x20008000:
                        hw = self.ram[src - 0x20000000:src - 0x20000000 + 2]
                    else:
                        hw = self.flash[src - t.FLASH_BASE:src - t.FLASH_BASE + 2]
                    if bytes(hw) != b"\xff\xff":
                        d = b + i - t.FLASH_BASE
                        self.flash[d:d + 2] = hw
            else:
                break
        self.locked = True
        self.reset()

    def reset(self):
        """Which firmware runs now: FLSun's reset stub jumps to 0x08001538."""
        t = self.t
        self.resets += 1
        shim = bytes(self.flash[0x1538:0x1548])
        if shim == open(t.SHIM_BIN, "rb").read():
            img = open(t.SHIPPED_BIN, "rb").read()
            app = bytes(self.flash[0x7000:0x7000 + len(img)])
            self.version = self.shipped if app == img else \
                ("other" if app == self.shipped_image else "broken")
        elif self.flash[:0x6000] == self.stock_image[:0x6000]:
            self.version = STOCK_VERSION
        else:
            self.version = "broken"


class FakeLink:
    board = None

    def __init__(self, dev):
        self.dev = dev

    def run(self, fn):
        return fn(self)

    def __getattr__(self, name):
        return getattr(self.board, name)


class Flash(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp()
        os.environ["FLSUN_KLIPPER_CONFIG_DIR"] = self.dir
        self.tool = load("adxl_flash", os.path.join(REPO, "mcu", "adxl_flash.py"))
        self.board = Board(self.tool)
        tool = self.tool

        class Link(FakeLink, tool.Link):
            board = self.board

            def __init__(self, dev):
                FakeLink.__init__(self, dev)

            def rd(self, a):
                return self.board.rd(a)

            def w32(self, a, v):
                self.board.w32(a, v)

            def w16(self, a, v):
                self.board.w16(a, v)

            def version(self):
                return self.board.version

            def commands(self):
                return {"debug_write order=%c addr=%u val=%u"}

            def run(self, fn):
                return fn(self)

        self.patches = [mock.patch.object(tool, "Link", Link),
                        mock.patch.object(tool, "find_device", return_value=DEV),
                        mock.patch.object(tool, "held", return_value=None),
                        mock.patch.object(tool.time, "sleep"),
                        mock.patch("builtins.print")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        import shutil
        shutil.rmtree(self.dir)

    def flash(self):
        return self.tool.main(["adxl_flash.py", "flash", "--yes"])

    def test_stock_to_deltakit(self):
        self.assertEqual(self.flash(), 0)
        self.assertEqual(self.board.version, self.board.shipped)
        # page 0-1 (read-protected) are FLSun's still
        self.assertEqual(self.board.flash[:0x1000],
                         self.board.stock_image[:0x1000])
        bk = os.path.join(self.dir, "mcu_backup", "adxl-45af3133",
                          "adxl_flash_128k.bin")
        with open(bk, "rb") as f:
            self.assertEqual(f.read(), self.board.stock_image)
        self.assertEqual(self.tool.status()["state"], "current")

    def test_current_does_nothing(self):
        self.flash()
        resets = self.board.resets
        self.assertEqual(self.flash(), 0)
        self.assertEqual(self.board.resets, resets)

    def test_update_from_an_older_image(self):
        self.flash()
        # pretend Kiln OS put another image there in place
        other = bytearray(open(self.tool.SHIPPED_BIN, "rb").read())
        other[100] ^= 0xff
        self.board.flash[0x7000:0x7000 + len(other)] = other
        self.board.shipped_image = bytes(other)
        self.board.version = "v0.14.0-17-g9ef7a5b01-kiln"
        self.assertEqual(self.tool.status()["state"], "old")
        self.assertEqual(self.flash(), 0)
        self.assertEqual(self.board.version, self.board.shipped)

    def test_update_without_a_backup_here(self):
        self.flash()
        import shutil
        shutil.rmtree(os.path.join(self.dir, "mcu_backup"))
        self.board.flash[0x7000 + 100] ^= 0xff
        self.board.version = "v0.14.0-17-g9ef7a5b01-kiln"
        self.assertEqual(self.flash(), 0)
        self.assertEqual(self.board.version, self.board.shipped)

    def test_rollback(self):
        self.flash()
        self.assertEqual(self.tool.main(["adxl_flash.py", "rollback", "--yes"]), 0)
        self.assertEqual(self.board.version, STOCK_VERSION)
        self.assertEqual(self.board.flash[:0x6000],
                         self.board.stock_image[:0x6000])

    def test_refused_erase_leaves_flsun(self):
        # a clone that locks more than 4 KB: page 2 can't be erased
        erase = self.board.erase

        def locked_more(a):
            if a - self.tool.FLASH_BASE < 0x1800:
                self.board.sr |= 0x10
                return False
            return erase(a)
        self.board.erase = locked_more
        self.assertEqual(self.flash(), 1)
        self.assertEqual(self.board.version, STOCK_VERSION)

    def test_unknown_firmware_untouched(self):
        self.board.version = "v0.12.0-1-gdeadbeef"
        before = bytes(self.board.flash)
        self.assertEqual(self.flash(), 1)
        self.assertEqual(bytes(self.board.flash), before)

    def test_files_match_their_sums(self):
        self.tool.check_sums()
        with open(self.tool.SHIPPED_DICT) as f:
            self.assertEqual(json.load(f)["version"], "v0.14.0-0-gc9559fa04")


if __name__ == "__main__":
    unittest.main()
