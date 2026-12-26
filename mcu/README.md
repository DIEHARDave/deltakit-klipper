# Flashing the T1 Pro mainboard with current Klipper

FLSun ships the T1 Pro's mainboard with Klipper firmware from 2022 (`v0.10.0-439-gdfa5afdf`). Upstream Klipper (DeltaKit Klipper) still runs with it, but:

- every start shows two warnings: the firmware is "missing feature `spi_set_sw_bus`" and "`STEPPER_STEP_BOTH_EDGE`";
- the ADXL345 can't be used, so `MEASURING_RESONANCES` / `SHAPER_CALIBRATE` don't work.

This folder has everything needed to flash the mainboard with current Klipper firmware from the printer itself, over SSH. It doesn't involve opening the printer, an ST-Link or a PC toolchain. A guided script backs up the mainboard first and puts a rollback image on the mainboard's card, then flashes one step at a time and asks before each step.

## Tested on real hardware

All of this was done on a real FLSun T1 Pro (FLSun firmware 1.0.0.6, mainboard firmware `v0.10.0-439-gdfa5afdf`, a 64 GB FAT32 card in the mainboard's slot), not just in theory. On 2026-10-26, `mcu_update.py` ran the whole way through on it, starting from FLSun's stock mainboard firmware:

| Step | Result on the T1 Pro |
|---|---|
| 1. Checks | All passed; the mainboard's card was listed. |
| 2. Backup | 524288 bytes read in 668 s, checksums written. The bootloader matched the reference T1 Pro's, and the firmware cut from the backup was byte-identical to FLSun's stock image (`stock/`). |
| 3. Rollback image | `ROLLBACK.BIN` (357920 bytes), `MCUFULL.BIN` (524288 bytes) and `ROLLBACK.TXT` written and read back OK. |
| 4. Flash | `Robin_nano35.bin` (41072 bytes) written to the card. |
| 5. Power cycle | After switching off and on, the mainboard reported `v0.13.0-816-gee2c6fb6b`. The bootloader had renamed the file to `ROBIN_NANO35.CUR`. |
| 6. Checks | Klipper restarted once for `adxl.cfg`. Then: no firmware warnings, version recorded, `adxl.cfg` included, numpy present, `ACCELEROMETER_QUERY` answered. |
| 7. `PROBE_ACCURACY` | Run 1: range 0.047 mm, standard deviation 0.014 mm. Run 2: range 0.038 mm, standard deviation 0.011 mm, average −0.29 mm both times. |
| 8. `MEASURING_RESONANCES` | X: EI 40.6 Hz (MZV 34.6 Hz, 2.9 % vibrations). Y: MZV 34.6 Hz. Saved. An earlier manual run on the same printer gave the same values. |
| Test print | `calicat_PLA_12m41s.gcode` (PLA, OrcaSlicer, adaptive mesh) completed: all 175 layers in 13 min 42 s, 1735 of 1748 mm of filament, on the new firmware with the new input shaper. |

**The bundled firmware is now Klipper v0.14.0** (since 2026-12-22); the run above installed `v0.13.0-816-gee2c6fb6b`. The flashing steps are the same and the commands it understands are the same as v0.13.0-816's. Its code is byte-identical to the v0.14 image that a T1 Pro has been running since 2026-12-22 (flashed by Kiln OS, which builds the same Klipper with the same settings and came up ready); only the version text differs. The guided run hasn't been repeated with the v0.14.0 image yet.

**The rollback was tested on the same printer too.** Just before that run, `mcu_update.py rollback` put FLSun's stock firmware back on the flashed mainboard. After the power cycle, the first start stopped with "MCU Protocol error" while Klipper dropped `adxl.cfg`. The script restarted Klipper, and it came up ready on `v0.10.0-439-gdfa5afdf` with FLSun's two usual warnings.

## The regular T1 (no bootloader)

The regular T1's mainboard is **not** laid out like the T1 Pro's. A T1 owner
provided a full dump showing FLSun's Klipper starts at `0x08000000`, ends
before `0x08006800`, and the remainder of flash is erased. There is no bootloader
or SD-card update path. `mcu_update.py` recognizes the known regular-T1
firmware version (`v1.0.6.3`) during its first checks and routes to the
no-bootloader workflow below, instead of checking the SD card. If the version
is different, it checks the full-flash backup for that layout and routes to the
same workflow before any T1 Pro card write. The guided T1 path runs
`t1_flash.py backup` and `install` for you, then goes on to the same checks as
on the T1 Pro: the restart for `adxl.cfg`, the firmware version, `PROBE_ACCURACY`
and `MEASURING_RESONANCES`.

**Tested on a real regular T1** by a T1 owner on 2026-11-16
([deltakit-updater#1](https://github.com/DIEHARDave/deltakit-updater/issues/1)):
starting from FLSun's `v1.0.6.3-18-g9d78b20`, `mcu_update.py` recognized the
board, ran the backup and the no-bootloader install, and went through the rest
of the checks (`PROBE_ACCURACY`, `MEASURING_RESONANCES`). The printer runs the
new firmware with everything working. The T1 rollback hasn't been run on real
hardware yet.

`t1_flash.py` is the separate path for this board. It uses Klipper's `debug_write`/`debug_read` over the local USB serial link:

1. `backup` reads the whole 512 KB flash and records the STM32's unique ID and
   option bytes in a sidecar JSON file. Keep both output files off the printer
   as well. Make this backup from the exact board being tested; an issue
   attachment without its matching metadata is not accepted. `install` checks
   the UID and live flash against it; `rollback` checks the UID and option bytes.
2. `install` checks the image vectors, writes it at `0x08007000` using the
   STM32 halfword flash-program sequence, and verifies the bytes with
   `debug_read`. Only after that succeeds does it ask you to type `INSTALL T1`.
   If you decline, the staged image remains and rerunning `install` with that
   same image resumes at the page-zero confirmation. The backup and full live
   flash comparison each take about 12 minutes over this serial link.
3. The assembled RAM flasher then erases page 0, writes the jump shim, and
   resets into the image. `rollback` asks for `ROLL BACK T1`, erases flash, and
   restores the original first 28 KB from the full backup.

The tool stops Klipper only after checking Moonraker reports that no print is
running, and starts it again afterwards. It requires the printer's Klipper
Python environment and the same Klipper `klippy` directory used by the service.
For example:

```sh
sudo /home/pi/klippy-env-upstream/bin/python \
  ~/deltakit-klipper/mcu/t1_flash.py backup \
  /home/pi/printer_data/config/mcu_backup/t1-full.bin

sudo /home/pi/klippy-env-upstream/bin/python \
  ~/deltakit-klipper/mcu/t1_flash.py install \
  --backup /home/pi/printer_data/config/mcu_backup/t1-full.bin \
  --image ~/deltakit-klipper/mcu/firmware/klipper.bin

sudo /home/pi/klippy-env-upstream/bin/python \
  ~/deltakit-klipper/mcu/t1_flash.py rollback \
  --backup /home/pi/printer_data/config/mcu_backup/t1-full.bin
```

The host-workflow suite also models the serial debug commands and flash behavior.
If the MCU stops answering over serial, rollback through Klipper is
unavailable; recovery then requires an external SWD programmer (read
protection is off on the regular T1, so an ST-Link can write the backup back).

`install` stops before writing anything if the chip's read protection is on
(option bytes other than `a5 5a`). Read protection write-protects the first
4 KB of flash, so page 0 couldn't be rewritten. `mcu_update.py` checks the same
right after the backup.

## The V400's accelerometer board

The V400's ADXL345 isn't on the mainboard. It sits on a small USB board of its own, which runs Klipper too: FLSun's `v0.10.0-455-ge002f0cf`. Upstream Klipper needs the same version on every MCU, so it can't use that board until it runs the same Klipper. `adxl_flash.py` puts DeltaKit's firmware (`adxl/klipper.bin`, `v0.14.0-0-gc9559fa04`) on it over the board's own USB cable.

**Tested on a real V400** with Kiln OS's copy of the same procedure (2026-12-26): from FLSun's firmware, back to it, and again. This script's update from another firmware and back was run on the same board; `ACCELEROMETER_QUERY` answered after each. The run from FLSun's firmware inside DeltaKit itself (the prompt, the restart) hasn't been tried on a V400 yet; `test/test_adxl.py` runs it against a simulated board.

**How you use it:** while the board runs FLSun's firmware, a prompt in Mainsail, Fluidd and HelixScreen offers **Flash** or **Keep stock** at each start (after the power-loss question, if there is one). Flash takes about a minute with the console showing each step; Klipper keeps running meanwhile and restarts at the end with the board set up. Keep stops the prompt until DeltaKit ships another firmware for the board. The `DELTAKIT_ADXL` macro shows the prompt again, or **Check** when no board was plugged in at start. Over SSH:

```sh
~/klippy-env-upstream/bin/python ~/deltakit-klipper/mcu/adxl_flash.py status
~/klippy-env-upstream/bin/python ~/deltakit-klipper/mcu/adxl_flash.py flash
sudo systemctl restart klipper
```

At each start of the klipper service, `flsun_klipper_cfg.py includes` asks the board which firmware it runs. On DeltaKit's it adds the board's `[mcu adxl]` (by its `/dev/serial/by-id` name), `[adxl345]` (cs `adxl:PA4`, `spi1`) and `[resonance_tester]` (probe point 0, 0, 20) to `flsun_klipper_includes.cfg`. On FLSun's, or unplugged, it adds nothing, so Klipper always starts. Your own `[adxl345]` in `printer_upstream.cfg` turns that off.

**How the flash works.** The board is a GD32-type STM32F103 clone (Cortex-M4, 128 KB flash, 32 KB RAM), 8 MHz crystal, USB on PA11/PA12, with read protection on and no bootloader: FLSun's firmware starts at `0x08000000` and ends below `0x6000`. Read protection write-locks the first 4 KB, so page 0 can't change, but FLSun's reset handler there only sets the stack and jumps to `0x08001538`, which can be written. Through Klipper's `debug_read`/`debug_write`, while FLSun's firmware runs:

1. It reads the whole 128 KB into `mcu_backup/adxl-<chip ID>/` in the config folder (about 30 s), with `info.json` and its SHA-256. Download it from Mainsail or Fluidd and keep it off the printer too.
2. It writes the firmware at `0x08007000` and reads it back.
3. It loads `adxl/ramflash.bin` into RAM the firmware doesn't use (`0x20005000`–`0x20008000`) and points VTOR at a vector table there. At the next interrupt that code erases page 2, writes the 16-byte `adxl/shim.bin` (stack and jump to `0x08007000`) at `0x08001538`, and resets the board. If the erase is refused, it writes nothing and FLSun's firmware starts again.

The board comes back under the same `/dev/serial/by-id` name. Only a power cut during step 3 (milliseconds) would leave it unable to start; an ST-Link on its SWD pads would then be needed (removing read protection erases the chip; then write the backup, or the firmware and the shim). A newer DeltaKit firmware later is written at `0x08013800` while the old one runs and copied over (about 2 s). A board Kiln OS flashed is updated the same way; its backup of FLSun's firmware stays on Kiln OS's card.

**Back to FLSun's firmware:** stop Klipper (`sudo systemctl stop klipper`), run `adxl_flash.py rollback` (it asks `ROLL BACK ADXL`), then start Klipper. It writes FLSun's pages back from the backup and page 2 with the RAM flasher.

`adxl/` holds `klipper.bin`, `klipper.dict` and `klipper.config` (Klipper v0.14.0 built with that config and Arm GNU Toolchain 13.2.rel1, as the mainboard's), `ramflash.S`/`.bin` (the regular T1's RAM flasher at `0x20005200`, stopping before it programs over a page it couldn't erase), `shim.S`/`.bin` (at `0x08001538`) and `SHA256SUMS`, which the script checks first.

## The S1 and S1 Pro (not tried yet)

**EXPERIMENTAL.** Nobody has run this on an S1 or S1 Pro yet. If you run into
problems, please report them in an
[issue](https://github.com/DIEHARDave/deltakit-klipper/issues), with the output
of `mcu_update.py`. What's known comes from the stock
mainboard dumps published with Guilouz's FLSun S1 Open Source Edition:

- **S1:** the same STM32F103 as the T1 Pro, with the same MKS Robin Nano
  bootloader and stock firmware (`v0.10.0-439-gdfa5afdf`). Both are
  byte-identical to the T1 Pro's (same SHA-256). So `mcu_update.py` takes the
  T1 Pro route: backup, card, power cycle. The card check only reads, so it
  shows whether the mainboard has a card slot with a card in it before
  anything is written.
- **S1 Pro:** the regular T1's layout: no bootloader, FLSun's `v1.0.6.3`
  firmware (the copy on the regular T1 even carries an "S1Pro" label). So
  `mcu_update.py` takes the no-bootloader route above. Whether read protection
  is off on the S1 Pro isn't known; the flasher stops if it's on. FLSun's
  firmware holds the part fan pin (`PC7`) low from power-on and the new
  firmware doesn't, so the part fan may run for a few seconds after power-on
  until Klipper connects.

The routing goes by the firmware on the mainboard, as on the T1s. The printer
model (from FLSun's `product.ini`, see `scripts/flsun_klipper_cfg.py model`)
only changes the wording and notes, and which ADXL345 file the checks expect:
`s1_adxl.cfg` instead of `adxl.cfg`. The bundled `klipper.bin` is the same for
all four printers: Klipper takes the pins from the printer's config.

## What you need (T1 Pro procedure below)

- A T1 Pro running upstream Klipper through [DeltaKit Klipper](../README.md), which needs [DeltaKit Moonraker](https://github.com/DIEHARDave/deltakit-moonraker). `sudo ~/deltakit-klipper/scripts/switch_klipper.sh status` should say `Set up: upstream Klipper`. For a regular T1, use [the no-bootloader procedure above](#the-regular-t1-no-bootloader).
- A **FAT32 microSD card in the mainboard's own slot**. That's not the slot on the printer's Linux board: the mainboard can't see that one. The card used here is 64 GB. MKS bootloaders can be picky about large cards, so if the flash isn't picked up, try one of 32 GB or less.
- SSH access as `root`, or as `pi` with `sudo`, and access to the printer's power switch.
- About 30 minutes. The printer can't print during the update.

## Updating

```sh
sudo python3 ~/deltakit-klipper/mcu/mcu_update.py
```

The script does one step and asks before the next. It remembers where it is: after the power cycle, or after any interruption, run the same command again and it carries on. `... mcu_update.py status` shows where it's at.

| Step | What happens | Klipper stopped |
|---|---|---|
| 1. Checks | Checks the bundled image's checksums, the tools, that Klipper is ready and idle, the firmware the mainboard runs now, and that its chip, clock, serial port and baud rate match the image (it stops if not). Then it reads the card's file list. A firmware file already on the card, which the bootloader would flash at the next power-on, is removed if you agree. | about 30 s |
| 2. Backup | Reads the whole 512 KB flash, the option bytes and the chip ID through Klipper. It saves them to `~/printer_data/config/mcu_backup/<date>/` with checksums, plus the firmware cut out of it and the bootloader. It compares both with the tested T1 Pro's. **Download that folder** (Mainsail or Fluidd, config files): it's the only copy of your mainboard's bootloader. | about 12 min |
| 3. Rollback image | Writes `ROLLBACK.BIN` (your current firmware, ready for the bootloader), `MCUFULL.BIN` (the full backup) and `ROLLBACK.TXT` to the card. Each file is read back and checked. None of them is a name the bootloader flashes. | about 1 min |
| 4. Flash | Writes the new firmware to the card as `Robin_nano35.bin`. Nothing changes yet. | about 1 min |
| 5. Power cycle | **You switch the printer off with its switch, wait 10 seconds and switch it on.** The bootloader only flashes at power-on; a reboot or Klipper restart isn't enough. The bootloader flashes the file and renames it `ROBIN_NANO35.CUR`. After about 2 minutes, run the script again. It checks the version the mainboard reports. | |
| 6. Checks | Restarts Klipper once, so that `flsun_klipper/adxl.cfg` gets included. Then it checks: the firmware version, that the two warnings are gone, that the version is recorded, that `adxl.cfg` is included, that numpy is installed, and that `ACCELEROMETER_QUERY` gets an answer. | |
| 7. `PROBE_ACCURACY` | Runs `G28` and `PROBE_ACCURACY` and shows the results. Clear the bed and clean the nozzle first. The first run after the printer has been idle can read low, so run it again until it's steady (answer `n` to repeat). | |
| 8. `MEASURING_RESONANCES` | Homes, measures with the ADXL345, saves the input shaper to `printer_upstream.cfg` and restarts Klipper. Shows the fitted shapers and the recommendation. | |

### On the touchscreen

With DeltaKit Updater on a T1 Pro or T1, the touchscreen shows where the update is, so whoever is at the printer can see it too ([the upgrade status page](https://github.com/DIEHARDave/deltakit-updater#the-upgrade-status-page-on-the-screen)):

- **While a step runs**, the step, its progress (the backup has a progress bar) and the step's output, with "Don't switch the printer off". The printer's own screen is stopped until the step ends.
- **While the script waits for your answer** over SSH, "Waiting for your answer on the computer" and the question. Tap the screen to get the printer's screen back meanwhile.
- **After step 4**, "Switch the printer OFF, wait 10 seconds, switch it back ON", until you do.
- **After the power cycle**, the screen checks the firmware the mainboard now reports by itself: "New mainboard firmware installed" (the update then carries on at step 6 when you run the script again), or that it didn't install.
- **Until the update is finished or rolled back**, the page comes back at every start and says what's next. Tap the screen to use the printer meanwhile.

The top of the page always says whether Klipper and the mainboard firmware are DeltaKit's or FLSun's stock ones. A rollback shows the same pages.

## Rolling back

Any of these puts back the firmware the mainboard had before (FLSun's, normally):

1. **Over SSH:**

   ```sh
   sudo python3 ~/deltakit-klipper/mcu/mcu_update.py rollback
   ```

   It writes the firmware from your backup to the card. If there's no backup, it writes FLSun's stock image from `stock/`. Then it asks you to power-cycle. Run the same command again afterwards to check. The first start on the old firmware stops with an "MCU Protocol error" while Klipper drops `adxl.cfg`; the script restarts Klipper once to clear that.
2. **By hand, if the printer won't talk to the mainboard:** take the card out of the mainboard. On a computer, rename `ROLLBACK.BIN` to `Robin_nano35.bin`, put the card back and switch the printer on. `stock/stock_klipper_app.bin` is FLSun's firmware unconverted; `ROLLBACK.BIN` on the card is already converted.
3. **ST-Link, last resort:** nothing here writes the bootloader, but if it were ever damaged, `MCUFULL.BIN` / `mcu_flash_full_512k.bin` is the whole chip. The STM32 is read-protected (RDP level 1), so removing the protection erases it first. Then write the backup at `0x08000000`.

After rolling back, `switch_klipper.sh stock` works again; it refuses while the mainboard runs newer firmware.

## What's in this folder

| File | |
|---|---|
| `mcu_update.py` | The guided update and rollback. Python 3.7, standard library only. |
| `t1_flash.py` | Backup, no-bootloader install, and rollback for a regular T1. |
| `adxl_flash.py` | The V400 accelerometer board's firmware, in place over its USB cable ([above](#the-v400s-accelerometer-board)). `adxl/` has its firmware, RAM flasher and jump shim. |
| `firmware/klipper.bin` | Klipper `v0.14.0-0-gc9559fa04` (the v0.14.0 release, the same Klipper DeltaKit Klipper installs) for the T1 Pro mainboard, plain, **not** converted for the bootloader. |
| `firmware/klipper.dict` | Its command dictionary. |
| `firmware/klipper.config` | The `make menuconfig` settings it was built with. |
| `stock/stock_klipper_app.bin` | FLSun's mainboard firmware (`v0.10.0-439-gdfa5afdf`, plain), read from a T1 Pro: the fallback rollback image. It's unmodified upstream Klipper v0.10, GPLv3; FLSun didn't change Klipper's `src/`. |
| `*/SHA256SUMS` | Checksums; the script checks them before using anything. |

The tools it uses, in `../tools/`:

- `mcu_read_flash.py`: reads the mainboard's flash through Klipper's `debug_read`.
- `t1_sd_card.py`: lists, reads and writes files on the mainboard's card, without converting them, with read-back checks. It refuses the `Robin_nano*.bin` names.
- `t1_spi_flash.py`: upstream Klipper's `spi_flash` with the T1 Pro's board definition; this is what writes firmware.
- `sim_transfer.py`: stand-ins for those three, used only in the kiln-sim simulator with its **Mainboard transfers** set to **Simulated**. There the simulator reads the emulated mainboard's flash and puts files on its card itself, in seconds instead of hours, so the update's steps, pages, power cycle and checks can be tried quickly. The bootloader still flashes from the card at the power cycle. The script finds the simulator through the device tree's `/chosen/kiln-sim,media`, which a printer doesn't have; on a printer it always uses the real tools.

`../wheels/` has numpy for `SHAPER_CALIBRATE`. DeltaKit Klipper installs it automatically.

## Building the firmware yourself

```sh
git clone https://github.com/Klipper3d/klipper && cd klipper
git checkout v0.14.0                            # c9559fa04, or a newer Klipper
cp ~/deltakit-klipper/mcu/firmware/klipper.config .config
make olddefconfig && make
```

The bundled image was built this way with Arm GNU Toolchain 13.2.rel1; with that toolchain the build comes out byte-identical. Other compilers give a different but equivalent image.

The settings: STM32F103 (`stm32f103xe`), 28 KiB bootloader (application at `0x08007000`), 8 MHz crystal, serial on USART3 (PB11/PB10), 250000 baud. Use `out/klipper.bin` as it is. `t1_spi_flash.py` converts it for the MKS bootloader (`scripts/update_mks_robin.py`) by itself, so an image converted beforehand would be converted twice and wouldn't run. To flash your own build with the script, replace `firmware/klipper.bin` and `klipper.dict` and update `firmware/SHA256SUMS`.

## Details worth knowing

- **The mainboard:** STM32F103VE with 512 KB flash, a CH340 USB-serial chip, and FLSun's MKS Robin Nano 28 KiB bootloader. At power-on the bootloader looks on its microSD card for `Robin_nano35.bin` (it also knows `Robin_nano.bin`), flashes it and renames it to `.CUR`. The card sits on the STM32's SDIO pins; Klipper drives them as software SPI (`PC8, PD2, PC12`, CS `PC11`).
- **Only a power-on flashes.** `spi_flash` resets the mainboard and prints "This board requires a manual reboot". It means switching the power off and on.
- **`t1_spi_flash.py -c` always reports success.** It only shows that the card can be read.
- **FLSun's Klipper can't talk to new firmware.** DeltaKit Klipper records the version the mainboard reports (`~/printer_data/flsun_klipper_mcu_version`). While it isn't FLSun's, `switch_klipper.sh stock`, `uninstall.sh` and DeltaKit Updater's `[restore]` keep upstream Klipper running. That way the printer doesn't end up on a Klipper that can't connect.
- **The ADXL345 config follows the firmware.** `adxl.cfg` (FLSun's pins `PE11`–`PE14` and its `[resonance_tester]`) is only included while the mainboard runs newer firmware. When the firmware changes either way, Klipper rewrites the includes and asks for one restart.
