"""Apply the selected desktop rules after installation and package updates."""

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__:
    from .agents import set_agents, set_login_feedback
    from .branding import brand_home, set_branding
    from .defaults import set_defaults
    from .files import file_defaults, file_manager, file_portal
    from .firefox_addons import addon_settings, install_addons
    from .firefox_desktop import set_browser_routes
    from .neovim import remove_omarchy_nvim, set_stock_neovim
else:
    from agents import set_agents, set_login_feedback
    from branding import brand_home, set_branding
    from defaults import set_defaults
    from files import file_defaults, file_manager, file_portal
    from firefox_addons import addon_settings, install_addons
    from firefox_desktop import set_browser_routes
    from neovim import remove_omarchy_nvim, set_stock_neovim

LOCAL = Path("/usr/local/lib/anserize")
UPSTREAM = Path("/usr/share/omarchy")
HOOK = Path("/etc/pacman.d/hooks/85-anserize-desktop.hook")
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
        if policy.get("browser") and key in (
            "text/html",
            "x-scheme-handler/http",
            "x-scheme-handler/https",
        ):
            if "chromium.desktop" in ids and not Path("/usr/bin/chromium").exists():
                ids = ["firefox.desktop" if i == "chromium.desktop" else i for i in ids]
                line = key + "=" + ";".join(ids) + "\n"
        if (
            separator
            and not key.startswith("#")
            and any(i in policy["remove"] for i in ids)
        ):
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
    files = policy.get("files", {})
    if files.get("manager"):
        changed |= file_portal(
            home / ".config/xdg-desktop-portal/hyprland-portals.conf", UPSTREAM, write
        )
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
        text = (
            """-- Anserize web app filter
local upstream = o
local excluded = { HOSTS }
local o = setmetatable({ bind = function(keys, label, action, ...)
  if type(action) == "table" and type(action.webapp) == "string" then
    local host = action.webapp:match("^https?://([^/:?#]+)")
    if host and excluded[host:lower()] then return end
  end
  return upstream.bind(keys, label, action, ...)
end }, { __index = upstream })
""".replace("HOSTS", hosts)
            + end
            + text
        )
    return write(path, text)


def firefox_rules(browser, files):
    helper = str(LOCAL / "firefox-webapps")
    changed = False
    # GIO also selects registered handlers as fallbacks when no default is set.
    entry = Path("/usr/share/applications/firefox.desktop")
    excluded = {
        "x-scheme-handler/" + scheme for scheme in browser.get("exclude_schemes", [])
    }
    if excluded and entry.is_file():
        text = re.sub(
            r"(?m)^MimeType=([^\n]*)",
            lambda m: (
                "MimeType=" + ";".join(v for v in m[1].split(";") if v not in excluded)
            ),
            entry.read_text(),
        )
        if write(entry, text):
            subprocess.run(["update-desktop-database", str(entry.parent)], check=True)
            changed = True
    # Patch the entry points reached through both PATH and the Omarchy dispatcher.
    for name, action, args in (
        ("omarchy-launch-webapp", "open", '"$1"'),
        ("omarchy-launch-or-focus-webapp", "focus", '"$2"'),
        ("omarchy-webapp-window-class", "class", '"$1"'),
    ):
        path = Path("/usr/bin") / name
        text = path.read_text()
        line = f"if [[ $(omarchy-cmd-default-browser) == firefox.desktop ]]; then exec {helper} {action} {args}; fi\n"
        if line not in text:
            header = re.match(r"\A#![^\n]*bash[^\n]*\n(?:#[^\n]*\n|\n)*", text)
            if not header:
                raise ValueError(f"Cannot identify the shell entry point in {path}.")
            changed |= write(path, text[: header.end()] + line + text[header.end() :])

    upstream_policy = UPSTREAM / "default/firefox/policies.json"
    defaults = (
        json.loads(upstream_policy.read_text())["policies"]
        if upstream_policy.is_file()
        else {}
    )
    for folder in (upstream_policy.parent, Path("/usr/lib/firefox/distribution")):
        path = folder / "policies.json"
        data = json.loads(path.read_text()) if path.is_file() else {}
        before = json.dumps(data)
        policies = data.setdefault("policies", {})
        for name, value in defaults.items():
            policies.setdefault(name, value)
        preferences = policies.setdefault("Preferences", {})
        for name, value in defaults.get("Preferences", {}).items():
            preferences.setdefault(name, value)
        setting = {"Value": True, "Status": "default"}
        if preferences.get("browser.taskbarTabs.enabled") != setting:
            preferences["browser.taskbarTabs.enabled"] = setting
        if files.get("manager") == "folio.desktop":
            preferences["widget.use-xdg-desktop-portal.file-picker"] = {
                "Value": 1,
                "Status": "default",
            }
        installed_addons = addon_settings(browser.get("addons", []), LOCAL / "firefox")
        if installed_addons:
            data["policies"].setdefault("ExtensionSettings", {}).update(
                installed_addons
            )
        if json.dumps(data) != before:
            changed |= write(path, json.dumps(data, indent=2) + "\n")

    for entry in (UPSTREAM / "applications").glob("*.desktop"):
        text = entry.read_text()
        if re.search(r"(?m)^Exec=omarchy-launch-webapp https?://", text):
            pattern = r"(?m)^StartupWMClass=.*$"
            if re.search(pattern, text):
                text = re.sub(pattern, lambda _: "StartupWMClass=" + entry.stem, text)
            else:
                text = text.replace(
                    "[Desktop Entry]\n",
                    "[Desktop Entry]\nStartupWMClass=" + entry.stem + "\n",
                    1,
                )
            changed |= write(entry, text)

    # A fresh Firefox install does not need Chromium's native messaging setup.
    setup = UPSTREAM / "install/user/all.sh"
    step = 'run_logged "$OMARCHY_INSTALL/user/chromium.sh"'
    changed |= write(
        setup,
        setup.read_text().replace(
            "\n" + step + "\n",
            f"\nif command -v chromium >/dev/null; then {step}; fi\n",
        ),
    )
    return changed


