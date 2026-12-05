"""Apply Anser's artwork and display names to the installed desktop."""

# Parts based on Anser's original branding helper.
# MIT License
#
# Copyright (c) Simone Laricchiuta
# Copyright (c) David Heinemeier Hansson
# Copyright (c) 2026 Anton Hvornum
#
# Permission is hereby granted, free of charge, to any person obtaining
# a copy of this software and associated documentation files (the
# "Software"), to deal in the Software without restriction, including
# without limitation the rights to use, copy, modify, merge, publish,
# distribute, sublicense, and/or sell copies of the Software, and to
# permit persons to whom the Software is furnished to do so, subject to
# the following conditions:
#
# The above copyright notice and this permission notice shall be
# included in all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
# EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
# MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
# NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE
# LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
# OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION
# WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path

WELCOME = ("firstRun.agentBody", "firstRun.keybindingsBody")


def stock_asset(assets, data):
    return assets / "stock" / hashlib.sha256(data).hexdigest()


def existing_file(path):
    return path.is_file() and not path.is_symlink()


def prepare_assets(upstream, assets, write):
    welcome = assets / "welcome.json"
    if welcome.is_file():
        return False
    default = upstream / "default"
    plymouth = default / "plymouth"
    logo = assets / "logo.png"
    stock = plymouth / "logo.png"
    if stock.is_file():
        write(stock_asset(assets, stock.read_bytes()), logo.read_bytes())
    write(
        stock_asset(assets, (upstream / "logo.txt").read_bytes()),
        (assets / "logo.txt").read_bytes(),
    )

    def alpha(path):
        return subprocess.check_output(
            ["magick", path, "-alpha", "extract", "-depth", "8", "gray:-"]
        )

    if stock.is_file() and Path("/usr/bin/omarchy-plymouth-preview").is_file():
        shape = alpha(stock)
        preview = Path("/usr/bin/omarchy-plymouth-preview").read_text()
        preview = preview.replace('\nimv -f "$output_path"\n', "\n")
        env = {**os.environ, "OMARCHY_PATH": str(upstream), "MAGICK_THREAD_LIMIT": "1"}
        with tempfile.TemporaryDirectory() as work:
            output = Path(work) / "preview.png"
            for folder in [plymouth, *sorted((upstream / "themes").glob("*/"))]:
                if folder == plymouth:
                    replacement = logo
                    background, foreground = "#1a1b26", "#c0caf5"
                else:
                    original = folder / "unlock.png"
                    if not existing_file(original) or alpha(original) != shape:
                        continue
                    colors = tomllib.loads((folder / "colors.toml").read_text())
                    background, foreground = colors["background"], colors["foreground"]
                    replacement = stock_asset(assets, original.read_bytes())
                    data = subprocess.check_output(
                        [
                            "magick",
                            logo,
                            "-channel",
                            "RGB",
                            "-fill",
                            colors["accent"],
                            "-colorize",
                            "100",
                            "+channel",
                            "-strip",
                            "PNG32:-",
                        ],
                        env=env,
                    )
                    write(replacement, data)
                original_preview = folder / "preview-unlock.png"
                if existing_file(original_preview):
                    subprocess.run(
                        ["bash", "-s", "--", background, foreground, replacement, output],
                        input=preview,
                        text=True,
                        env=env,
                        check=True,
                    )
                    write(
                        stock_asset(assets, original_preview.read_bytes()),
                        output.read_bytes(),
                    )

    messages = {}
    for path in (default / "i18n").glob("*/cli.json"):
        entries = json.loads(path.read_text())
        for key in WELCOME:
            message = entries.get(key, "")
            if "Omarchy" in message:
                messages[message] = message.replace("Omarchy", "Anser")
    write(welcome, json.dumps(messages, ensure_ascii=False, indent=2) + "\n")
    return True


def replace_stock_art(path, assets, write):
    if not existing_file(path):
        return False
    replacement = stock_asset(assets, path.read_bytes())
    return replacement.is_file() and write(path, replacement.read_bytes())


