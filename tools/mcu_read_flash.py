# Reads the T1 Pro mainboard's flash through Klipper's debug_read command.
#
# FLSun's STM32F103 is read-protected, so an ST-Link can't read it; Klipper,
# running on the chip, can. Klipper must be stopped (backup_mcu.sh does that).
#
#   python mcu_read_flash.py <klippy dir> <out file> <start> <length>
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import logging, os, sys, struct, time

# A stopped Klipper leaves the MCU configured, so it keeps sending sensor
# reports; upstream's serialhdl logs each unhandled one as a warning.
logging.basicConfig(level=logging.ERROR)

klippy_dir, out = sys.argv[1], sys.argv[2]
start, length = int(sys.argv[3], 0), int(sys.argv[4], 0)
sys.path.insert(0, klippy_dir)
import reactor, serialhdl

PORT = '/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0'
# A progress line every 32 KiB: 16 for the whole 512 KiB flash.
PROGRESS_EVERY = 32768
# Klipper retries for ever, both the connect and each read. A mainboard
# answers within seconds; one that hasn't connected after CONNECT_TIMEOUT, or
# hasn't answered a read for READ_TIMEOUT, won't, and the backup stops with
# an error instead of hanging (seconds).
CONNECT_TIMEOUT = 300
READ_TIMEOUT = 60

r = reactor.Reactor()
ser = serialhdl.SerialReader(r)
result = []
# When to give up if nothing more has come back.
deadline = [time.time() + CONNECT_TIMEOUT]


def give_up(eventtime):
    if result == [True]:
        return r.NEVER
    if time.time() < deadline[0]:
        return eventtime + 5.
    print('ERROR: the mainboard stopped answering (no reply in %d s)'
          % (READ_TIMEOUT if result else CONNECT_TIMEOUT), flush=True)
    # Klipper's serial thread would keep a normal exit waiting for ever.
    os._exit(1)


def run(eventtime):
    t0 = time.time()
    try:
        ser.connect_uart(PORT, 250000)
        # Connected: from now on result says so to give_up.
        result.append(False)
        deadline[0] = time.time() + READ_TIMEOUT
        with open(out, 'wb') as f:
            for addr in range(start, start + length, 4):
                p = ser.send_with_response(
                    'debug_read order=2 addr=%d' % addr, 'debug_result')
                f.write(struct.pack('<I', p['val'] & 0xffffffff))
                deadline[0] = time.time() + READ_TIMEOUT
                done = addr + 4 - start
                if done % PROGRESS_EVERY == 0 and done < length:
                    # mcu_update.py turns these into the progress bar on
                    # the touchscreen.
                    print('Read %d of %d bytes' % (done, length), flush=True)
        print('Read %d bytes in %.0f s' % (length, time.time() - t0))
        result[:] = [True]
    except Exception as e:
        print('ERROR: %r' % (e,))
    finally:
        ser.disconnect()
        r.end()


r.register_callback(run)
r.register_timer(give_up, r.monotonic() + 5.)
r.run()
sys.exit(0 if result == [True] else 1)
