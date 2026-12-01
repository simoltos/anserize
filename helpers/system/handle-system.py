#!/usr/bin/python3 -BE
"""Apply a validated Anser plan to Omarchy and its local desktop accounts."""

import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import sys
import tempfile

import agent_install
import firefox_addons
import firefox_assets
import manage

STATE = Path("/var/lib/anser")
HELPERS = Path("/usr/lib/anser")
UPSTREAM = Path("/usr/share/omarchy")
SIZE = re.compile(r"(?m)^[ \t]*font-size[ \t]*=[^\n]*$")
NOICE = 'return { { "folke/noice.nvim", opts = { cmdline = { view = "cmdline" } } } }\n'


def setting(path, content, apply):
    old = path.read_text() if path.is_file() else None
    if old == content:
        return
    print(f"{'Set' if apply else 'Would set'} {path}", flush=True)
    if apply:
        if content is None:
            path.unlink()
        else:
            manage.write(path, content)


def personal(home, plan, previous, apply):
    for name in plan.get("applications", {}).get("remove", []):
        path = home / ".local/share/applications" / name
        if path.is_file() or path.is_symlink():
            print(f"{'Remove' if apply else 'Would remove'} {path}", flush=True)
            if apply:
                path.unlink()
    config = home / ".config"
    points = plan.get("ghostty", {}).get("font_size_pt")
    if points is not None:
        target = config / "ghostty/config.ghostty"
        if not target.exists():
            target = config / "ghostty/config"
        template = target if target.is_file() else UPSTREAM / "config/ghostty/config"
        text = template.read_text()
        new, count = SIZE.subn(f"font-size = {points}", text)
        setting(target, new if count else text.rstrip("\n") + f"\nfont-size = {points}\n", apply)

    path = config / "nvim/lua/plugins/anserize-cmdline.lua"
    if plan.get("editor", {}).get("cmdline") == "bottom":
        setting(path, NOICE, apply)
    elif previous.get("editor", {}).get("cmdline") == "bottom" and path.is_file():
        if path.read_text() != NOICE:
            raise ValueError(f"Resolve the local change in {path} before removing it.")
        setting(path, None, apply)

    path = home / ".local/state/omarchy/workspace-layouts/default.lua"
    layout = plan.get("workspace", {}).get("default")
    if layout:
        setting(path, f'o.workspace_mode({{ default = "{layout}" }})\n', apply)
    elif previous.get("workspace", {}).get("default"):
        setting(path, None, apply)


def users():
    for entry in pwd.getpwall():
        if 1000 <= entry.pw_uid < 65534 and Path(entry.pw_dir).parent == Path("/home"):
            if os.geteuid() in (0, entry.pw_uid) and Path(entry.pw_dir).is_dir():
                yield entry


def homes(plan, previous, apply):
    personal(Path("/etc/skel"), plan, previous, apply)
    for user in users():
        args = [sys.executable, "-BE", __file__, "user", "apply" if apply else "diff"]
        if os.geteuid() != user.pw_uid:
            args = ["runuser", "-u", user.pw_name, "--", *args]
        subprocess.run(args, check=True, input=json.dumps([plan, previous]), text=True,
                       env={"PATH": "/usr/bin:/bin", "HOME": user.pw_dir, "USER": user.pw_name})


def verified_package(path, checksum):
    signature = path.with_name(path.name + ".sig")
    if not path.is_file() or not signature.is_file():
        return False
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
            return False
    return subprocess.run(["gpgv", "--keyring", "/usr/share/anser/omarchy.gpg", signature, path],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def prepare_pins(packages, installed):
    cache = Path("/mnt/anserize-cache")
    if not cache.is_mount():
        cache = Path("/var/cache/anser")
    pinned = []
    for name, pin in packages.get("rc", {}).items():
        if name in installed:
            continue
        url = pin["url"]
        directory = cache / "pinned" / pin["sha256"]
        directory.mkdir(parents=True, exist_ok=True)
        archive = directory / url.rsplit("/", 1)[1]
        if not verified_package(archive, pin["sha256"]):
            with tempfile.TemporaryDirectory(dir=directory) as work:
                source = Path(work) / archive.name
                for ext in ("", ".sig"):
                    subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location",
                                    "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "6",
                                    "--retry", "1", "--max-time", "120",
                                    "--output", str(source) + ext, url + ext], check=True)
                if not verified_package(source, pin["sha256"]):
                    raise ValueError(f"{name} failed its checksum or signature check.")
                source.with_suffix(source.suffix + ".sig").replace(str(archive) + ".sig")
                source.replace(archive)
        pinned.append(str(archive))
    return pinned


