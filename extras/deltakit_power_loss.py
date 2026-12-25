# Power loss recovery for upstream Klipper on the FLSun T1, S1 and V400.
#
# The same design as Kiln OS's power-loss resume (kiln-os
# klipper/common/extras/ad5x_resume.py), on DeltaKit's names:
#
#   - While a print runs, its state is taken every `interval` seconds (only
#     when the file has moved on), always between two G-code lines: the
#     save takes the G-code lock, which the SD reader holds for a whole
#     line, so the file position, the G-code state and the toolhead
#     position belong together. Nothing is needed from the slicer.
#   - The state is written WRITE_DELAY seconds later, once the toolhead has
#     carried out the moves queued up to it (Klipper plans about a second
#     ahead; a state ahead of the nozzle would skip those moves). It's
#     written in a thread of its own (an fsync on the eMMC can take most of
#     a second) to a temporary file, flushed and renamed, so a power cut
#     leaves either the old checkpoint or the new one, never a broken file.
#   - Saved: the file and the position in it, the G-code position, offset
#     and modes, speed and flow factors, feed rate, the heater targets
#     (the S1's outer bed zone too), part fan, pressure advance, extruder
#     current, velocity limits, the bed mesh in use (its points: an
#     adaptive mesh isn't a saved profile) and the slicer's layer count.
#   - When a print completes or is cancelled, the checkpoint is removed.
#   - After a restart, printer.deltakit_power_loss.interrupted is True until
#     the print is resumed (RESUME_INTERRUPTED, in power_loss.cfg) or
#     discarded (PLR_DISCARD).
#   - Mainsail and Fluidd ask about it with power_loss.cfg's PROMPT_MACRO.
#     Its lines only reach a client subscribed to Klipper's G-code output,
#     and after a power cut Klipper is often ready before Moonraker has
#     subscribed. So the prompt is run when a subscriber turns up (again for
#     a later one: Moonraker restarted), or after PROMPT_WAIT seconds without
#     one.
#
# The print goes on from the last save: up to `interval` + WRITE_DELAY
# seconds of it are printed again.
#
# The S1 and S1 Pro also have a power-loss signal from the power supply (PD3
# on the mainboard). With power_loss_pin set, a power cut while printing
# (the pin active for power_loss_debounce seconds) marks the last written
# checkpoint as power-lost, asks Moonraker to shut the host down cleanly
# (power_loss_host: shutdown) and stops Klipper at once, so the motors and
# heaters stop drawing on what's left in the power supply. A state taken
# but not yet written is dropped: the moves before it may not have run. If
# the pin already reads active when Klipper starts, its polarity is wrong
# for this printer: it's ignored and a warning is logged.
#
# [deltakit_power_loss]
# path: ~/printer_data/flsun_klipper_power_loss.json
# interval: 10          # seconds between saves while printing
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import json, logging, math, os, threading, time

DEFAULT_PATH = '~/printer_data/flsun_klipper_power_loss.json'
# Seconds between taking the state and writing it: the moves queued before
# it are carried out by then (toolhead.py keeps about 1 s of moves queued)
WRITE_DELAY = 3.
# How long a power loss or klippy's exit waits for a write under way
FLUSH_TIMEOUT = 2.
TMC_EXTRUDER = ('tmc5160 extruder', 'tmc2209 extruder', 'tmc2208 extruder')
# The Mainsail/Fluidd prompt (power_loss.cfg), and how long it waits for a
# client to subscribe to the G-code output before it's run anyway
PROMPT_MACRO = '_FLSUN_PLR_PROMPT'
PROMPT_WAIT = 120.
# When upstream webhooks.py's list of subscribers can't be found (a Klipper
# that changed it), the prompt is run this long after Klipper is ready
PROMPT_FALLBACK = 30.


