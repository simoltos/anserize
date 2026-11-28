"""Exclude providers from Omarchy's agent setup and usage panel."""

import json
import re
from pathlib import Path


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