def set_branding(upstream, local, write):
    assets = local / "branding"
    default = upstream / "default"
    changed = prepare_assets(upstream, assets, write)
    for source, active, name in (
        (
            upstream / "logo.txt",
            Path("/etc/skel/.config/omarchy/branding/screensaver.txt"),
            "logo.txt",
        ),
        (
            default / "plymouth/logo.png",
            Path("/usr/share/plymouth/themes/omarchy/logo.png"),
            "logo.png",
        ),
        (
            default / "sddm/omarchy/logo.png",
            Path("/usr/share/sddm/themes/omarchy/logo.png"),
            "logo.png",
        ),
    ):
        if existing_file(source):
            replacement = (assets / name).read_bytes()
            if existing_file(active) and active.read_bytes() == source.read_bytes():
                changed |= write(active, replacement)
            changed |= write(source, replacement)
        changed |= replace_stock_art(active, assets, write)

    for art in (
        default / "plymouth/preview-unlock.png",
        Path("/usr/share/plymouth/themes/omarchy/preview-unlock.png"),
        *(upstream / "themes").glob("*/unlock.png"),
        *(upstream / "themes").glob("*/preview-unlock.png"),
    ):
        changed |= replace_stock_art(art, assets, write)

    def edit(path, replacements):
        nonlocal changed
        if existing_file(path):
            text = path.read_text()
            for old, new in replacements:
                text = text.replace(old, new)
            changed |= write(path, text)

    for path in (Path("/etc/os-release"), upstream / "etc-overrides/os-release"):
        edit(path, [('NAME="Omarchy"', 'NAME="Anser"')])
    for path in (Path("/etc/issue"), Path("/usr/share/factory/etc/issue")):
        edit(path, [(r"\S{PRETTY_NAME} \r (\l)", r"\S{PRETTY_NAME} (\l)")])
    for path in (
        default / "wayland-sessions/omarchy.desktop",
        Path("/usr/local/share/wayland-sessions/omarchy.desktop"),
    ):
        edit(path, [("Name=Omarchy", "Name=Anser")])
    for path in (
        default / "sddm/omarchy/metadata.desktop",
        Path("/usr/share/sddm/themes/omarchy/metadata.desktop"),
        default / "plymouth/omarchy.plymouth",
        Path("/usr/share/plymouth/themes/omarchy/omarchy.plymouth"),
    ):
        edit(
            path,
            [
                ("Name=Omarchy", "Name=Anser"),
                ("Description=Omarchy", "Description=Anser"),
            ],
        )
    edit(default / "limine/limine.conf", [("Omarchy Bootloader", "Anser Bootloader")])
    edit(Path("/etc/fastfetch/config.jsonc"), [("Omarchy $version", "Anser $version")])
    edit(default / "hypr/bindings/utilities.lua", [('"Omarchy menu"', '"Anser menu"')])
    menu = default / "omarchy/omarchy-menu.jsonc"
    text = re.sub(
        r'(?m)^([ \t]*"update\.omarchy"[^\n]*?"label"\s*:\s*)"Omarchy"',
        r'\1"Anser"',
        menu.read_text(),
    )
    changed |= write(menu, text)
    edit(
        upstream / "shell/plugins/agents/Panel.qml",
        [("my Omarchy desktop", "my Anser desktop")],
    )
    edit(
        Path("/usr/bin/omarchy-launch-floating-terminal-with-presentation"),
        [("--title=Omarchy", "--title=Anser")],
    )
    edit(
        Path("/usr/bin/omarchy-menu-keybindings"),
        [("/Omarchy menu/", "/(Anser|Omarchy) menu/")],
    )

    for catalog in (default / "i18n").glob("*/*.json"):
        if catalog.name not in ("cli.json", "keybindings.json", "menu.json"):
            continue
        data = json.loads(catalog.read_text())
        if catalog.name == "cli.json":
            keys = (
                *WELCOME,
                "migrate.pending",
                "reset.noSnapshotWhy",
                "reset.reinstallHint",
            )
        elif catalog.name == "keybindings.json":
            keys = ("Omarchy menu",)
        else:
            keys = ("update.omarchy",)
        modified = False
        for key in keys:
            value = data.get(key, "")
            if "Omarchy" in value:
                data[key] = value.replace("Omarchy Quattro", "Anser").replace(
                    "Omarchy", "Anser"
                )
                modified = True
        if (
            catalog.name == "keybindings.json"
            and "Omarchy menu" in data
            and "Anser menu" not in data
        ):
            data["Anser menu"] = data["Omarchy menu"]
            modified = True
        if modified:
            changed |= write(
                catalog, json.dumps(data, ensure_ascii=False, indent=2) + "\n"
            )

    splash = default / "splash/ui/Logo.qml"
    if splash.is_file():
        # The initramfs copies QML, but no external art. Embed the same logo
        # for the greeter and for the early LUKS passphrase screen.
        png = base64.b64encode((assets / "logo.png").read_bytes()).decode()
        qml = ('import QtQuick\nItem {\n  property color color\n  width: 810; height: 190\n'
               '  Image { anchors.fill: parent; fillMode: Image.PreserveAspectFit; '
               'source: "data:image/png;base64,' + png + '" }\n}\n')
        pending = assets / "splash-rebuild"
        if splash.read_text() != qml:
            if os.path.ismount("/boot"):
                pending.touch()
            changed |= write(splash, qml)
        if pending.exists() and os.path.ismount("/boot") and not Path("/var/lib/pacman/db.lck").exists():
            command = ["/usr/bin/limine-mkinitcpio"] if Path("/boot/limine.conf").exists() else ["mkinitcpio", "-P"]
            subprocess.run(command, check=True)
            pending.unlink()

    shell = Path("/usr/bin/omarchy-launch-shell")
    text = shell.read_text()
    command = "/usr/bin/python3 -B /usr/lib/anser/manage.py brand-user\n"
    if command not in text:
        anchor = "\n# Quickshell only logs"
        if anchor not in text:
            raise ValueError("Cannot find the Omarchy shell startup.")
        changed |= write(shell, text.replace(anchor, "\n" + command + anchor, 1))
    return changed


def brand_home(assets, home, write):
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    state = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state")
    replace_stock_art(config / "omarchy/branding/screensaver.txt", assets, write)
    messages = json.loads((assets / "welcome.json").read_text())
    for filename in ("live.json", "history.json"):
        path = state / "omarchy/notifications" / filename
        if not existing_file(path):
            continue
        try:
            records = json.loads(path.read_text())
        except (ValueError, UnicodeError):
            continue
        if not isinstance(records, list):
            continue
        changed = False
        for record in records:
            if not isinstance(record, dict) or record.get("app") != "omarchy-action":
                continue
            for key in ("body", "rawBody"):
                value = record.get(key)
                if isinstance(value, str) and value in messages:
                    record[key] = messages[value]
                    changed = True
        if changed:
            write(path, json.dumps(records, ensure_ascii=False, indent=2) + "\n")
