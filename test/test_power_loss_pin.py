#!/usr/bin/env python3
"""extras/deltakit_power_loss.py with a stand-in for Klipper: the checkpoint
taken every 10 s and written once the moves before it ran, and the S1's
power-loss pin: what a PD3 signal does while printing, while idle, after a
short glitch, and with the pin's polarity wrong.

    python3 test/test_power_loss_pin.py
"""

import contextlib
import importlib.util
import json
import os
import shutil
import tempfile
import unittest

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


class VirtualSD(Status):
    def __init__(self, status):
        Status.__init__(self, status)
        self.active = True

    def is_active(self):
        return self.active

    def is_cmd_from_sd(self):
        return False


class Gcode:
    def __init__(self):
        self.messages = []
        self.scripts = []
        self.locked = 0

    def register_command(self, name, func, desc=None):
        return lambda gcmd: None

    @contextlib.contextmanager
    def get_mutex(self):
        self.locked += 1
        yield

    def run_script_from_command(self, script):
        self.scripts.append(script)

    def run_script(self, script):
        self.scripts.append(script)

    def respond_info(self, msg):
        self.messages.append(msg)


class Buttons:
    def __init__(self):
        self.registered = []

    def register_buttons(self, pins, callback):
        self.registered.append((pins, callback))


class ClientConnection:
    def __init__(self, uid):
        self.uid = uid
        self.closed = False

    def is_closed(self):
        return self.closed


class GCodeHelper:
    """Upstream webhooks.py's: the G-code output subscribers."""
    def __init__(self):
        self.clients = {}

    def _handle_subscribe_output(self, web_request):
        pass

    def subscribe(self, uid):
        client = ClientConnection(uid)
        self.clients[client] = {}
        return client


class Webhooks:
    def __init__(self, connected=True):
        self.connected = connected
        self.calls = []
        self.gcode_helper = GCodeHelper()
        self._endpoints = {
            'gcode/subscribe_output':
                self.gcode_helper._handle_subscribe_output}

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
            'virtual_sdcard': VirtualSD({'file_path': '/g/part.gcode',
                                         'file_position': 1234}),
            'gcode_move': Status({'gcode_position': z, 'homing_origin': z,
                                  'absolute_coordinates': True,
                                  'absolute_extrude': False,
                                  'speed_factor': 1., 'extrude_factor': 1.,
                                  'speed': 50.}),
            'toolhead': Status({'max_velocity': 300., 'max_accel': 3000.,
                                'square_corner_velocity': 5.,
                                'minimum_cruise_ratio': .5}),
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


class PowerLossPin(unittest.TestCase):
    def setUp(self):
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
        printer.reactor.advance(3.)  # the polarity check, the first save
        if state == 'printing':
            # written once the moves before it ran
            printer.reactor.advance(plr.WRITE_DELAY)
            module.writer.flush()
        self.addCleanup(module.writer.stop)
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

    def test_saved_without_slicer_layers(self):
        printer, module = self.start(power_loss_pin=None)
        saved = self.saved()
        self.assertEqual(saved['file_position'], 1234)
        self.assertEqual(saved['velocity'], [300., 3000., 5., .5])
        self.assertIsNone(plr.check_state(saved))
        self.assertGreater(printer.gcode.locked, 0)

    def test_state_waits_for_the_moves_before_it(self):
        printer, module = self.start(power_loss_pin=None)
        sd = printer.objects['virtual_sdcard'].status
        sd['file_position'] = 5000
        printer.reactor.advance(module.interval)       # taken
        module.writer.flush()
        self.assertEqual(self.saved()['file_position'], 1234)
        printer.reactor.advance(plr.WRITE_DELAY)       # written
        module.writer.flush()
        self.assertEqual(self.saved()['file_position'], 5000)

    def test_power_loss_drops_a_state_not_written_yet(self):
        printer, module = self.start()
        printer.objects['virtual_sdcard'].status['file_position'] = 5000
        printer.reactor.advance(module.interval)       # taken, not written
        self.pin(printer.reactor.now, 1)
        printer.reactor.advance(0.1)
        self.assertEqual(self.saved()['file_position'], 1234)
        self.assertTrue(self.saved()['power_lost'])

    def test_complete_removes_the_checkpoint(self):
        printer, module = self.start(power_loss_pin=None)
        printer.objects['print_stats'].status['state'] = 'complete'
        printer.reactor.advance(1.)
        module.writer.flush()
        self.assertFalse(os.path.exists(self.path))
        self.assertFalse(module.get_status(0)['interrupted'])

    def test_checkpoint_from_before_the_start(self):
        printer, module = self.start(power_loss_pin=None)
        printer2 = Printer('standby')
        module2 = plr.DeltakitPowerLoss(Config(printer2, {'path': self.path}))
        self.assertTrue(module2.get_status(0)['interrupted'])
        self.assertEqual(module2.get_status(0)['checkpoint']['current_layer'], 7)

    def test_broken_checkpoint_is_ignored(self):
        with open(self.path, 'w') as f:
            json.dump({'file_path': '/g/part.gcode'}, f)
        module = plr.DeltakitPowerLoss(Config(Printer('standby'),
                                              {'path': self.path}))
        self.assertFalse(module.get_status(0)['interrupted'])

    def test_no_pin_configured(self):
        printer, module = self.start(power_loss_pin=None)
        self.assertEqual(printer.buttons.registered, [])
        self.assertIsNone(module.get_status(0)['power_loss_pin'])


