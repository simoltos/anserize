"""Set the desktop defaults for a new home directory."""

import json
import re


def jsonc(text):
    tokens = r'"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*[\s\S]*?\*/'
    text = re.sub(tokens, lambda m: m[0] if m[0].startswith('"') else " ", text)
    tokens = r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])'
    return json.loads(re.sub(tokens, lambda m: "" if m[0] == "," else m[0], text))


def json_text(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


AWAKE_ON = "trigger.toggle.idle-lock-on"
AWAKE_OFF = "trigger.toggle.idle-lock-off"
AWAKE_FOR = "trigger.toggle.anser-awake-for"
AWAKE_MENU = {
    AWAKE_ON: {"icon": "", "label": "Stay Awake",
               "when": '[[ ! -f "$XDG_RUNTIME_DIR/anser-stay-awake.active" ]]', "action": "anser stay-awake on"},
    AWAKE_OFF: {"icon": "", "label": "Allow Sleep",
                "when": '[[ -f "$XDG_RUNTIME_DIR/anser-stay-awake.active" ]]', "action": "anser stay-awake off"},
    AWAKE_FOR: {"icon": "", "label": "Stay Awake for…",
                "action": 'duration=$(omarchy-menu-input "Keep awake for (e.g. 30m, 2h)") && anser stay-awake on "$duration"'},
}


def set_defaults(profile, config, upstream, local, writer=None):
    changed = False

    def write(path, content):
        nonlocal changed
        if writer is not None:
            changed |= writer(path, content)
            return
        if content is None:
            if path.exists():
                path.unlink()
                changed = True
            return
        if path.is_file() and path.read_text() == content:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        # Replace a skeleton link without writing to its package file.
        if path.is_symlink():
            path.unlink()
        path.write_text(content)
        changed = True

    desktop = profile.get("terminal", {}).get("default")
    if desktop is not None:
        target = config / "xdg-terminals.list"
        lines = target.read_text().splitlines() if target.is_file() else []
        choices = [
            line.strip()
            for line in lines
            if line.strip() and not line.lstrip().startswith("#")
        ]
        if not choices or choices[0] != desktop:
            write(
                target,
                "\n".join(
                    [desktop, *(line for line in lines if line.strip() != desktop)]
                )
                + "\n",
            )

    menu = profile.get("menu", {})
    if menu:
        target = config / "omarchy/extensions/omarchy-menu.jsonc"
        entries = jsonc(target.read_text()) if target.is_file() else {}
        original = json_text(entries)
        stock = jsonc((upstream / "default/omarchy/omarchy-menu.jsonc").read_text())
        for key, fields in AWAKE_MENU.items():
            if menu.get("system_awake"):
                if key != AWAKE_FOR and key not in stock:
                    raise ValueError(f"This Omarchy version has no Stay Awake menu entry {key}.")
                entry = entries.setdefault(key, {})
                for field, value in fields.items():
                    # Omarchy supplies empty icons and raw IDs for partial menu rows.
                    if field in ("icon", "label"):
                        entry.setdefault(field, value)
                    else:
                        entry[field] = value
            elif key in entries and (entries[key].get("action") == fields["action"] or
                                     ("when" in fields and entries[key].get("when") == fields["when"])):
                for field, value in fields.items():
                    if entries[key].get(field) == value:
                        del entries[key][field]
                if not entries[key]:
                    del entries[key]
        for option, section in (
            ("terminals", "install.terminal."),
            ("terminals", "setup.default.terminal."),
            ("browsers", "install.browser."),
            ("browsers", "setup.default.browser."),
            ("dictation", "setup.default.dictation."),
        ):
            visible = menu.get(option)
            if visible is None:
                continue
            choices = {
                key.removeprefix(section) for key in stock if key.startswith(section)
            }
            if not choices:
                raise ValueError(
                    f"The ISO does not have the selected menu: {section}"
                )
            for name in choices:
                key = section + name
                if name not in visible:
                    entries.setdefault(key, {})["when"] = "false"
                elif entries.get(key, {}).get("when") == "false":
                    del entries[key]["when"]
                    if not entries[key]:
                        del entries[key]
        section = "setup.default.dictation"
        if menu.get("dictation") == [] and section in stock:
            entries.setdefault(section, {})["when"] = "false"
        elif "dictation" in menu and entries.get(section, {}).get("when") == "false":
            del entries[section]["when"]
            if not entries[section]:
                del entries[section]
        remove = "remove.browser.firefox"
        if menu.get("browsers") == ["firefox"] and remove in stock:
            entries.setdefault(remove, {})["when"] = "false"
        elif entries.get(remove, {}).get("when") == "false":
            del entries[remove]["when"]
            if not entries[remove]:
                del entries[remove]
        if json_text(entries) != original:
            write(target, json_text(dict(sorted(entries.items()))))

    clear = profile.get("dictation", {}).get("clear_if")
    target = config / "omarchy/defaults/dictation"
    selected = profile.get("dictation", {}).get("default")
    if selected and selected != "none":
        write(target, selected + "\n")
    elif writer is not None or (clear is not None and target.is_file() and target.read_text().strip() == clear):
        if "dictation" in profile:
            write(target, None)

    if "starship" in profile:
        target = config / "starship.toml"
        if profile["starship"].get("compact"):
            write(target, (local / "starship.toml").read_text())
        elif target.is_file():
            write(target, (upstream / "config/starship.toml").read_text())
    return changed
