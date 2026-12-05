"""Apply the selected desktop rules after installation and package updates."""

import json
import os
import pwd
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__:
    from . import desktop_icons, desktop_icons_backport
    from .agents import panel_changes, reconcile_user, set_agents, set_login_feedback
    from .branding import brand_home, set_branding
    from .defaults import set_defaults
    from .files import file_associations, file_defaults, file_manager, file_portal
    from .firefox_desktop import set_browser_routes
    from .neovim import remove_omarchy_nvim, set_cmdline, set_stock_neovim
    from .system_files import SystemFiles
else:
    import desktop_icons
    import desktop_icons_backport
    from agents import panel_changes, reconcile_user, set_agents, set_login_feedback
    from branding import brand_home, set_branding
    from defaults import set_defaults
    from files import file_associations, file_defaults, file_manager, file_portal
    from firefox_desktop import set_browser_routes
    from neovim import remove_omarchy_nvim, set_cmdline, set_stock_neovim
    from system_files import SystemFiles

LOCAL = Path("/usr/lib/anser")
DATA = Path("/var/lib/anser")
ASSETS = Path("/usr/share/anser")
UPSTREAM = Path("/usr/share/omarchy")
HOOK = Path("/etc/pacman.d/hooks/85-anserize-desktop.hook")
RULES = DATA / "desktop.json"


def write(path, data, mode=None):
    if data is None:
        if path.is_file() or path.is_symlink():
            path.unlink()
            return True
        return False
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
            os.fsync(out.fileno())
            os.replace(stage, path)
            parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
        finally:
            stage.unlink(missing_ok=True)
    return True


def desktop_users():
    for account in pwd.getpwall():
        home = Path(account.pw_dir)
        if 1000 <= account.pw_uid < 65534 and home.parent == Path("/home") and home.is_dir():
            if os.geteuid() in (0, account.pw_uid):
                yield account


def run_for_user(account, args, **options):
    if os.geteuid() != account.pw_uid:
        args = ["runuser", "-u", account.pw_name, "--", *args]
    subprocess.run(args, check=True, env={"PATH": "/usr/bin:/bin", "HOME": account.pw_dir,
                                         "USER": account.pw_name}, **options)


def remove_entries(folder, ids):
    changed = False
    for name in ids:
        file = folder / name
        if file.is_file() or file.is_symlink():
            changed |= write(file, None)
    return changed


def mime_defaults(path, policy):
    if not path.is_file():
        return False
    lines = []
    for line in path.read_text().splitlines(keepends=True):
        key, separator, value = line.rstrip("\n").partition("=")
        ids = value.split(";")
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


