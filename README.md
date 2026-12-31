<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo/deltakit-klipper-logo-dark.png">
    <img src="docs/logo/deltakit-klipper-logo.png" alt="DeltaKit Klipper logo: a delta printer with a klipper badge" width="520">
  </picture>
</p>

# DeltaKit Klipper (deltakit-klipper)

*Formerly FLSUN_klipper. Part of DeltaKit, the plugin family for FLSun printers. The folder on the printer is now `~/deltakit-klipper` and the plugin is `deltakit-klipper`. The config-link folder (`~/printer_data/config/flsun_klipper`), the `flsun_klipper_*` state files and the G-code macro names are unchanged, so existing `printer_upstream.cfg` includes keep working.*

> **Easiest install: use [DeltaKit Updater](https://github.com/DIEHARDave/deltakit-updater).** Install DeltaKit Updater once, then turn on `deltakit-klipper` in its **PLUGINS** window (a button in Mainsail's and Fluidd's Macros panel). It installs this plugin, keeps it updated and can remove it again. It needs `deltakit-moonraker`: turn both on at the same time and DeltaKit Updater installs Moonraker first. The manual steps under [Install](#install) still work.

> **Parts:** the printers, boards, readers and other gear that go with this project are listed at [projects.die-hard.net/gear](https://projects.die-hard.net/gear) (Amazon affiliate links).

Runs current upstream [Klipper](https://github.com/Klipper3d/klipper) on the **FLSun T1, S1 and V400** (T1 Pro and S1 Pro too), in place of FLSun's 2022 fork, and updates it from Mainsail's or Fluidd's update manager like any other Klipper. Klipper v0.13 and v0.14 are both supported.

> **FLSun S1 and S1 Pro: EXPERIMENTAL.** The S1 config is made from FLSun's stock S1 files and passes the offline checks, but nobody has run it on an S1 yet. See [FLSun S1 and S1 Pro](#flsun-s1-and-s1-pro-experimental) before installing, and if you run into problems, please report them in an [issue](https://github.com/DIEHARDave/deltakit-klipper/issues). Reports that it works help too.

> **FLSun V400 (Speeder Pad): supported, tested on a real V400.** Upstream Klipper v0.14 runs on a V400 on FLSun's stock mainboard firmware. The Speeder Pad keeps FLSun's older folder layout, which the install leaves where it is. See [FLSun V400](#flsun-v400-speeder-pad) first.

The mainboard isn't flashed: upstream Klipper talks to FLSun's mainboard firmware as it is. FLSun's Klipper, its `printer.cfg` and its service stay on the printer untouched, and one command switches between the two.

## What it does

1. **Installs upstream Klipper beside FLSun's.** It goes into `~/klipper-upstream`, a git checkout of Klipper's `master`, with its own Python environment in `~/klippy-env-upstream`. FLSun's `~/klipper` and `~/klippy-env` aren't touched.
2. **Adds a config for upstream Klipper.** `printer_upstream.cfg` is made from your `printer.cfg`: your `[probe]` section and your calibration (delta calibration, bed meshes, PID, input shaper), plus the heater PID and delta calibration from `printer.cfg`'s main sections if they aren't in that block. If `printer_upstream.cfg` ever lacks a SAVE_CONFIG block, the one in `printer.cfg` is copied in when Klipper starts. The hardware and FLSun's macros come from this repo (`flsun_klipper/t1_pro.cfg`, or `s1.cfg` / `s1_pro.cfg` on the S1s), so fixes arrive with updates.
3. **Points the klipper service at upstream Klipper** with a systemd drop-in. FLSun's `klipper.service` and `klipper.env` aren't edited. If upstream Klipper doesn't start, the installer switches back to FLSun's Klipper and stops with the error.

Plugins add their `[include]` lines to `deltakit_plugin_includes.cfg`, which the DeltaKit Updater makes, so FLSun's `printer.cfg` stays as it was (older plugin versions add them to `printer.cfg`, which works too). Each time upstream Klipper starts, the lines of both files are copied into `flsun_klipper_includes.cfg`. FLSun's Klipper reads only `printer.cfg`, so after switching back to it the plugins in the new file aren't loaded. The few plugin files that only work with FLSun's Klipper are swapped for upstream versions (DeltaKit Macros' pause at layer). On the S1s, FLSun's own `flsun_func.cfg` is left out: `s1.cfg` has its contents, redone for upstream Klipper.

### What FLSun's Klipper did that this keeps

FLSun changed about 900 lines of Klipper and added a closed-source library. These behaviors are rebuilt as macros and a small module:

| FLSun's Klipper | Here |
|---|---|
| Switched the hotend heater's relay (PD6) on whenever the nozzle got a target | `M104`, `M109`, `SET_HEATER_TEMPERATURE` and `PID_CALIBRATE` do the same. The relay now also switches off if Klipper stops with an error. |
| Paused for a filament runout only if it lasted 1 second | Same 1-second check (`_FLSUN_RUNOUT`) |
| `F106 S0/S1` chamber light | Same command, from `extras/deltakit_box_light.py` |
| Loaded the `default` bed mesh at startup | Same |
| Power loss recovery: saved the print at each layer change and offered to continue | Saves every 10 seconds instead, and asks in Mainsail and Fluidd ([below](#power-loss-recovery)) |
| `M205 X` set the square corner velocity | Same, as a macro |
| Used the slicer's `ACCEL_TO_DECEL` | Upstream dropped it and ignores it, which made prints 15–30% slower. `SET_VELOCITY_LIMIT` turns it into the equivalent `MINIMUM_CRUISE_RATIO`. |
| Looser heater checks for the extruder | Same values (`[verify_heater extruder]`) |

### What's different

- **No ADXL345 (resonance measurement) on FLSun's mainboard firmware,** which speaks an older protocol. Your input shaper values keep working; to measure again, [flash the mainboard](mcu/README.md) or see [Input shaping](#input-shaping).
- **No size calibration** (`SIZE_ANALYZE`, `M101`, `x_offset`/`y_offset` in `[printer]`). It does nothing unless you ran FLSun's size calibration.
- **No FLSun bed-mesh adjustments.** FLSun's Klipper added a fixed 0.08 mm pattern to every new 7×7 mesh and lowered Z slightly along moves longer than 10 mm. Meshes made with FLSun's Klipper already include the first. If first layers look different from before, this is the place to look.
- **FLSun-only commands are gone:** `F100`, `F102`–`F104`, `F108`, `F109`, `M108`, `M101`, `M665`, `PRINTER_WORKMODE`. The stock macros no longer use them.
- The extruder's `min_temp` is 0 °C instead of -200 °C, so a broken thermistor stops the printer.
- With FLSun's mainboard firmware, Klipper reports two warnings at every start: the firmware is missing `spi_set_sw_bus` and `STEPPER_STEP_BOTH_EDGE`. They're harmless; [flashing the mainboard](mcu/README.md) removes them.

## Requirements

- A T1 Pro with FLSun's firmware 1.0.0.6 (FLSun's Klipper reports `1.0.1.5`; the mainboard reports `v0.10.0-439-gdfa5afdf`). For the S1 and S1 Pro, see [below](#flsun-s1-and-s1-pro-experimental); for the V400, [further below](#flsun-v400-speeder-pad).
- [DeltaKit Moonraker](https://github.com/DIEHARDave/deltakit-moonraker). Upstream Klipper's Python packages need Python 3.10 or newer and a working compiler, and FLSun's image has neither; DeltaKit Moonraker installs both.
- About 300 MB free.

Klipper's compiled Python packages (numpy, greenlet, cffi, markupsafe) come prebuilt where one matches the printer's Python: a cp38 build for the V400 from this repo's [release](https://github.com/DIEHARDave/deltakit-klipper/releases/tag/prebuilt-1), and an in-repo cp313 numpy for the T1 family. `install.sh` checks the hash and uses it as a pip `--find-links`; anything without a matching wheel compiles as before, and `FROM_SOURCE=1` skips the fetch. See [Updating the prebuilt wheels](#updating-the-prebuilt-wheels).

## Install

With [DeltaKit Updater](https://github.com/DIEHARDave/deltakit-updater): set `deltakit-klipper: yes` in `deltakit_plugins.cfg`, or run `ENABLE_PLUGIN NAME=deltakit-klipper`.

By hand, with the printer idle, SSH in as `pi` and run:

```sh
cd ~
git clone https://github.com/DIEHARDave/deltakit-klipper.git deltakit-klipper
~/deltakit-klipper/install.sh
```

The install takes about 10 minutes, most of it compiling Klipper's Python packages. Klipper is down only for the last few seconds. It can be run again at any time. Klipper stays at whatever version the update manager last installed; `KLIPPER_REF=<commit, tag or branch>` before the command switches it.

## After installing

- **Check homing and the probe first:** `G28`, then `PROBE_ACCURACY` in the middle of the bed. The probe is a pressure sensor that only triggers while moving, so `QUERY_PROBE` always shows `open`. The very first probe after the printer has been idle can read low; run `PROBE_ACCURACY` until its results are steady before calibrating.
- **Calibration** (`BED_LEVEL_1`, `BED_LEVEL_2`, `PID_EXTRUDER`, `PID_BED`) works as before. `SAVE_CONFIG` writes to `printer_upstream.cfg`, so FLSun's `printer.cfg` keeps its own calibration.
- **Your own changes** go in `printer_upstream.cfg`, below the `[include]` lines. Don't edit `flsun_klipper/*.cfg`; updates replace them.
- **Updates:** Klipper and DeltaKit Klipper both show in the update manager. Upstream Klipper still supports FLSun's mainboard firmware, but a future version could drop it; Klipper would then stop with a protocol or "command format mismatch" error. If that happens, switch back to FLSun's Klipper, then go back to the previous version with `git -C ~/klipper-upstream checkout <commit>` and `KLIPPER_REF=<commit> ~/deltakit-klipper/install.sh`.

## Switching

```sh
sudo ~/deltakit-klipper/scripts/switch_klipper.sh stock      # FLSun's Klipper with printer.cfg
sudo ~/deltakit-klipper/scripts/switch_klipper.sh upstream   # upstream Klipper with printer_upstream.cfg
~/deltakit-klipper/scripts/switch_klipper.sh status
```

Switching restarts Klipper and refuses to run during a print. With DeltaKit Updater on a T1, the touchscreen says which Klipper it is switching to until Klipper is ready.

## Power loss recovery

It works like Kiln OS's power-loss resume. While printing, it saves where the print is every 10 seconds: the file and the position in it, the toolhead position, the temperatures, fan, Z offset, the bed mesh in use (an adaptive one too), pressure advance, extruder current, speed limits and the slicer's layer count. Nothing has to be set in the slicer. Each save is taken between two G-code lines and written 3 seconds later, once the printer has carried out the moves before it. The checkpoint is written to a new file that then replaces the old one, so a power cut never leaves a broken checkpoint. When the print completes or is cancelled, it's removed.

After the power comes back, Mainsail and Fluidd ask whether to continue the print. Check that the part is still stuck to the bed first. **Resume** (or `RESUME_INTERRUPTED`) warms the bed and the nozzle and homes; on a delta that moves the nozzle up, away from the part. Then it heats to the print's temperatures, restores the offset, mesh and fan, moves over the part and carries on. **Discard** (or `PLR_DISCARD`) forgets the print.

- The print goes on from the last save, so up to about 13 seconds of it is printed again, and there may be a mark at that height. Before lowering the nozzle onto the part it primes 3 mm of filament.
- The prompt shows the layer when the slicer reports layers (in Orca, `SET_PRINT_STATS_INFO CURRENT_LAYER={layer_num + 1}` in the **Layer change G-code** and `SET_PRINT_STATS_INFO TOTAL_LAYER=[total_layer_count]` in the **Machine start G-code**), else only the height.
- A checkpoint saved by an older DeltaKit Klipper (at a layer change) still resumes.
- The question comes once Moonraker is connected to Klipper, which after a power cut can be a little after Klipper is ready. If Moonraker is restarted while the print is still waiting, it asks again. Mainsail opened later still shows the question.
- If the bed cooled down long enough for the part to come loose, resuming won't help.
- Moonraker's history shows the resumed part as a new job.

**On the S1 and S1 Pro**, the power supply's power-loss signal (`PD3`) is used too, set by `power_loss_pin` in `config/s1.cfg`. When it signals a power loss during a print, Klipper does three things:

1. It marks the checkpoint, so the prompt says the power supply reported it.
2. It asks Moonraker to shut the core board down cleanly.
3. It stops at once, so the motors and heaters stop drawing on what's left in the power supply.

The print resumes from the last checkpoint written before the signal; a save taken but not yet written is dropped, since the moves before it may not have run. A signal shorter than 0.05 s is ignored (`power_loss_debounce`). Outside a print, the signal does nothing. `power_loss_host: keep` leaves the core board running. If `PD3` already reads "power lost" when Klipper starts, the signal is ignored and Klipper says so in the console. `printer.deltakit_power_loss.power_loss_pin` then shows `ignored`.

## Input shaping

**With the mainboard flashed** (see [The mainboard](#the-mainboard-optional)), upstream Klipper uses the ADXL345 itself: `MEASURING_RESONANCES` homes, runs `SHAPER_CALIBRATE` and saves the result to `printer_upstream.cfg`, as on FLSun's Klipper. `config/adxl.cfg` (`config/s1_adxl.cfg` on the S1s) holds the ADXL345 and `[resonance_tester]` settings from FLSun's `printer.cfg`. It's only included while the mainboard runs newer firmware than FLSun's, since FLSun's firmware can't run it. When the firmware changes either way, Klipper rewrites the includes and asks for a `RESTART`. `SHAPER_CALIBRATE` needs numpy, and none on PyPI or piwheels runs on FLSun's Debian 10, so `wheels/` has one built on a T1 Pro for DeltaKit Moonraker's Python 3.13 (`wheels/build_numpy.sh` shows how). `install.sh` installs it, and so does each start of Klipper while the mainboard is flashed and numpy is missing. After flashing FLSun's firmware back, the first start stops with an "MCU Protocol error"; `RESTART` once.

**With FLSun's mainboard firmware**, FLSun's Klipper can still use the ADXL345:

1. `sudo ~/deltakit-klipper/scripts/switch_klipper.sh stock`
2. Run FLSun's `MEASURING_RESONANCES` (or `SHAPER_CALIBRATE`). The results are saved to `printer.cfg`.
3. `sudo ~/deltakit-klipper/scripts/switch_klipper.sh upstream`. Before upstream Klipper starts, the new `[input_shaper]` values are copied from `printer.cfg`'s SAVE_CONFIG block into `printer_upstream.cfg`'s. The old file is kept as `printer_upstream.cfg.bak-<date>`.

Values only get copied when `printer.cfg`'s shaper has changed since upstream Klipper last started. The first start after updating DeltaKit Klipper only records the values, so a calibration made on FLSun's Klipper before that update still needs copying by hand once. A calibration upstream Klipper made itself on a flashed mainboard is never overwritten by older `printer.cfg` values.

## The mainboard (optional)

DeltaKit Klipper works with FLSun's mainboard firmware as it is. Flashing the mainboard with current Klipper firmware removes the two firmware warnings and makes the ADXL345 work (`MEASURING_RESONANCES`). **[mcu/README.md](mcu/README.md)** has the tested firmware image, a guided script that backs up the mainboard, puts a rollback image on its card and flashes one confirmed step at a time, and the ways back. It was all done on a real T1 Pro, and the regular T1 (which has no bootloader and gets its own flash path) has been flashed successfully by a T1 owner. The S1's mainboard has the T1 Pro's bootloader and firmware, the S1 Pro's the regular T1's layout, so the same two paths apply; neither has been run on an S1 yet ([mcu/README.md](mcu/README.md#the-s1-and-s1-pro-not-tried-yet)).

```sh
sudo python3 ~/deltakit-klipper/mcu/mcu_update.py
```

## FLSun S1 and S1 Pro (EXPERIMENTAL)

**Nobody has run this on an S1 or S1 Pro yet.** Everything below comes from FLSun's S1 and S1 Pro update packages (S1 1.0.7.1 to 1.0.8.2, S1 Pro 1.0.0.11 to 1.0.1.1) and the stock mainboard dumps published with Guilouz's FLSun S1 Open Source Edition. The config loads and its macros run in upstream Klipper's offline batch mode, against both FLSun's mainboard firmware and the bundled firmware. That catches config errors, not wrong pins or wrong temperatures. If you try it, stay at the printer for the first homing and heat-up, and keep your hand near the power switch.

**Please report what you find**, problems or success, in an [issue](https://github.com/DIEHARDave/deltakit-klipper/issues). Include:

- The model (S1 or S1 Pro) and FLSun firmware version.
- What happened, and what you expected.
- `~/printer_data/logs/klippy.log` from that start of Klipper.

Start with FLSun's mainboard firmware and leave [the mainboard](#the-mainboard-optional) flash for later: it's the least tried part on the S1s.

**Why it should work:** the S1's Linux board is the same kind as the T1's (Rockchip RV1126 family, armv7, Debian 10, the same `/home/pi` layout), so the install, [DeltaKit Moonraker](https://github.com/DIEHARDave/deltakit-moonraker), [DeltaKit Updater](https://github.com/DIEHARDave/deltakit-updater) and switching work the same way (none of them has been tried on an S1 either). The S1's mainboard runs the T1 Pro's exact firmware (`v0.10.0-439-gdfa5afdf`), the S1 Pro's the regular T1's (`v1.0.6.3`), and Klipper takes the pins from the config. Every S1 and S1 Pro release in that range has the same pins, so any of those versions should do.

**Which printer it sets up for:** `install.sh` reads FLSun's `~/qt/out_linux/product.ini` (`ProductType=S1` or `S1Pro`); without it, `printer.cfg` tells (a second bed heater, `HotBed1`, means an S1). `printer_upstream.cfg` then includes `flsun_klipper/s1.cfg` or `flsun_klipper/s1_pro.cfg`, and keeps that from then on. To see what it picked, or to set it yourself on the first install:

```sh
python3 ~/deltakit-klipper/scripts/flsun_klipper_cfg.py model
FLSUN_KLIPPER_MODEL=s1_pro ~/deltakit-klipper/install.sh      # t1_pro, s1 or s1_pro
```

To change it later, edit the `[include flsun_klipper/....cfg]` line in `printer_upstream.cfg`. The S1 Pro's config is the S1's with FLSun's S1 Pro part fan settings (`max_power` 0.55 and a soft start).

### Going back to FLSun's Klipper

The install leaves FLSun's own Klipper, `printer.cfg` and `klipper.service` untouched, so the way back is the same as on the T1 (neither has been tried on an S1 yet). With the printer idle, SSH in as `pi`:

```sh
sudo ~/deltakit-klipper/scripts/switch_klipper.sh stock
```

This restarts Klipper as FLSun's, with `printer.cfg`. `sudo ~/deltakit-klipper/scripts/switch_klipper.sh upstream` switches back to upstream Klipper. To remove this repo completely, see [Uninstall](#uninstall).

If you flashed the mainboard, flash FLSun's firmware back first ([mcu/README.md](mcu/README.md)): FLSun's Klipper only works with FLSun's mainboard firmware, and `switch_klipper.sh stock` refuses until it's back.

### What FLSun's S1 Klipper did that this keeps

| FLSun's S1 Klipper | Here |
|---|---|
| Two bed zones: `M140`/`M190` heat both, `A0` or `B0` leaves out the inner or the outer one | Same (`config/s1_upstream_compat.cfg`). `M190` waits for both zones. |
| Switched the hotend relay (PE1) on with a nozzle target | Same as on the T1, and off if Klipper stops with an error |
| Runout: prints the 500 mm of filament still in the tube, then pauses; a clog (filament there but not moving) pauses at once | Same. The countdown stops if the filament comes back. |
| `CALIBRATE_MOTOR` for the closed-loop tower motors | Same pin sequence |
| Lights, laser, screen LEDs, box fan, drying box (`box_led_on`, `laser_on`, `screen_led_on`, `drying_box_1`, ...) | Same macros |
| Looser heater checks, including the outer bed zone | Same values (`[verify_heater ...]`) |
| `bed_level_1` runs `bed_level_2` after its restart; `MEASURING_RESONANCES` homes after its restart | Same, kept in saved variables instead of FLSun's module |
| `M17` (all motors on) | A macro, used by `CALIBRATE_MOTOR` |

Calibration macros are FLSun's S1 names: `bed_level_1`, `bed_level_2`, `PID_HOTEND`, `PID_BED` (both bed zones) and, on a flashed mainboard, `MEASURING_RESONANCES`.

### What's different on the S1s

On top of the [T1 list](#whats-different) (no ADXL345 on FLSun's mainboard firmware, no size calibration, no FLSun bed-mesh adjustments, the two firmware warnings):

- **No self-adapting pressure advance** (`self_adaption_pressure_advance`). Its code is in FLSun's closed library; the fixed `pressure_advance` (0.015) stays.
- **Power loss:** the S1's power supply signals a power loss on `PD3`. With FLSun's Klipper, that saved the print and lifted the nozzle as the power went. Here, [power loss recovery](#power-loss-recovery) resumes from the last save (every 10 seconds), as on the T1. `PD3` stops the print at once and shuts the core board down cleanly ([below](#power-loss-recovery)). The nozzle isn't lifted. Both bed zones' temperatures are saved and restored.
- **No pause when a hot bed drops:** FLSun's Klipper paused a print when a bed zone set to 100 °C or more fell below 90 °C. Klipper's own heater checks still stop a heater that can't keep its temperature.
- **FLSun-only commands are gone:** `F104`, `F107`, `M105 S1`, `LOAD_FUNCTION_SWITCH`. The filament sensors are always on; `SET_FILAMENT_SENSOR` still switches them.
- FLSun's screen-app features (AI print detection, structured-light calibration) aren't part of Klipper and weren't looked at.

**The mainboard:** `mcu_update.py` takes the T1 Pro's card route on the S1 and the regular T1's no-bootloader route on the S1 Pro. Both are untried on the S1s; see [mcu/README.md](mcu/README.md#the-s1-and-s1-pro-not-tried-yet).

## FLSun V400 (Speeder Pad)

**Tested on a real V400.** The config comes from the `printer.cfg` in FLSun's Speeder Pad image V1.4 (`#Vol:1.4 2023-06-21`). Upstream Klipper v0.14 loads it and runs against FLSun's stock mainboard firmware on a real V400. As with any printer new to this config, stay at the machine for the first homing and heat-up, and keep your hand near the power switch.

**Please report what you find**, problems or success, in an [issue](https://github.com/DIEHARDave/deltakit-klipper/issues). Include:

- The Speeder Pad image version (`#Vol:` at the top of FLSun's `printer.cfg`) and whether you changed the mainboard or Klipper before.
- What happened, and what you expected.
- `~/klipper_logs/klippy.log` from that start of Klipper.

**Only the stock V400 is covered:** FLSun's Speeder Pad and FLSun's MKS Robin Nano V2 mainboard (STM32F103) with FLSun's firmware. V400s fitted with another board (the GD32F303 "Nano V2.1" clone, MKS Nano V3, BTT SKR 3) have other pins. If you already moved your V400 to mainline Klipper with KIAUH, you don't need this plugin.

**FLSun's Super Racer isn't supported yet,** nor are the Speeder Pad's other printers. The installers stop on them before changing anything. If yours is a V400 and is refused, run the installer with `FLSUN_KLIPPER_MODEL=v400` in front.

**Why it works:** the V400's mainboard runs the same firmware as the T1 Pro and the S1, byte for byte (`v0.10.0-439-gdfa5afdf`), and Klipper takes the pins from the config. Install the plugins in this order: [DeltaKit Moonraker](https://github.com/DIEHARDave/deltakit-moonraker#flsun-v400-speeder-pad) first, then this one. [DeltaKit Updater](https://github.com/DIEHARDave/deltakit-updater#the-v400-speeder-pad) does that by itself.

### The Speeder Pad's folders

The Speeder Pad isn't the T1's Linux board. It runs Ubuntu 20.04, FLSun's Klipper runs on Python 2.7, and FLSun's files are in an older layout: `~/klipper_config/printer_1`, `~/klipper_logs` and `~/gcode_files`. FLSun's factory reset, USB and printer-switch scripts use those paths.

The install moves none of them. It makes `~/printer_data` out of links into them, as DeltaKit's parts expect, plus two folders of its own:

| `~/printer_data/...` | Is |
|---|---|
| `config` | a link to `~/klipper_config/printer_1` |
| `logs` | a link to `~/klipper_logs` |
| `gcodes` | a link to `~/gcode_files` |
| `comms`, `systemd` | new folders, used only by DeltaKit |

DeltaKit Klipper, DeltaKit Moonraker and DeltaKit Updater share it. Uninstalling the last of them removes `~/printer_data`, and FLSun's folders are as they were.

`printer_upstream.cfg` and the `flsun_klipper/` folder end up in `~/klipper_config/printer_1`, beside FLSun's `printer.cfg`. Upstream Klipper prints from `~/printer_data/gcodes`, which is FLSun's `~/gcode_files`.

### Which printer it sets up for

`install.sh` picks the V400 when `printer.cfg` has TMC2209 drivers (`[tmc2209 stepper_a]`) and a `print_radius` of 145 mm or more. `printer_upstream.cfg` then includes `flsun_klipper/v400.cfg`, and keeps that from then on. To check what it picked, or to set the model on the first install:

```sh
python3 ~/deltakit-klipper/scripts/flsun_klipper_cfg.py model
FLSUN_KLIPPER_MODEL=v400 ~/deltakit-klipper/install.sh
```

The heater PIDs and the delta calibration come from FLSun's `printer.cfg`, as on the T1.

### What's different on the V400

- **The mainboard can be in any of the Speeder Pad's USB ports.** FLSun's Klipper only looks in one. DeltaKit Klipper looks for it each time the klipper service starts, and tells it apart from a tag reader with the same USB chip. After moving the cable, restart the klipper service or the pad; `FIRMWARE_RESTART` isn't enough.
- **The ADXL345 is on its own USB board,** which runs FLSun's Klipper v0.10; upstream Klipper needs the same version on every MCU, so it can't use that board as it comes. A prompt in Mainsail, Fluidd and HelixScreen offers DeltaKit's firmware for it (**Flash** or **Keep stock**; the `DELTAKIT_ADXL` macro shows it again). The flash goes over the board's own USB cable in about a minute, with no bootloader, ST-Link or power cycle, and backs up FLSun's firmware first. After it, Klipper restarts with the board's `[mcu adxl]`, `[adxl345]` and `[resonance_tester]`, and `ACCELEROMETER_QUERY` and `SHAPER_CALIBRATE` work. Details and the way back: [mcu/README.md](mcu/README.md#the-v400s-accelerometer-board). Your own `[adxl345]` in `printer_upstream.cfg` turns this off. Your input shaper values keep working either way.
- **Delta calibration saves everything.** FLSun's Klipper never saved `delta_radius` or the tower angles after `DELTA_CALIBRATE`. Upstream Klipper saves them all, as Klipper intends. FLSun's `M665 A B C` (add to the arm lengths) isn't available.
- **`M205 X`** (square corner velocity) works, as a macro.
- **[Power loss recovery](#power-loss-recovery)** is added, as on the T1. The V400 has no power-loss signal from its power supply, so it resumes from the last save (every 10 seconds).
- The two firmware warnings at every start are the same as on the T1.

### Going back to FLSun's Klipper

FLSun's Klipper, its `printer.cfg` and `klipper.service` aren't changed, so the way back is the same as on the T1 (not tried on a V400 yet):

```sh
sudo ~/deltakit-klipper/scripts/switch_klipper.sh stock
```

[Uninstall](#uninstall) removes this plugin, and with it `~/printer_data` once no other DeltaKit part uses it.

**The mainboard:** `mcu_update.py` treats the V400's mainboard like the T1 Pro's (bootloader, update from the mainboard's SD card). It hasn't been tried on a V400. Leave it for later; upstream Klipper works with FLSun's firmware.

## Testing changes

`test/check_config.sh` loads the config with upstream Klipper on any Linux PC (WSL works), against the command dictionary of FLSun's mainboard firmware, and runs `test/commands.gcode`. It catches config errors and commands the stock mainboard firmware doesn't have, without a printer:

```sh
test/check_config.sh ~/klipper ~/klippy-env/bin/python
MODEL=s1 test/check_config.sh ~/klipper ~/klippy-env/bin/python       # or MODEL=s1_pro, MODEL=v400
```

For the S1s it uses FLSun's stock S1 `printer.cfg` (`test/s1/`), and `test/s1/commands.gcode` also checks the two bed zones after each `M140`/`M190`, the part fan of the model and the ADXL345 include. A third argument, a firmware build's `klipper.dict` (for example `mcu/firmware/klipper.dict`), checks against a flashed mainboard instead. For the V400 it uses FLSun's V1.4 `printer.cfg` (`test/v400/`). `python3 test/test_model.py` tests how the printer model is picked, and `test/test_legacy_layout.sh` tests the V400's `~/printer_data` links.

## Updating the prebuilt wheels

When Klipper's `klippy-requirements.txt` changes its versions, or for a new Python, install Klipper on a printer, then run `~/deltakit-klipper/tools/build-prebuilt.sh`. It writes `~/prebuilt/klipper-wheels-<pytag>-<arch>-<os>.tar` and prints its hash. Build on a **V400** for the `cp38`/`armv7l`/`ubuntu2004` asset; the T1 family's Debian 10 build can't share it (different interpreter ABI and glibc). The V400's stock Python 3.8 mis-reports `aarch64` to `sysconfig`, but its userland is 32-bit and that env can only install `armv7l` wheels, so `build-prebuilt.sh` tags them `armv7l` (it exports `_PYTHON_HOST_PLATFORM=linux-armv7l` when `dpkg` reports `armhf`). Publish the tar to the release `PREBUILT_URL` points at, then set `PREBUILT_WHEELS_<pytag>_SHA256` in `install.sh`. Until then, installs still work: pip uses whatever wheels match and compiles the rest. The in-repo cp313 numpy is built separately; see `wheels/build_numpy.sh`.

## Uninstall

With DeltaKit Updater: `DISABLE_PLUGIN NAME=deltakit-klipper`. By hand:

```sh
~/deltakit-klipper/uninstall.sh
rm -rf ~/deltakit-klipper
```

This switches back to FLSun's Klipper and removes `~/klipper-upstream` and `~/klippy-env-upstream`. `printer_upstream.cfg` is kept, with the calibration made under upstream Klipper, and a later install uses it again.

## Credits

- [Klipper](https://github.com/Klipper3d/klipper)
- [BehaviorBean/flsun-t1pro-debian12-klipper](https://github.com/BehaviorBean/flsun-t1pro-debian12-klipper): showed that upstream Klipper works with FLSun's mainboard firmware, and the hardware notes (hotend relay, probe, chamber light)
- [mulcmu/T1-pyro](https://github.com/mulcmu/T1-pyro): mainboard and bootloader research

## License

GPL-3.0, like Klipper. See [LICENSE](LICENSE). The config is derived from FLSun's stock `printer.cfg`.
