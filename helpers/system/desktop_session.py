"""Find the account's Hyprland displays before restarting its Omarchy shell."""

import json
import os
from pathlib import Path
import socket
import subprocess


def environments():
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    if not (runtime / "hypr").is_dir():
        return []
    env = dict(os.environ, XDG_RUNTIME_DIR=str(runtime), OMARCHY_PATH="/usr/share/omarchy",
               DBUS_SESSION_BUS_ADDRESS=f"unix:path={runtime}/bus")
    try:
        probe = subprocess.run(["hyprctl", "-j", "instances"], env=env, capture_output=True, text=True, timeout=5)
    except subprocess.TimeoutExpired:
        return []
    # Hyprland 0.57 can print only the closing bracket after the last logout.
    listing = probe.stdout.strip()
    if probe.returncode or listing in ("", "]"):
        return []
    sessions = []
    for instance in json.loads(listing):
        signature = instance["instance"]
        display = instance["wl_socket"]
        if not signature or Path(signature).name != signature or signature == "..":
            continue
        sessions.append(dict(env, HYPRLAND_INSTANCE_SIGNATURE=signature, WAYLAND_DISPLAY=display))
    return sessions


def restart_deferral(sessions):
    # Omarchy stops shells on every display and relaunches only one.
    if not sessions:
        return "no Hyprland session is available"
    if len(sessions) > 1:
        return "multiple Hyprland sessions are open"
    env = sessions[0]
    runtime = Path(env["XDG_RUNTIME_DIR"])
    display = runtime / env["WAYLAND_DISPLAY"]
    control = runtime / "hypr" / env["HYPRLAND_INSTANCE_SIGNATURE"] / ".socket.sock"
    if display.parent != runtime or not control.is_socket():
        return "the session display is unavailable"
    # A compositor that exited can leave a socket file behind.
    try:
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(1)
            connection.connect(str(display))
    except OSError:
        return "the session display is unavailable"
    try:
        lock_status = subprocess.run(["omarchy-hyprland-session-locked"], env=env, timeout=5).returncode
    except subprocess.TimeoutExpired:
        lock_status = None
    if lock_status != 1:
        return "the session is locked or its lock state is unavailable"
    return ""


def restart_for_update(args):
    sessions = environments()
    reason = restart_deferral(sessions)
    if reason:
        print(f"Omarchy will load the shell at the next login because {reason}.", flush=True)
        return
    # The release PATH contains our own omarchy-restart-shell adapter.
    subprocess.run(["/usr/bin/omarchy-restart-shell", *args], env=sessions[0], check=True)
