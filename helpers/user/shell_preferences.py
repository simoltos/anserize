"""Reconcile the user's workspace widget, system menu button, and app icons."""

import json
import os
from pathlib import Path
import subprocess

from files import user_file
from user_diff import change


BAR_SECTIONS = ("left", "centerBegin", "center", "centerEnd", "right", "tray")
NUMBERS = "omarchy.workspaces"
DOTS = "anser.workspaces"
SYSTEM_MENU = "anser.system-menu"
INDICATORS = "omarchy.indicators"
ANSER_INDICATORS = "anser.indicators"
ICONS_SELECTOR = Path("/usr/bin/omarchy-icons-set")


def widget_id(entry):
    return entry.get("id") if isinstance(entry, dict) else entry


def bar_preferences(home, plan, upstream, assets, apply, write):
    path = home / ".config/omarchy/shell.json"
    stock = upstream / "config/omarchy/shell.json"
    config = json.loads((path if path.is_file() else stock).read_text())
    bar = config.get("bar", {})
    layout = bar.get("layout")
    explicit_style = "workspace_style" in plan
    style = plan.get("workspace_style", "numbers")
    enabled = plan["system_menu"]
    if layout is None:
        if not (explicit_style or enabled or plan.get("system_awake")):
            return
        layout = json.loads(stock.read_text())["bar"]["layout"]
    if not isinstance(layout, dict):
        raise ValueError(f"Expected a bar layout object in {path}.")

    before = {name: layout[name] for name in BAR_SECTIONS if name in layout}
    if any(not isinstance(entries, list) for entries in before.values()):
        raise ValueError(f"Expected lists in the bar layout in {path}.")
    ids = [widget_id(entry) for entries in before.values() for entry in entries]
    old_style = "dots" if DOTS in ids else "numbers" if NUMBERS in ids else "hidden"
    old_enabled = SYSTEM_MENU in ids
    workspace_id = DOTS if style == "dots" else NUMBERS
    manage_workspaces = explicit_style or DOTS in ids
    updated = dict(before)
    workspace_added = False
    menu = None
    for section, entries in before.items():
        revised = []
        for entry in entries:
            name = widget_id(entry)
            if name in (DOTS, NUMBERS) and manage_workspaces:
                if not workspace_added:
                    replacement = dict(entry, id=workspace_id) if isinstance(entry, dict) else workspace_id
                    revised.append(replacement)
                    workspace_added = True
            elif name in (INDICATORS, ANSER_INDICATORS):
                selected = ANSER_INDICATORS if plan.get("system_awake") else INDICATORS
                revised.append(dict(entry, id=selected) if isinstance(entry, dict) else selected)
            elif name == SYSTEM_MENU:
                if menu is None:
                    menu = entry
            else:
                revised.append(entry)
        updated[section] = revised
    if explicit_style and not workspace_added:
        updated.setdefault("left", []).append({"id": workspace_id})
    if enabled:
        updated.setdefault("right", []).append(menu if menu is not None else {"id": SYSTEM_MENU})

    if plan.get("system_awake") and any(name in (INDICATORS, ANSER_INDICATORS) for name in ids):
        refreshed = install_indicators(home, upstream, assets, apply, write)
        if INDICATORS in ids:
            change("Stay Awake (bar)", "Omarchy idle lock", "keep the computer awake with the lid closed")
        elif refreshed:
            print("Stay Awake: refresh the system sleep indicator")
    elif ANSER_INDICATORS in ids:
        print("Stay Awake: restore the Omarchy idle indicator")
    new_widgets = []
    if style == "dots":
        new_widgets.append((DOTS, "bar.workspaces.style"))
    if enabled:
        new_widgets.append((SYSTEM_MENU, "bar.system_menu.enable"))
    for plugin, key in new_widgets:
        if install_widget(home, assets, plugin, apply, write):
            if (plugin == DOTS and old_style == style) or (plugin == SYSTEM_MENU and old_enabled):
                print(f"{key}: refresh bundled widget")
    if before == updated:
        return
    if old_style != style and manage_workspaces:
        change("bar.workspaces.style", old_style, style)
    elif any(ids.count(name) > 1 for name in (DOTS, NUMBERS)) and workspace_added:
        print("bar.workspaces.style: remove duplicate workspace widgets")
    if old_enabled != enabled:
        change("bar.system_menu.enable", str(old_enabled).lower(), str(enabled).lower())
    elif enabled and (ids.count(SYSTEM_MENU) > 1 or not before.get("right")
                      or widget_id(before["right"][-1]) != SYSTEM_MENU):
        print("bar.system_menu.enable: place the button at the right end")
    if apply:
        config.setdefault("bar", {})["layout"] = {**layout, **updated}
        write(user_file(path), json.dumps(config, indent=2, ensure_ascii=False) + "\n")


