"""Read the profile and set the defaults for a new user."""

import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib
from urllib.parse import urlsplit

PACKAGE = re.compile(r"[a-z0-9@_+][a-z0-9@._+\-]*")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+@\-]*")
SECTIONS = {
    "packages": {"install", "remove"},
    "terminal": {"default"},
    "ghostty": {"font_size_pt"},
    "dock": {"replace"},
    "menu": {"terminals"},
    "dictation": {"clear_if"},
    "applications": {"remove"},
    "bindings": {"exclude_web_hosts"},
    "browser": {"default", "firefox_sites", "exclude_schemes"},
}


def identifier(value, pattern=IDENTIFIER):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"Invalid name: {value!r}")


def read_profile(path):
    with path.open("rb") as stream:
        profile = tomllib.load(stream)
    for section, options in profile.items():
        if section not in SECTIONS or not isinstance(options, dict):
            raise ValueError(f"Invalid section: {section}")
        for key, value in options.items():
            if key not in SECTIONS[section]:
                raise ValueError(f"Invalid setting: {section}.{key}")
            if section == "browser" and key == "firefox_sites":
                if not isinstance(value, dict):
                    raise ValueError(
                        "Use a table of names and URLs for browser.firefox_sites."
                    )
                for name, url in value.items():
                    identifier(name)
                    if not isinstance(url, str) or any(
                        c.isspace() or ord(c) < 32 for c in url
                    ):
                        raise ValueError(f"Invalid URL for {name}.")
                    parts = urlsplit(url)
                    if parts.scheme not in ("http", "https") or not parts.hostname:
                        raise ValueError(f"Use an HTTP or HTTPS URL for {name}.")
            elif section == "browser" and key == "exclude_schemes":
                if not isinstance(value, list) or not all(
                    isinstance(s, str) and re.fullmatch(r"[a-z][a-z0-9.+-]*", s)
                    for s in value
                ):
                    raise ValueError("Use URL schemes for browser.exclude_schemes.")
                options[key] = sorted(set(value))
            elif section == "browser":
                if value != "firefox.desktop":
                    raise ValueError(
                        "The supported browser profile is firefox.desktop."
                    )
            elif section == "applications":
                if not isinstance(value, list) or not all(
                    isinstance(name, str)
                    and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+ -]*\.desktop", name)
                    for name in value
                ):
                    raise ValueError(
                        "Use a list of desktop entry IDs for applications.remove."
                    )
                options[key] = sorted(set(value))
            elif section == "bindings":
                if not isinstance(value, list) or not all(
                    isinstance(host, str)
                    and re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host)
                    for host in value
                ):
                    raise ValueError("Use DNS names for bindings.exclude_web_hosts.")
                options[key] = sorted(set(value))
            elif section in ("packages", "menu"):
                if not isinstance(value, list):
                    raise ValueError(f"Use a list for {section}.{key}.")
                for item in value:
                    identifier(item, PACKAGE if section == "packages" else IDENTIFIER)
                options[key] = sorted(set(value))
            elif section == "dock":
                if not isinstance(value, dict):
                    raise ValueError("Use a table for dock.replace.")
                for old, new in value.items():
                    identifier(old)
                    identifier(new)
                if any(new in value and value[new] != new for new in value.values()):
                    raise ValueError(
                        "Use different source and target IDs in dock.replace."
                    )
            elif section == "ghostty":
                if (
                    type(value) not in (int, float)
                    or (isinstance(value, float) and not math.isfinite(value))
                    or value <= 0
                ):
                    raise ValueError("Set ghostty.font_size_pt to a positive number.")
            else:
                identifier(value)
                if section == "terminal" and not value.endswith(".desktop"):
                    raise ValueError("Use a desktop entry ID for terminal.default.")
    packages = profile.get("packages", {})
    browser = profile.get("browser", {})
    if browser and not browser.get("default"):
        raise ValueError("Set browser.default for the browser profile.")
    if set(packages.get("install", [])) & set(packages.get("remove", [])):
        raise ValueError("A package cannot be in both lists.")
    return profile


def jsonc(text):
    tokens = r'"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*[\s\S]*?\*/'
    text = re.sub(tokens, lambda m: m[0] if m[0].startswith('"') else " ", text)
    tokens = r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])'
    return json.loads(re.sub(tokens, lambda m: "" if m[0] == "," else m[0], text))


