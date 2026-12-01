#!/usr/bin/python3 -BE
"""Apply the extension lists to Firefox profiles owned by the current user."""

import configparser
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys

import firefox_theme
from firefox_profiles import default_profile, ensure_profile, named_profiles
from manage import write

STATE = Path.home() / ".local/state/anser/firefox-addons.json"


def installed_ids(profile):
    database = profile / "extensions.json"
    if not database.is_file():
        return set()
    return {entry["id"] for entry in json.loads(database.read_text())["addons"]
            if entry.get("type") in ("extension", "theme") and entry.get("visible", True)
            and (entry.get("location") != "app-profile" or Path(entry["path"]).exists())}


def save(owned):
    write(STATE, json.dumps(owned, sort_keys=True, indent=2) + "\n", 0o600)


def changes(wanted, owned, installed):
    add = sorted(set(wanted) - installed)
    drop = sorted((set(owned) - set(wanted)) & installed)
    return add, drop


def reconcile_profile(path, label, wanted, owned, apply):
    previous = owned.get(str(path), {})
    installed = installed_ids(path)
    add, drop = changes(wanted, previous, installed)
    for operation, items in (("Install", add), ("Remove", drop)):
        for ident in items:
            print(f"{operation} Firefox add-on {ident} in {label} ({path})", flush=True)
    if not apply:
        return
    if add or drop:
        from firefox_session import open_profile
        with open_profile(path) as browser:
            # Firefox decides what is installed and verifies each XPI signature.
            installed = {a["id"] for a in browser.command("webExtension.moz:listExtensions")["extensions"]}
            add, drop = changes(wanted, previous, installed)
            for ident in add:
                ref, xpi = wanted[ident]
                if not xpi:
                    raise ValueError(f"Missing XPI for {ref}.")
                previous[ident] = ref
                owned[str(path)] = previous
                save(owned)
                try:
                    result = browser.command("webExtension.install",
                                             extensionData={"type": "archivePath", "path": xpi},
                                             **{"moz:permanent": True})
                except ValueError:
                    # Firefox rejected the installation. Do not claim a later manual install.
                    previous.pop(ident)
                    save(owned)
                    raise
                if result["extension"] != ident:
                    raise ValueError(f"Firefox returned a different extension ID for {ref}.")
            for ident in drop:
                browser.command("webExtension.uninstall", extension=ident)
                previous.pop(ident)
                save(owned)
    keep = {ident: ref for ident, ref in previous.items() if ident in wanted}
    if keep:
        owned[str(path)] = keep
    else:
        owned.pop(str(path), None)
    save(owned)


def apply_lists(browser, apply):
    owned = json.loads(STATE.read_text()) if STATE.exists() else {}
    names = named_profiles()
    labels = {path: name for name, paths in names.items() for path in paths}
    selected = {}
    default = browser.get("addons", [])
    if default:
        path = default_profile()
        if path is None and apply:
            ensure_profile()
            names = named_profiles()
            labels = {p: n for n, paths in names.items() for p in paths}
            path = default_profile()
        if path is None or not path.is_dir():
            print("Waiting for the default Firefox profile.", flush=True)
        else:
            path = path.resolve()
            selected[path] = set(default)
            labels.setdefault(path, "default")
    for name, refs in browser.get("profiles", {}).items():
        matches = names.get(name, set())
        if len(matches) > 1:
            raise ValueError(f"More than one Firefox profile is named {name!r}.")
        if not matches:
            print(f"Waiting for Firefox profile {name!r}.", flush=True)
        for path in matches:
            selected.setdefault(path, set()).update(refs)

    themed = set()
    assets = browser.get("addon_files", {})
    paths = set(selected) | {Path(p) for p in owned if Path(p) in labels}
    for path in sorted(paths):
        wanted = {}
        for ref in sorted(selected.get(path, set())):
            asset = assets[ref]
            ident = asset["id"] or next((i for i, old in owned.get(str(path), {}).items() if old == ref), ref)
            if ident in wanted:
                raise ValueError(f"Two add-on sources refer to {ident} in {labels[path]}.")
            wanted[ident] = (ref, asset["path"])
        reconcile_profile(path, labels[path], wanted, owned, apply)
        if "amo:omafox" in selected.get(path, set()):
            themed.add(str(path))
    firefox_theme.reconcile(themed, apply)


def reconcile(browser, apply):
    if not (browser.get("addons") or browser.get("profiles") or STATE.exists()
            or firefox_theme.PROFILES.exists()):
        return
    if apply:
        STATE.parent.mkdir(parents=True, exist_ok=True)
    if not STATE.parent.is_dir():
        apply_lists(browser, apply)
        return
    fd = os.open(STATE.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if apply else fcntl.LOCK_SH)
        apply_lists(browser, apply)
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        if sys.argv[1:] != ["provision"] or os.geteuid() == 0:
            raise ValueError("Run provision as the desktop user.")
        rules = json.loads(Path("/var/lib/anser/desktop.json").read_text())
        reconcile(rules.get("browser", {}), True)
    except (OSError, ValueError, RuntimeError, configparser.Error, subprocess.SubprocessError) as error:
        sys.exit(f"Firefox add-ons: {error}")
