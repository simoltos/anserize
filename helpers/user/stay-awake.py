#!/usr/bin/python3 -BE
"""Hold a logind sleep and lid inhibitor for the current desktop account."""

import fcntl
import math
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time

from manage import write


UNIT = "anser-stay-awake.service"
USAGE = "Usage: anser stay-awake [toggle | on [DURATION] | off | status]"


def deadline(duration):
    match = re.fullmatch(r"([0-9]+)([smhd]?)", duration)
    if not match or int(match[1]) == 0:
        raise ValueError("Use a positive duration such as 30m, 2h, or 1d.")
    seconds = int(match[1]) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[match[2]]
    end = math.ceil(time.time()) + seconds
    if end > 253402300799:  # Last second of year 9999, representable in the status display.
        raise ValueError("The duration exceeds the supported date range.")
    return end


def notify(message):
    address = os.environ["NOTIFY_SOCKET"]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.sendto(message.encode(), "\0" + address[1:] if address.startswith("@") else address)


def hold(request, active):
    # systemd verifies the HUP handler at READY. Consume reloads synchronously,
    # with the signal blocked before D-Bus can create a thread.
    reloads = {signal.SIGHUP}
    signal.signal(signal.SIGHUP, lambda *_: None)
    signal.pthread_sigmask(signal.SIG_BLOCK, reloads)
    import dbus

    bus = dbus.SystemBus()
    manager = bus.get_object("org.freedesktop.login1", "/org/freedesktop/login1", introspect=False)
    try:
        lock = manager.Inhibit("sleep:handle-lid-switch", "Anser", "Keep background work running",
                               "block", dbus_interface="org.freedesktop.login1.Manager", timeout=10)
    except dbus.DBusException as error:
        raise ValueError(f"logind could not inhibit sleep: {error.get_dbus_message()}") from error
    # logind releases both locks as soon as the holder exits, including on logout.
    with os.fdopen(lock.take(), "rb"):
        while True:
            end = int(request.read_text())
            write(active, f"{end}\n", 0o600)
            notify("READY=1")
            while True:
                if end == 0:
                    signal.sigwait(reloads)
                    break
                remaining = end - time.time()
                if remaining <= 0:
                    return
                if signal.sigtimedwait(reloads, min(remaining, 86400)) is not None:
                    break
            notify(f"RELOADING=1\nMONOTONIC_USEC={time.monotonic_ns() // 1000}")


def status(active):
    try:
        end = int(active.read_text())
    except FileNotFoundError:
        return "off"
    if not end:
        return "on (until turned off or logout)"
    return "on until " + time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(end))


def main(args):
    if args in (["-h"], ["--help"]):
        print(USAGE)
        return
    if not os.geteuid():
        raise ValueError("Run anser stay-awake as the desktop user.")
    runtime = Path(f"/run/user/{os.getuid()}")
    request = runtime / "anser-stay-awake.request"
    active = runtime / "anser-stay-awake.active"
    if args == ["_hold"] and "NOTIFY_SOCKET" in os.environ:
        hold(request, active)
        return
    if args == ["status"]:
        print(status(active))
        return
    args = args or ["toggle"]
    if args not in (["on"], ["off"], ["toggle"]) and not (len(args) == 2 and args[0] == "on"):
        raise ValueError(USAGE)
    end = deadline(args[1]) if len(args) == 2 else 0
    ctl = ["/usr/bin/systemctl", "--user"]
    with (runtime / "anser-stay-awake.lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        if args == ["off"] or (args == ["toggle"] and active.exists()):
            subprocess.run([*ctl, "stop", UNIT], check=True)
        else:
            if subprocess.run([*ctl, "is-active", "--quiet", "graphical-session.target"]).returncode:
                raise ValueError("Start a graphical session before turning on Stay Awake.")
            write(request, f"{end}\n", 0o600)
            # A timed holder can exit while the manager is delivering its reload.
            previous = active.exists()
            result = subprocess.run([*ctl, "reload-or-restart", UNIT], capture_output=True, text=True)
            if result.returncode:
                if previous and not active.exists():
                    subprocess.run([*ctl, "start", UNIT], check=True)
                else:
                    raise ValueError(result.stderr.strip() or "Cannot activate Stay Awake.")
        print(status(active))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Stay Awake: {error}")
