"""Limit the Omafox theme hook and its stylesheets to selected Firefox profiles."""

import configparser
import os
from pathlib import Path
import subprocess
import tempfile

from firefox_assets import omafox_path
from manage import write

STATE = Path.home() / ".local/state/anser"
PROFILES = STATE / "omafox-profiles.ini"
HOOK = Path.home() / ".config/omarchy/hooks/theme-set.d/anser-omafox"
HOOK_TEXT = "#!/bin/sh\nexec /usr/bin/python3 -BE /usr/lib/anser/firefox_theme.py\n"


def profile_list(paths, owned=()):
    entries = []
    for index, path in enumerate(sorted(paths)):
        if "\n" in path or "\r" in path:
            raise ValueError(f"Invalid Omafox profile directory: {path!r}")
        entries.append(f"[Profile{index}]\nIsRelative=0\nPath={path}\nOwned={int(path in owned)}\n")
    return "".join(entries)


def scoped(action, paths):
    # Upstream setup and remove also act on HOME's hook and palette.
    # A private HOME confines these two operations to the listed stylesheets.
    with tempfile.TemporaryDirectory() as temp:
        ini = Path(temp) / "profiles.ini"
        ini.write_text(profile_list(paths))
        current = Path.home() / ".local/state/omarchy/current"
        omafox = omafox_path(Path.home())
        hosts = Path.home() / ".mozilla/native-messaging-hosts"
        env = dict(os.environ, HOME=temp, OMAFOX_FIREFOX_PROFILES_FILE=str(ini),
                   OMAFOX_ZEN_PROFILES_FILE="/dev/null", OMAFOX_THEME_DIR=str(current / "theme"),
                   OMAFOX_THEME_NAME_FILE=str(current / "theme.name"),
                   OMAFOX_NATIVE_HOST_PATH=str(omafox / "omafox-native-host"),
                   OMAFOX_NATIVE_MANIFEST_PATH=str(hosts / "org.omarchy.omafox.json"),
                   OMAFOX_HOOK_SOURCE=str(omafox / "omafox-hook"))
        subprocess.run([omafox / "omafox", action], env=env, check=True, stdout=subprocess.DEVNULL)


def configured(path):
    markers = {"chrome/userChrome.css": "/* BEGIN OMAFOX FIREFOX CHROME */",
               "chrome/userContent.css": "/* BEGIN OMAFOX FIREFOX BLANK PAGE */",
               "user.js": "// BEGIN OMAFOX FIREFOX BLANK PAGE"}
    return (path / "chrome/omafox-blank-page.css").is_file() and all(
        (path / name).is_file() and marker in (path / name).read_text()
        for name, marker in markers.items()
    )


def reconcile(desired, apply):
    old = set()
    owned = set()
    if PROFILES.is_file():
        ini = configparser.RawConfigParser()
        ini.read(PROFILES)
        old = {ini[s]["Path"] for s in ini.sections()}
        owned = {ini[s]["Path"] for s in ini.sections() if ini.getboolean(s, "Owned", fallback=True)}
    if not desired and not old and not HOOK.exists():
        return
    if HOOK.exists() and HOOK.read_text() != HOOK_TEXT:
        raise ValueError(f"Resolve the local change in {HOOK}.")
    removed = {path for path in owned - desired if Path(path).is_dir()}
    missing = {path for path in desired if not configured(Path(path))}
    if removed or missing or desired != old or bool(desired) != HOOK.exists():
        print("Update Omafox theme integration for " + (", ".join(sorted(desired)) or "no Firefox profiles"), flush=True)
        if not apply:
            return
        if removed:
            scoped("remove", removed)
        if desired:
            # Record ownership before setup so an interrupted run can resume.
            write(PROFILES, profile_list(desired, owned | missing), 0o600)
            if missing:
                scoped("setup", missing)
            write(HOOK, HOOK_TEXT, 0o755)
            subprocess.run([HOOK], check=True)
        else:
            HOOK.unlink(missing_ok=True)
            PROFILES.unlink(missing_ok=True)


if __name__ == "__main__":
    os.execve(omafox_path(Path.home()) / "omafox", ["omafox", "sync"],
              dict(os.environ, OMAFOX_FIREFOX_PROFILES_FILE=str(PROFILES),
                   OMAFOX_ZEN_PROFILES_FILE="/dev/null"))
