"""Set file associations and route Omarchy file actions to Folio."""

import os
import re
import subprocess
from pathlib import Path


def user_file(path):
    """Keep links to personal dotfiles. Replace a link to a system template locally."""
    target = path.resolve()
    if path.is_symlink() and (not target.is_file() or target.stat().st_uid != os.geteuid()
                              or not os.access(target.parent, os.W_OK)):
        return path
    return target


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
    entries = []
    for line in lines[start:end]:
        key, sep, old = line.partition("=")
        if not sep or key.strip() not in values:
            entries.append(line)
        elif key.strip() in pending:
            new = pending.pop(key.strip())
            if keep_choices and old.strip() not in ("", "gtk", "hyprland"):
                entries.append(line)
            elif new is not None:
                entries.append(key + "=" + new)
    lines[start:end] = entries + [
        f"{key}={value}" for key, value in pending.items() if value is not None
    ]
    return "\n".join(lines) + "\n"


ROLE_TYPES = {
    "browser": ("text/html", "x-scheme-handler/http", "x-scheme-handler/https"),
    "file_manager": ("inode/directory",),
    "pdf": ("application/pdf",),
    "epub": ("application/epub+zip",),
    "markdown": ("text/markdown",),
    "mailto": ("x-scheme-handler/mailto",),
}


def file_defaults(path, roles, write):
    defaults = {
        mime: roles[role]
        for role, types in ROLE_TYPES.items()
        if role in roles
        for mime in types
    }
    if not defaults or (not path.is_file() and not any(defaults.values())):
        return False
    text = path.read_text() if path.is_file() else ""
    return write(path, set_entries(text, "Default Applications", defaults))


def file_associations(roles, write):
    changed = False
    for role, types in ROLE_TYPES.items():
        desktop = roles.get(role)
        if not desktop:
            continue
        path = Path("/usr/share/applications") / desktop
        if not path.is_file():
            raise ValueError(f"Install the desktop entry for {desktop}.")
        text = path.read_text()
        mime = re.search(r"(?m)^MimeType=(.*)$", text)
        current = mime[1].split(";") if mime else []
        if set(types).issubset(current):
            continue
        value = ";".join(dict.fromkeys([*(t for t in current if t), *types])) + ";"
        changed |= write(path, set_entries(text, "Desktop Entry", {"MimeType": value}))
    if changed:
        subprocess.run(["update-desktop-database", "/usr/share/applications"], check=True)
    return changed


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
