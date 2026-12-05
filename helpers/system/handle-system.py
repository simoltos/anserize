#!/usr/bin/python3 -BE
"""Apply a validated system profile and dispatch personal profiles."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import manage
import update

STATE = Path("/var/lib/anser")
HELPERS = Path("/usr/lib/anser")
UPSTREAM = Path("/usr/share/omarchy")


def users(action, selected=None):
    failed = []
    for account in manage.desktop_users():
        print(f"Personal preferences for {account.pw_name}", flush=True)
        try:
            if selected is None:
                manage.run_for_user(account, ["/usr/bin/anser", action, "--user"])
            else:
                manage.run_for_user(account, [HELPERS / "handle-user.py", action], input=json.dumps(selected), text=True)
        except subprocess.CalledProcessError:
            failed.append(account.pw_name)
    if failed:
        raise ValueError("Profiles still need attention for " + ", ".join(failed) + ".")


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
        if name not in packages.get("install", []):
            continue
        if installed.get(name) == pin["version"]:
            manifest = subprocess.check_output(["/usr/bin/anser", "_packages", "manifest", name], text=True)
            if manifest.strip() == pin["mtree_sha256"]:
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
    if action in ("apply-users", "diff-users"):
        users(action.removesuffix("-users"))
        return
    request = json.load(sys.stdin)
    if action in ("apply-selected-users", "diff-selected-users"):
        users(action.split("-")[0], request)
        return
    if action == "install":
        if os.geteuid() != 0:
            raise ValueError("Package installation requires root privileges.")
        if request.get("rc"):
            inventory = json.loads(subprocess.check_output(["/usr/bin/anser", "_packages", "inventory"], text=True))
            request["pinned_files"] = prepare_pins(request, inventory)
        subprocess.run(["/usr/bin/anser", "_packages", "apply"], input=json.dumps(request), text=True, check=True)
        return
    plan = request["plan"]
    previous = request["previous"] or {}
    # The desktop plan describes changes from a stock image. For a running
    # system, also resolve a return to the stock package and released extras.
    installed = json.loads(subprocess.check_output(["/usr/bin/anser", "_packages", "inventory"], text=True))
    packages = plan.setdefault("packages", {})
    wanted = set(packages.get("install", []))
    removed = set(packages.get("remove", []))
    if not previous.get("aur", {}).get("enable", True) and plan.get("aur", {}).get("enable", True):
        wanted.add("yay")
    image = Path("/mnt/anserize-input").is_mount()
    for package, enabled in plan["package_apps"].items():
        if package == "omarchy-nvim" and image:
            continue
        if enabled and package not in installed:
            wanted.add(package)
        if not enabled and package in installed:
            removed.add(package)
    if plan.get("editor", {}).get("stock_neovim"):
        if image:
            removed.discard("neovim")
        else:
            removed.add("omarchy-nvim")
    origins = STATE / "package-origins.json"
    previous_owners = json.loads(origins.read_text()) if origins.exists() else {}
    extras = set(request["requested_packages"])
    retained = extras | request.get("pending_packages", {}).keys()
    for name in extras - previous_owners.keys():
        previous_owners[name] = name in installed
    for name, preexisting in previous_owners.items():
        if not preexisting and name not in retained and name not in wanted and not plan["package_apps"].get(name):
            removed.add(name)
    packages["forbidden"] = sorted(name for name, enabled in plan["package_apps"].items() if not enabled)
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
        return
    if action == "update":
        if os.geteuid(): raise ValueError("System updates require root privileges.")
        manage.write(origins, json.dumps(previous_owners, sort_keys=True) + "\n")
        update.system_update(request, packages)
        manage.write(origins, json.dumps({name: previous_owners[name] for name in retained if name in previous_owners},
                                        sort_keys=True) + "\n")
        return
    if action != "apply" or os.geteuid() != 0:
        raise ValueError("Expected a validated system apply from anser.")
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
    if plan["package_apps"]["foot"] and "foot.desktop" in previous.get("applications", {}).get("remove", []):
        stock = UPSTREAM / "default/applications/foot.desktop"
        if stock.is_file():
            manage.write(UPSTREAM / "applications/foot.desktop", stock.read_bytes())
    manage.install_policy(plan, HELPERS)
    manage.write(origins, json.dumps({name: previous_owners[name] for name in retained if name in previous_owners},
                                     sort_keys=True) + "\n")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"Error: {error}")