def terminal_rules(policy):
    desktop = policy["defaults"].get("terminal", {}).get("default")
    if not desktop:
        return False
    changed = False
    for folder in (
        UPSTREAM / "default/xdg-terminal-exec",
        Path("/usr/share/xdg-terminal-exec"),
    ):
        path = folder / "hyprland-xdg-terminals.list"
        if not path.is_file():
            continue
        comments, terminals = [], []
        for line in path.read_text().splitlines():
            if line.lstrip().startswith("#"):
                comments.append(line)
            elif (
                line.strip()
                and line.strip() != desktop
                and line.strip() not in policy["remove"]
            ):
                terminals.append(line)
        changed |= write(path, "\n".join([*comments, desktop, *terminals]) + "\n")

    if "foot.desktop" in policy["remove"]:
        foot = UPSTREAM / "applications/foot.desktop"
        if foot.is_file():
            changed |= write(
                UPSTREAM / "default/applications/foot.desktop", foot.read_bytes()
            )
        script = Path("/usr/bin/omarchy-install-terminal")
        old = '    cp "$OMARCHY_PATH/applications/$desktop_id" ~/.local/share/applications/'
        new = """    source="$OMARCHY_PATH/default/applications/$desktop_id"
    [[ -f $source ]] || source="/usr/share/applications/$desktop_id"
    cp "$source" ~/.local/share/applications/"""
        changed |= write(script, script.read_text().replace(old, new))
    return changed


def system_rules(policy):
    changed = terminal_rules(policy)
    changed |= remove_entries(UPSTREAM / "applications", policy["remove"])
    changed |= user_rules(policy, Path("/etc/skel"))
    for path in (
        UPSTREAM / "default/applications/mimeapps.list",
        Path("/usr/share/applications/mimeapps.list"),
    ):
        changed |= mime_defaults(path, policy)
        changed |= file_defaults(path, policy.get("files", {}), write)
    if policy.get("files"):
        changed |= file_manager(policy["files"], UPSTREAM, write)
    changed |= dock_defaults(UPSTREAM / "config/omarchy/shell.json", policy)
    changed |= set_defaults(
        policy["defaults"], Path("/etc/skel/.config"), UPSTREAM, LOCAL
    )
    if policy["defaults"].get("editor", {}).get("stock_neovim"):
        changed |= set_stock_neovim(LOCAL, write)
    if policy["defaults"].get("dictation", {}).get("choose_model"):
        path = Path("/usr/bin/omarchy-install-dictation-voxtype")
        text = path.read_text().replace(
            "voxtype setup --download --no-post-install", "voxtype setup model"
        )
        prompt = "$(omarchy-i18n dictation.installVoxtype)"
        question = "$(omarchy-i18n dictation.installVoxtype | sed -E 's/ ?[(（]~150 ?(MB|Mo)[)）]//')"
        changed |= write(path, text.replace(prompt, question))
    excluded = policy.get("agents", {}).get("exclude", [])
    if excluded:
        changed |= set_agents(excluded, UPSTREAM, write)
    if policy.get("agents", {}).get("login_feedback"):
        changed |= set_login_feedback(write)
    changed |= web_bindings(policy)
    provision = Path("/usr/bin/omarchy-provision-user")
    text = provision.read_text()
    if policy.get("browser"):
        changed |= firefox_rules(policy["browser"], policy.get("files", {}))
        changed |= set_browser_routes(
            UPSTREAM, policy["defaults"].get("menu", {}), write
        )
        default = (
            "env -u BROWSER XDG_CURRENT_DESKTOP= xdg-settings set default-web-browser "
        )
        setup = (
            'case "$(omarchy-cmd-default-browser || true)" in\n'
            f'  ""|firefox.desktop) {default}firefox.desktop ;;\n'
            "esac\n"
            f"{LOCAL}/firefox-webapps seed\n"
        )
        if setup not in text:
            pattern = r"(?m)^" + re.escape(default) + r"(?:chromium|firefox)\.desktop\n"
            text, count = re.subn(pattern, lambda _: setup, text)
            if count != 1:
                raise ValueError(
                    f"Cannot identify the default browser step in {provision}."
                )
    text = re.sub(
        r"(?m)^xdg-mime default ([^ \n]+) [^\n]+\n",
        lambda m: "" if m[1] in policy["remove"] else m[0],
        text,
    )
    changed |= write(provision, text)
    refresh = Path("/usr/bin/omarchy-refresh-applications")
    text = refresh.read_text()
    command = f"/usr/bin/python3 -B {LOCAL}/manage.py user\n"
    if command not in text:
        anchor = "update-desktop-database "
        if not any(line.startswith(anchor) for line in text.splitlines()):
            raise ValueError(
                f"Cannot identify the application refresh step in {refresh}."
            )
        text = text.replace("\n" + anchor, "\n" + command + anchor, 1)
        changed |= write(refresh, text)
    if policy.get("branding", {}).get("desktop"):
        changed |= set_branding(UPSTREAM, LOCAL, write)
    return changed


