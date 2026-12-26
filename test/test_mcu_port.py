#!/usr/bin/env python3
"""The V400's mainboard is found in whichever USB port it is plugged into, and
told apart from a tag reader, which has the same USB chip.

    python3 test/test_mcu_port.py      (Linux: it makes links and terminals)
"""

import os
import re
import sys
import threading
import tty
import unittest
from unittest import mock

import test_model
from test_model import V400_CFG

NAME = "platform-5200000.ehci1-controller-usb-0:1.%d:1.0-port0"


def klipper_crc(data):
    crc = 0xffff
    for d in data:
        d ^= crc & 0xff
        d ^= (d & 0x0f) << 4
        crc = ((d << 8) | (crc >> 8)) ^ (d >> 4) ^ (d << 3)
    return bytes([crc >> 8 & 0xff, crc & 0xff])


class McuPort(test_model.Model):
    def setUp(self):
        super().setUp()
        self.stock(V400_CFG)
        self.byid = os.path.join(self.dir, "by-path")
        os.mkdir(self.byid)
        self.cfg.V400_MCU_PORT = self.port(4)
        self.cfg.V400_USB_PORTS = os.path.join(self.byid, "platform-5200000*-port0")
        self.cfg.SYS_TTY = os.path.join(self.dir, "tty")
        self.cfg.MCU_WAIT = 0
        self.cfg.KLIPPY_PYTHON = sys.executable
        os.environ.pop("DELTAKIT_KEEP_MCU_PORT", None)

    def port(self, n):
        return os.path.join(self.byid, NAME % n)

    def plug(self, n, usb_id="1a86:7523", node=None):
        node = node or os.path.join(self.dir, "ttyUSB%d" % n)
        usb = os.path.join(self.dir, "usb", str(n))
        interface = os.path.join(usb, "if0", "tty")
        os.makedirs(interface)
        for name, value in zip(("idVendor", "idProduct"), usb_id.split(":")):
            with open(os.path.join(usb, name), "w") as f:
                f.write(value + "\n")
        os.makedirs(os.path.join(self.cfg.SYS_TTY, os.path.basename(node)))
        os.symlink(interface, os.path.join(
            self.cfg.SYS_TTY, os.path.basename(node), "device"))
        os.symlink(node, self.port(n))

    def written(self):
        self.cfg.cmd_includes()
        return self.cfg.written_mcu_port()

    def test_usual_port_adds_nothing(self):
        self.plug(4)
        self.assertIsNone(self.written())

    def test_other_port(self):
        self.plug(3)
        self.plug(4, "0403:6001")
        self.assertEqual(self.written(), self.port(3))

    def test_moved_back(self):
        self.plug(3)
        self.assertEqual(self.written(), self.port(3))
        os.remove(self.port(3))
        self.plug(4)
        self.assertIsNone(self.written())

    def test_nothing_plugged_in_keeps_the_port(self):
        self.plug(3)
        self.written()
        os.remove(self.port(3))
        self.assertEqual(self.written(), self.port(3))

    def test_running_klipper_is_not_disturbed(self):
        self.plug(3)
        self.written()
        self.plug(4)
        with mock.patch.dict(os.environ, DELTAKIT_KEEP_MCU_PORT="1"), \
                mock.patch.object(self.cfg, "probe_ports") as probe:
            self.assertEqual(self.written(), self.port(3))
        probe.assert_not_called()

    def test_reader_too(self):
        self.plug(3)
        self.plug(4)
        with mock.patch.object(self.cfg, "probe_ports",
                               return_value=self.port(3)) as probe:
            self.assertEqual(self.written(), self.port(3))
        probe.assert_called_once_with([self.port(4), self.port(3)])
        # Neither answers: the port from last time.
        with mock.patch.object(self.cfg, "probe_ports", return_value=None):
            self.assertEqual(self.written(), self.port(3))

    def test_other_printers_are_left_alone(self):
        self.stock(test_model.T1_CFG)
        self.plug(3)
        self.assertIsNone(self.written())

    def test_same_port_as_v400_cfg(self):
        with open(os.path.join(test_model.REPO, "config", "v400.cfg")) as f:
            serial = re.search(r"^serial: (\S+)", f.read(), re.M).group(1)
        fresh = test_model.load("fresh", self.cfg.__file__)
        self.assertEqual(serial, fresh.V400_MCU_PORT)

    def terminal(self, answer):
        """A terminal that answers what it gets with answer(data)."""
        master, slave = os.openpty()
        tty.setraw(slave)
        self.addCleanup(os.close, slave)
        self.addCleanup(os.close, master)

        def run():
            while True:
                try:
                    data = os.read(master, 64)
                    if data:
                        os.write(master, answer(data))
                except OSError:
                    return
        threading.Thread(target=run, daemon=True).start()
        return os.ttyname(slave)

    def test_probe(self):
        try:
            import serial  # noqa: F401
        except ImportError:
            self.skipTest("no pyserial")
        nak = bytes([5, 0x13])
        reader = self.terminal(lambda d: b"\x00\x00\xff\x00\xff\x00" + d)
        silent = self.terminal(lambda d: b"")
        board = self.terminal(lambda d: nak + klipper_crc(nak) + b"\x7e")
        self.assertEqual(self.cfg.probe_ports([silent, board]), board)
        self.assertIsNone(self.cfg.probe_ports([silent]))
        # A reader that only echoes sends our own block back.
        self.assertEqual(self.cfg.probe_ports([reader, board]), board)


# Only this file's tests, not test_model's.
for _name in dir(test_model.Model):
    if _name.startswith("test_"):
        setattr(McuPort, _name, None)


if __name__ == "__main__":
    unittest.main()
