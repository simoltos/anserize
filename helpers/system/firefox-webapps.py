#!/usr/bin/python3 -B
"""Open Firefox site windows in the default profile."""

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

import argparse
import configparser
import fcntl
import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

RULES = Path("/var/lib/anser/desktop.json")


def http_url(url):
    parts = urlsplit(url)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or any(c.isspace() or ord(c) < 32 for c in url)
    ):
        raise ValueError("Expected an HTTP or HTTPS URL")
    return parts


def url_key(url):
    parts = http_url(url)
    return (
        parts.scheme,
        parts.netloc.lower(),
        parts.path or "/",
        parts.query,
        parts.fragment,
    )


def profile_roots():
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return (config / "mozilla/firefox", Path.home() / ".mozilla/firefox")


def default_profile():
    for root in profile_roots():
        ini = configparser.RawConfigParser()
        if not ini.read(root / "profiles.ini"):
            continue
        installs = {
            root / ini[s]["Default"]
            for s in ini.sections()
            if s.startswith("Install") and ini[s].get("Default")
        }
        if len(installs) == 1:
            return installs.pop()
        for path in sorted(installs):
            info = configparser.RawConfigParser()
            info.read(path / "compatibility.ini")
            if (
                info.get("Compatibility", "LastPlatformDir", fallback="")
                == "/usr/lib/firefox"
            ):
                return path
        for s in ini.sections():
            if s.startswith("Profile") and ini[s].get("Default") == "1":
                return root / ini[s]["Path"]
    return None


def seed():
    if not any((p / "profiles.ini").exists() for p in profile_roots()):
        # Let Firefox select the default profile for this installation.
        with tempfile.TemporaryDirectory() as temp:
            subprocess.run(
                [
                    "firefox",
                    "--headless",
                    "--screenshot",
                    temp + "/blank.png",
                    "about:blank",
                ],
                check=True,
                timeout=60,
                env={**os.environ, "XDG_RUNTIME_DIR": temp},
            )
    profile = default_profile()
    if not profile or not profile.is_dir():
        return
    registry = profile / "taskbartabs/taskbartabs.json"
    if registry.exists():
        return
    source = Path(os.environ.get("OMARCHY_PATH", "/usr/share/omarchy"))
    sites = dict(json.loads(RULES.read_text())["browser"].get("firefox_sites", {}))
    for desktop in sorted((source / "applications").glob("*.desktop")):
        entry = configparser.RawConfigParser(strict=False)
        entry.read(desktop)
        item = entry["Desktop Entry"]
        command = shlex.split(item.get("Exec", ""))
        url = item.get("X-Anser-WebAppURL")
        if len(command) == 2 and command[0] == "omarchy-launch-webapp":
            url = command[1]
        if not url:
            continue
        sites[desktop.stem] = url
    records = []
    for name, url in sites.items():
        parts = http_url(url)
        records.append(
            dict(
                id=str(uuid5(NAMESPACE_URL, url)),
                name=name,
                startUrl=url,
                scopes=[dict(hostname=parts.hostname, prefix=parts.path or "/")],
                userContextId=0,
                shortcutRelativePath=name + ".desktop",
            )
        )
    # Never replace Firefox's registry, or seed a profile that is in use.
    with (profile / ".parentlock").open("a+b") as lock:
        try:
            fcntl.lockf(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        registry.parent.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=registry.parent, mode="w") as stage:
            json.dump(dict(version=1, taskbarTabs=records), stage)
            stage.flush()
            try:
                os.link(stage.name, registry)
            except FileExistsError:
                pass


