# The FLSUN V400's accelerometer board in Mainsail, Fluidd and HelixScreen.
#
# The V400's ADXL345 sits on its own USB board with FLSun's Klipper v0.10,
# which upstream Klipper can't use (it needs the same version on every MCU).
# At each start of the klipper service flsun_klipper_cfg.py includes asks the
# board (mcu/adxl_flash.py status): on DeltaKit's firmware its config goes in
# flsun_klipper_includes.cfg; on FLSun's, nothing, and the state is saved for
# this module.
#
# On FLSun's firmware this shows a prompt once Moonraker listens (after the
# power-loss question, if there is one): "Flash" or "Keep stock". Flash runs
# mcu/adxl_flash.py flash in the background (about a minute, no power cycle;
# Klipper keeps running, the board isn't in its config), shows its progress
# in the console, then writes the includes again and runs RESTART, which
# loads the board's config. Keep stops the prompt at start until DeltaKit
# ships another firmware for the board.
#
# Commands: DELTAKIT_ADXL (v400.cfg's macro; the prompt again, or "Check"
# when no board was plugged in at start), DELTAKIT_ADXL_FLASH,
# DELTAKIT_ADXL_CONTINUE.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import json, logging, os, subprocess, sys

REPO_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
TOOL = os.path.join(REPO_DIR, 'mcu', 'adxl_flash.py')
CFG_SCRIPT = os.path.join(REPO_DIR, 'scripts', 'flsun_klipper_cfg.py')
SHIPPED_DICT = os.path.join(REPO_DIR, 'mcu', 'adxl', 'klipper.dict')
DATA = os.path.expanduser('~/printer_data')
STATE = os.environ.get('DELTAKIT_ADXL_STATE',
                       os.path.join(DATA, 'deltakit_adxl.json'))
