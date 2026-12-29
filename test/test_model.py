#!/usr/bin/env python3
"""Which printer flsun_klipper_cfg.py sets up: t1_pro (also the regular T1),
s1, s1_pro or v400, and what follows from that (the model file printer_upstream.cfg
includes, the ADXL345 file, the heater control it adds).

    python3 test/test_model.py
"""

import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T1_CFG = os.path.join(REPO, "test", "printer.cfg")
S1_CFG = os.path.join(REPO, "test", "s1", "printer.cfg")
V400_CFG = os.path.join(REPO, "test", "v400", "printer.cfg")
SR_CFG = os.path.join(REPO, "test", "sr", "printer.cfg")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Model(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        os.environ.pop("FLSUN_KLIPPER_MODEL", None)
        os.environ["FLSUN_KLIPPER_CONFIG_DIR"] = self.dir
        os.environ["FLSUN_KLIPPER_MCU_VERSION_FILE"] = os.path.join(self.dir, "mcu_version")
        os.environ["FLSUN_KLIPPER_STOCK_SHAPER_FILE"] = os.path.join(self.dir, "shaper")
        # The V400's accelerometer board: none plugged in, state kept here
        os.environ["DELTAKIT_ADXL_GLOB"] = os.path.join(self.dir, "no-adxl-*")
        os.environ["DELTAKIT_ADXL_STATE"] = os.path.join(self.dir, "adxl.json")
        self.product = os.path.join(self.dir, "product.ini")
        os.environ["FLSUN_KLIPPER_PRODUCT_INI"] = self.product
        self.cfg = load("cfg", os.path.join(REPO, "scripts", "flsun_klipper_cfg.py"))

    def tearDown(self):
        os.environ.pop("FLSUN_KLIPPER_MODEL", None)
        shutil.rmtree(self.dir)

    def stock(self, path, fan_cycle_time=None):
        with open(path, encoding="utf-8") as f:
            text = f.read()
        if fan_cycle_time:
            text = text.replace("cycle_time: 0.00005", "cycle_time: " + fan_cycle_time, 1)
        with open(self.cfg.STOCK_CFG, "w", encoding="utf-8") as f:
            f.write(text)

    def product_type(self, value):
        with open(self.product, "w") as f:
            f.write("[Product]\nProductType=%s\n" % value)

    def model(self):
        return self.cfg.printer_model()[0]

    def test_default_is_t1_pro(self):
        self.assertEqual(self.model(), "t1_pro")
        self.stock(T1_CFG)
        self.assertEqual(self.model(), "t1_pro")

    def test_product_ini(self):
        self.stock(T1_CFG)      # product.ini wins over printer.cfg
        self.product_type("S1")
        self.assertEqual(self.model(), "s1")
        self.product_type("S1Pro")
        self.assertEqual(self.model(), "s1_pro")
        self.product_type("T1")  # not one FLSun writes; printer.cfg decides
        self.assertEqual(self.model(), "t1_pro")

    def test_printer_cfg(self):
        self.stock(S1_CFG)
        self.assertEqual(self.model(), "s1")
        self.stock(S1_CFG, fan_cycle_time="0.0001")
        self.assertEqual(self.model(), "s1_pro")

    def test_v400_printer_cfg(self):
        self.stock(V400_CFG)
        self.assertEqual(self.cfg.printer_model(), ("v400", self.cfg.STOCK_CFG))

    def test_v400_not_super_racer(self):
        # FLSun's Super Racer (also a Speeder Pad) has TMC2209s and a
        # print_radius of 132, so the radius tells it from a V400.
        with open(V400_CFG, encoding="utf-8") as f:
            text = f.read()
        sr = text.replace("print_radius: 152", "print_radius: 132")
        with open(self.cfg.STOCK_CFG, "w", encoding="utf-8") as f:
            f.write(sr)
        self.assertEqual(self.model(), "t1_pro")
        no_tmc = text.replace("[tmc2209 ", "[tmc_none ")
        with open(self.cfg.STOCK_CFG, "w", encoding="utf-8") as f:
            f.write(no_tmc)
        self.assertEqual(self.model(), "t1_pro")

    def test_super_racer_refused(self):
        self.stock(SR_CFG)
        with self.assertRaises(SystemExit) as e:
            self.cfg.cmd_create()
        self.assertIn("Super Racer", str(e.exception))
        self.assertFalse(os.path.exists(self.cfg.UPSTREAM_CFG))
        with mock.patch.dict(os.environ, FLSUN_KLIPPER_MODEL="v400"):
            self.cfg.refuse_unsupported()
        with open(self.cfg.UPSTREAM_CFG, "w") as f:
            f.write("[include flsun_klipper/v400.cfg]\n")
        self.cfg.refuse_unsupported()

    def test_speeder_pad_without_tmc_refused(self):
        pad = os.path.join(self.dir, "klipper_config", "printer_1")
        os.makedirs(pad)
        self.stock(T1_CFG)
        config = self.cfg.split_saved(self.cfg.read(self.cfg.STOCK_CFG))[0]
        self.assertFalse(self.cfg.unsupported(config))
        with mock.patch.object(self.cfg, "CONFIG_DIR", pad):
            self.assertTrue(self.cfg.unsupported(config))

    def test_supported_not_refused(self):
        for path in (T1_CFG, S1_CFG, V400_CFG):
            self.stock(path)
            self.cfg.refuse_unsupported()

    def test_printer_upstream_cfg_wins(self):
        self.stock(S1_CFG)
        self.product_type("S1")
        with open(self.cfg.UPSTREAM_CFG, "w") as f:
            f.write("[include flsun_klipper/s1_pro.cfg]\n[include flsun_klipper_includes.cfg]\n")
        self.assertEqual(self.model(), "s1_pro")
        os.environ["FLSUN_KLIPPER_MODEL"] = "t1_pro"
        self.assertEqual(self.model(), "t1_pro")
        os.environ["FLSUN_KLIPPER_MODEL"] = "s2"
        with self.assertRaises(SystemExit):
            self.model()

    def create(self):
        with mock.patch("builtins.print"):
            self.cfg.cmd_create()
        with open(self.cfg.UPSTREAM_CFG, encoding="utf-8") as f:
            return f.read()

    def test_create_s1(self):
        self.stock(S1_CFG)
        self.product_type("S1Pro")
        text = self.create()
        self.assertIn("[include flsun_klipper/s1_pro.cfg]", text)
        self.assertNotIn("t1_pro.cfg", text)
        self.assertIn("FLSun S1 Pro", text)
        # FLSun's SAVE_CONFIG block has the extruder and inner bed PID; the
        # outer bed's comes from printer.cfg's main section.
        config, saved = self.cfg.split_saved(text)
        self.assertIn("#*# [extruder]\n#*# control = pid", saved)
        self.assertNotIn("[extruder]", config)
        self.assertIn("[heater_generic HotBed1]\ncontrol:pid\npid_Kp: 18.240", config)
        self.assertEqual(self.model(), "s1_pro")

    def test_create_s1_factory_pid(self):
        # A printer.cfg whose outer bed has no control: the S1's factory values.
        with open(S1_CFG, encoding="utf-8") as f:
            text = f.read()
        text = "\n".join(l for l in text.split("\n")
                         if not l.startswith(("control", "pid_K")))
        with open(self.cfg.STOCK_CFG, "w", encoding="utf-8") as f:
            f.write(text)
        out = self.create()
        self.assertIn("printer.cfg's factory settings", out)
        self.assertIn("[heater_generic HotBed1]\ncontrol: pid\npid_Kp: 18.240", out)

    def test_create_t1_unchanged(self):
        self.stock(T1_CFG)
        text = self.create()
        self.assertIn("[include flsun_klipper/t1_pro.cfg]", text)
        self.assertIn("FLSun T1 Pro", text)
        self.assertNotIn("HotBed1", text)

    def test_create_v400(self):
        self.stock(V400_CFG)
        text = self.create()
        self.assertIn("[include flsun_klipper/v400.cfg]", text)
        self.assertIn("FLSun V400", text)
        config, saved = self.cfg.split_saved(text)
        # FLSun's V400 printer.cfg keeps the PIDs in the main sections and the
        # delta calibration in its SAVE_CONFIG block.
        self.assertIn("[extruder]\ncontrol = pid\npid_kp = 18.240", config)
        self.assertIn("[heater_bed]\ncontrol = pid\npid_kp = 80.041", config)
        self.assertIn("#*# position_endstop = 418.529942", saved)
        self.assertIn("#*# delta_radius = 161.75", saved)
        self.assertIn("pin: !PA11", config)
        self.assertEqual(self.model(), "v400")

    def includes(self, version):
        with open(os.environ["FLSUN_KLIPPER_MCU_VERSION_FILE"], "w") as f:
            f.write(version + "\n")
        with mock.patch.object(self.cfg, "cmd_numpy"), mock.patch("builtins.print"):
            self.cfg.cmd_includes()
        with open(self.cfg.INCLUDES_CFG) as f:
            return f.read()

    def test_includes_s1(self):
        self.stock(S1_CFG)
        self.product_type("S1")
        self.create()
        stock = self.includes("v0.10.0-439-gdfa5afdf")
        # FLSun's flsun_func.cfg (included by its S1 printer.cfg) is not.
        self.assertNotIn("flsun_func.cfg", stock)
        self.assertNotIn("adxl", stock)
        flashed = self.includes("v0.14.0")
        self.assertIn("[include flsun_klipper/s1_adxl.cfg]", flashed)

    def test_includes_v400(self):
        self.stock(V400_CFG)
        self.create()
        # The ADXL345 is on its own board: nothing added, even once flashed.
        flashed = self.includes("v0.14.0")
        self.assertNotIn("adxl", flashed)
        self.assertIn("[include timelapse.cfg]", flashed)

    def test_includes_t1(self):
        self.stock(T1_CFG)
        self.create()
        self.assertIn("[include flsun_klipper/adxl.cfg]", self.includes("v0.14.0"))

    def test_includes_wildcard_brackets(self):
        # pushraker writes [include pushraker.cf[g]]: the name keeps both
        # brackets, with or without the file, and a comment stays out of it
        self.stock(T1_CFG)
        with open(self.cfg.STOCK_CFG, encoding="utf-8") as f:
            text = f.read()
        with open(self.cfg.STOCK_CFG, "w", encoding="utf-8") as f:
            f.write("[include pushraker.cf[g]]\n[include extra.cfg]  # note]\n" + text)
        self.create()
        out = self.includes("v0.14.0")
        self.assertIn("[include pushraker.cf[g]]\n", out)
        self.assertIn("[include extra.cfg]\n", out)


if __name__ == "__main__":
    sys.exit(unittest.main())
