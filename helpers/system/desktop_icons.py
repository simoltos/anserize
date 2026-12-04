"""Reconcile desktop icon preferences in the desktop user's shell configuration."""

import fcntl
import json
import os
from pathlib import Path
import subprocess
import time

if __package__:
    from .files import user_file
else:
    from files import user_file


PLUGIN = "omarchy.desktop-icons"
DEFAULTS = Path("/usr/share/omarchy/config/omarchy/shell.json")
GENERATION = Path("/run/anser-desktop-icons-generation")
FIELDS = {"enable": "disabledPlugins", "size": "iconSize", "spacing": "spacing"}


def current(config, field):
    if field == "enable":
        disabled = config.get("disabledPlugins", [])
        if not isinstance(disabled, list):
            raise ValueError("Expected disabledPlugins to be a list in shell.json.")
        return {"value": PLUGIN not in disabled}
    styles = config.get("desktopIcons", {})
    if not isinstance(styles, dict):
        raise ValueError("Expected desktopIcons to be an object in shell.json.")
    key = FIELDS[field]
    return {"value": styles[key]} if key in styles else {}


def set_field(config, field, target):
    if field == "enable":
        disabled = config.setdefault("disabledPlugins", [])
        if target["value"]:
            disabled[:] = [item for item in disabled if item != PLUGIN]
        elif PLUGIN not in disabled:
            disabled.append(PLUGIN)
    else:
        styles = config.setdefault("desktopIcons", {})
        key = FIELDS[field]
        if "value" in target:
            styles[key] = target["value"]
        else:
            styles.pop(key, None)


def preferences(policy, home, state, apply, write, declarative=False):
    path = user_file(home / ".config/omarchy/shell.json")
    source = path if path.is_file() else DEFAULTS
    config = json.loads(source.read_text())
    if declarative:
        defaults = json.loads(DEFAULTS.read_text())
        changed = False
        for field in FIELDS:
            target = {"value": policy[field]} if field in policy else current(defaults, field)
            previous = current(config, field)
            if previous != target:
                before = json.dumps(previous["value"]) if previous else "inherited"
                after = json.dumps(target["value"]) if target else "inherited"
                print(f"desktop.icons.{field}: {before} -> {after}", flush=True)
                set_field(config, field, target)
                changed = True
        if apply:
            if changed:
                write(path, json.dumps(config, indent=2, ensure_ascii=False) + "\n")
            state.unlink(missing_ok=True)
        return changed
    saved = json.loads(state.read_text()) if state.is_file() else {}
    owners = dict(saved.get("fields", {}))
    pending = dict(owners)
    created = set(saved.get("sections", []))
    new_file = saved.get("newFile", not path.exists())
    changed = False
    for field in FIELDS:
        if field not in policy and field not in owners:
            continue
        old = current(config, field)
        if field in policy:
            wanted = {"value": policy[field]}
            if old == wanted:
                continue
            print(f"{'Set' if apply else 'Would set'} desktop.icons.{field} for {home.name}", flush=True)
            original = owners.get(field, {}).get("original", old)
            pending[field] = owners[field] = {"original": original, "managed": wanted}
        else:
            owner = owners.pop(field)
            print(f"{'Release' if apply else 'Would release'} desktop.icons.{field} for {home.name}", flush=True)
            if not path.is_file() or old != owner["managed"]:
                continue
            wanted = owner["original"]
        group = "disabledPlugins" if field == "enable" else "desktopIcons"
        if group not in config:
            created.add(group)
        set_field(config, field, wanted)
        changed = True
    if not apply:
        return changed

    def record(fields, sections):
        return json.dumps({"fields": fields, "sections": sorted(sections), "newFile": new_file},
                          sort_keys=True) + "\n"

    if changed:
        # Keep the original values until the shell configuration is safely on disk.
        write(state, record(pending, created), 0o600)
        for group in created.copy():
            if not config.get(group):
                config.pop(group, None)
                created.remove(group)
        if not owners and new_file and config == json.loads(DEFAULTS.read_text()):
            path.unlink(missing_ok=True)
        else:
            write(path, json.dumps(config, indent=2, ensure_ascii=False) + "\n")
    if owners:
        write(state, record(owners, created), 0o600)
    else:
        state.unlink(missing_ok=True)
    return changed


