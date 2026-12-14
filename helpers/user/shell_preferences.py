"""Reconcile the user's workspace widget, system menu button, and app icons."""

import json
import os
from pathlib import Path
import subprocess

import desktop_session
from files import user_file
from user_diff import change


BAR_SECTIONS = ("left", "centerBegin", "center", "centerEnd", "right", "tray")
NUMBERS = "omarchy.workspaces"
DOTS = "anser.workspaces"
SYSTEM_MENU = "anser.system-menu"
DICTATION = "anser.dictation"
INDICATORS = "omarchy.indicators"
ANSER_INDICATORS = "anser.indicators"
INDICATOR_SOURCES = ("bar/indicators/PasswordlessSudo.qml", "bar/indicators/RemoteSession.qml",
                     "services/remote-session/RemoteSessionModel.js")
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
    cohere = plan.get("cohere", False)
    custom_indicators = plan.get("system_awake") or plan.get("sudo_shortcut")
    if layout is None:
        if not (explicit_style or enabled or custom_indicators or cohere):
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
    microphone_added = False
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
                selected = ANSER_INDICATORS if custom_indicators else INDICATORS
                revised.append(dict(entry, id=selected) if isinstance(entry, dict) else selected)
            elif name == DICTATION:
                if cohere and not microphone_added:
                    revised.append(entry)
                    microphone_added = True
            elif name == SYSTEM_MENU:
                if menu is None:
                    menu = entry
            else:
                revised.append(entry)
        updated[section] = revised
    if explicit_style and not workspace_added:
        updated.setdefault("left", []).append({"id": workspace_id})
    if cohere and not microphone_added:
        right = updated.setdefault("right", [])
        position = next((i + 1 for i, entry in enumerate(right) if widget_id(entry) == "omarchy.tray"), 0)
        right.insert(position, {"id": DICTATION})
    if cohere != (DICTATION in ids):
        change("Dictation microphone (bar)", "hidden" if cohere else "Cohere", "Cohere" if cohere else "hidden")
    if enabled:
        updated.setdefault("right", []).append(menu if menu is not None else {"id": SYSTEM_MENU})

    indicator_change = None
    if custom_indicators and any(name in (INDICATORS, ANSER_INDICATORS) for name in ids):
        indicator_change = install_indicators(home, upstream, assets, plan, apply, write)
        if INDICATORS in ids and plan.get("system_awake"):
            change("Stay Awake (bar)", "Omarchy idle lock", "keep the computer awake with the lid closed")
        elif INDICATORS in ids:
            change("Passwordless sudo (bar)", "Omarchy default", "open the duration chooser on hover and click")
        elif indicator_change:
            print("Refresh the personal bar indicators")
    elif ANSER_INDICATORS in ids:
        print("Restore the Omarchy bar indicators")
    new_widgets = []
    if style == "dots":
        new_widgets.append((DOTS, "bar.workspaces.style"))
    if enabled:
        new_widgets.append((SYSTEM_MENU, "bar.system_menu.enable"))
    if cohere:
        new_widgets.append((DICTATION, "dictation.default"))
    for plugin, key in new_widgets:
        if install_widget(home, assets, plugin, apply, write):
            if plugin in ids:
                print(f"{key}: refresh bundled widget")
    if before == updated:
        return indicator_change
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
    return indicator_change


def install_indicators(home, upstream, assets, plan, apply, write):
    source = upstream / "shell/plugins/bar/widgets"
    widget = (source / "Indicators.qml").read_text()
    loader = '"../indicators/" + indicatorSlot.indicatorId + ".qml"'
    if widget.count(loader) != 1:
        raise ValueError("This Omarchy version uses an unknown indicator layout.")
    native_dir = source.parent / "indicators"
    native = json.dumps(native_dir.as_uri() + "/")
    # Local widgets use public commands and state instead of the native bar's service objects.
    overrides = {"Dnd": "Dnd.qml", "NightLight": "NightLight.qml", "RemoteSession": "RemoteSession.qml",
                 "StayAwake": "StayAwake.qml" if plan.get("system_awake") else "Idle.qml"}
    if plan.get("sudo_shortcut"):
        overrides["PasswordlessSudo"] = "SudoShortcut.qml"
    path = home / ".config/omarchy/plugins" / ANSER_INDICATORS / "Indicators.qml"
    had_shortcut = path.is_file() and '"SudoShortcut.qml"' in path.read_text()
    if had_shortcut != ("PasswordlessSudo" in overrides):
        change("bar.passwordless_sudo.shortcut", "duration chooser" if had_shortcut else "Omarchy default",
               "duration chooser" if "PasswordlessSudo" in overrides else "Omarchy default")
    widget = widget.replace(loader, f'({json.dumps(overrides)})[indicatorSlot.indicatorId] || '
                            f'{native} + indicatorSlot.indicatorId + ".qml"')
    manifest = json.loads((source / "Indicators.manifest.json").read_text())
    manifest.update(id=ANSER_INDICATORS, name="Anser indicators", omarchy={"clonedFrom": INDICATORS})
    generated = {"Indicators.qml": widget.encode(), "manifest.json": (json.dumps(manifest, indent=2) + "\n").encode()}
    for relative in INDICATOR_SOURCES:
        path = upstream / "shell/plugins" / relative
        generated["native/" + path.name] = path.read_bytes()
    return install_widget(home, assets, ANSER_INDICATORS, apply, write, generated)


