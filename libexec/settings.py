"""Read the profile and set the defaults for a new user."""

import json
import math
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

if __package__:
    from .desktop.firefox_addons import ADDONS
else:
    from desktop.firefox_addons import ADDONS

PACKAGE = re.compile(r"[a-z0-9@_+][a-z0-9@._+\-]*")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+@\-]*")
SECTIONS = {
    "packages": {"install", "remove", "rc"},
    "terminal": {"default"},
    "ghostty": {"font_size_pt"},
    "workspace": {"default"},
    "starship": {"compact"},
    "editor": {"stock_neovim"},
    "branding": {"desktop"},
    "files": {"manager", "reader"},
    "dock": {"replace"},
    "menu": {"terminals", "browsers", "dictation"},
    "dictation": {"clear_if", "choose_model"},
    "applications": {"remove"},
    "bindings": {"exclude_web_hosts"},
    "browser": {"default", "firefox_sites", "exclude_schemes", "addons"},
    "agents": {"exclude", "login_feedback"},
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
            if section == "packages" and key == "rc":
                if not isinstance(value, dict):
                    raise ValueError("Use a table for packages.rc.")
                for name, pin in value.items():
                    identifier(name, PACKAGE)
                    if not isinstance(pin, dict) or set(pin) != {"version", "sha256"}:
                        raise ValueError(f"Set a version and SHA-256 for {name}.")
                    identifier(pin["version"], re.compile(r"[0-9][A-Za-z0-9._+~-]*"))
                    identifier(pin["sha256"], re.compile(r"[0-9a-f]{64}"))
            elif section == "browser" and key == "firefox_sites":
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
            elif section == "browser" and key == "addons":
                if not isinstance(value, list) or not all(
                    isinstance(name, str) and name in ADDONS for name in value
                ):
                    raise ValueError(
                        "Use copy-url, yt-dlp or whatsapp-slim for browser.addons."
                    )
                options[key] = sorted(set(value))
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
            elif section == "files":
                supported = {
                    "manager": "folio.desktop",
                    "reader": "com.bilingify.readest.desktop",
                }
                if value != supported[key]:
                    raise ValueError(f"Use {supported[key]} for files.{key}.")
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
            elif section == "workspace":
                if value not in ("floating", "dwindle", "scrolling"):
                    raise ValueError(
                        "Use floating, dwindle, or scrolling for workspace.default."
                    )
            elif (section, key) in (
                ("starship", "compact"),
                ("editor", "stock_neovim"),
                ("branding", "desktop"),
                ("agents", "login_feedback"),
                ("dictation", "choose_model"),
            ):
                if type(value) is not bool:
                    raise ValueError(f"Use true or false for {section}.{key}.")
            elif section in ("packages", "menu", "agents"):
                if not isinstance(value, list):
                    raise ValueError(f"Use a list for {section}.{key}.")
                for item in value:
                    identifier(item, PACKAGE if section == "packages" else IDENTIFIER)
                if section == "agents" and set(value) - {"grok", "grokbot"}:
                    raise ValueError(
                        "The supported agent exclusions are grok and grokbot."
                    )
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
    if set(packages.get("rc", {})) - set(packages.get("install", [])):
        raise ValueError("Include each pinned package in packages.install.")
    browser = profile.get("browser", {})
    for key, name in (("manager", "folio"), ("reader", "readest")):
        if key in profile.get("files", {}) and name not in packages.get("install", []):
            raise ValueError(f"Include {name} in packages.install.")
    if browser and not browser.get("default"):
        raise ValueError("Set browser.default for the browser profile.")
    if set(packages.get("install", [])) & set(packages.get("remove", [])):
        raise ValueError("A package cannot be in both lists.")
    if profile.get("editor", {}).get("stock_neovim") and (
        "neovim" not in packages.get("install", [])
        or "omarchy-nvim" in packages.get("remove", [])
    ):
        raise ValueError(
            "Install neovim and let the stock Neovim setup remove omarchy-nvim during system finalization."
        )
    return profile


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
    remaining = drop
    if implicit:
        subprocess.run(["pacman", "-D", "--asexplicit", *implicit], check=True)
    # Both file managers own the same D-Bus activation file. Make the switch
    # inside the private build disk before installing the replacement package.
    if "folio" in wanted and "nautilus" in drop:
        early = sorted({"nautilus", "nautilus-python"} & set(drop))
        subprocess.run(["pacman", "-R", "--noconfirm", "--", *early], check=True)
        remaining = [p for p in drop if p not in early]
    for name, pin in settings.get("rc", {}).items():
        if name in installed:
            current = subprocess.check_output(
                ["pacman", "-Q", name], text=True
            ).split()[1]
            if current != pin["version"]:
                missing.append(name)
    if missing:
        subprocess.run(["bash", media / "install-packages", *missing], check=True)
    if remaining:
        subprocess.run(["pacman", "-Rns", "--noconfirm", "--", *remaining], check=True)
    installed = package_names("-Qq")
    if wanted - installed or removed & installed:
        raise ValueError("The package selection does not match the profile.")
    for name, pin in settings.get("rc", {}).items():
        if (
            subprocess.check_output(["pacman", "-Q", name], text=True).split()[1]
            != pin["version"]
        ):
            raise ValueError(
                f"The installed version of {name} does not match packages.rc."
            )
    desktop = profile.get("terminal", {}).get("default")
    if desktop:
        check_terminal(desktop)
    if (
        profile.get("browser", {}).get("default")
        and not Path("/usr/share/applications/firefox.desktop").is_file()
    ):
        raise ValueError("Install Firefox for the browser profile.")
    from desktop.manage import install_policy

    changed = install_policy(profile, media / "desktop")
    result = "changed" if missing or implicit or drop or changed else "current"
    Path("/mnt/anserize-tmp/result").write_text(result + "\n")


if __name__ == "__main__":
    try:
        configure()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Cannot apply the profile: {exc}")
