#!/usr/bin/env python3
"""The S1's power-loss pin in extras/deltakit_power_loss.py, with a stand-in for
Klipper: what a PD3 signal does while printing, while idle, after a short
glitch, and with the pin's polarity wrong.

    python3 test/test_power_loss_pin.py
"""

import importlib.util
import json
import os
import shutil
import tempfile
import threading
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


plr = load("deltakit_power_loss", os.path.join(REPO, "extras", "deltakit_power_loss.py"))


class CommandError(Exception):
    pass


class Reactor:
    NOW, NEVER = 0., 9e99

    def __init__(self):
        self.now = 100.
        self.timers = {}
        self.callbacks = []

    def monotonic(self):
        return self.now

    def register_timer(self, callback, waketime=NEVER):
        self.timers[callback] = waketime
        return callback

    def update_timer(self, timer, waketime):
        self.timers[timer] = waketime

    def register_callback(self, callback, waketime=NOW):
        self.callbacks.append((waketime, callback))

    def advance(self, seconds):
        self.now += seconds
        for waketime, callback in list(self.callbacks):
            if waketime <= self.now:
                self.callbacks.remove((waketime, callback))
                callback(self.now)
        for timer, waketime in list(self.timers.items()):
            if waketime <= self.now:
                self.timers[timer] = timer(self.now)


class Status:
    def __init__(self, status):
        self.status = status

    def get_status(self, eventtime):
        return self.status


class Gcode:
    def __init__(self):
        self.messages = []

    def register_command(self, name, func, desc=None):
        return lambda gcmd: None

    def respond_info(self, msg):
        self.messages.append(msg)


class Buttons:
    def __init__(self):
        self.registered = []

    def register_buttons(self, pins, callback):
        self.registered.append((pins, callback))


class Webhooks:
    def __init__(self, connected=True):
        self.connected = connected
        self.calls = []

    def call_remote_method(self, method, **kwargs):
        if not self.connected:
            raise CommandError("Remote method '%s' not registered" % method)
        self.calls.append(method)


class Printer:
    command_error = CommandError

    def __init__(self, state='printing'):
        self.reactor = Reactor()
        self.gcode = Gcode()
        self.buttons = Buttons()
        self.webhooks = Webhooks()
        self.shutdown_msg = None
        z = type('Coord', (), {'x': 1., 'y': 2., 'z': 3., 'e': 4.})
        self.objects = {
            'gcode': self.gcode, 'webhooks': self.webhooks,
            'print_stats': Status({'state': state, 'print_duration': 10.,
                                   'info': {'current_layer': 7,
                                            'total_layer': 90}}),
            'virtual_sdcard': Status({'file_path': '/g/part.gcode',
                                      'file_position': 1234}),
            'gcode_move': Status({'gcode_position': z, 'homing_origin': z,
                                  'absolute_coordinates': True,
                                  'absolute_extrude': False,
                                  'speed_factor': 1., 'extrude_factor': 1.}),
            'toolhead': Status({}),
            'extruder': Status({'target': 220., 'pressure_advance': .015}),
            'heater_bed': Status({'target': 60.}),
            'heater_generic HotBed1': Status({'target': 55.}),
        }
        self.handlers = {}

    def get_reactor(self):
        return self.reactor

    def load_object(self, config, name):
        return self.buttons if name == 'buttons' else None

    def lookup_object(self, name, default=None):
        return self.objects.get(name, default)

    def register_event_handler(self, event, callback):
        self.handlers[event] = callback

    def is_shutdown(self):
        return self.shutdown_msg is not None

    def invoke_shutdown(self, msg):
        self.shutdown_msg = msg


class Config:
    def __init__(self, printer, options):
        self.printer = printer
        self.options = options

    def get_printer(self):
        return self.printer

    def get(self, option, default=None):
        return self.options.get(option, default)

    def getfloat(self, option, default=None, **kw):
        return float(self.options.get(option, default))

    def getchoice(self, option, choices, default=None):
        return choices[self.options.get(option, default)]


class SyncThread:
    """The checkpoint writes, in the test's own thread."""

    def __init__(self, target, daemon=None):
        self.target = target

    def start(self):
        self.target()


class PowerLossPin(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(plr, 'threading', types.SimpleNamespace(
            Thread=SyncThread, Lock=threading.Lock))
        patch.start()
        self.addCleanup(patch.stop)
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.path = os.path.join(self.dir, 'plr.json')

    def start(self, state='printing', pin_at_start=0, **options):
        printer = Printer(state)
        options.setdefault('path', self.path)
        options.setdefault('power_loss_pin', 'PD3')
        module = plr.DeltakitPowerLoss(Config(printer, options))
        printer.handlers['klippy:ready']()
        if options['power_loss_pin']:
            self.assertEqual(printer.buttons.registered[0][0], ['PD3'])
            self.pin = printer.buttons.registered[0][1]
            if pin_at_start:
                self.pin(printer.reactor.now, 1)
        printer.reactor.advance(3.)  # the polarity check
        if state == 'printing':
            module._checkpoint()
        return printer, module

    def saved(self):
        with open(self.path) as f:
            return json.load(f)

    def test_power_loss_while_printing(self):
        printer, module = self.start()
        self.pin(printer.reactor.now, 1)
        printer.reactor.advance(0.1)
        self.assertIn('PD3', printer.shutdown_msg)
        self.assertEqual(printer.webhooks.calls, ['shutdown_machine'])
        self.assertTrue(self.saved()['power_lost'])
        self.assertEqual(self.saved()['file_position'], 1234)

    def test_outer_bed_target_saved(self):
        printer, module = self.start()
        self.assertEqual(module.state['outer_bed_target'], 55.)

    def test_glitch_is_ignored(self):
        printer, module = self.start()
        self.pin(printer.reactor.now, 1)
        self.pin(printer.reactor.now + 0.01, 0)
        printer.reactor.advance(0.1)
        self.assertIsNone(printer.shutdown_msg)

    def test_idle_does_nothing(self):
        printer, module = self.start(state='standby')
        self.pin(printer.reactor.now, 1)
        printer.reactor.advance(0.1)
        self.assertIsNone(printer.shutdown_msg)
        self.assertEqual(printer.webhooks.calls, [])

    def test_keep_host(self):
        printer, module = self.start(power_loss_host='keep')
        self.pin(printer.reactor.now, 1)
        printer.reactor.advance(0.1)
        self.assertIsNotNone(printer.shutdown_msg)
        self.assertEqual(printer.webhooks.calls, [])

    def test_no_moonraker_still_stops(self):
        printer, module = self.start()
        printer.webhooks.connected = False
        self.pin(printer.reactor.now, 1)
        printer.reactor.advance(0.1)
        self.assertIsNotNone(printer.shutdown_msg)

    def test_wrong_polarity_is_ignored(self):
        printer, module = self.start(pin_at_start=1)
        self.assertEqual(module.get_status(0)['power_loss_pin'], 'ignored')
        self.assertTrue(printer.gcode.messages)
        self.pin(printer.reactor.now, 0)
        self.pin(printer.reactor.now, 1)
        printer.reactor.advance(0.1)
        self.assertIsNone(printer.shutdown_msg)

    def test_no_pin_configured(self):
        printer, module = self.start(power_loss_pin=None)
        self.assertEqual(printer.buttons.registered, [])
        self.assertIsNone(module.get_status(0)['power_loss_pin'])


if __name__ == '__main__':
    unittest.main()