class StateWriter:
    """Writes the checkpoint in a thread of its own so that Klipper's
    reactor never waits for the eMMC. At most one write is under way; a
    state handed over meanwhile replaces any still waiting. clear() bumps
    the epoch: a write of an older epoch still under way drops its file
    instead of renaming it over the removed one."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.waiting = None     # (epoch, state)
        self.busy = False
        self.epoch = 0
        self.stopping = False
        self.thread = None

    def submit(self, state):
        with self.lock:
            if self.stopping:
                return
            self.waiting = (self.epoch, state)
            if self.thread is None:
                self.thread = threading.Thread(
                    target=self._run, name="deltakit_power_loss-writer")
                self.thread.daemon = True
                self.thread.start()
            self.cond.notify_all()

    def clear(self):
        """Drop what waits and void a write under way, then remove the
        file."""
        with self.lock:
            self.epoch += 1
            self.waiting = None
            try:
                os.remove(self.path)
            except OSError:
                pass

    def flush(self, timeout=FLUSH_TIMEOUT):
        """Wait until nothing waits or is under way; True if all was
        written."""
        end = time.monotonic() + timeout
        with self.lock:
            while self.waiting is not None or self.busy:
                left = end - time.monotonic()
                if left <= 0. or self.thread is None:
                    return False
                self.cond.wait(left)
            return True

    def stop(self, timeout=FLUSH_TIMEOUT):
        done = self.flush(timeout)
        with self.lock:
            self.stopping = True
            self.cond.notify_all()
        return done

    def _run(self):
        while True:
            with self.lock:
                while self.waiting is None and not self.stopping:
                    self.cond.wait()
                if self.waiting is None:
                    return
                epoch, state = self.waiting
                self.waiting = None
                self.busy = True
            try:
                self._write_one(epoch, state)
            except Exception:
                logging.exception("deltakit_power_loss: can't write %s",
                                  self.path)
            finally:
                with self.lock:
                    self.busy = False
                    self.cond.notify_all()

    def _write_one(self, epoch, state):
        tmp = self.path + '.tmp'
        try:
            with open(tmp, 'w') as f:
                json.dump(state, f)
                f.flush()
                os.fsync(f.fileno())
            with self.lock:
                if epoch == self.epoch:
                    os.replace(tmp, self.path)
                    tmp = None
            # The rename itself on the disk too (best effort: not on every
            # file system)
            try:
                dfd = os.open(os.path.dirname(self.path) or '.', os.O_RDONLY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
            except OSError:
                pass
        finally:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass


def check_state(state):
    """None if state is a checkpoint RESUME_INTERRUPTED can use, else why
    not."""
    def num(v):
        return (isinstance(v, (int, float)) and not isinstance(v, bool)
                and math.isfinite(v))
    if not isinstance(state, dict) or not state:
        return "not a JSON object"
    if not isinstance(state.get('file_path'), str) or not state['file_path']:
        return "no file"
    p = state.get('file_position')
    if not isinstance(p, int) or isinstance(p, bool) or p < 0:
        return "no file position"
    for key in ('x', 'y', 'z', 'e', 'z_offset', 'extruder_target',
                'bed_target', 'speed_factor', 'extrude_factor'):
        if not num(state.get(key)):
            return "no %s" % (key,)
    mesh = state.get('mesh_points')
    if mesh is not None:
        pts = mesh.get('points') if isinstance(mesh, dict) else None
        if not (isinstance(mesh.get('params'), dict) and isinstance(pts, list)
                and pts and all(isinstance(r, list) and r
                                and len(r) == len(pts[0])
                                and all(num(z) for z in r) for r in pts)):
            return "bad bed mesh"
    return None


class DeltakitPowerLoss:
    def __init__(self, config):
        self.printer = printer = config.get_printer()
        self.reactor = printer.get_reactor()
        self.path = os.path.expanduser(config.get('path', DEFAULT_PATH))
        self.interval = config.getfloat('interval', 10., minval=1.)
        self.writer = StateWriter(self.path)
        self.state = self._load()
        # True only for a checkpoint left from before this start of Klipper.
        self.interrupted = bool(self.state)
        self.written = None         # the last state handed to the writer
        self.to_write = None        # (when, state): taken, not written yet
        self.last_pos = None
        self.last_state = None
        self.saved_at = None
        self.prompt_since = None    # when the prompt started waiting
        self.prompted = set()       # subscribers it was run for
        self.prompt_run = False
        self.pin = config.get('power_loss_pin', None)
        self.pin_active = False
        self.pin_disabled = False
        self.power_lost = False
        if self.pin is not None:
            self.debounce = config.getfloat('power_loss_debounce', 0.05,
                                            minval=0., maxval=1.)
            self.host_action = config.getchoice(
                'power_loss_host', {'shutdown': 'shutdown', 'keep': 'keep'},
                'shutdown')
            buttons = printer.load_object(config, 'buttons')
            buttons.register_buttons([self.pin], self._pin_changed)
            self.confirm_timer = self.reactor.register_timer(self._confirm)
        gcode = self.gcode = printer.lookup_object('gcode')
        gcode.register_command('PLR_DISCARD', self.cmd_PLR_DISCARD,
                               desc=self.cmd_PLR_DISCARD_help)
        gcode.register_command('PLR_CONTINUE_FILE', self.cmd_PLR_CONTINUE_FILE,
                               desc=self.cmd_PLR_CONTINUE_FILE_help)
        gcode.register_command('PLR_RESTORE_MESH', self.cmd_PLR_RESTORE_MESH,
                               desc=self.cmd_PLR_RESTORE_MESH_help)
        printer.register_event_handler('klippy:ready', self._handle_ready)
        printer.register_event_handler('klippy:disconnect',
                                       self._handle_disconnect)

    def _handle_ready(self):
        self.vsd = self.printer.lookup_object('virtual_sdcard')
        self.print_stats = self.printer.lookup_object('print_stats')
        self.gcode_move = self.printer.lookup_object('gcode_move')
        self.toolhead = self.printer.lookup_object('toolhead')
        self.save_timer = self.reactor.register_timer(self._tick,
                                                      self.reactor.NOW)
        if self.interrupted:
            self.prompt_since = self.reactor.monotonic()
            self.reactor.register_timer(self._prompt, self.reactor.NOW)
        if self.pin is not None:
            # The MCU reports the pin's state shortly after connecting.
            self.reactor.register_callback(self._check_polarity,
                                           self.reactor.monotonic() + 2.)

    def _handle_disconnect(self):
        self.writer.stop()

    # --- the power-loss pin (S1) ----------------------------------------------
    def _check_polarity(self, eventtime):
        if self.pin_active:
            self.pin_disabled = True
            msg = ("deltakit_power_loss: power_loss_pin %s reads active with the "
                   "power on; ignoring it (check its polarity)" % (self.pin,))
            logging.warning(msg)
            self.gcode.respond_info(msg.split(': ', 1)[1])

    def _pin_changed(self, eventtime, state):
        self.pin_active = bool(state)
        if self.pin_active and not self.pin_disabled and not self.power_lost:
            self.reactor.update_timer(self.confirm_timer,
                                      self.reactor.monotonic() + self.debounce)

    def _confirm(self, eventtime):
        if (not self.pin_active or self.pin_disabled or self.power_lost
                or self.printer.is_shutdown()):
            return self.reactor.NEVER
        stats = self.print_stats.get_status(eventtime)
        if stats['state'] != 'printing' or not self.written:
            logging.info("deltakit_power_loss: power loss signal (not printing)")
            return self.reactor.NEVER
        self.power_lost = True
        logging.warning("deltakit_power_loss: power loss at file position %s",
                        self.vsd.get_status(eventtime).get('file_position'))
        # The last written state: one taken since may be ahead of the nozzle
        self.to_write = None
        state = dict(self.written, power_lost=True)
        self.state = self.written = state
        self.writer.submit(state)
        self.writer.flush()
        if self.host_action == 'shutdown':
            webhooks = self.printer.lookup_object('webhooks')
            try:
                webhooks.call_remote_method('shutdown_machine')
            except self.printer.command_error:
                logging.warning("deltakit_power_loss: Moonraker isn't connected; "
                                "the host isn't shut down")
        self.printer.invoke_shutdown("Power loss detected (%s)" % (self.pin,))
        return self.reactor.NEVER

    # --- the prompt -----------------------------------------------------------
    def _subscribers(self):
        """The clients subscribed to the G-code output (Moonraker), from
        upstream webhooks.py's GCodeHelper; None when it can't be found."""
        webhooks = self.printer.lookup_object('webhooks', None)
        endpoint = getattr(webhooks, '_endpoints', {}).get(
            'gcode/subscribe_output')
        clients = getattr(getattr(endpoint, '__self__', None), 'clients', None)
        if not isinstance(clients, dict):
            return None
        return set(getattr(c, 'uid', id(c)) for c in clients
                   if not (hasattr(c, 'is_closed') and c.is_closed()))

    def _prompt(self, eventtime):
        if not (self.interrupted and self.state):
            return self.reactor.NEVER       # resumed or discarded
        if self.print_stats.get_status(eventtime)['state'] in ('printing',
                                                                'paused'):
            return eventtime + 1.
        waited = eventtime - self.prompt_since
        subscribers = self._subscribers()
        if subscribers is None:
            if waited < PROMPT_FALLBACK:
                return eventtime + 1.
            self._run_prompt()
            return self.reactor.NEVER
        new = subscribers - self.prompted
        self.prompted |= subscribers
        if new or (not self.prompt_run and waited >= PROMPT_WAIT):
            self._run_prompt()
        return eventtime + 1.

    def _run_prompt(self):
        self.prompt_run = True
        try:
            self.gcode.run_script(PROMPT_MACRO)
        except Exception:
            logging.exception("deltakit_power_loss: %s", PROMPT_MACRO)

    # --- the checkpoint file --------------------------------------------------
    def _load(self):
        try:
            with open(self.path) as f:
                state = json.load(f)
        except FileNotFoundError:
            return None
        except Exception as e:
            why = "unreadable (%s)" % (e,)
        else:
            why = check_state(state)
            if why is None:
                return state
        logging.warning("deltakit_power_loss: ignoring %s: %s", self.path, why)
        return None

    # --- saving ---------------------------------------------------------------
    def _tick(self, eventtime):
        try:
            self._check(eventtime)
        except Exception:
            logging.exception("deltakit_power_loss")
        # (_check may have waited for the G-code lock)
        return self.reactor.monotonic() + (
            1. if self.last_state == 'printing' else self.interval)

    def _check(self, eventtime):
        state = self.print_stats.get_status(eventtime)['state']
        prev, self.last_state = self.last_state, state
        if state in ('complete', 'cancelled') and prev != state:
            if self.written or self.state:
                logging.info("deltakit_power_loss: print %s, checkpoint "
                             "removed", state)
            self.to_write = None
            self.last_pos = None
            self._clear()
            return
        if self.to_write is not None:
            if state not in ('printing', 'paused'):
                # Ended some other way (error, shutdown): the moves queued
                # before the taken state may not have run
                self.to_write = None
            elif eventtime >= self.to_write[0]:
                self._write(self.to_write[1])
                self.to_write = None
        if state != 'printing' or not self.vsd.is_active():
            return
        if (self.saved_at is not None
                and eventtime - self.saved_at < self.interval):
            return
        if self.vsd.get_status(eventtime)['file_position'] == self.last_pos:
            return
        # Between two lines: the SD reader holds the G-code lock for a whole
        # line, so this waits for the end of the current one
        with self.gcode.get_mutex():
            now = self.reactor.monotonic()
            if (self.print_stats.get_status(now)['state'] != 'printing'
                    or not self.vsd.is_active() or self.vsd.is_cmd_from_sd()):
                return
            pos = self.vsd.get_status(now)['file_position']
            if pos == self.last_pos:
                return
            snap = self.snapshot(now)
        if snap is None:
            return
        self.last_pos = pos
        self.saved_at = now
        self.to_write = (now + WRITE_DELAY, snap)

    def _write(self, state):
        self.state = self.written = state
        # This print's checkpoint replaces an older one
        self.interrupted = False
        self.writer.submit(state)

    def snapshot(self, eventtime):
        lookup = self.printer.lookup_object
        vsd = self.vsd.get_status(eventtime)
        if not vsd.get('file_path'):
            return None
        stats = self.print_stats.get_status(eventtime)
        move = self.gcode_move.get_status(eventtime)
        pos = move['gcode_position']
        th = self.toolhead.get_status(eventtime)
        heaters = {}
        for name in ('extruder', 'heater_bed', 'heater_generic HotBed1'):
            obj = lookup(name, None)
            heaters[name] = obj.get_status(eventtime)['target'] if obj else 0.
        extruder = lookup('extruder', None)
        es = extruder.get_status(eventtime) if extruder else {}
        fan = lookup('fan', None)
        tmc = None
        for name in TMC_EXTRUDER:
            tmc = lookup(name, None)
            if tmc is not None:
                break
        mesh_name, mesh_points = '', None
        bm = lookup('bed_mesh', None)
        if bm is not None and bm.get_mesh() is not None:
            zm = bm.get_mesh()
            mesh_name = bm.get_status(eventtime).get('profile_name') or ''
            # Copies: the writer's thread reads them later
            mesh_points = {'params': dict(zm.get_mesh_params()),
                           'points': [list(r) for r in
                                      zm.get_probed_matrix()]}
        info = stats.get('info') or {}
        return {
            'file_path': vsd['file_path'],
            'file_position': vsd['file_position'],
            'time': time.time(),
            'x': pos.x, 'y': pos.y, 'z': pos.z, 'e': pos.e,
            'absolute_coordinates': move['absolute_coordinates'],
            'absolute_extrude': move['absolute_extrude'],
            'speed_factor': move['speed_factor'],
            'extrude_factor': move['extrude_factor'],
            'speed': move.get('speed', 0.),
            'z_offset': move['homing_origin'].z,
            'extruder_target': heaters['extruder'],
            'bed_target': heaters['heater_bed'],
            # The S1's outer bed zone; 0 on printers without one.
            'outer_bed_target': heaters['heater_generic HotBed1'],
            'fan_speed': fan.get_status(eventtime)['speed'] if fan else 0.,
            'pressure_advance': es.get('pressure_advance', 0.),
            'smooth_time': es.get('smooth_time'),
            'extruder_current': (tmc.get_status(eventtime).get('run_current')
                                 if tmc else None),
            'velocity': [th.get('max_velocity'), th.get('max_accel'),
                         th.get('square_corner_velocity'),
                         th.get('minimum_cruise_ratio')],
            'mesh': mesh_name,
            'mesh_points': mesh_points,
            'current_layer': info.get('current_layer'),
            'total_layer': info.get('total_layer'),
            'print_duration': stats['print_duration'],
        }

    def _clear(self):
        self.state = self.written = None
        self.interrupted = False
        self.writer.clear()

    # --- resuming -------------------------------------------------------------
    cmd_PLR_DISCARD_help = "Forget the interrupted print"

    def cmd_PLR_DISCARD(self, gcmd):
        self._clear()
        gcmd.respond_info("Interrupted print discarded")

    cmd_PLR_RESTORE_MESH_help = (
        "Load the interrupted print's bed mesh (used by RESUME_INTERRUPTED)")

    def cmd_PLR_RESTORE_MESH(self, gcmd):
        state = self.state or {}
        mesh = state.get('mesh_points')
        if not mesh:
            if state.get('mesh'):
                self.gcode.run_script_from_command(
                    'BED_MESH_PROFILE LOAD="%s"' % (state['mesh'],))
            else:
                self.gcode.run_script_from_command("BED_MESH_CLEAR")
            return
        from . import bed_mesh
        try:
            zm = bed_mesh.ZMesh(mesh['params'], state.get('mesh') or 'resume')
            zm.build_mesh(mesh['points'])
        except Exception as e:
            # Stops RESUME_INTERRUPTED here, before the nozzle goes down
            raise gcmd.error("Can't rebuild the saved bed mesh: %s" % (e,))
        self.printer.lookup_object('bed_mesh').set_mesh(zm)

    cmd_PLR_CONTINUE_FILE_help = (
        "Continue the interrupted print's file from its checkpoint "
        "(used by RESUME_INTERRUPTED)")

    def cmd_PLR_CONTINUE_FILE(self, gcmd):
        state = self.state
        if not state:
            raise gcmd.error("There is no interrupted print to resume")
        path = state['file_path']
        root = os.path.realpath(os.path.expanduser(self.vsd.sdcard_dirname))
        if not os.path.realpath(path).startswith(root + os.sep):
            raise gcmd.error("%s isn't in the G-code folder" % (path,))
        if (not os.path.isfile(path)
                or os.path.getsize(path) < state['file_position']):
            raise gcmd.error("%s is gone or changed" % (path,))
        rel = os.path.relpath(path, root)
        gcmd.respond_info("Continuing %s from byte %d" % (
            rel, state['file_position']))
        # The checkpoint stays until the resumed print completes (and the
        # resumed print saves its own), so a second power cut can be
        # recovered too.
        self.interrupted = False
        self.last_pos = None
        self.saved_at = None
        self.gcode.run_script_from_command(
            "M23 %s\nM26 S%d\nM24" % (rel, state['file_position']))
        # Opening the file reset print_stats' layer info, and upstream ignores
        # CURRENT_LAYER until TOTAL_LAYER is set, so restore both now.
        if state.get('total_layer'):
            self.gcode.run_script_from_command(
                "SET_PRINT_STATS_INFO TOTAL_LAYER=%d CURRENT_LAYER=%d" % (
                    state['total_layer'], state.get('current_layer') or 0))

    def get_status(self, eventtime):
        return {'interrupted': self.interrupted and bool(self.state),
                'checkpoint': {k: v for k, v in (self.state or {}).items()
                               if k != 'mesh_points'},
                'power_loss_pin': (None if self.pin is None else
                                   'ignored' if self.pin_disabled else
                                   'active' if self.pin_active else 'ok')}


def load_config(config):
    return DeltakitPowerLoss(config)
