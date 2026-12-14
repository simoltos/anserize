#!/usr/bin/python3 -BE
"""Apply preferences with the permissions of the account that owns them."""

from contextlib import redirect_stdout
import hashlib
import fcntl
import io
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import sys
import tempfile

import desktop_session
import dictation
import firefox_addons
import firefox_assets
import manage
import shell_preferences
import personal_policy
import user_diff
from defaults import set_defaults
from files import user_file


SIZE = re.compile(r"(?m)^[ \t]*font-size[ \t]*=[^\n]*$")
NOICE = 'return { { "folke/noice.nvim", opts = { cmdline = { view = "cmdline" } } } }\n'
MANUAL_COMPLETION = """return {
  {
    "saghen/blink.cmp",
    optional = true,
    opts = {
      completion = {
        menu = { auto_show = false },
        ghost_text = { enabled = false },
      },
      cmdline = {
        completion = {
          menu = { auto_show = false },
          ghost_text = { enabled = false },
        },
      },
    },
  },
}
"""
START = "-- Anser touchpad gesture\n"
END = "-- End Anser touchpad gesture\n"
SETTINGS = "-- Anser touchpad settings\n"
END_SETTINGS = "-- End Anser touchpad settings\n"
GESTURE = """local anser_gesture = hl.gesture
hl.gesture = function(spec)
  if type(spec) == "table" and spec.fingers == 3 and spec.direction == "horizontal"
      and (not spec.mods or spec.mods == "") and (not spec.scale or spec.scale == 1) then
    return
  end
  return anser_gesture(spec)
end
"""
SHORTCUT = "-- Anser Stay Awake shortcut\n"
END_SHORTCUT = "-- End Anser Stay Awake shortcut\n"
AWAKE_BIND = 'if o then o.rebind("SUPER + CTRL + I", "Keep the computer awake", "anser stay-awake toggle") end\n'


def setting(path, text, apply, preview=None):
    old = path.read_text() if path.is_file() else None
    if old == text:
        return False
    if not apply:
        if preview is None:
            user_diff.file_edit(path, old, text)
        else:
            preview(old, text)
        return True
    print(f"{'Remove' if text is None else 'Set'} {path}", flush=True)
    if text is None:
        path.unlink(missing_ok=True)
    else:
        manage.write(user_file(path), text)
    return True


def hyprland_text(original, plan):
    for start, end in ((START, END), (SETTINGS, END_SETTINGS), (SHORTCUT, END_SHORTCUT)):
        if start in original or end in original:
            head, marker, tail = original.partition(start)
            _, close, rest = tail.partition(end)
            if not marker or not close or start in rest or end in rest:
                raise ValueError(f"Invalid managed Hyprland section {start.strip()}.")
            original = head + rest
    settings = SETTINGS + hyprland_settings(plan) + END_SETTINGS
    if plan.get("system_awake"):
        settings += SHORTCUT + AWAKE_BIND + END_SHORTCUT
    return START + GESTURE + END + original.rstrip("\n") + "\n" + settings


def hyprland_settings(plan):
    natural = str(plan["natural_scroll"]).lower()
    dynamic = str(plan["dynamic_workspaces"]).lower()
    settings = ("hl.gesture = anser_gesture\n"
                f"hl.config({{ input = {{ touchpad = {{ natural_scroll = {natural} }} }}, "
                f"gestures = {{ workspace_swipe_create_new = {dynamic} }} }})\n")
    if plan["workspace_swipe"]:
        settings += 'hl.gesture({ fingers = 3, direction = "horizontal", action = "workspace" })\n'
    return settings


def hyprland_config(path, plan, apply):
    if not path.is_file() and not plan.get("explicit"):
        return False
    source = path if path.is_file() else manage.UPSTREAM / "config/hypr/hyprland.lua"
    original = source.read_text()
    text = hyprland_text(original, plan)
    if path.is_file() and text == original:
        return False
    if not apply:
        # Only interpret the Lua Anser generates. Other Lua can compute values at runtime.
        section = original.partition(SETTINGS)[2].partition(END_SETTINGS)[0]
        values = re.search(r"natural_scroll = (true|false).*workspace_swipe_create_new = (true|false)", section)
        previous = {}
        if values and START + GESTURE + END in original:
            saved = {"natural_scroll": values[1] == "true", "dynamic_workspaces": values[2] == "true",
                     "workspace_swipe": 'action = "workspace"' in section}
            if hyprland_settings(saved) == section:
                previous = saved
        previous["system_awake"] = SHORTCUT + AWAKE_BIND + END_SHORTCUT in original
        user_diff.hyprland(previous, plan)
        return True
    # Validate our Lua without loading session-only Omarchy callbacks in the verifier.
    with tempfile.TemporaryDirectory(prefix="anser-hypr-") as runtime:
        candidate = Path(runtime) / "settings.lua"
        candidate.write_text(hyprland_text("", plan))
        env = dict(os.environ, XDG_RUNTIME_DIR=runtime)
        check = subprocess.run(["Hyprland", "--verify-config", "-c", candidate],
                               env=env, capture_output=True,
                               text=True, timeout=20)
        if check.returncode:
            raise ValueError(check.stdout.strip() or check.stderr.strip())
    return setting(path, text, apply)


