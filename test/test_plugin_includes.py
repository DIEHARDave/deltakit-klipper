#!/usr/bin/env python3
"""The [include] lines upstream Klipper gets: plugins' from
deltakit_plugin_includes.cfg, the rest from printer.cfg, each once; and
SET_GCODE_OFFSET, which saves an offset only when it changes.

    python3 test/test_plugin_includes.py
"""

import os
import re
import unittest

from test_model import REPO, Model as Base


class Includes(Base):
    # Only this file's tests, not the ones of test_model.Model.
    def put(self, name, text=""):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def includes(self):
        self.cfg.cmd_includes()
        with open(self.cfg.INCLUDES_CFG, encoding="utf-8") as f:
            return [ln for ln in f.read().splitlines() if ln.startswith("[")]

    def test_same_as_from_printer_cfg(self):
        for n in ("timelapse.cfg", "lanetag_klipper.cfg", "pushraker.cfg",
                  "flsun_macros/a.cfg", "flsun_macros/pause_at_layer.cfg"):
            self.put(n)
        plugins = ("[include flsun_macros/*.cfg]\n[include lanetag_klipper.cfg]\n"
                   "[include pushraker.cf[g]]\n")
        self.put("printer.cfg", plugins + "[include timelapse.cfg]\n")
        before = self.includes()
        self.assertIn("[include flsun_klipper/compat/flsun_macros.cfg]"
                      "  # instead of flsun_macros/pause_at_layer.cfg", before)
        self.put("printer.cfg", "[include timelapse.cfg]\n")
        self.put("deltakit_plugin_includes.cfg", "# comment\n\n" + plugins)
        self.assertEqual(self.includes(), before)
        # In both files, as after a move cut short: still once.
        self.put("printer.cfg", plugins + "[include timelapse.cfg]\n")
        self.assertEqual(self.includes(), before)

    def test_owner_wins(self):
        self.put("lanetag_klipper.cfg")
        self.put("printer.cfg", "[include mine.cfg]\n")
        self.put("deltakit_plugin_includes.cfg", "[include lanetag_klipper.cfg]\n")
        self.assertEqual(self.includes(), ["[include lanetag_klipper.cfg]",
                                           "[include mine.cfg]"])

    @unittest.skipIf(os.name == "nt", "needs symlinks")
    def test_uninstalled_plugins_are_left_out(self):
        self.put("flsun_macros/a.cfg")
        os.symlink("/nonexistent/b.cfg", os.path.join(self.dir, "flsun_macros", "b.cfg"))
        self.put("printer.cfg", "[include gone_but_yours.cfg]\n")
        self.put("deltakit_plugin_includes.cfg",
                 "[include printwarden.cfg]\n[include flsun_macros/*.cfg]\n")
        self.assertEqual(self.includes(), ["[include flsun_macros/a.cfg]",
                                           "[include gone_but_yours.cfg]"])


try:
    import jinja2
except ImportError:
    jinja2 = None


@unittest.skipUnless(jinja2, "needs jinja2")
class Offsets(unittest.TestCase):
    def saved(self, model, stored, **params):
        """The value SET_GCODE_OFFSET saves, or None."""
        with open(os.path.join(REPO, "config", model + ".cfg"), encoding="utf-8") as f:
            text = f.read()
        body = re.search(r"^\[gcode_macro SET_GCODE_OFFSET\]\n.*?^gcode:\n(.*?)(?=^\S)",
                         text, re.M | re.S).group(1)
        # As Klipper sets jinja up (klippy/extras/gcode_macro.py).
        env = jinja2.Environment("{%", "%}", "{", "}")
        out = env.from_string(body).render(
            params={k: str(v) for k, v in params.items()},
            printer={"save_variables": {"variables":
                                        {"gcode_offsets": stored} if stored else {}}})
        self.assertIn("_SET_GCODE_OFFSET", out)
        m = re.search(r'SAVE_VARIABLE VARIABLE=gcode_offsets VALUE="(.*)"', out)
        return m and m.group(1)

    def test_only_changes_are_saved(self):
        z = {"x": None, "y": None, "z": "0.05"}
        for model in ("t1_pro", "s1", "v400"):
            with self.subTest(model):
                # What the timelapse's park does for every frame.
                self.assertIsNone(self.saved(model, z, X=0, Y=0))
                self.assertIsNone(self.saved(model, None, X=0, Y=0))
                self.assertIsNone(self.saved(model, z, Z="0.050"))
                self.assertIn("'z': '0.02'", self.saved(model, z, Z="0.02"))
                self.assertIn("0.06", self.saved(model, z, Z_ADJUST="0.01"))
                self.assertIn("'z': '0'", self.saved(model, z, Z=0))
                self.assertIn("'x': '1'", self.saved(model, z, X=1))


def load_tests(loader, _tests, _pattern):
    suite = unittest.TestSuite()
    for case, names in ((Includes, ("test_same_as_from_printer_cfg", "test_owner_wins",
                                    "test_uninstalled_plugins_are_left_out")),
                        (Offsets, ("test_only_changes_are_saved",))):
        suite.addTests(case(n) for n in names)
    return suite


if __name__ == "__main__":
    unittest.main()
