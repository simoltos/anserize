#!/usr/bin/python3 -BE
"""Split a mixed profile when replacing an older Anser installation."""

import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import manage
from defaults import set_defaults


def release_skeleton_defaults(root):
    rules = root / "var/lib/anser/desktop.json"
    if not rules.is_file():
        return
    policy = json.loads(rules.read_text())
    old = policy.get("defaults", {})
    skel = root / "etc/skel"
    config = skel / ".config"
    font = config / "ghostty/config"
    if old.pop("ghostty", None) and font.is_file():
        template = root / "usr/share/omarchy/config/ghostty/config"
        line = re.search(r"(?m)^[ \t]*font-size[ \t]*=.*$", template.read_text()) if template.is_file() else None
        if line:
            manage.write(font, re.sub(r"(?m)^[ \t]*font-size[ \t]*=.*$", line[0], font.read_text()))
    if old.pop("workspace", None):
        (skel / ".local/state/omarchy/workspace-layouts/default.lua").unlink(missing_ok=True)
    if old.get("editor", {}).pop("cmdline", None):
        (config / "nvim/lua/plugins/anserize-cmdline.lua").unlink(missing_ok=True)
    if old.pop("menu", None):
        stock_menu = {
            "terminals": ["alacritty", "foot", "ghostty", "kitty"],
            "browsers": ["chromium", "chrome", "brave", "brave-origin", "edge", "firefox", "zen"],
            "dictation": ["superwhisper", "voxtype"],
        }
        set_defaults({"menu": stock_menu}, config, root / "usr/share/omarchy", root / "usr/share/anser")
    old.pop("starship", None)
    for key in ("default", "install"):
        policy.get("agents", {}).pop(key, None)
    for key in ("addon_files", "addons", "profiles"):
        policy.get("browser", {}).pop(key, None)
    manage.write(rules, json.dumps(policy, indent=2, sort_keys=True) + "\n")


def main(root):
    config = root / "etc/anser/root.profile.asr"
    if config.is_symlink():
        raise ValueError(f"Use a regular profile at {config}.")
    state = root / "var/lib/anser"
    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        completed = state / "profile-scopes"
        if completed.is_file():
            return
        profiles = json.loads(subprocess.check_output([root / "usr/bin/anser", "_split", config], text=True))
        if profiles["user"]:
            if root == Path("/"):
                for account in manage.desktop_users():
                    manage.run_for_user(account, ["/usr/lib/anser/handle-user.py", "seed"],
                                        text=True, input=profiles["user"])
                release_skeleton_defaults(root)
            backup = config.with_name("root.profile.asr.previous")
            try:
                with backup.open("x") as original:
                    original.write(config.read_text())
            except FileExistsError:
                pass
            manage.write(config, profiles["root"], 0o644)
        manage.write(completed, "1\n")
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]).resolve())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Profile migration: {error}")
