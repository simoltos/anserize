"""Apply the selected desktop rules after installation and package updates."""

import json
import os
from pathlib import Path
import stat
import sys
import tempfile

LOCAL = Path("/usr/local/lib/anserize")
UPSTREAM = Path("/usr/share/omarchy")
HOOK = Path("/etc/pacman.d/hooks/zz-anserize-desktop.hook")
RULES = LOCAL / "desktop.json"


def write(path, data, mode=None):
    if isinstance(data, str):
        data = data.encode()
    if path.is_file():
        current = stat.S_IMODE(path.stat().st_mode)
        if mode is None:
            mode = current
        if current == mode and path.read_bytes() == data:
            return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        stage = Path(out.name)
        try:
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), 0o644 if mode is None else mode)
            os.replace(stage, path)
        finally:
            stage.unlink(missing_ok=True)
    return True


def remove_entries(folder, ids):
    changed = False
    for name in ids:
        file = folder / name
        if file.is_file() or file.is_symlink():
            file.unlink()
            changed = True
    return changed


def user_rules(policy, home):
    return remove_entries(home / ".local/share/applications", policy["remove"])


def system_rules(policy):
    changed = remove_entries(UPSTREAM / "applications", policy["remove"])
    changed |= user_rules(policy, Path("/etc/skel"))
    refresh = Path("/usr/bin/omarchy-refresh-applications")
    text = refresh.read_text()
    command = f"/usr/bin/python3 -B {LOCAL}/manage.py user\n"
    if command not in text:
        anchor = "update-desktop-database "
        if not any(line.startswith(anchor) for line in text.splitlines()):
            raise ValueError(f"Cannot identify the application refresh step in {refresh}.")
        text = text.replace("\n" + anchor, "\n" + command + anchor, 1)
        changed |= write(refresh, text)
    return changed


def install_policy(profile, source):
    removed = profile.get("applications", {}).get("remove", [])
    if not removed and not RULES.exists():
        return False
    policy = {"remove": removed}
    changed = write(LOCAL / "manage.py", (source / "manage.py").read_bytes())
    changed |= write(RULES, json.dumps(policy, indent=2, sort_keys=True) + "\n")
    changed |= write(HOOK, (source / "desktop.hook").read_bytes())
    changed |= system_rules(policy)
    return changed


if __name__ == "__main__":
    try:
        rules = json.loads(RULES.read_text())
        if sys.argv[1:] == ["system"]:
            system_rules(rules)
        elif sys.argv[1:] == ["user"]:
            user_rules(rules, Path.home())
        else:
            raise ValueError("Use system or user.")
    except (OSError, ValueError) as exc:
        sys.exit(f"Cannot apply the Anserize desktop rules: {exc}")
