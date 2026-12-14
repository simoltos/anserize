#!/usr/bin/python3 -BE
"""Configure and control the account's on-demand Cohere recorder."""

import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from manage import write
from user_diff import change


UNIT = "anser-dictation.service"
ADAPTER = Path("/usr/lib/anser/dictation.py")
SETTINGS = Path(".local/state/anser/dictation.json")
LANGUAGES = ("auto", "ar", "de", "el", "en", "es", "fr", "it", "ja", "ko", "nl", "pl", "pt", "vi", "zh")


def configuration(home, plan, apply):
    if plan.get("default") != "cohere-asr":
        return None

    def expand(path):
        return home / path[2:] if path.startswith("~/") else Path(path)

    executable = expand(plan["executable"])
    model = expand(plan["model"])
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ValueError(f"Cannot execute the Cohere recorder: {executable}")
    for filename in ("model.safetensors", "tokenizer.json"):
        path = model / filename
        if not path.is_file() or not os.access(path, os.R_OK) or not path.stat().st_size:
            raise ValueError(f"Missing or unreadable Cohere model file: {path}")
    if apply:
        result = subprocess.run([executable, "--list-languages"], capture_output=True, text=True, timeout=10)
        codes = re.findall(r"\(([a-z]{2})\)", result.stdout)
        if result.returncode or not codes or plan["language"] not in ["auto", *codes]:
            raise ValueError(f"Cannot verify dictation language {plan['language']} with {executable}")
        help_text = subprocess.run([executable, "--help"], capture_output=True, text=True, timeout=10, check=True)
        if "--type" not in help_text.stdout or (plan["stream"] and "--stream" not in help_text.stdout):
            raise ValueError(f"Rebuild {executable} with support for Wayland typing and streaming.")
    return {"executable": str(executable), "model": str(model),
            "language": plan["language"], "stream": plan["stream"]}


def reconcile(home, plan, apply):
    settings = home / SETTINGS
    desired = configuration(home, plan, apply)
    if desired is None and not settings.exists():
        return False
    previous = json.loads(settings.read_text()) if settings.exists() else {}
    # Hyprland checks for the backend executable; omarchy-dictation dispatches
    # to its adapter. Only manage links whose targets Anser can identify.
    commands = home / ".local/bin"
    links = [
        (commands / "omarchy-dictation-cohere-asr", str(ADAPTER), str(ADAPTER) if desired else None),
        (commands / "cohere-asr", previous.get("executable"), desired["executable"] if desired else None),
    ]
    edits = {}
    for path, old, target in links:
        current = os.readlink(path) if path.is_symlink() else None
        if current == target and (current is not None or not path.exists()):
            continue
        if (current is not None and current != old) or (current is None and path.exists()):
            if desired:
                raise ValueError(f"An existing command occupies {path}.")
            continue
        edits[path] = target
    if previous == desired and not edits:
        return False
    if desired:
        for key, value in desired.items():
            if previous.get(key) != value:
                prefix = "dictation.cohere_asr" if key in ("model", "executable") else "dictation"
                change(f"{prefix}.{key}", json.dumps(previous.get(key, "unset")), json.dumps(value))
        if edits:
            print("Connect Cohere to Omarchy dictation")
    else:
        print("Remove the personal Cohere dictation adapter")
    if not apply:
        return True
    if not desired:
        runtime = Path(f"/run/user/{os.getuid()}")
        if (runtime / "bus").is_socket():
            control("stop", previous)
    if desired:
        commands.mkdir(exist_ok=True, parents=True)
    for path, target in edits.items():
        if target is None:
            path.unlink()
        elif not path.is_symlink():
            path.symlink_to(target)
        else:
            with tempfile.TemporaryDirectory(dir=commands) as tmp:
                link = Path(tmp) / path.name
                link.symlink_to(target)
                link.replace(path)
    write(settings, json.dumps(desired) + "\n" if desired else None, 0o600)
    return True


def control(action, settings):
    runtime = Path(f"/run/user/{os.getuid()}")
    env = dict(os.environ, XDG_RUNTIME_DIR=str(runtime), DBUS_SESSION_BUS_ADDRESS=f"unix:path={runtime}/bus")
    ctl = ["/usr/bin/systemctl", "--user"]
    active = subprocess.run([*ctl, "is-active", "--quiet", UNIT], env=env, check=False).returncode == 0
    if action == "stop" or (active and action == "toggle"):
        if active:
            # SIGINT closes the microphone and lets Cohere deliver the final words.
            subprocess.run([*ctl, "stop", UNIT], env=env, check=True)
        return
    if active:
        return
    argv = [settings["executable"], "-d", settings["model"], "--language", settings["language"], "--type"]
    if settings["stream"]:
        argv.append("--stream")
    marker = runtime / "anser-dictation.active"
    # The Omarchy dispatcher holds a lock until this command returns. Run just
    # the recorder as a transient service, so the next keypress can stop it.
    command = ["/usr/bin/systemd-run", "--user", "--quiet", "--collect", "--unit=" + UNIT,
               "--service-type=exec", "--expand-environment=no", "--property=PartOf=graphical-session.target",
               "--property=KillSignal=SIGINT", "--property=TimeoutStopSec=60",
               f"--property=ExecStartPost=/usr/bin/touch {marker}",
               f"--property=ExecStopPost=-/usr/bin/unlink {marker}"]
    for key in ("WAYLAND_DISPLAY", "PIPEWIRE_RUNTIME_DIR", "PIPEWIRE_REMOTE"):
        if key in env:
            command.append(f"--setenv={key}={env[key]}")
    subprocess.run([*command, "--", *argv], env=env, check=True)


def main(args):
    if os.geteuid() == 0:
        raise ValueError("Run dictation as the desktop user.")
    path = Path.home() / SETTINGS
    if len(args) == 1 and args[0] in ("start", "stop", "toggle"):
        # Omarchy serializes these commands. A long mise update may hold the
        # profile lock and must never prevent stopping the microphone.
        control(args[0], json.loads(path.read_text()))
        return
    if len(args) != 2 or args[0] != "language" or args[1] not in LANGUAGES:
        raise ValueError("Use start, stop, toggle or language CODE.")
    with (path.parent / "user-profile.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        settings = json.loads(path.read_text())
        settings["language"] = args[1]
        write(path, json.dumps(settings) + "\n", 0o600)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, KeyError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Dictation: {error}")