def install_indicators(home, upstream, assets, apply, write):
    source = upstream / "shell/plugins/bar/widgets"
    widget = (source / "Indicators.qml").read_text()
    loader = '"../indicators/" + indicatorSlot.indicatorId + ".qml"'
    if widget.count(loader) != 1:
        raise ValueError("This Omarchy version uses an unknown Stay Awake indicator layout.")
    native = json.dumps((source.parent / "indicators").as_uri() + "/")
    personal = json.dumps((assets / "shell-plugins/anser.indicators/StayAwake.qml").as_uri())
    widget = widget.replace(loader, f'indicatorSlot.indicatorId === "StayAwake" ? {personal} : '
                            f'{native} + indicatorSlot.indicatorId + ".qml"')
    manifest = json.loads((source / "Indicators.manifest.json").read_text())
    manifest.update(id=ANSER_INDICATORS, name="Anser indicators", omarchy={"clonedFrom": INDICATORS})
    target = home / ".config/omarchy/plugins" / ANSER_INDICATORS
    changed = False
    for name, content in (("Indicators.qml", widget), ("manifest.json", json.dumps(manifest, indent=2)+"\n")):
        path = target / name
        if not path.is_file() or path.read_text() != content:
            changed = True
            if apply:
                write(user_file(path), content)
    return changed


def install_widget(home, assets, plugin, apply, write):
    source = assets / "shell-plugins" / plugin
    target = home / ".config/omarchy/plugins" / plugin
    # Put the manifest last so discovery sees a complete plugin on first use.
    manifest = source / "manifest.json"
    files = sorted(path for path in source.rglob("*") if path.is_file() and path != manifest)
    changed = False
    for path in [*files, manifest]:
        data = path.read_bytes()
        destination = target / path.relative_to(source)
        if not destination.is_file() or destination.read_bytes() != data:
            changed = True
            if apply:
                write(user_file(destination), data)
    return changed


def icon_set(home, selected, upstream, apply, write):
    state = home / ".local/state/anser/icon-set"
    status = state.read_text().strip() if state.is_file() else ""
    if selected is None and not status:
        return
    if not ICONS_SELECTOR.is_file():
        # Omarchy 4.5 already uses each app's own icon.
        if selected not in (None, "original", "anser-classic"):
            raise ValueError(f"Icon set {selected} requires Omarchy's icon set selector.")
        return

    desired = selected or "papercraft"
    if desired == "anser-classic":
        source = Path("/usr/share/anser/classic-icons")
        directory = home / ".config/omarchy/icons/anser-classic"
        for icon in sorted(source.glob("*.svg")):
            target = directory / icon.name
            if not target.is_file() or target.read_bytes() != icon.read_bytes():
                if apply:
                    write(user_file(target), icon.read_bytes())
                    write(state, "pending\n", 0o600)
                status = "pending"
    command = ["/usr/bin/omarchy", "icons"]
    options = dict(cwd=home, env=dict(os.environ, OMARCHY_PATH=str(upstream)),
                   check=True, text=True, timeout=30)
    current = subprocess.run([*command, "current", "--id"], capture_output=True, **options).stdout.strip()
    if current != desired or status == "pending":
        if current == desired:
            print(f"desktop.icon_set: redraw {desired}")
        else:
            change("desktop.icon_set", current, desired)
        if apply:
            # The selector saves the name before it draws the icons. Keep a retry
            # marker if the draw fails after saving the name.
            write(state, "pending\n", 0o600)
            subprocess.run([*command, "set", desired], **options)
    if apply and selected is None:
        state.unlink(missing_ok=True)
    elif apply:
        write(state, "managed\n", 0o600)


def reconcile(home, plan, upstream, assets, apply, write):
    bar_preferences(home, plan, upstream, assets, apply, write)
    if not plan.get("system_awake"):
        directory = home / ".config/omarchy/plugins" / ANSER_INDICATORS
        files = [directory / name for name in ("manifest.json", "Indicators.qml")]
        if any(path.is_file() for path in files):
            print("Stay Awake: remove the Anser indicator files")
            if apply:
                for path in files:
                    write(path, None)
                if not any(directory.iterdir()):
                    directory.rmdir()
    icon_set(home, plan.get("icon_set"), upstream, apply, write)