def reload_hyprland():
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    if not any(path.is_socket() for path in (runtime / "hypr").glob("*/.socket.sock")):
        print("Hyprland will read the settings at the next login.", flush=True)
        return
    env = dict(os.environ, XDG_RUNTIME_DIR=str(runtime))
    result = subprocess.run(["hyprctl", "-j", "instances"], text=True, env=env, capture_output=True, timeout=5)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Cannot query the active Hyprland sessions.")
    sessions = json.loads(result.stdout or "[]")
    if not sessions:
        print("Hyprland will read the settings at the next login.", flush=True)
    for session in sessions:
        signature = session["instance"]
        command = ["hyprctl", "-i", signature]
        subprocess.run([*command, "reload"], check=True, env=env, timeout=5, stdout=subprocess.DEVNULL)
        errors = subprocess.check_output([*command, "configerrors"], text=True, env=env, timeout=5).strip()
        if errors:
            raise ValueError(errors)
        print(f"Reloaded Hyprland on {session['wl_socket']}.", flush=True)


def neovim_preferences(config, editor, apply):
    cmdline = config / "nvim/lua/plugins/anserize-cmdline.lua"

    def cmdline_mode(text):
        if text is None:
            return "Neovim default (no override)"
        return "bottom" if text == NOICE else "custom Lua configuration"

    setting(cmdline, NOICE if editor["cmdline"] == "bottom" else None, apply,
            lambda old, new: user_diff.change("apps.neovim.cmdline", cmdline_mode(old), cmdline_mode(new)))

    def completion_mode(text):
        if text is None:
            return "Neovim default"
        return "manual (Ctrl+Space)" if text == MANUAL_COMPLETION else "custom Lua configuration"

    completion = config / "nvim/lua/plugins/anser-completion.lua"
    setting(completion, MANUAL_COMPLETION if editor.get("completion") == "manual" else None, apply,
            lambda old, new: user_diff.change("apps.neovim.completion", completion_mode(old), completion_mode(new)))


def apply_preferences(plan, home, apply):
    config = home / ".config"
    speech = plan.get("dictation", {})
    adapter_changed = dictation.reconcile(home, speech, apply)
    backend_changed = set_defaults({"dictation": speech}, config, manage.UPSTREAM, manage.ASSETS,
                                   writer=lambda path, value: setting(path, value, apply, user_diff.dictation))
    points = plan["ghostty"]["font_size_pt"]
    target_folder = config / "ghostty"
    target = target_folder / "config.ghostty"
    if not target.is_file():
        target = target_folder / "config"
    if target.is_file() or plan["ghostty"].get("explicit"):
        template = target if target.is_file() else manage.UPSTREAM / "config/ghostty/config"
        text = template.read_text()
        new, count = SIZE.subn(f"font-size = {points}", text)
        setting(target, new if count else text.rstrip("\n") + f"\nfont-size = {points}\n", apply, user_diff.font)

    neovim_preferences(config, plan["editor"], apply)
    layout_file = home / ".local/state/omarchy/workspace-layouts/default.lua"
    layout = plan.get("workspace", {}).get("default")
    previous_layout = layout_file.read_text() if layout_file.is_file() else None
    hypr_file = config / "hypr/hyprland.lua"
    previous_hypr = hypr_file.read_text() if hypr_file.is_file() else None
    layout_text = f'o.workspace_mode({{ default = "{layout}" }})\n' if layout else None
    layout_changed = setting(layout_file, layout_text, apply, user_diff.layout)
    changed = False
    try:
        changed = hyprland_config(hypr_file, plan["hyprland"], apply)
        if apply and (layout_changed or changed or backend_changed or adapter_changed):
            reload_hyprland()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        if apply and (changed or layout_changed):
            if changed:
                setting(hypr_file, previous_hypr, True)
            if layout_changed:
                setting(layout_file, previous_layout, True)
            reload_hyprland()
        raise

    shell_config = config / "omarchy/shell.json"
    stock_shell = manage.UPSTREAM / "config/omarchy/shell.json"
    if shell_config.is_file() or stock_shell.is_file():
        def pins(old, new):
            previous = json.loads(old if old is not None else stock_shell.read_text())
            user_diff.change("dock.pins", json.dumps(previous["dock"]["pinned"]),
                             json.dumps(json.loads(new)["dock"]["pinned"]))

        manage.dock_defaults(shell_config, {"remove": [], "pins": plan["dock"]["pins"]}, stock_shell,
                             writer=lambda path, value: setting(path, value, apply, pins))
        manage.desktop_icons.reconcile_user(plan.get("desktop_icons", {}), home, apply, manage.write,
                                            declarative=True)
    shell_preferences.reconcile(home, plan["shell"], manage.UPSTREAM, manage.ASSETS, apply, manage.write)
    previews = {
        "omarchy-menu.jsonc": user_diff.menu,
        "starship.toml": lambda old, new: user_diff.prompt(
            old, new, manage.UPSTREAM / "config/starship.toml", manage.ASSETS / "starship.toml"),
    }
    set_defaults({"menu": plan["menu"], "starship": plan["starship"]}, config, manage.UPSTREAM, manage.ASSETS,
                 writer=lambda path, value: setting(path, value, apply, previews.get(path.name)))
    personal_policy.reconcile(plan, home, manage.UPSTREAM, apply, manage.write)
    manage.reconcile_user(plan.get("agents", {}), home, apply, manage.write, declarative=True)

    browser = plan["browser"]
    if shutil.which("firefox"):
        assets = firefox_assets.resolve(browser, apply, home=home)
        if apply and assets:
            firefox_assets.install_hosts(assets, home=home)
        browser["addon_files"] = assets
        firefox_addons.reconcile(browser, apply)
    elif browser.get("addons") or browser.get("profiles"):
        print("Firefox preferences are ready to apply when Firefox is available.", flush=True)


