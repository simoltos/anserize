"""Prepare the selected personal profile for new accounts in an installation image."""

import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, "/usr/lib/anser")
import agent_install
import firefox_assets
import manage


def main():
    if not Path("/mnt/anserize-input").is_mount():
        raise ValueError("Prepare the new account template inside the ISO build.")
    profile = Path("/usr/share/anser/user.profile.asr")
    plan = json.loads(subprocess.check_output(
        ["runuser", "-u", "nobody", "--", "/usr/bin/anser", "_user-plan", profile]))
    assets = firefox_assets.resolve(plan["browser"], apply=True)
    if "amo:omafox" in assets:
        firefox_assets.omafox_runtime(None)
    agent_install.prepare(plan.get("agents", {}).get("install", []), plan.get("codex_policy", {}))
    # Omarchy provisions the new account as its owner after copying /etc/skel.
    manage.write(Path("/etc/skel/.config/anser/profile.asr"), profile.read_bytes(), 0o644)


if __name__ == "__main__":
    main()
