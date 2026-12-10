"""Exclude providers from Omarchy's agent setup and usage panel."""

import fcntl
import json
import os
import re
from pathlib import Path

if __package__:
    from . import agent_install
else:
    import agent_install


def reconcile_user(policy, home, apply, write, declarative=False):
    state = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / "anser/default-agent.json"
    if not (declarative or policy.get("install") or policy.get("default") or state.is_file()):
        return
    if not apply:
        user_settings(policy, home, state, False, write, declarative)
        return
    if not os.geteuid():
        raise ValueError("Apply the agent settings as the desktop user.")
    state.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # User provisioning can run while an administrator applies the profile.
    lock = os.open(state.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        user_settings(policy, home, state, True, write, declarative)
    finally:
        os.close(lock)


def user_settings(policy, home, state, apply, write, declarative):
    for name in policy.get("install", []):
        agent_install.ensure(home, name, apply)
    desired = policy.get("default")
    path = home / ".config/omarchy/defaults/agent"
    current = path.read_text() if path.exists() else None
    if declarative:
        target = desired + "\n" if desired else None
        if current != target:
            before = current.strip() if current else "no agent selected"
            print(f"Default agent: {before} -> {desired or 'no agent selected'}", flush=True)
            if apply and target is None:
                path.unlink(missing_ok=True)
            elif apply:
                write(path, target)
        if apply:
            state.unlink(missing_ok=True)
        return
    if not desired and not state.is_file():
        return
    saved = json.loads(state.read_text()) if state.is_file() else None
    if desired:
        target = desired + "\n"
        if current == target and (not saved or saved["managed"] == target):
            return
        print(f"{'Set' if apply else 'Would set'} default agent to {desired} for {home.name}", flush=True)
        if apply:
            original = saved["previous"] if saved else current
            write(state, json.dumps({"previous": original, "managed": target}) + "\n", 0o600)
            write(path, target)
    elif saved:
        print(f"{'Release' if apply else 'Would release'} default agent for {home.name}", flush=True)
        if apply:
            if current == saved["managed"]:
                if saved["previous"] is None:
                    path.unlink(missing_ok=True)
                else:
                    write(path, saved["previous"])
            state.unlink()


def panel_changes(upstream, hidden):
    """Return the QML edits that affect only the top bar agent panel."""
    folder = upstream / "shell/plugins/agents"
    panel = folder / "Panel.qml"
    main = folder / "Main.qml"
    marker = "// Anser panel: "
    choices = re.compile(r"(?ms)(^  readonly property var (?:addProviders|signInProviders): \[\n)(.*?)(^  \])")
    row = re.compile(r'(?m)^([ \t]*)(?:// Anser panel: )?(\{ providerId: "([^"]+)",[^\n]+)$')

    def filter_row(match):
        indent, entry, name = match.groups()
        return indent + (marker if name in hidden else "") + entry

    if panel.is_file() or hidden:
        original = panel.read_text()
        updated, count = choices.subn(
            lambda part: part[1] + row.sub(filter_row, part[2]) + part[3], original
        )
        if hidden and count != 1:
            raise ValueError(f"Cannot identify the account choices in {panel}.")
        if updated != original:
            yield panel, updated

    if main.is_file() or hidden:
        original = main.read_text()
        guard = r"(?m)^    if \(\[[^\n]*\]\.includes\(id\)\) return false // Anser panel\n"
        updated = re.sub(guard, "", original)
        if hidden:
            anchor = "  function providerEnabled(id) {\n"
            if updated.count(anchor) != 1:
                raise ValueError(f"Cannot identify the provider check in {main}.")
            code = f"    if ({json.dumps(hidden)}.includes(id)) return false // Anser panel\n"
            updated = updated.replace(anchor, anchor + code)
        if updated != original:
            yield main, updated


def set_login_feedback(write):
    path = Path("/usr/bin/omarchy-agent-account-add")
    text = path.read_text()
    # Backport the 4.5 helper. Let newer installation logic take over.
    stock = '''if omarchy-cmd-missing "$provider"; then
  say "$(omarchy-i18n agents.installingCli "$name")"
  if [[ $events == "true" ]]; then
    mise use -g "$package" >/dev/null 2>&1 || fail "$(omarchy-i18n agents.installCliFailed "$name")"
  else
    mise use -g "$package" || exit 1
  fi
fi
'''
    if stock not in text:
        return False
    setup = '''cli_missing() {
  local mise_data=${MISE_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/mise}
  local command directory
  command=$(type -P "$provider") || return 0
  case "$command" in
    "$mise_data"/shims/*|"$mise_data"/command-wrappers/bin/*) ;;
    *) return 1 ;;
  esac
  mise where "$package" >/dev/null 2>&1 && return 1

  local IFS=:
  for directory in $PATH; do
    case "$directory" in
      "$mise_data"/shims|"$mise_data"/command-wrappers/bin) continue ;;
    esac
    [[ -x "${directory:-.}/$provider" && -f "${directory:-.}/$provider" ]] && return 1
  done
  return 0
}

if cli_missing; then
  say "$(omarchy-i18n agents.installingCli "$name")"
  install=(mise use -g "$package")
  if omarchy-mise-default-tools declares "$package"; then
    install=(mise install "$package")
  fi
  if [[ $events == "true" ]]; then
    interruptible "${install[@]}" >/dev/null 2>&1 || fail "$(omarchy-i18n agents.installCliFailed "$name")"
  else
    interruptible "${install[@]}" || exit 1
  fi
fi
'''
    text = text.replace(stock, setup, 1)
    text = re.sub(
        r'(?m)^([ \t]+interruptible env [^\n]+ "\$\{login_command\[@\]\}")(?= \|\||$)',
        r"\1 2>&1",
        text,
    )
    return write(path, text)


def set_agents(excluded, upstream, write):
    folder = upstream / "shell/plugins/agents"
    path = folder / "Panel.qml"
    choices = "|".join(map(re.escape, excluded))
    text = re.sub(
        rf'(?m)^[ \t]*\{{ providerId: "(?:{choices})", providerName: "[^"]+" \}},?\n',
        "",
        path.read_text(),
    )
    changed = write(path, text)

    path = folder / "Main.qml"
    text = path.read_text()
    anchor = "  function providerEnabled(id) {\n"
    line = f"    if ({json.dumps(excluded)}.includes(id)) return false\n"
    if line not in text:
        if anchor not in text:
            raise ValueError("Cannot find the agent provider check.")
        changed |= write(path, text.replace(anchor, anchor + line, 1))

    path = Path("/usr/bin/omarchy-agent-usage-update")
    text = path.read_text()
    anchor = '  local agent="$1"\n'
    line = f'  case "$agent" in {choices}) return 1 ;; esac\n'
    if line not in text:
        changed |= write(path, text.replace(anchor, anchor + line, 1))

    path = Path("/usr/bin/omarchy-agent-account-add")
    text = path.read_text()
    if "grok" in excluded:
        text = text.replace("for p in claude codex grok; do", "for p in claude codex; do")
    anchor = "# The provider can be left out when it's your default agent:\n"
    guard = (
        f'case "${{1:-}}" in {choices}) echo "This agent is disabled." >&2; exit 1 ;; esac\n'
    )
    if guard not in text:
        text = text.replace(anchor, guard + "\n" + anchor, 1)
    if "grok" in excluded:
        # An existing selection must not turn an implicit account label into a Grok login.
        text = text.replace(' || $default == "grok"', "")
    changed |= write(path, text)

    menu = upstream / "default/omarchy/omarchy-menu.jsonc"
    rows = {
        "grok": ("setup.default.agent.grok",),
        "grokbot": ("install.ai.grok-bot", "remove.ai.grok-bot"),
    }
    ids = [item for provider in excluded for item in rows[provider]]
    pattern = r'(?m)^[ \t]*"(?:' + "|".join(map(re.escape, ids)) + r')":.*\n'
    changed |= write(menu, re.sub(pattern, "", menu.read_text()))

    if "grok" in excluded:
        tools = Path("/etc/mise/conf.d/omarchy-tools.toml")
        if tools.is_file():
            changed |= write(tools, re.sub(r"(?m)^grok[ \t]*=.*\n", "", tools.read_text()))
        wrappers = Path("/etc/mise/conf.d/omarchy-agent-accounts.toml")
        if wrappers.is_file():
            changed |= write(
                wrappers,
                re.sub(r"(?m)^\[wrappers\.grok\]\n(?:[^\[\n][^\n]*\n)*", "", wrappers.read_text()),
            )
    return changed