class Prompt(unittest.TestCase):
    """The Mainsail/Fluidd prompt after a restart waits for a client
    subscribed to the G-code output: after a power cut Klipper is often
    ready before Moonraker."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.path = os.path.join(self.dir, 'plr.json')
        # A print that was running: its checkpoint is on the disk
        printer = Printer('printing')
        module = plr.DeltakitPowerLoss(Config(printer, {'path': self.path}))
        printer.handlers['klippy:ready']()
        printer.reactor.advance(1.)
        printer.reactor.advance(plr.WRITE_DELAY)
        module.writer.flush()
        module.writer.stop()

    def restart(self, printer=None):
        """Klipper starting after the power came back."""
        printer = printer or Printer('standby')
        module = plr.DeltakitPowerLoss(Config(printer, {'path': self.path}))
        printer.handlers['klippy:ready']()
        self.addCleanup(module.writer.stop)
        return printer, module

    def prompts(self, printer):
        return printer.gcode.scripts.count(plr.PROMPT_MACRO)

    def test_waits_for_moonraker(self):
        printer, module = self.restart()
        printer.reactor.advance(5.)
        self.assertEqual(self.prompts(printer), 0)
        printer.webhooks.gcode_helper.subscribe(1)
        printer.reactor.advance(1.)
        self.assertEqual(self.prompts(printer), 1)
        printer.reactor.advance(plr.PROMPT_WAIT)
        self.assertEqual(self.prompts(printer), 1)

    def test_moonraker_already_there(self):
        printer = Printer('standby')
        printer.webhooks.gcode_helper.subscribe(1)
        printer, module = self.restart(printer)
        printer.reactor.advance(0.)
        self.assertEqual(self.prompts(printer), 1)

    def test_again_for_a_restarted_moonraker(self):
        printer, module = self.restart()
        old = printer.webhooks.gcode_helper.subscribe(1)
        printer.reactor.advance(1.)
        old.closed = True
        printer.reactor.advance(1.)
        printer.webhooks.gcode_helper.subscribe(2)
        printer.reactor.advance(1.)
        self.assertEqual(self.prompts(printer), 2)

    def test_without_moonraker_after_a_while(self):
        printer, module = self.restart()
        printer.reactor.advance(plr.PROMPT_WAIT - 2.)
        self.assertEqual(self.prompts(printer), 0)
        printer.reactor.advance(3.)
        self.assertEqual(self.prompts(printer), 1)
        printer.reactor.advance(10.)
        self.assertEqual(self.prompts(printer), 1)
        # Moonraker turns up late: it gets the prompt too
        printer.webhooks.gcode_helper.subscribe(1)
        printer.reactor.advance(1.)
        self.assertEqual(self.prompts(printer), 2)

    def test_stops_once_discarded(self):
        printer, module = self.restart()
        module._clear()     # PLR_DISCARD
        printer.webhooks.gcode_helper.subscribe(1)
        printer.reactor.advance(plr.PROMPT_WAIT + 5.)
        self.assertEqual(self.prompts(printer), 0)

    def test_not_while_printing(self):
        printer, module = self.restart(Printer('printing'))
        printer.webhooks.gcode_helper.subscribe(1)
        printer.reactor.advance(5.)
        self.assertEqual(self.prompts(printer), 0)

    def test_no_checkpoint_no_prompt(self):
        os.remove(self.path)
        printer, module = self.restart()
        printer.webhooks.gcode_helper.subscribe(1)
        printer.reactor.advance(plr.PROMPT_WAIT + 5.)
        self.assertEqual(self.prompts(printer), 0)

    def test_unknown_webhooks_falls_back_to_a_delay(self):
        printer = Printer('standby')
        printer.webhooks._endpoints = {}
        printer, module = self.restart(printer)
        printer.reactor.advance(plr.PROMPT_FALLBACK - 2.)
        self.assertEqual(self.prompts(printer), 0)
        printer.reactor.advance(3.)
        printer.reactor.advance(plr.PROMPT_WAIT)
        self.assertEqual(self.prompts(printer), 1)


if __name__ == '__main__':
    unittest.main()
