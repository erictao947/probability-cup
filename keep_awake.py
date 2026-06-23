"""Keep the laptop awake indefinitely while on AC power.

- On AC power: assert no-sleep (macOS: caffeinate subprocess; Windows:
  SetThreadExecutionState — no admin required; Linux: systemd-inhibit).
- On battery: release the assertion and let the OS sleep normally.
- Checks power state every 60 s, logs transitions, runs until Ctrl-C.

Run:  python3 keep_awake.py
"""

import logging
import platform
import subprocess
import sys
import time

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s keep_awake %(message)s")
log = logging.getLogger("keep_awake")

SYSTEM = platform.system()
CHECK_INTERVAL = 60


def on_ac_power() -> bool:
    try:
        if SYSTEM == "Darwin":
            out = subprocess.run(["pmset", "-g", "batt"],
                                 capture_output=True, text=True,
                                 timeout=10).stdout
            return "AC Power" in out
        if SYSTEM == "Windows":
            import ctypes

            class SYSTEM_POWER_STATUS(ctypes.Structure):
                _fields_ = [("ACLineStatus", ctypes.c_byte),
                            ("BatteryFlag", ctypes.c_byte),
                            ("BatteryLifePercent", ctypes.c_byte),
                            ("SystemStatusFlag", ctypes.c_byte),
                            ("BatteryLifeTime", ctypes.c_ulong),
                            ("BatteryFullLifeTime", ctypes.c_ulong)]
            status = SYSTEM_POWER_STATUS()
            if ctypes.windll.kernel32.GetSystemPowerStatus(
                    ctypes.byref(status)):
                return status.ACLineStatus == 1
            return True  # can't tell -> assume plugged in (user said 24/7 AC)
        # Linux
        try:
            with open("/sys/class/power_supply/AC/online") as f:
                return f.read().strip() == "1"
        except OSError:
            return True
    except Exception as e:  # noqa: BLE001
        log.warning("power detection failed (%s); assuming AC", e)
        return True


class Awake:
    """Platform-specific sleep inhibition, acquire/release."""

    def __init__(self):
        self.proc = None          # macOS / Linux helper process
        self.active = False

    def acquire(self):
        if self.active:
            return
        if SYSTEM == "Darwin":
            # -d display, -i idle, -m disk, -s system (AC only by design)
            self.proc = subprocess.Popen(["caffeinate", "-dims"])
        elif SYSTEM == "Windows":
            import ctypes
            ES_CONTINUOUS = 0x80000000
            ES_SYSTEM_REQUIRED = 0x00000001
            ES_DISPLAY_REQUIRED = 0x00000002
            ctypes.windll.kernel32.SetThreadExecutionState(
                ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
        else:
            try:
                self.proc = subprocess.Popen(
                    ["systemd-inhibit", "--what=sleep:idle",
                     "--why=ProbabilityCup", "sleep", "infinity"])
            except FileNotFoundError:
                log.warning("systemd-inhibit not found; cannot inhibit")
        self.active = True
        log.info("sleep inhibition ACQUIRED (%s)", SYSTEM)

    def release(self):
        if not self.active:
            return
        if self.proc:
            self.proc.terminate()
            self.proc = None
        elif SYSTEM == "Windows":
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
        self.active = False
        log.info("sleep inhibition RELEASED — system may sleep normally")

    def alive(self) -> bool:
        return self.proc is None or self.proc.poll() is None


ALWAYS_AWAKE = True  # user choice: never sleep, even on battery


def main():
    log.info("starting on %s; checking power every %ds. Ctrl-C to stop. "
             "ALWAYS_AWAKE=%s", SYSTEM, CHECK_INTERVAL, ALWAYS_AWAKE)
    awake = Awake()
    last_state = None
    try:
        while True:
            ac = on_ac_power()
            if ac != last_state:
                log.info("power source: %s%s", "AC" if ac else "BATTERY",
                         "" if ac or not ALWAYS_AWAKE
                         else " (staying awake anyway)")
                last_state = ac
            if ac or ALWAYS_AWAKE:
                if awake.active and not awake.alive():
                    log.warning("inhibitor process died; re-acquiring")
                    awake.active = False
                awake.acquire()
            else:
                awake.release()
            time.sleep(CHECK_INTERVAL)
    except KeyboardInterrupt:
        pass
    finally:
        awake.release()
        log.info("stopped")
        sys.exit(0)


if __name__ == "__main__":
    main()