KEEP = os.path.join(DATA, '.deltakit-adxl-keep')
LOG = os.path.join(DATA, 'logs', 'deltakit-adxl-flash.log')
# How long the prompt waits for Moonraker to subscribe to the G-code output
# before it's shown anyway, or (no subscriber list in this Klipper) after
# ready
PROMPT_WAIT = 120.
PROMPT_FALLBACK = 15.


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def read_text(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ''


class DeltakitAdxl:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        self.printer.register_event_handler('klippy:ready', self._ready)
        self.gcode.register_command(
            '_DELTAKIT_ADXL_SHOW', self.cmd_SHOW,
            desc="The accelerometer board's firmware")
        self.gcode.register_command(
            'DELTAKIT_ADXL_FLASH', self.cmd_FLASH,
            desc="Flash DeltaKit's firmware onto the accelerometer board")
        self.gcode.register_command(
            'DELTAKIT_ADXL_CONTINUE', self.cmd_CONTINUE,
            desc="Keep the accelerometer board's firmware")
        self.offered = False
        self.ready_time = None
        self.prompted = set()
        self.shown = False
        self.proc = None
        self.log = None
        self.log_pos = 0

    # --- at start -------------------------------------------------------------
    def _ready(self):
        self.ready_time = self.reactor.monotonic()
        self.reactor.register_timer(self._startup, self.reactor.NOW)

    def _subscribers(self):
        webhooks = self.printer.lookup_object('webhooks', None)
        endpoint = getattr(webhooks, '_endpoints', {}).get(
            'gcode/subscribe_output')
        clients = getattr(getattr(endpoint, '__self__', None), 'clients', None)
        if not isinstance(clients, dict):
            return None
        return set(getattr(c, 'uid', id(c)) for c in clients
                   if not (hasattr(c, 'is_closed') and c.is_closed()))

    def _busy(self, eventtime):
        """A print runs, or the power-loss question is open."""
        stats = self.printer.lookup_object('print_stats', None)
        if stats and stats.get_status(eventtime)['state'] in ('printing',
                                                              'paused'):
            return True
        plr = self.printer.lookup_object('deltakit_power_loss', None)
        return bool(plr and plr.get_status(eventtime).get('interrupted'))

    def _startup(self, eventtime):
        try:
            if not self._due(startup=True):
                return self.reactor.NEVER
            if self._busy(eventtime):
                return eventtime + 1.
            waited = eventtime - self.ready_time
            subscribers = self._subscribers()
            if subscribers is None:
                if waited < PROMPT_FALLBACK:
                    return eventtime + 1.
                self._show(startup=True)
                return self.reactor.NEVER
            new = subscribers - self.prompted
            self.prompted |= subscribers
            if new or (not self.shown and waited >= PROMPT_WAIT):
                self.shown = True
                self._show(startup=True)
            return eventtime + 1.
        except Exception:
            logging.exception('deltakit_adxl: prompt failed')
            return self.reactor.NEVER

    # --- the prompt -----------------------------------------------------------
    def _prompt(self, title, lines, buttons):
        out = ['action:prompt_end', 'action:prompt_begin %s' % title]
        out += ['action:prompt_text %s' % line for line in lines]
        out += ['action:prompt_footer_button %s' % b for b in buttons]
        out.append('action:prompt_show')
        for line in out:
            self.gcode.respond_raw('// ' + line)

    def _due(self, startup):
        """Whether the start-up prompt has something to ask."""
        if self.printer.lookup_object('adxl345', None) is not None:
            return False
        state = read_json(STATE)
        if not state.get('present') or state.get('state') not in ('stock',
                                                                  'old'):
            return False
        shipped = read_json(SHIPPED_DICT).get('version')
        return not (startup and read_text(KEEP) == shipped)

    def _show(self, startup=False):
        if self.printer.lookup_object('adxl345', None) is not None:
            if not startup:
                self.gcode.respond_info(
                    'The accelerometer is set up (ACCELEROMETER_QUERY, '
                    'SHAPER_CALIBRATE).')
            return False
        state = read_json(STATE)
        shipped = read_json(SHIPPED_DICT).get('version')
        current = state.get('state')
        if not state.get('present') or current not in ('stock', 'old'):
            if startup:
                return False
            if not state.get('present'):
                first = ('No accelerometer board was found when Klipper '
                         'started.')
            elif current == 'current':
                first = ("The accelerometer board runs DeltaKit's firmware "
                         "but isn't set up yet.")
            else:
                first = ("The accelerometer board didn't answer as expected "
                         "(%s)." % (state.get('error') or state.get('version')
                                    or 'no version'))
            self.offered = False
            self._prompt('Accelerometer', [
                first,
                'Plug its USB cable into the pad, then Check: it puts '
                "DeltaKit's firmware on the board if it needs it, then "
                'restarts Klipper.'],
                ['Close|DELTAKIT_ADXL_CONTINUE',
                 'Check|DELTAKIT_ADXL_FLASH|primary'])
            return True
        if startup and read_text(KEEP) == shipped:
            return False
        if current == 'stock':
            first = ("The accelerometer's USB board runs FLSun's firmware, "
                     "which upstream Klipper can't use: no "
                     "ACCELEROMETER_QUERY or SHAPER_CALIBRATE.")
        else:
            first = ("The accelerometer's USB board runs %s; this Klipper "
                     "needs %s." % (state.get('version'), shipped))
        self.offered = True
        self._prompt('Accelerometer firmware', [
            first,
            "Flash DeltaKit's firmware onto it? About a minute over USB, no "
            "power cycle; Klipper restarts after. Don't unplug it meanwhile.",
            'To flash later, run the DELTAKIT_ADXL macro.'],
            ['%s|DELTAKIT_ADXL_CONTINUE' % ('Keep stock' if current == 'stock'
                                            else 'Keep'),
             'Flash|DELTAKIT_ADXL_FLASH|primary'])
        return True

    def cmd_SHOW(self, gcmd):
        if self.proc is not None:
            gcmd.respond_info('The accelerometer flash is running.')
            return
        self._show()

    def cmd_CONTINUE(self, gcmd):
        self.gcode.respond_raw('// action:prompt_end')
        if not self.offered:
            return
        self.offered = False
        try:
            with open(KEEP, 'w') as f:
                f.write('%s\n' % read_json(SHIPPED_DICT).get('version'))
        except OSError:
            logging.exception("deltakit_adxl: can't save the choice")
        gcmd.respond_info('The accelerometer board keeps its firmware. To '
                          "flash DeltaKit's later, run the DELTAKIT_ADXL "
                          'macro.')

    # --- the flash ------------------------------------------------------------
    def cmd_FLASH(self, gcmd):
        self.gcode.respond_raw('// action:prompt_end')
        self.offered = False
        eventtime = self.reactor.monotonic()
        stats = self.printer.lookup_object('print_stats')
        if stats.get_status(eventtime)['state'] in ('printing', 'paused'):
            raise gcmd.error('A print is running; flash after it.')
        if self.proc is not None:
            raise gcmd.error('The accelerometer flash is already running.')
        if self.printer.lookup_object('adxl345', None) is not None:
            raise gcmd.error('The accelerometer is set up already.')
        try:
            os.makedirs(os.path.dirname(LOG), exist_ok=True)
            self.log = open(LOG, 'w+')
            self.proc = subprocess.Popen(
                [sys.executable, '-u', TOOL, 'flash', '--yes'],
                stdout=self.log, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            self.proc = None
            raise gcmd.error("Can't start %s: %s" % (TOOL, e))
        self.log_pos = 0
        gcmd.respond_info('Accelerometer board: checking it and flashing '
                          "DeltaKit's firmware if it needs it (about a minute;"
                          " don't unplug it). Log: %s" % LOG)
        self.reactor.register_timer(self._watch, self.reactor.NOW)

    def _new_lines(self):
        try:
            self.log.flush()
            with open(LOG) as f:
                f.seek(self.log_pos)
                text = f.read()
                self.log_pos = f.tell()
        except OSError:
            return []
        return [l for l in text.splitlines()
                if l.strip() and not l.startswith('ERROR:root:')]

    def _watch(self, eventtime):
        for line in self._new_lines():
            self.gcode.respond_info('ADXL: %s' % line)
        rc = self.proc.poll()
        if rc is None:
            return eventtime + 1.
        self.proc = None
        try:
            self.log.close()
        except OSError:
            pass
        if rc != 0:
            self.gcode.respond_info(
                'The accelerometer flash stopped (exit %d); see %s. The board '
                "keeps the firmware it had." % (rc, LOG))
            return self.reactor.NEVER
        # the board's config into flsun_klipper_includes.cfg (in the
        # background: it asks the board, a few seconds), then RESTART reads it
        try:
            self.log = open(LOG, 'a')
            self.proc = subprocess.Popen(
                [sys.executable, CFG_SCRIPT, 'includes'],
                stdout=self.log, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, start_new_session=True,
                env=dict(os.environ, DELTAKIT_KEEP_MCU_PORT='1'))
        except OSError as e:
            self.proc = None
            self.gcode.respond_info(
                "The board was flashed, but writing its config failed (%s). "
                "Restart the klipper service." % e)
            return self.reactor.NEVER
        self.reactor.register_timer(self._configured, eventtime + 1.)
        return self.reactor.NEVER

    def _configured(self, eventtime):
        rc = self.proc.poll()
        if rc is None:
            return eventtime + 1.
        self.proc = None
        try:
            self.log.close()
        except OSError:
            pass
        if rc != 0:
            self.gcode.respond_info(
                "The board was flashed, but writing its config failed (exit "
                "%d, see %s). Restart the klipper service." % (rc, LOG))
            return self.reactor.NEVER
        self.gcode.respond_info('Accelerometer board flashed; restarting '
                                'Klipper to set it up.')
        self.printer.request_exit('restart')
        return self.reactor.NEVER


def load_config(config):
    return DeltakitAdxl(config)