def prune():
    profile = default_profile()
    if not profile:
        return
    registry = profile / "taskbartabs/taskbartabs.json"
    if not registry.is_file() or registry.is_symlink():
        return
    policy = json.loads(RULES.read_text())
    removed = set(policy["remove"])
    hosts = set(policy["exclude_hosts"])
    if not removed or not hosts:
        return
    with (profile / ".parentlock").open("a+b") as lock:
        try:
            fcntl.lockf(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        data = json.loads(registry.read_text())
        if data.get("version") != 1:
            return
        records = data["taskbarTabs"]
        kept = []
        for app in records:
            url = app["startUrl"]
            shortcut = app.get("shortcutRelativePath")
            bundled = (
                shortcut in removed
                and shortcut == app.get("name", "") + ".desktop"
                and urlsplit(url).hostname in hosts
                and app.get("id") == str(uuid5(NAMESPACE_URL, url))
                and app.get("userContextId") == 0
            )
            if not bundled:
                kept.append(app)
        if kept != records:
            data["taskbarTabs"] = kept
            with tempfile.NamedTemporaryFile(dir=registry.parent, mode="w", delete=False) as stage:
                try:
                    json.dump(data, stage)
                    stage.flush()
                    os.replace(stage.name, registry)
                finally:
                    Path(stage.name).unlink(missing_ok=True)


def find_app(profile, url):
    if not profile:
        return None
    try:
        data = json.loads((profile / "taskbartabs/taskbartabs.json").read_text())
    except FileNotFoundError:
        return None
    if data.get("version") != 1:
        return None
    key = url_key(url)
    scoped = []
    for app in data["taskbarTabs"]:
        start = app["startUrl"]
        if app.get("userContextId") != 0 or urlsplit(start).scheme not in (
            "http",
            "https",
        ):
            continue
        start_key = url_key(start)
        if start_key == key:
            return app
        # A site's manifest can choose a different start page when pinned
        # through Firefox. Preserve explicit query/fragment links.
        if key[:2] == start_key[:2]:
            for scope in app["scopes"]:
                prefix = scope.get("prefix", "/")
                if scope["hostname"] == urlsplit(url).hostname and key[2].startswith(
                    prefix
                ):
                    scoped.append((len(prefix), app))
    return max(scoped, key=lambda match: match[0])[1] if scoped else None


def focus_window(window_class):
    result = subprocess.run(["hyprctl", "-j", "clients"], capture_output=True)
    if result.returncode:
        return False
    for client in sorted(
        json.loads(result.stdout), key=lambda c: c.get("focusHistoryID", 0)
    ):
        if client.get("class") != window_class:
            continue
        address = client["address"]
        if client.get("workspace", {}).get("name") == "special:minimized":
            active = subprocess.check_output(["hyprctl", "-j", "activeworkspace"])
            workspace = int(json.loads(active)["id"])
            if workspace > 0:
                subprocess.run(
                    [
                        "hyprctl",
                        "dispatch",
                        f'hl.dsp.window.move({{ workspace = "{workspace}", window = "address:{address}" }})',
                    ],
                    check=True,
                )
        return (
            subprocess.run(
                [
                    "hyprctl",
                    "dispatch",
                    f'hl.dsp.focus({{ window = "address:{address}" }})',
                ]
            ).returncode
            == 0
        )
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("seed", "prune", "open", "focus", "class"))
    parser.add_argument("url", nargs="?")
    args = parser.parse_args()
    if args.action == "seed":
        seed()
        return
    if args.action == "prune":
        prune()
        return
    if not args.url:
        parser.error("a URL is required")
    http_url(args.url)
    profile = default_profile()
    if args.action != "class" and (
        not profile or not (profile / "taskbartabs/taskbartabs.json").exists()
    ):
        seed()
        profile = default_profile()
    app = find_app(profile, args.url)
    if app:
        ident = str(UUID(app["id"]))
        window = Path(
            app.get("shortcutRelativePath") or f"firefox.webapp-{ident}.desktop"
        ).stem
        if args.action == "class":
            print(window)
            return
        if args.action == "focus" and focus_window(window):
            return
        os.execlp(
            "firefox",
            "firefox",
            "-profile",
            str(profile),
            "-taskbar-tab",
            ident,
            "-new-window",
            args.url,
            "-container",
            "0",
        )
    if args.action == "class":
        return
    os.execlp("firefox", "firefox", "--new-window", args.url)


if __name__ == "__main__":
    try:
        main()
    except (
        OSError,
        ValueError,
        configparser.Error,
        subprocess.SubprocessError,
    ) as error:
        sys.exit(f"Firefox web apps: {error}")
