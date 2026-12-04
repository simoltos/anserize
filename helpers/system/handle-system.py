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


def homes(plan, previous, apply):
    personal(Path("/etc/skel"), plan, previous, apply)
    for account in manage.desktop_users():
        args = [sys.executable, "-BE", __file__, "user", "apply" if apply else "diff"]
        manage.run_for_user(account, args, input=json.dumps([plan, previous]), text=True)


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
        if installed.get(name) == pin["version"]:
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
        manage.desktop_icons.reconcile_user(plan.get("desktop_icons", {}), home, apply, manage.write)
        manage.reconcile_user(plan.get("agents", {}), home, apply, manage.write)
        firefox_addons.reconcile(plan.get("browser", {}), apply)
        personal(home, plan, previous, apply)
        return
    request = json.load(sys.stdin)
    plan = request["plan"]
    previous = request["previous"] or {}
    # The desktop plan describes changes from a stock image. For a running
    # system, also resolve a return to the stock package and released extras.
    installed = json.loads(subprocess.check_output(["/usr/bin/anser", "_packages", "inventory"], text=True))
    packages = plan.setdefault("packages", {})
    wanted = set(packages.get("install", []))
    removed = set(packages.get("remove", []))
    image = Path("/mnt/anserize-input").is_mount()
    before_apps = previous.get("package_apps", {})
    for package, enabled in plan["package_apps"].items():
        if package == "omarchy-nvim" and image:
            continue
        if enabled and before_apps.get(package) is False:
            wanted.add(package)
        if not enabled and before_apps.get(package) is True:
            removed.add(package)
    if plan.get("editor", {}).get("stock_neovim"):
        if image:
            removed.discard("neovim")
        else:
            removed.add("omarchy-nvim")
    browser = plan.get("browser", {})
    assets = firefox_assets.resolve(browser, action == "apply")
    if assets:
        browser["addon_files"] = assets
        wanted.update({"python-gobject", "libsoup3"})
        if "amo:omafox" in assets and not firefox_assets.OMAFOX.is_dir() and not shutil.which("cc"):
            wanted.add("gcc")
    origins = STATE / "package-origins.json"
    previous_owners = json.loads(origins.read_text()) if origins.exists() else {}
    extras = set(request["requested_packages"])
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
    for pkg in sorted(wanted - installed.keys()):
        print(f"Install package {pkg}", flush=True)
    for pkg in sorted(removed & installed.keys()):
        print(f"Remove package {pkg}", flush=True)
    if action == "diff":
        manage.desktop_icons_backport.ensure(plan.get("desktop_icons", {}).get("enable", False), apply=False)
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
    if image:
        with tempfile.NamedTemporaryFile(mode="w", dir="/run", prefix="anserize-") as source:
            json.dump(packages, source)
            source.flush()
            subprocess.run([HELPERS / "install-packages.sh", source.name], check=True)
    else:
        subprocess.run(["/usr/bin/anser", "_packages", "apply"], input=json.dumps(packages), text=True, check=True)
    firefox_assets.install_hosts(assets)
    if plan["package_apps"]["foot"] and "foot.desktop" in previous.get("applications", {}).get("remove", []):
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
