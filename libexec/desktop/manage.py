"""Apply the selected desktop rules after installation and package updates."""

import json
import os
from pathlib import Path
import re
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


def mime_defaults(path, policy):
    if not path.is_file():
        return False
    lines = []
    for line in path.read_text().splitlines(keepends=True):
        key, separator, value = line.rstrip("\n").partition("=")
        ids = value.split(";")
        if separator and not key.startswith("#") and any(i in policy["remove"] for i in ids):
            kept = [i for i in ids if i not in policy["remove"]]
            if any(kept):
                lines.append(key + "=" + ";".join(kept) + "\n")
        else:
            lines.append(line)
    return write(path, "".join(lines))


def dock_defaults(path, policy):
    if not path.is_file():
        return False
    data = json.loads(path.read_text())
    pins = data.get("dock", {}).get("pinned")
    if not isinstance(pins, list):
        return False
    excluded = {name.removesuffix(".desktop") for name in policy["remove"]}
    desired = []
    for pin in pins:
        pin = policy["replace_pins"].get(pin, pin)
        if pin not in excluded and pin not in desired:
            desired.append(pin)
    if desired == pins:
        return False
    data["dock"]["pinned"] = desired
    return write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def user_rules(policy, home):
    apps = home / ".local/share/applications"
    changed = remove_entries(apps, policy["remove"])
    for path in [apps / "mimeapps.list", *(home / ".config").glob("*mimeapps.list")]:
        changed |= mime_defaults(path, policy)
    changed |= dock_defaults(home / ".config/omarchy/shell.json", policy)
    return changed


def web_bindings(policy):
    path = UPSTREAM / "default/hypr/bindings/applications.lua"
    if not path.is_file() and not policy["exclude_hosts"]:
        return False
    end = "-- End Anserize web app filter\n"
    text = path.read_text()
    if text.startswith("-- Anserize web app filter\n"):
        text = text.split(end, 1)[1]
    if policy["exclude_hosts"]:
        hosts = ", ".join('["' + host + '"] = true' for host in policy["exclude_hosts"])
        # Limit the filter to upstream application bindings. User bindings load later.
        text = """-- Anserize web app filter
local upstream = o
local excluded = { HOSTS }
local o = setmetatable({ bind = function(keys, label, action, ...)
  if type(action) == "table" and type(action.webapp) == "string" then
    local host = action.webapp:match("^https?://([^/:?#]+)")
    if host and excluded[host:lower()] then return end
  end
  return upstream.bind(keys, label, action, ...)
end }, { __index = upstream })
""".replace("HOSTS", hosts) + end + text
    return write(path, text)


def system_rules(policy):
    changed = remove_entries(UPSTREAM / "applications", policy["remove"])
    changed |= user_rules(policy, Path("/etc/skel"))
    for path in (UPSTREAM / "default/applications/mimeapps.list", Path("/usr/share/applications/mimeapps.list")):
        changed |= mime_defaults(path, policy)
    changed |= dock_defaults(UPSTREAM / "config/omarchy/shell.json", policy)
    changed |= web_bindings(policy)
    provision = Path("/usr/bin/omarchy-provision-user")
    text = provision.read_text()
    text = re.sub(
        r"(?m)^xdg-mime default ([^ \n]+) [^\n]+\n",
        lambda m: "" if m[1] in policy["remove"] else m[0], text,
    )
    changed |= write(provision, text)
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
    hosts = profile.get("bindings", {}).get("exclude_web_hosts", [])
    if not (removed or hosts or RULES.exists()):
        return False
    policy = {"remove": removed, "exclude_hosts": hosts, "replace_pins": profile.get("dock", {}).get("replace", {})}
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
