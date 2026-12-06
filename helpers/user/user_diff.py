"""Describe personal preference writes before Anser applies them."""

import difflib
import json
import os
import re
import subprocess

from defaults import AWAKE_MENU, AWAKE_ON, jsonc


def change(key, before, after):
    if before == after:
        print(f"{key}: {after} (rewrite configuration)")
    else:
        print(f"{key}: {before} -> {after}")


def file_edit(path, old, new):
    before = old.splitlines(keepends=True) if old is not None else []
    after = new.splitlines(keepends=True) if new is not None else []
    source = "/dev/null" if old is None else str(path)
    target = "/dev/null" if new is None else str(path)
    for line in difflib.unified_diff(before, after, fromfile=source, tofile=target, n=0):
        print(line.rstrip("\n"))


def dictation(old, new):
    before = old.strip() if old and old.strip() else "no backend selected"
    after = new.strip() if new else "no backend selected (remove preference)"
    change("dictation.default", before, after)


def font(old, new):
    def size(text):
        values = re.findall(r"(?m)^[ \t]*font-size[ \t]*=[ \t]*(.*)$", text or "")
        return values[-1].strip() + " pt" if values else "inherited"
    change("apps.ghostty.font_size_pt", size(old), size(new))


def layout(old, new):
    def mode(text):
        if text is None:
            return "Omarchy default (no override)"
        match = re.fullmatch(r'\s*o\.workspace_mode\(\{\s*default\s*=\s*"([^"]+)"\s*\}\)\s*', text)
        return match[1] if match else "custom Lua configuration"
    change("desktop.workspace", mode(old), mode(new))


def running_option(name):
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return None
    try:
        output = subprocess.check_output(["hyprctl", "-j", "getoption", name],
                                         stderr=subprocess.DEVNULL, timeout=1)
        result = json.loads(output)
        value = result.get("bool") if isinstance(result, dict) else None
        return value if isinstance(value, bool) else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def hyprland(previous, plan):
    fields = (
        ("desktop.touchpad.natural_scroll", "natural_scroll", "input:touchpad:natural_scroll"),
        ("desktop.workspaces.dynamic", "dynamic_workspaces", "gestures:workspace_swipe_create_new"),
        ("desktop.touchpad.workspace_swipe (3-finger horizontal swipe)", "workspace_swipe", None),
    )
    reported = False
    for key, field, option in fields:
        wanted = "on" if plan[field] else "off"
        before = previous.get(field)
        if before is not None:
            if before == plan[field]:
                continue
            change(key, "on" if before else "off", wanted)
        else:
            live = running_option(option) if option else None
            if live is None:
                change(key, "current value unknown", wanted)
            elif live == plan[field]:
                print(f"{key}: {wanted} in session (make explicit)")
            else:
                change(key, "on in session" if live else "off in session", wanted)
        reported = True
    before_binding = previous.get("system_awake", False)
    if bool(before_binding) != bool(plan.get("system_awake")):
        labels = ("Omarchy idle lock", "system sleep and lid switch")
        change("Super+Ctrl+I", labels[bool(before_binding)], labels[bool(plan.get("system_awake"))])
        reported = True
    if not reported:
        print("Hyprland: rewrite managed rules with the same preference values")


def menu(old, new):
    before = jsonc(old) if old is not None else {}
    after = jsonc(new)
    def condition(entry):
        value = entry.get("when")
        if value is None:
            return "Omarchy default"
        return "hidden" if value == "false" else value

    if any(before.get(key) != after.get(key) for key in AWAKE_MENU):
        def mode(entries):
            return ("keep background work running with the lid closed"
                    if entries.get(AWAKE_ON, {}).get("action") == AWAKE_MENU[AWAKE_ON]["action"]
                    else "Omarchy idle lock and screensaver")
        change("desktop.stay_awake.mode (menu)", mode(before), mode(after))
    for name in sorted((before.keys() | after.keys()) - AWAKE_MENU.keys()):
        if before.get(name) != after.get(name):
            change(f"menu {name}", condition(before.get(name, {})), condition(after.get(name, {})))


def prompt(old, new, stock, compact):
    def style(text):
        if text is None:
            return "no personal configuration"
        for name, path in (("compact", compact), ("Omarchy default", stock)):
            if path.is_file() and text == path.read_text():
                return name
        return "custom prompt"
    change("apps.starship.compact", style(old), style(new))