def main():
    action = sys.argv[1]
    if action == "user":
        plan, previous = json.load(sys.stdin)
        home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
        apply = sys.argv[2] == "apply"
        manage.reconcile_user(plan.get("agents", {}), home, apply, manage.write)
        firefox_addons.reconcile(plan.get("browser", {}), apply)
        personal(home, plan, previous, apply)
        return
    request = json.load(sys.stdin)
    plan = request["plan"]
    previous = request["previous"] or {}
    # The desktop plan describes changes from a stock image. For a running
    # system, also resolve a return to the stock package and released extras.
    installed = set(subprocess.check_output(["pacman", "-Qq"], text=True).splitlines())
    packages = plan.setdefault("packages", {})
    wanted = set(packages.get("install", []))
    browser = plan.get("browser", {})
    assets = firefox_assets.resolve(browser, action == "apply")
    if assets:
        browser["addon_files"] = assets
        wanted.update({"python-gobject", "libsoup3"})
        if "amo:omafox" in assets and not firefox_assets.OMAFOX.is_dir() and not shutil.which("cc"):
            wanted.add("gcc")
    removed = set(packages.get("remove", []))
    if request["foot"] and "foot" not in installed:
        wanted.add("foot")
    origins = STATE / "extra-packages.json"
    previous_owners = json.loads(origins.read_text()) if origins.exists() else {}
    extras = set(request["extras"])
    for name in extras - previous_owners.keys():
        previous_owners[name] = name in installed
    for name, preexisting in previous_owners.items():
        if not preexisting and name not in extras and name not in wanted:
            removed.add(name)
    packages["install"] = sorted(wanted)
    packages["remove"] = sorted(removed)
    for name in plan.get("applications", {}).get("remove", []):
        path = UPSTREAM / "applications" / name
        if path.is_file():
            print(f"{'Remove' if action == 'apply' else 'Would remove'} {path}", flush=True)
    for pkg in sorted(set(packages.get("install", [])) - installed):
        print(f"Install package {pkg}", flush=True)
    for pkg in sorted(set(packages.get("remove", [])) & installed):
        print(f"Remove package {pkg}", flush=True)
    if action == "diff":
        for path, _ in manage.panel_changes(UPSTREAM, plan.get("agents", {}).get("hide_in_panel", [])):
            print(f"Update agent panel in {path}", flush=True)
        homes(plan, previous, False)
        return
    if action != "apply" or os.geteuid() != 0:
        raise ValueError("Expected a validated system apply from anser.")
    agent_install.prepare(plan.get("agents", {}).get("install", []))
    packages["pinned_files"] = prepare_pins(packages, installed)
    # Remember ownership before installing. An interrupted first apply can
    # then distinguish a retry from a package originally installed by the user.
    manage.write(origins, json.dumps(previous_owners, sort_keys=True) + "\n")
    with tempfile.NamedTemporaryFile(mode="w", dir="/run", prefix="anserize-") as source:
        json.dump(plan, source)
        source.flush()
        subprocess.run([HELPERS / "apply-profile.sh", source.name], check=True)
    firefox_assets.install_hosts(assets)
    if request["foot"] and "foot.desktop" in previous.get("applications", {}).get("remove", []):
        stock = UPSTREAM / "default/applications/foot.desktop"
        if stock.is_file():
            manage.write(UPSTREAM / "applications/foot.desktop", stock.read_bytes())
    manage.install_policy(plan, HELPERS)
    homes(plan, previous, True)
    manage.write(origins, json.dumps({name: previous_owners[name] for name in extras}, sort_keys=True) + "\n")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"Error: {error}")
