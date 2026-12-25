"""tools/sim_transfer.py, the mainboard transfer tools' stand-ins for the
kiln-sim simulator's Simulated transfers, against a stand-in for the
simulator's /mainboard/ calls; and how mcu_update.py picks them.

    cd mcu && python3 -m unittest test_sim_transfer
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import types
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

import mcu_update  # noqa: E402
import sim_transfer  # noqa: E402

FLASH = bytes((i * 7 + 3) & 0xff for i in range(0x80000))


class Simulator:
    """The simulator's /mainboard/ calls, in memory."""

    def __init__(self):
        self.mode = "simulated"
        self.card = {}
        self.calls = []
        sim = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, status, body, ctype="application/json"):
                if not isinstance(body, bytes):
                    body = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def go(self, method):
                u = urllib.parse.urlsplit(self.path)
                parts = [urllib.parse.unquote(p) for p in u.path.strip("/").split("/")]
                sim.calls.append((method, "/".join(parts[1:])))
                q = urllib.parse.parse_qs(u.query)
                if parts[:2] == ["mainboard", "transfers"]:
                    return self.answer(200, {"mode": sim.mode})
                if sim.mode != "simulated":
                    return self.answer(409, {"error": "emulated"})
                if parts[:2] == ["mainboard", "memory"]:
                    a, n = int(q["addr"][0]) - 0x08000000, int(q["len"][0])
                    return self.answer(200, FLASH[a:a + n], "application/octet-stream")
                if parts[:2] == ["mainboard", "reset"]:
                    return self.answer(200, {"reset": True})
                if parts[:2] == ["mainboard", "card"] and len(parts) == 2:
                    return self.answer(200, {"files": [
                        {"name": n, "size": len(d), "modified": "2026-12-24 10:00"}
                        for n, d in sim.card.items()]})
                name = parts[2]
                found = [n for n in sim.card if n.lower() == name.lower()]
                if method == "PUT":
                    n = int(self.headers["Content-Length"])
                    for old in found:
                        del sim.card[old]
                    sim.card[name] = self.rfile.read(n)
                    return self.answer(200, {"name": name})
                if not found:
                    return self.answer(404, {"error": "no file %s" % name})
                if method == "GET":
                    return self.answer(200, sim.card[found[0]], "application/octet-stream")
                del sim.card[found[0]]
                return self.answer(200, {"removed": name})

            def do_GET(self):
                self.go("GET")

            def do_PUT(self):
                self.go("PUT")

            def do_POST(self):
                self.go("POST")

            def do_DELETE(self):
                self.go("DELETE")

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class SimTransferTest(unittest.TestCase):
    def setUp(self):
        self.sim = Simulator()
        self.tmp = tempfile.TemporaryDirectory()
        self.dt = os.path.join(self.tmp.name, "kiln-sim,media")
        with open(self.dt, "wb") as f:
            f.write(self.sim.url.encode() + b"\0")
        self.patches = [mock.patch.object(sim_transfer, "DT_MEDIA", self.dt),
                        mock.patch.dict(os.environ, {"SIM_TRANSFER_PACE": "0"})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.sim.close()
        self.tmp.cleanup()

    def run_tool(self, *args):
        out = io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), mock.patch.object(sys, "argv", ["x"] + list(args)):
            try:
                sim_transfer.main()
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else 1
                if not isinstance(e.code, int) and e.code:
                    out.write(str(e.code) + "\n")
        return code, out.getvalue()

    def path(self, name):
        return os.path.join(self.tmp.name, name)

    def test_mode(self):
        self.assertEqual(sim_transfer.mode(), "simulated")
        self.sim.mode = "emulated"
        self.assertEqual(sim_transfer.mode(), "emulated")
        with mock.patch.object(sim_transfer, "DT_MEDIA", self.path("none")):
            self.assertEqual(sim_transfer.mode(), "emulated")
        self.sim.close()
        self.sim.mode = "simulated"
        self.assertEqual(sim_transfer.mode(), "emulated")  # can't be asked

    def test_read_flash(self):
        out_file = self.path("full.bin")
        code, out = self.run_tool("read-flash", "/klippy", out_file, "0x08000000", "0x80000")
        self.assertEqual(code, 0, out)
        with open(out_file, "rb") as f:
            self.assertEqual(f.read(), FLASH)
        progress = [m.groups() for m in mcu_update.READ_PROGRESS.finditer(out)]
        self.assertEqual(len(progress), 15)
        self.assertEqual(progress[-1], (str(0x80000 - 32768), str(0x80000)))
        self.assertIn("Read %d bytes in" % 0x80000, out)

    def test_read_flash_refused_when_emulated(self):
        self.sim.mode = "emulated"
        code, out = self.run_tool("read-flash", "/klippy", self.path("f"), "0x08000000", "0x10")
        self.assertNotEqual(code, 0)
        self.assertIn("ERROR: emulated", out)

    def test_card_put_ls_get_rm(self):
        src = self.path("rollback.bin")
        with open(src, "wb") as f:
            f.write(b"r" * 1000)
        code, out = self.run_tool("card", "put", "ROLLBACK.BIN", src)
        self.assertEqual(code, 0, out)
        self.assertIn("Wrote ROLLBACK.BIN (1000 bytes, sha256", out)
        self.assertIn("read back OK", out)
        self.assertEqual(self.sim.calls[-1], ("POST", "reset"))

        code, out = self.run_tool("card", "ls")
        self.assertEqual(code, 0, out)
        # as mcu_update.py reads the names: the first word after its "  | "
        lines = ["  | " + l for l in out.split("\n")]
        names = [l.split()[1].lower() for l in lines
                 if l.startswith("  | ") and len(l.split()) > 1]
        self.assertIn("rollback.bin", names)

        back = self.path("back.bin")
        code, out = self.run_tool("card", "get", "rollback.bin", back)
        self.assertEqual(code, 0, out)
        with open(back, "rb") as f:
            self.assertEqual(f.read(), b"r" * 1000)

        code, out = self.run_tool("card", "rm", "ROLLBACK.BIN")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.sim.card, {})
        self.assertEqual(self.sim.calls[-1], ("POST", "reset"))

    def test_card_refuses_firmware_names(self):
        src = self.path("x.bin")
        with open(src, "wb") as f:
            f.write(b"x")
        code, out = self.run_tool("card", "put", "Robin_nano35.bin", src)
        self.assertNotEqual(code, 0)
        self.assertIn("flashed by the bootloader", out)
        self.assertEqual(self.sim.card, {})

    def test_card_get_missing(self):
        code, out = self.run_tool("card", "get", "NOPE.BIN", self.path("n"))
        self.assertNotEqual(code, 0)
        self.assertIn("ERROR: no file NOPE.BIN", out)

    def test_spi_flash(self):
        klipper_dir = self.path("klipper")
        os.makedirs(os.path.join(klipper_dir, "scripts"))
        conv = os.path.join(klipper_dir, "scripts", "update_mks_robin.py")
        with open(conv, "w") as f:
            f.write("import sys\nd = open(sys.argv[1], 'rb').read()\n"
                    "open(sys.argv[2], 'wb').write(bytes(b ^ 0x5a for b in d))\n")
        fake = types.ModuleType("t1_spi_flash")
        fake.BOARD = {"conversion_script": "scripts/update_mks_robin.py",
                      "firmware_path": "Robin_nano35.bin"}
        fake.KLIPPER_DIR = klipper_dir
        work = self.path("work")
        os.makedirs(work)
        image = os.path.join(work, "klipper.bin")
        with open(image, "wb") as f:
            f.write(b"\x01\x02" * 500)
        with mock.patch.dict(sys.modules, {"t1_spi_flash": fake}):
            code, out = self.run_tool("spi-flash", "/dev/ttyX", "flsun-t1-pro", image)
        self.assertEqual(code, 0, out)
        self.assertIn("Firmware Upload Complete: Robin_nano35.bin, Size: 1000", out)
        expect = bytes(b ^ 0x5a for b in b"\x01\x02" * 500)
        self.assertEqual(self.sim.card["Robin_nano35.bin"], expect)
        with open(os.path.join(work, "Robin_nano35.bin"), "rb") as f:
            self.assertEqual(f.read(), expect)  # next to its input, as upstream
        self.assertEqual(self.sim.calls[-1], ("POST", "reset"))

    def test_spi_flash_other_board(self):
        image = self.path("klipper.bin")
        with open(image, "wb") as f:
            f.write(b"k")
        code, out = self.run_tool("spi-flash", "/dev/ttyX", "flsun-v400", image)
        self.assertNotEqual(code, 0)
        self.assertIn("isn't simulated", out)

    def test_update_picks_the_tools(self):
        """mcu_update.py: the real tools, unless the simulator says simulated."""
        tools = mcu_update.TOOLS
        load = mcu_update.importlib.util.spec_from_file_location

        def spec_with_dt(name, path):
            spec = load(name, path)
            real = spec.loader.exec_module

            def exec_module(mod):
                real(mod)
                mod.DT_MEDIA = self.dt
            spec.loader.exec_module = exec_module
            return spec

        with mock.patch.object(mcu_update.importlib.util, "spec_from_file_location",
                               side_effect=spec_with_dt), \
                mock.patch.object(mcu_update, "note"):
            self.assertEqual(mcu_update.transfer_tool("t1_sd_card.py", "card")[1:],
                             [os.path.join(tools, "sim_transfer.py"), "card"])
            self.sim.mode = "emulated"
            self.assertEqual(mcu_update.transfer_tool("t1_sd_card.py", "card")[1:],
                             [os.path.join(tools, "t1_sd_card.py")])
        # no device tree property (a printer): the real tool
        self.assertEqual(mcu_update.transfer_tool("mcu_read_flash.py", "read-flash")[1:],
                         [os.path.join(tools, "mcu_read_flash.py")])


if __name__ == "__main__":
    unittest.main()
