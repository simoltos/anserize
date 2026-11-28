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


def set_defaults(profile, skel, upstream, local):
    changed = False

    def write(path, content):
        nonlocal changed
        if path.is_file() and path.read_text() == content:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        # Replace a skeleton link without writing to its package file.
        if path.is_symlink():
            path.unlink()
        path.write_text(content)
        changed = True

    size = profile.get("ghostty", {}).get("font_size_pt")
    if size is not None:
        target = skel / "ghostty/config"
        source = target if target.is_file() else upstream / "config/ghostty/config"
        text = source.read_text()
        key = r"(?m)^[ \t]*font-size[ \t]*=[^\n]*$"
        entry = f"font-size = {int(size) if size == int(size) else size}"
        new, count = re.subn(key, entry, text)
        write(target, new if count else text.rstrip("\n") + "\n" + entry + "\n")

    desktop = profile.get("terminal", {}).get("default")
    if desktop is not None:
        target = skel / "xdg-terminals.list"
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

    replacements = profile.get("dock", {}).get("replace", {})
    if replacements:
        target = skel / "omarchy/shell.json"
        source = target if target.is_file() else upstream / "config/omarchy/shell.json"
        shell = json.loads(source.read_text())
        dock = shell.setdefault("dock", {})
        pins = dock.get("pinned")
        if pins is None:
            pins = json.loads((upstream / "config/omarchy/shell.json").read_text())[
                "dock"
            ]["pinned"]
        desired = []
        managed = set(replacements.values())
        for item in [*pins, *replacements.values()]:
            item = replacements.get(item, item)
            if item not in managed or item not in desired:
                desired.append(item)
        if desired != pins:
            dock["pinned"] = desired
            write(target, json_text(shell))

    menu = profile.get("menu", {})
    if menu:
        target = skel / "omarchy/extensions/omarchy-menu.jsonc"
        entries = jsonc(target.read_text()) if target.is_file() else {}
        original = json_text(entries)
        stock = jsonc((upstream / "default/omarchy/omarchy-menu.jsonc").read_text())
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
            if not choices or not set(visible).issubset(choices):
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
        if menu.get("browsers") == ["firefox"] and "remove.browser.firefox" in stock:
            entries.setdefault("remove.browser.firefox", {})["when"] = "false"
        if json_text(entries) != original:
            write(target, json_text(dict(sorted(entries.items()))))

    clear = profile.get("dictation", {}).get("clear_if")
    target = skel / "omarchy/defaults/dictation"
    if clear is not None and target.is_file() and target.read_text().strip() == clear:
        target.unlink()
        changed = True

    layout = profile.get("workspace", {}).get("default")
    if layout:
        write(
            skel.parent / ".local/state/omarchy/workspace-layouts/default.lua",
            f'o.workspace_mode({{ default = "{layout}" }})\n',
        )
    if profile.get("starship", {}).get("compact"):
        prompt = (local / "starship.toml").read_text()
        write(skel / "starship.toml", prompt)
        write(upstream / "config/starship.toml", prompt)
    return changed