def install_policy(profile, source):
    removed = profile.get("applications", {}).get("remove", [])
    hosts = profile.get("bindings", {}).get("exclude_web_hosts", [])
    browser = profile.get("browser", {})
    agents = profile.get("agents", {})
    files = profile.get("files", {})
    branding = profile.get("branding", {})
    defaults = {
        k: profile[k]
        for k in (
            "terminal",
            "ghostty",
            "workspace",
            "starship",
            "editor",
            "dock",
            "menu",
            "dictation",
        )
        if k in profile
    }
    if not (
        removed
        or hosts
        or browser
        or agents
        or branding
        or files
        or defaults
        or RULES.exists()
    ):
        return False
    policy = {
        "remove": removed,
        "exclude_hosts": hosts,
        "browser": browser,
        "agents": agents,
        "files": files,
        "branding": branding,
        "defaults": defaults,
        "replace_pins": profile.get("dock", {}).get("replace", {}),
    }
    changed = write(LOCAL / "manage.py", (source / "manage.py").read_bytes())
    changed |= write(LOCAL / "defaults.py", (source / "defaults.py").read_bytes())
    changed |= write(LOCAL / "files.py", (source / "files.py").read_bytes())
    changed |= write(LOCAL / "agents.py", (source / "agents.py").read_bytes())
    changed |= write(LOCAL / "branding.py", (source / "branding.py").read_bytes())
    if branding.get("desktop"):
        for name in ("logo.txt", "logo.png"):
            asset = Path("branding") / name
            changed |= write(LOCAL / asset, (source / asset).read_bytes())
    changed |= write(LOCAL / "neovim.py", (source / "neovim.py").read_bytes())
    changed |= write(
        LOCAL / "firefox_addons.py", (source / "firefox_addons.py").read_bytes()
    )
    changed |= write(
        LOCAL / "firefox_desktop.py", (source / "firefox_desktop.py").read_bytes()
    )
    if defaults.get("starship", {}).get("compact"):
        changed |= write(
            LOCAL / "starship.toml", (source / "starship.toml").read_bytes()
        )
    if browser:
        changed |= write(
            LOCAL / "firefox-webapps", (source / "firefox-webapps").read_bytes(), 0o755
        )
        changed |= install_addons(
            browser.get("addons", []),
            UPSTREAM,
            source.parent / "firefox-addons",
            LOCAL,
            write,
        )
    changed |= write(RULES, json.dumps(policy, indent=2, sort_keys=True) + "\n")
    changed |= write(HOOK, (source / "desktop.hook").read_bytes())
    old_hook = HOOK.with_name("zz-anserize-desktop.hook")
    if (
        old_hook.is_file()
        and f"Exec = /usr/bin/python3 -B {LOCAL}/manage.py system"
        in old_hook.read_text()
    ):
        old_hook.unlink()
        changed = True
    changed |= system_rules(policy)
    return changed


if __name__ == "__main__":
    try:
        rules = json.loads(RULES.read_text())
        if sys.argv[1:] == ["system"]:
            system_rules(rules)
        elif sys.argv[1:] == ["stock-neovim"]:
            if rules["defaults"].get("editor", {}).get("stock_neovim"):
                remove_omarchy_nvim()
        elif sys.argv[1:] == ["brand-user"]:
            if rules.get("branding", {}).get("desktop"):
                brand_home(LOCAL / "branding", Path.home(), write)
        elif sys.argv[1:] == ["user"]:
            user_rules(rules, Path.home())
            if rules.get("browser"):
                subprocess.run([LOCAL / "firefox-webapps", "prune"], check=True)
        else:
            raise ValueError("Use system, stock-neovim, brand-user, or user.")
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Cannot apply the Anserize desktop rules: {exc}")