def dock_defaults(path, policy, fallback=None, writer=None):
    source = path if path.is_file() else fallback
    if source is None or not source.is_file():
        return False
    data = json.loads(source.read_text())
    pins = data.get("dock", {}).get("pinned")
    if not isinstance(pins, list):
        return False
    excluded = {name.removesuffix(".desktop") for name in policy["remove"]}
    desired = [pin for pin in policy.get("pins", pins) if pin not in excluded]
    if desired == pins:
        return False
    data["dock"]["pinned"] = desired
    return (writer or write)(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def user_rules(policy, home):
    apps = home / ".local/share/applications"
    changed = remove_entries(apps, policy["remove"])
    config = home / ".config"
    paths = {apps / "mimeapps.list", config / "mimeapps.list", *config.glob("*mimeapps.list")}
    roles = policy.get("roles", {})
    if home != Path("/etc/skel") and "mailto" in roles and roles["mailto"] is None:
        # Leave an existing user's choice of mail application available.
        roles = {role: value for role, value in roles.items() if role != "mailto"}
    for path in sorted(paths):
        changed |= mime_defaults(path, policy)
        if path == config / "mimeapps.list" or path.is_file():
            changed |= file_defaults(path, roles, write)
    changed |= dock_defaults(
        config / "omarchy/shell.json", policy, UPSTREAM / "config/omarchy/shell.json"
    )
    files = policy.get("files", {})
    if files.get("manager"):
        changed |= file_portal(
            config / "xdg-desktop-portal/hyprland-portals.conf", UPSTREAM, write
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
    helper = str(LOCAL / "firefox-webapps.py")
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
    roles = policy.get("roles", {})
    if "terminal" not in roles:
        return False
    desktop = roles["terminal"]
    changed = False
    excluded = set(policy["remove"])
    if desktop is None:
        excluded.add("foot.desktop")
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
                and line.strip() not in excluded
            ):
                terminals.append(line)
        first = [desktop] if desktop else []
        changed |= write(path, "\n".join([*comments, *first, *terminals]) + "\n")
    if desktop is None:
        path = Path("/etc/skel/.config/xdg-terminals.list")
        if path.is_file():
            lines = path.read_text().splitlines(keepends=True)
            changed |= write(path, "".join(line for line in lines if line.strip() not in excluded))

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


def update_helper_paths():
    # These commands can contain calls installed by the previous runtime.
    changed = False
    for name in (
        "omarchy-apply-system", "omarchy-launch-shell", "omarchy-provision-user",
        "omarchy-refresh-applications", "omarchy-launch-webapp",
        "omarchy-launch-or-focus-webapp", "omarchy-webapp-window-class",
    ):
        path = Path("/usr/bin") / name
        if path.is_file():
            text = path.read_text()
            for helper in ("manage.py", "firefox-webapps.py"):
                text = text.replace(f"/usr/lib/anserize/{helper} ", f"{LOCAL}/{helper} ")
            changed |= write(path, text)
    return changed


def system_rules(policy, refreshed=False):
    global write
    writer = write
    with SystemFiles(DATA / "system-files.json", writer, policy, refreshed) as files:
        write = files.write
        try:
            changed = apply_system_rules(policy)
        finally:
            write = writer
    if desktop_icons_backport.ensure(policy.get("desktop_icons", {}).get("enable", False)):
        desktop_icons.mark_provider_change(write)
        changed = True
    return changed


def apply_system_rules(policy):
    roles = policy.get("roles", {})
    changed = terminal_rules(policy)
    changed |= remove_entries(UPSTREAM / "applications", policy["remove"])
    changed |= user_rules(policy, Path("/etc/skel"))
    for path in (
        UPSTREAM / "default/applications/mimeapps.list",
        Path("/usr/share/applications/mimeapps.list"),
    ):
        changed |= mime_defaults(path, policy)
        changed |= file_defaults(path, roles, write)
    if policy.get("files"):
        changed |= file_manager(policy["files"], UPSTREAM, write)
    changed |= file_associations(roles, write)
    changed |= dock_defaults(UPSTREAM / "config/omarchy/shell.json", policy)
    changed |= set_defaults(
        policy["defaults"], Path("/etc/skel/.config"), UPSTREAM, ASSETS, writer=write
    )
    editor = policy["defaults"].get("editor", {})
    if editor.get("stock_neovim") and Path("/mnt/anserize-input").is_mount():
        changed |= set_stock_neovim(LOCAL, write)
    changed |= set_cmdline(editor, write)
    if "editor" in roles and roles["editor"] is None:
        path = Path("/usr/bin/omarchy-launch-editor")
        text = path.read_text()
        changed |= write(
            path,
            text.replace('  editor="nvim"\n', '  exit 1\n').replace(
                '|| editor="nvim"', '|| exit 1'
            ),
        )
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
    for path, content in panel_changes(UPSTREAM, policy.get("agents", {}).get("hide_in_panel", [])):
        changed |= write(path, content)
    if policy.get("agents", {}).get("login_feedback"):
        changed |= set_login_feedback(write)
    if not policy.get("aur", {}).get("enable", True):
        for command in ("omarchy-update-aur-pkgs", "omarchy-pkg-aur-accessible",
                        "omarchy-pkg-aur-add", "omarchy-pkg-aur-install"):
            path = Path("/usr/bin") / command
            if path.is_file():
                text = path.read_text()
                guard = ("exit 0" if command == "omarchy-update-aur-pkgs" else
                         'echo "AUR disabled by the Anser system profile." >&2; exit 1')
                header = re.match(r"\A#![^\n]*\n(?:#[^\n]*\n|\n)*", text)
                if not header:
                    raise ValueError(f"Unknown AUR entry point {path}")
                if not text[header.end():].startswith(guard + "\n"):
                    changed |= write(path, text[:header.end()] + guard + "\n" + text[header.end():])
        menu = UPSTREAM / "default/omarchy/omarchy-menu.jsonc"
        content = menu.read_text()
        installer = Path("/usr/bin/omarchy-install-browser").read_text()
        blocked = {name for name, body in re.findall(r"(?ms)^([a-z-]+)\)\n(.*?)^\s*;;", installer)
                   if "omarchy-pkg-aur-add " in body}
        lines = []
        for line in content.splitlines(keepends=True):
            entry = re.match(r'^\s*"([^"]+)":', line)
            if entry:
                key = entry[1]
                if key == "install.aur" or "omarchy-install-editor-emacs" in line:
                    continue
                if key.startswith(("install.browser.", "setup.default.browser.")) and key.split(".")[-1] in blocked:
                    continue
            lines.append(line)
        changed |= write(menu, "".join(lines))
        removal = Path("/usr/bin/omarchy-pkg-remove")
        if removal.is_file():
            changed |= write(removal, removal.read_text().replace("yay -Q", "pacman -Q"))
    changed |= web_bindings(policy)
    provision = Path("/usr/bin/omarchy-provision-user")
    text = provision.read_text()
    if policy.get("browser"):
        changed |= firefox_rules(policy["browser"], policy.get("files", {}))
        changed |= set_browser_routes(
            UPSTREAM, policy["defaults"].get("menu", {}), write
        )
    if "browser" in roles:
        default = "env -u BROWSER XDG_CURRENT_DESKTOP= xdg-settings set default-web-browser "
        browser = roles["browser"]
        setup = "# Anserize selects the browser in the file associations.\n"
        if browser:
            setup += default + browser + "\n"
        if browser == "firefox.desktop":
            setup += f"{LOCAL}/firefox-webapps.py seed\n"
        if setup not in text:
            pattern = r"(?m)^" + re.escape(default) + r"chromium\.desktop\n"
            text, count = re.subn(pattern, lambda _: setup, text)
            if count != 1:
                raise ValueError(
                    f"Cannot identify the default browser step in {provision}."
                )
    text = re.sub(
        r"(?m)^xdg-mime default ([^ \n]+) [^\n]+\n",
        lambda m: "" if m[1] in policy["remove"] or "mailto" in roles else m[0],
        text,
    )
    # Older images called separate helpers with the machine's browser and agent
    # settings. Provision personal preferences only from the owner's profile.
    for legacy in (f"{LOCAL}/firefox_addons.py provision\n",
                   f"/usr/bin/python3 -BE {LOCAL}/manage.py agent-user\n"):
        text = text.replace(legacy, "")
    command = "/usr/bin/anser apply --user\n"
    if command not in text:
        anchor = "omarchy-done mark finalize-user"
        if text.count(anchor) != 1:
            raise ValueError(f"Cannot identify the final user setup step in {provision}.")
        text = text.replace(anchor, command + anchor)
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
        changed |= set_branding(UPSTREAM, DATA, write)
    return changed


def policy_for(profile):
    removed = profile.get("applications", {}).get("remove", [])
    hosts = profile.get("bindings", {}).get("exclude_web_hosts", [])
    browser = profile.get("browser", {})
    agents = profile.get("agents", {})
    files = profile.get("files", {})
    roles = profile.get("roles", {})
    branding = profile.get("branding", {})
    defaults = {
        k: profile[k]
        for k in (
            "ghostty",
            "workspace",
            "starship",
            "editor",
            "menu",
            "dictation",
        )
        if k in profile
    }
    if roles.get("terminal"):
        defaults["terminal"] = {"default": roles["terminal"]}
    if not (
        removed
        or hosts
        or not profile.get("aur", {}).get("enable", True)
        or browser
        or agents
        or branding
        or files
        or roles
        or "dock" in profile
        or "desktop_icons" in profile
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
        "roles": roles,
        "aur": profile.get("aur", {}),
    }
    if "desktop_icons" in profile:
        policy["desktop_icons"] = profile["desktop_icons"]
    if "dock" in profile:
        policy["pins"] = profile["dock"]["pins"]
    return policy


def install_policy(profile, source):
    policy = policy_for(profile)
    if not policy:
        return False
    changed = False
    if policy["branding"].get("desktop"):
        for name in ("logo.txt", "logo.png"):
            changed |= write(DATA / "branding" / name, (ASSETS / "branding" / name).read_bytes())
    changed |= write(RULES, json.dumps(policy, indent=2, sort_keys=True) + "\n")
    changed |= write(HOOK, (ASSETS / "desktop.hook").read_bytes())
    old_hook = HOOK.with_name("zz-anserize-desktop.hook")
    former_commands = {
        f"Exec = /usr/bin/python3 -B {LOCAL}/manage.py system",
        "Exec = /usr/bin/python3 -B /usr/lib/anserize/manage.py system",
    }
    if old_hook.is_file() and former_commands.intersection(old_hook.read_text().splitlines()):
        old_hook.unlink()
        changed = True
    changed |= update_helper_paths()
    changed |= system_rules(policy)
    return changed


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "install":
            install_policy(json.loads(Path(sys.argv[2]).read_text()), Path(__file__).parent)
            sys.exit(0)
        rules = json.loads(RULES.read_text())
        if sys.argv[1:] == ["system"]:
            pending = DATA / "update-job.json"
            if os.environ.get("ANSER_UPDATE_TRANSACTION") == "1" and pending.exists():
                job = json.loads(pending.read_text())
                rules = policy_for(job["system"]) or rules
            system_rules(rules, refreshed=True)
            if desktop_icons.GENERATION.is_file():
                for account in desktop_users():
                    if Path(f"/run/user/{account.pw_uid}/hypr").is_dir():
                        run_for_user(account, [sys.executable, "-BE", __file__, "icons-user"])
        elif sys.argv[1:] == ["icons-user"]:
            desktop_icons.refresh_sessions(False, True)
        elif sys.argv[1:] == ["agent-user"]:
            os.execv("/usr/bin/anser", ["anser", "apply", "--user"])
        elif sys.argv[1:] == ["stock-neovim"]:
            editor = rules["defaults"].get("editor", {})
            if editor.get("stock_neovim"):
                remove_omarchy_nvim(editor.get("remove_neovim", False))
        elif sys.argv[1:] == ["brand-user"]:
            if rules.get("branding", {}).get("desktop"):
                brand_home(DATA / "branding", Path.home(), write)
        elif sys.argv[1:] == ["user"]:
            user_rules(rules, Path.home())
            if rules.get("browser"):
                subprocess.run([LOCAL / "firefox-webapps.py", "prune"], check=True)
        else:
            raise ValueError("Use system, stock-neovim, brand-user, or user.")
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Cannot apply the Anser desktop rules: {exc}")