def mark_provider_change(write):
    if not os.path.ismount("/mnt/anserize-input"):
        write(GENERATION, f"{time.time_ns()}\n", 0o644)


def refresh_sessions(config_changed, apply):
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    if not (runtime / "hypr").is_dir():
        return
    generation = GENERATION.read_text().strip() if GENERATION.is_file() else ""
    if not config_changed and not generation:
        return
    env = dict(os.environ, XDG_RUNTIME_DIR=str(runtime), OMARCHY_PATH="/usr/share/omarchy",
               DBUS_SESSION_BUS_ADDRESS=f"unix:path={runtime}/bus")
    probe = subprocess.run(["hyprctl", "-j", "instances"], env=env, capture_output=True, text=True)
    if probe.returncode:
        return
    instances = json.loads(probe.stdout or "[]")
    for instance in instances:
        signature = instance["instance"]
        if Path(signature).name != signature or not signature:
            continue
        directory = runtime / "hypr" / signature
        socket = directory / ".socket.sock"
        session = dict(env, HYPRLAND_INSTANCE_SIGNATURE=signature, WAYLAND_DISPLAY=instance["wl_socket"])
        # Older helpers marked generations after rescanning manifests. That
        # did not replace QML already loaded by the background plugin.
        seen = directory / "anser-desktop-icons-restarted-generation"
        # Sessions created after the provider changed already loaded the installed files.
        reload_provider = bool(generation and socket.is_socket() and
                               socket.stat().st_ctime_ns <= int(generation) and
                               (not seen.is_file() or seen.read_text() != generation))
        if not (config_changed or reload_provider):
            continue
        ping = subprocess.run(["omarchy-shell", "shell", "ping"], env=session, capture_output=True)
        if ping.returncode:
            continue
        if reload_provider:
            # The stock restart command stops shells on every display. Only
            # use it when the one session it can relaunch is safely unlocked.
            if len(instances) > 1:
                reason = "multiple Hyprland sessions are open"
            elif subprocess.run(["omarchy-hyprland-session-locked"], env=session).returncode != 1:
                reason = "the session is locked or its lock state is unavailable"
            else:
                reason = ""
            if reason:
                print(f"Defer desktop icon shell restart on {instance['wl_socket']}: {reason}. "
                      "The new provider will load at the next login or safe reapply.", flush=True)
            else:
                print(f"{'Restart' if apply else 'Would restart'} the Omarchy shell on {instance['wl_socket']} "
                      "to load the desktop icon provider", flush=True)
                if apply:
                    subprocess.run(["hyprctl", "reload"], env=session, check=True, stdout=subprocess.DEVNULL)
                    subprocess.run(["omarchy-restart-shell"], env=session, check=True)
                    if directory.is_dir():
                        seen.write_text(generation)
                continue
        if config_changed:
            print(f"{'Refresh' if apply else 'Would refresh'} desktop icon settings on {instance['wl_socket']}", flush=True)
            if apply:
                subprocess.run(["omarchy-shell", "shell", "reloadConfig"], env=session,
                               check=True, stdout=subprocess.DEVNULL)


def reconcile_user(policy, home, apply, write, declarative=False):
    state = home / ".local/state/anser/desktop-icons.json"
    changed = False
    if declarative or policy or state.is_file():
        if apply:
            if not os.geteuid():
                raise ValueError("Apply desktop icon settings as the desktop user.")
            state.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            lock = os.open(state.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX)
                changed = preferences(policy, home, state, True, write, declarative)
            finally:
                os.close(lock)
        else:
            changed = preferences(policy, home, state, False, write, declarative)
    refresh_sessions(changed, apply)