def json_text(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def set_defaults(profile, skel, upstream):
    changed = False

    def write(path, content):
        nonlocal changed
        if path.is_file() and path.read_text() == content:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        # Replace a skeleton link without writing to its package file.
        if path.is_symlink():
            path.unlink()
        path.write_text(content)
        changed = True

    size = profile.get("ghostty", {}).get("font_size_pt")
    if size is not None:
        target = skel / "ghostty/config"
        source = target if target.is_file() else upstream / "config/ghostty/config"
        text = source.read_text()
        key = r"(?m)^[ \t]*font-size[ \t]*=[^\n]*$"
        entry = f"font-size = {int(size) if size == int(size) else size}"
        new, count = re.subn(key, entry, text)
        write(target, new if count else text.rstrip("\n") + "\n" + entry + "\n")

    desktop = profile.get("terminal", {}).get("default")
    if desktop is not None:
        target = skel / "xdg-terminals.list"
        lines = target.read_text().splitlines() if target.is_file() else []
        choices = [
            line.strip()
            for line in lines
            if line.strip() and not line.lstrip().startswith("#")
        ]
        if not choices or choices[0] != desktop:
            write(
                target,
                "\n".join(
                    [desktop, *(line for line in lines if line.strip() != desktop)]
                )
                + "\n",
            )

    replacements = profile.get("dock", {}).get("replace", {})
    if replacements:
        target = skel / "omarchy/shell.json"
        source = target if target.is_file() else upstream / "config/omarchy/shell.json"
        shell = json.loads(source.read_text())
        dock = shell.setdefault("dock", {})
        pins = dock.get("pinned")
        if pins is None:
            pins = json.loads((upstream / "config/omarchy/shell.json").read_text())[
                "dock"
            ]["pinned"]
        desired = []
        managed = set(replacements.values())
        for item in [*pins, *replacements.values()]:
            item = replacements.get(item, item)
            if item not in managed or item not in desired:
                desired.append(item)
        if desired != pins:
            dock["pinned"] = desired
            write(target, json_text(shell))

    visible = profile.get("menu", {}).get("terminals")
    if visible is not None:
        target = skel / "omarchy/extensions/omarchy-menu.jsonc"
        entries = jsonc(target.read_text()) if target.is_file() else {}
        original = json_text(entries)
        stock = jsonc((upstream / "default/omarchy/omarchy-menu.jsonc").read_text())
        for section in ("install.terminal.", "setup.default.terminal."):
            choices = {
                key.removeprefix(section) for key in stock if key.startswith(section)
            }
            if not choices or not set(visible).issubset(choices):
                raise ValueError(
                    f"The ISO does not have the selected terminal menu: {section}"
                )
            for name in choices:
                key = section + name
                if name not in visible:
                    entries.setdefault(key, {})["when"] = "false"
                elif entries.get(key, {}).get("when") == "false":
                    del entries[key]["when"]
                    if not entries[key]:
                        del entries[key]
        if json_text(entries) != original:
            write(target, json_text(dict(sorted(entries.items()))))

    clear = profile.get("dictation", {}).get("clear_if")
    target = skel / "omarchy/defaults/dictation"
    if clear is not None and target.is_file() and target.read_text().strip() == clear:
        target.unlink()
        changed = True
    return changed


def package_names(*flags):
    return set(subprocess.check_output(["pacman", *flags], text=True).splitlines())


def check_terminal(desktop):
    for folder in (
        "/etc/skel/.local/share/applications",
        "/usr/local/share/applications",
        "/usr/share/applications",
        "/usr/share/omarchy/applications",
    ):
        entry = Path(folder) / desktop
        if entry.is_file():
            command = re.search(r"(?m)^TryExec=(.+)$", entry.read_text())
            if command and not shutil.which(command[1].strip()):
                break
            return
    raise ValueError(f"Install the terminal for {desktop}.")


def configure():
    media = Path("/mnt/anserize-input")
    profile = json.loads((media / "profile.json").read_text())
    settings = profile.get("packages", {})
    wanted = set(settings.get("install", []))
    removed = set(settings.get("remove", []))
    installed = package_names("-Qq")
    missing = sorted(wanted - installed)
    implicit = sorted((wanted & installed) - package_names("-Qqe")) if wanted else []
    drop = sorted(removed & installed)
    if missing:
        subprocess.run(["bash", media / "install-packages", *missing], check=True)
    if implicit:
        subprocess.run(["pacman", "-D", "--asexplicit", *implicit], check=True)
    if drop:
        subprocess.run(["pacman", "-Rns", "--noconfirm", "--", *drop], check=True)
    installed = package_names("-Qq")
    if wanted - installed or removed & installed:
        raise ValueError("The package selection does not match the profile.")
    desktop = profile.get("terminal", {}).get("default")
    if desktop:
        check_terminal(desktop)
    if (
        profile.get("browser", {}).get("default")
        and not Path("/usr/share/applications/firefox.desktop").is_file()
    ):
        raise ValueError("Install Firefox for the browser profile.")
    changed = set_defaults(
        profile, Path("/etc/skel/.config"), Path("/usr/share/omarchy")
    )
    from desktop.manage import install_policy

    changed |= install_policy(profile, media / "desktop")
    result = "changed" if missing or implicit or drop or changed else "current"
    Path("/mnt/anserize-tmp/result").write_text(result + "\n")


if __name__ == "__main__":
    try:
        configure()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Cannot apply the profile: {exc}")