def install_widget(home, assets, plugin, apply, write, generated=None):
    source = assets / "shell-plugins" / plugin
    target = home / ".config/omarchy/plugins" / plugin
    # Put the manifest last so discovery sees a complete plugin on first use.
    files = {path.relative_to(source).as_posix(): path.read_bytes()
             for path in sorted(source.rglob("*")) if path.is_file()}
    files.update(generated or {})
    changed = False
    # Dependencies first, then the entry point, then the discovery manifest.
    entry = json.loads(files["manifest.json"])["entryPoints"]["barWidget"]
    for name in sorted(files, key=lambda n: (n == "manifest.json", n == entry, "/" not in n, n)):
        data = files[name]
        destination = target / name
        if not destination.is_file() or destination.read_bytes() != data:
            changed = True
            if apply:
                write(user_file(destination), data)
    return changed


def load_indicators(home, upstream, changed, apply):
    # A plugin rescan still uses Qt's compiled copies until this shell exits.
    # Compare against the running instance, so a failed or deferred restart
    # is retried and a fresh login never needs another restart.
    directory = home / ".config/omarchy/plugins" / ANSER_INDICATORS
    newest = max((path.stat().st_mtime_ns for path in directory.rglob("*")
                  if path.is_file() and path.suffix in (".qml", ".js", ".json")), default=0)
    sessions = desktop_session.environments()
    for session in sessions:
        result = subprocess.run(["qs", "list", "--json", "--path", upstream / "shell"],
                                env=session, check=True, capture_output=True, timeout=5)
        # qs prints this message even with --json when the shell is not running.
        if result.stdout.startswith(b"No running instances"):
            continue
        runtime = Path(session["XDG_RUNTIME_DIR"]) / "quickshell/by-pid"
        for instance in json.loads(result.stdout):
            try:
                started = (runtime / str(instance["pid"]) / "ipc.sock").stat().st_ctime_ns
            except FileNotFoundError:
                continue
            if changed or started < newest:
                break
        else:
            continue
        reason = desktop_session.restart_deferral(sessions)
        if reason:
            print(f"The updated bar indicators will load at the next login or safe reapply because {reason}.")
        else:
            print(f"{'Restart' if apply else 'Would restart'} the Omarchy shell to load the updated bar indicators",
                  flush=True)
            if apply:
                subprocess.run(["/usr/bin/omarchy-restart-shell"], env=session, check=True)
        return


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


def remove_widget(home, assets, plugin, apply, write):
    directory = home / ".config/omarchy/plugins" / plugin
    if not directory.is_dir():
        return
    source = assets / "shell-plugins" / plugin
    files = [directory / p.relative_to(source) for p in source.rglob("*") if p.is_file()]
    if plugin == ANSER_INDICATORS:
        files.extend(directory / name for name in ("manifest.json", "Indicators.qml"))
        files.extend(directory / "native" / Path(name).name for name in INDICATOR_SOURCES)
    if not any(path.is_file() for path in files):
        return
    print("Remove the personal bar indicator files" if plugin == ANSER_INDICATORS
          else "Remove the Cohere microphone widget")
    if apply:
        for path in files:
            write(path, None)
        for child in (directory / "i18n", directory / "native", directory):
            if child.is_dir() and not child.is_symlink() and not any(child.iterdir()):
                child.rmdir()


def reconcile(home, plan, upstream, assets, apply, write):
    if plan.get("sudo_shortcut"):
        sudo = upstream / "shell/plugins/bar/indicators/PasswordlessSudo.qml"
        # Omarchy 4.5 already handles the inactive click in the original widget.
        if "revealWhenInactive: false" not in sudo.read_text():
            plan = dict(plan, sudo_shortcut=False)
    indicator_change = bar_preferences(home, plan, upstream, assets, apply, write)
    if indicator_change is not None:
        load_indicators(home, upstream, indicator_change, apply)
    if not plan.get("cohere"):
        remove_widget(home, assets, DICTATION, apply, write)
    if not (plan.get("system_awake") or plan.get("sudo_shortcut")):
        remove_widget(home, assets, ANSER_INDICATORS, apply, write)
    icon_set(home, plan.get("icon_set"), upstream, apply, write)