def update_tools(plan, home):
    state = home / ".local/state/anser"
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state / "user-profile.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        policy = (plan or {}).get("codex_policy", {})
        if plan is not None:
            personal_policy.mise_policy(home, policy, True, manage.write)
        # Omarchy explicitly resets the cooldown. Use mise directly when the
        # account declares a policy so the configured cooldown takes effect.
        command = ["/usr/bin/mise", "up", "--global"] if policy else ["/usr/bin/omarchy-update-mise"]
        print(f"Updating mise tools for {home.name}...", flush=True)
        subprocess.run(command, cwd=home, check=True)


def local_preferences(home):
    # Read the account's data as its owner. Store only digests in the system
    # journal. An IP-detected location is never queried during an update.
    values = {}
    weather = home / ".local/state/omarchy/settings/weather.json"
    if weather.is_file():
        value = json.dumps(json.loads(weather.read_text()), sort_keys=True).encode()
        values["weather location"] = {"digest": hashlib.sha256(value).hexdigest()}
    for name in ("input.lua", "input.conf"):
        path = home / ".config/hypr" / name
        stock = manage.UPSTREAM / "config/hypr" / name
        if path.is_file():
            content = path.read_bytes()
            values[name] = {"digest": hashlib.sha256(content).hexdigest(),
                            "stock": stock.is_file() and stock.read_bytes() == content}
    return values


def main():
    if os.geteuid() == 0:
        raise ValueError("Run the user profile command as its owner.")
    home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
    action = sys.argv[1]
    if action == "_restart-shell":
        desktop_session.restart_for_update(sys.argv[2:])
        return
    if action == "_local-settings":
        print(json.dumps(local_preferences(home)))
        return
    if action == "_webapp-probe":
        from webapp_probe import verify
        verify()
        return
    if action == "seed":
        path = home / ".config/anser/user.profile.asr"
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent) as stream:
            stream.write(sys.stdin.read())
            stream.flush()
            os.fsync(stream.fileno())
            try:
                os.link(stream.name, path)
            except FileExistsError:
                return
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return
    plan = json.load(sys.stdin)
    if action == "update":
        update_tools(plan, home)
    elif action == "diff":
        output = io.StringIO()
        try:
            with redirect_stdout(output):
                apply_preferences(plan, home, False)
        finally:
            sys.stdout.write(output.getvalue())
        if not output.tell():
            print("No changes to personal preferences.")
    elif action == "apply":
        state = home / ".local/state/anser"
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Use a separate lock file from the Firefox and icon helpers.
        with (state / "user-profile.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            marker = state / "profile-applied"
            if not plan["profile_removed"]:
                manage.write(marker, "1\n", 0o600)
            apply_preferences(plan, home, True)
            if plan["profile_removed"]:
                marker.unlink(missing_ok=True)
    else:
        raise ValueError(f"Unknown user profile operation {action}.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"User profile: {error}")
