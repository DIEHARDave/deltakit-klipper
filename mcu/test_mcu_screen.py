"""The touchscreen pages of the guided mainboard update (mcu_update.py with
DeltaKit Updater's screen_status.py): what each way of ending a run leaves
on the screen, and what the start-up check after a power cycle does.

    cd mcu && python3 -m unittest test_mcu_screen
"""

import json
import os
import tempfile
import unittest
from unittest import mock

import mcu_update

TARGET = "v0.14.0-0-gc9559fa04"
STOCK = "v0.10.0-439-gdfa5afdf"


class FakeScreen:
    """Records the pages mcu_update.py asks for."""

    def __init__(self):
        self.pages = []
        self.cleared = False
        self.logged = []
        self.progress_values = []

    def show(self, heading, **kwargs):
        self.pages.append(dict(kwargs, heading=heading))

    def log(self, line):
        self.logged.append(line)

    def progress(self, value):
        self.progress_values.append(value)

    def flush(self):
        pass

    def clear(self):
        self.cleared = True

    @property
    def last(self):
        return self.pages[-1]


class FakeModule:
    def __init__(self):
        self.hooks = {}

    def add_boot_hook(self, name, argv):
        self.hooks[name] = argv

    def remove_boot_hook(self, name):
        self.hooks.pop(name, None)


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.screen = FakeScreen()
        self.module = FakeModule()
        self.tmp = tempfile.TemporaryDirectory()
        state_file = os.path.join(self.tmp.name, "state.json")
        self.patches = [
            mock.patch.object(mcu_update, "_screen", self.screen),
            mock.patch.object(mcu_update, "_screen_module", self.module),
            mock.patch.object(mcu_update, "_heading", "Step 4 of 8: x"),
            mock.patch.object(mcu_update, "STATE_FILE", state_file),
            mock.patch.object(mcu_update, "firmware_version",
                              return_value=TARGET),
            mock.patch.object(mcu_update, "pi_ids",
                              return_value=(os.getuid(), os.getgid())),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def hooked(self):
        return mcu_update.SCREEN_HOOK in self.module.hooks

    def test_power_cycle_holds_the_screen_and_survives_the_run(self):
        mcu_update.screen_finish({"step": "power_cycle"})
        page = self.screen.last
        self.assertEqual(page["tone"], "action")
        self.assertTrue(page["hold"])
        self.assertTrue(page["keep"])
        self.assertIn("Switch the printer OFF,", page["big"])
        self.assertTrue(self.hooked())
        self.assertEqual(self.module.hooks[mcu_update.SCREEN_HOOK][-1],
                         "screen")

    def test_on_disk_before_anything_says_power_off(self):
        """The power switch cuts the power at once: the hook and everything
        written are synced before the page that asks for it (a new boot hook
        came back empty in the simulator), and before step 4's own words."""
        events = []
        orig_add = self.module.add_boot_hook
        self.module.add_boot_hook = lambda n, a: (events.append("hook"),
                                                  orig_add(n, a))
        orig_show = self.screen.show
        self.screen.show = lambda h, **k: (events.append("page"), orig_show(h, **k))
        with mock.patch.object(mcu_update.os, "sync",
                               side_effect=lambda: events.append("sync")):
            mcu_update.screen_finish({"step": "power_cycle"})
            self.assertEqual(events, ["hook", "sync", "page"])
            del events[:]
            mcu_update.ready_for_power_off()
            self.assertEqual(events, ["hook", "sync"])

    def test_state_is_synced(self):
        with mock.patch.object(mcu_update.os, "fsync",
                               wraps=os.fsync) as fsync:
            mcu_update.save_state({"step": "power_cycle"})
        self.assertEqual(fsync.call_count, 2)  # the file and its directory
        self.assertEqual(mcu_update.load_state()["step"], "power_cycle")

    def test_rollback_power_cycle_too(self):
        mcu_update.screen_finish({"step": "rollback_power_cycle"})
        self.assertIn("rollback", self.screen.last["heading"])
        self.assertTrue(self.screen.last["hold"])
        self.assertTrue(self.hooked())

    def test_unfinished_step_can_be_tapped_away_but_comes_back(self):
        mcu_update.screen_finish({"step": "verify", "backup": "/x"})
        page = self.screen.last
        self.assertEqual(page["tone"], "wait")
        self.assertFalse(page["hold"])
        self.assertTrue(any("rollback" in l for l in page["lines"]))
        self.assertTrue(self.hooked())

    def test_failed_checks_show_in_red(self):
        with mock.patch.object(mcu_update, "_failed",
                               ["ACCELEROMETER_QUERY failed: Unknown"]):
            mcu_update.screen_finish({"step": "verify", "backup": "/x"})
        page = self.screen.last
        self.assertEqual(page["tone"], "error")
        self.assertEqual(page["heading"], "Not finished: a check failed")
        self.assertEqual(page["lines"][0],
                         "Failed: ACCELEROMETER_QUERY failed: Unknown")
        self.assertTrue(any("rollback" in l for l in page["lines"]))
        self.assertTrue(self.hooked())

    def test_nothing_changed_yet_leaves_nothing(self):
        self.module.hooks[mcu_update.SCREEN_HOOK] = ["old"]
        for step in ("check", "backup", "t1_backup"):
            self.screen.cleared = False
            mcu_update.screen_finish({"step": step})
            self.assertTrue(self.screen.cleared, step)
            self.assertFalse(self.hooked(), step)

    def test_done_shows_ok_for_a_while_and_drops_the_hook(self):
        self.module.hooks[mcu_update.SCREEN_HOOK] = ["old"]
        mcu_update.screen_finish({"step": "done"})
        page = self.screen.last
        self.assertEqual(page["tone"], "ok")
        self.assertTrue(page["expires"])
        self.assertIn("v0.14.0", page["lines"][0])
        self.assertFalse(self.hooked())

    def test_error_says_what_stopped_it(self):
        mcu_update.screen_finish({"step": "flash"}, "Writing the firmware "
                                 "failed.")
        page = self.screen.last
        self.assertEqual(page["tone"], "error")
        self.assertFalse(page["hold"])
        self.assertIn("Step 4 of 8", page["heading"])
        self.assertEqual(page["lines"][0], "Writing the firmware failed.")
        self.assertTrue(self.hooked())

    def test_boot_after_power_cycle_with_new_firmware(self):
        state = {"step": "power_cycle"}
        with mock.patch.object(mcu_update, "wait_ready", return_value=True), \
                mock.patch.object(mcu_update, "mcu_version",
                                  return_value=TARGET):
            mcu_update.boot_screen(state)
        self.assertEqual(state["step"], "verify")
        with open(mcu_update.STATE_FILE) as f:
            self.assertEqual(json.load(f)["step"], "verify")
        self.assertEqual(self.screen.pages[0]["heading"],
                         "Checking the mainboard firmware")
        self.assertIn("installed: v0.14.0", self.screen.last["heading"])
        self.assertFalse(self.screen.last["hold"])

    def test_boot_after_a_restart_instead_of_a_power_cycle(self):
        state = {"step": "power_cycle"}
        with mock.patch.object(mcu_update, "wait_ready", return_value=True), \
                mock.patch.object(mcu_update, "mcu_version",
                                  return_value=STOCK):
            mcu_update.boot_screen(state)
        self.assertEqual(state["step"], "power_cycle")
        self.assertEqual(self.screen.last["tone"], "action")
        self.assertIn(STOCK, self.screen.last["lines"][0])

    def test_boot_after_rollback(self):
        self.module.hooks[mcu_update.SCREEN_HOOK] = ["old"]
        state = {"step": "rollback_power_cycle"}
        with mock.patch.object(mcu_update, "wait_ready", return_value=True), \
                mock.patch.object(mcu_update, "mcu_version",
                                  return_value=STOCK):
            mcu_update.boot_screen(state)
        self.assertEqual(state["step"], "check")
        self.assertEqual(self.screen.last["tone"], "ok")
        self.assertFalse(self.hooked())

    def test_boot_with_nothing_unfinished_removes_the_hook(self):
        self.module.hooks[mcu_update.SCREEN_HOOK] = ["old"]
        mcu_update.boot_screen({"step": "done"})
        self.assertFalse(self.hooked())
        self.assertEqual(self.screen.pages, [])

    def test_questions_let_the_screen_go_and_take_it_back(self):
        with mock.patch("builtins.input", return_value="y"):
            self.assertTrue(mcu_update.ask("Start the backup?"))
        waiting, running = self.screen.pages[-2:]
        self.assertEqual(waiting["tone"], "wait")
        self.assertFalse(waiting["hold"])
        self.assertEqual(waiting["lines"], ["Start the backup? [y/N]"])
        self.assertNotIn("hold", running)  # the default: held, in progress

    def test_flash_reader_lines_move_the_progress_bar(self):
        script = ("print('Read 32768 of 524288 bytes', flush=True); "
                  "print('Read 524288 bytes in 600 s')")
        with mock.patch("builtins.print"):
            rc = mcu_update.run([mcu_update.sys.executable, "-c", script])
        self.assertEqual(rc, 0)
        self.assertEqual(self.screen.progress_values, [32768 / 524288])
        self.assertIn("Read 524288 bytes in 600 s", self.screen.logged)

    def test_short_version(self):
        self.assertEqual(mcu_update.short_version(TARGET), "v0.14.0")
        self.assertEqual(mcu_update.short_version(STOCK), STOCK)


if __name__ == "__main__":
    unittest.main()
