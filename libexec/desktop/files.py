"""Set file associations and route Omarchy file actions to Folio."""

import re
import subprocess
from pathlib import Path


def set_entries(text, section, values, *, keep_choices=False):
    """Set keys in one INI section and preserve comments and other sections."""
    lines = text.splitlines()
    header = f"[{section}]"
    if header not in lines:
        lines.extend(["", header] if lines else [header])
    start = lines.index(header) + 1
    end = next(
        (i for i in range(start, len(lines)) if lines[i].startswith("[")), len(lines)
    )
    pending = dict(values)
    for i in range(start, end):
        key, sep, old = lines[i].partition("=")
        if sep and key.strip() in pending:
            new = pending.pop(key.strip())
            if not keep_choices or old.strip() in ("", "gtk", "hyprland"):
                lines[i] = key + "=" + new
    lines[end:end] = [f"{key}={value}" for key, value in pending.items()]
    return "\n".join(lines) + "\n"


def file_defaults(path, settings, write):
    defaults = {}
    if "manager" in settings:
        defaults["inode/directory"] = settings["manager"]
    if "reader" in settings:
        defaults.update(
            dict.fromkeys(
                ("application/pdf", "application/epub+zip"), settings["reader"]
            )
        )
    if not defaults:
        return False
    text = path.read_text() if path.is_file() else ""
    return write(path, set_entries(text, "Default Applications", defaults))


def file_portal(path, upstream, write):
    template = upstream / "config/xdg-desktop-portal/hyprland-portals.conf"
    text = path.read_text() if path.is_file() else template.read_text()
    settings = {"org.freedesktop.impl.portal.FileChooser": "folio"}
    return write(path, set_entries(text, "preferred", settings, keep_choices=True))


def file_manager(settings, upstream, write):
    changed = False
    if "reader" in settings:
        path = Path("/usr/share/applications") / settings["reader"]
        # The stable package omits the file argument from its desktop entry.
        text = re.sub(r"(?m)^Exec=readest[ \t]*$", "Exec=readest %F", path.read_text())
        # Keep the existing text and Markdown handlers on a fresh desktop.
        text = re.sub(
            r"(?m)^MimeType=(.*)$",
            lambda m: (
                "MimeType="
                + ";".join(
                    t
                    for t in m[1].split(";")
                    if t not in ("text/plain", "text/markdown")
                )
            ),
            text,
        )
        if write(path, text):
            subprocess.run(["update-desktop-database", str(path.parent)], check=True)
            changed = True
    if "manager" not in settings:
        return changed

    template = upstream / "config/xdg-desktop-portal/hyprland-portals.conf"
    changed |= file_portal(template, upstream, write)
    changed |= file_portal(
        Path("/etc/xdg/xdg-desktop-portal/hyprland-portals.conf"), upstream, write
    )
    # Keep the existing Omarchy routes for personal bindings and scripts.
    replacements = {
        Path("/usr/bin/omarchy-launch-nautilus"): ("nautilus --new-window", "folio"),
        Path("/usr/bin/omarchy-launch-nautilus-cwd"): (
            "nautilus --new-window",
            "folio",
        ),
        Path("/usr/bin/omarchy-theme-bg-install"): ('nautilus "$', 'folio "$'),
        Path("/usr/bin/omarchy-install-gaming-retroarch"): (
            'setsid nautilus "$',
            'setsid folio "$',
        ),
        Path("/usr/bin/omarchy-install-service-dropbox"): (
            " python-gpgme nautilus-dropbox",
            " python-gpgme",
        ),
        Path("/usr/bin/omarchy-remove-service-dropbox"): (
            " python-gpgme nautilus-dropbox",
            " python-gpgme",
        ),
        upstream / "shell/plugins/panels/dropbox/Service.qml": (
            '"nautilus", "--select",',
            '"folio",',
        ),
        upstream / "default/hypr/windows.lua": (r"org\\.gnome\\.Nautilus", "folio"),
        upstream / "default/hypr/toggles/window-glassy.lua": (
            r"org\\.gnome\\.Nautilus",
            "folio",
        ),
    }
    for path, (old, new) in replacements.items():
        if path.is_file():
            changed |= write(path, path.read_text().replace(old, new))
    rules = upstream / "default/hypr/apps/system.lua"
    text = rules.read_text()
    chooser = 'o.window("folio-chooser", { tag = "+floating-window" })'
    if chooser not in text:
        changed |= write(rules, text.rstrip() + "\n" + chooser + "\n")
    return changed
