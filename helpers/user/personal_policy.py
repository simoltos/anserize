"""Apply the account's application choices and mise policy."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib
import uuid

from agent_install import ASSETS as AGENT_ASSETS, present, restore
from files import file_defaults, set_entries, user_file
from defaults import set_defaults


def agent_panel(home, allowed, upstream, apply, write):
    path = home / ".config/omarchy/shell.json"
    stock = upstream / "config/omarchy/shell.json"
    config = json.loads((path if path.exists() else stock).read_text())
    layout = config.get("bar", {}).get("layout", {})
    clone = "anser.agents"
    target = home / ".config/omarchy/plugins" / clone
    src = upstream / "shell/plugins/agents"
    changed = False
    if allowed is not None:
        panel = (src / "Panel.qml").read_text()
        # Include only declared providers in both the picker and the account view.
        pattern = r'(readonly property var (?:signInProviders|addProviders): \[\n.*?^  \])'
        panel, count = re.subn(pattern, lambda m: m[0] + ".filter(p => " + json.dumps(allowed) +
                               ".includes(p.providerId))", panel, flags=re.M | re.S)
        if count != 1:
            raise ValueError("Unsupported Omarchy agent picker.")
        panel = re.sub(r"(readonly property var ownModelOffers:) \{.*?^  }", r"\1 []", panel, flags=re.M | re.S)
        panel = panel.replace('localModelLines: root.localModelLines', 'localModelLines: []')
        panel = panel.replace('import "../panels/', 'import "upstream-panels/')
        main = (src / "Main.qml").read_text()
        anchor = 'function providerEnabled(id) {'
        if main.count(anchor) != 1:
            raise ValueError("Unsupported Omarchy agent panel.")
        main = main.replace(anchor, anchor + "\n    if (!" + json.dumps(allowed) + ".includes(id)) return false")
        manifest = json.loads((src / "manifest.json").read_text())
        manifest.update(id=clone, name="Anser agents", omarchy={"clonedFrom": "omarchy.agents"})
        files = {"Panel.qml": panel, "Main.qml": main, "manifest.json": json.dumps(manifest, indent=2)+"\n"}
        links = {item.name: item for item in src.iterdir() if item.name not in files}
        links["upstream-panels"] = src.parent / "panels"
        for name, item in links.items():
            link = target / name
            if link.is_symlink() and link.readlink() != item:
                raise ValueError(f"Unexpected agent plugin link {link}")
            if not link.is_symlink():
                changed = True
                if apply:
                    target.mkdir(parents=True, exist_ok=True)
                    link.symlink_to(item)
        for name, content in files.items():
            dest = target / name
            if not dest.is_file() or dest.read_text() != content:
                changed = True
                if apply:
                    write(dest, content)

    old_id, new_id = ("omarchy.agents", clone) if allowed is not None else (clone, "omarchy.agents")
    for entries in layout.values():
        for i, entry in enumerate(entries):
            if (entry.get("id") if isinstance(entry, dict) else entry) == old_id:
                entries[i] = dict(entry, id=new_id) if isinstance(entry, dict) else new_id
                changed = True
    if changed:
        print("agents.panel: " + (", ".join(allowed) if allowed is not None else "Omarchy default"))
        if apply:
            write(user_file(path), json.dumps(config, indent=2, ensure_ascii=False)+"\n")


def launcher_entries(home, names, apply, write):
    directory = home / ".local/share/applications"
    state = home / ".local/state/anser/launcher-overrides.json"
    owned = json.loads(state.read_text()) if state.is_file() else {}
    names = set(names)
    # Omarchy can seed a Pi launcher solely because a lazy mise shim exists.
    if not present(home, "pi"):
        names.add("omarchy-agent-pi")
    for name in sorted(names | owned.keys()):
        if not re.fullmatch(r"[\w@+. -]+", name) or name.startswith("."):
            raise ValueError("Invalid launcher ID.")
        path = directory / (name + ".desktop")
        current = path.read_text() if path.is_file() else None
        record = owned.get(name, {})
        original = record.get("original") if record and current == record["managed"] else current
        desired = original
        if name in names:
            system = Path("/usr/share/applications") / path.name
            source = original if original is not None else system.read_text() if system.is_file() else None
            if source is not None:
                desired = set_entries(source, "Desktop Entry", {"NoDisplay": "true"})
        if current != desired:
            print(f"menu.apps.exclude: {'hide' if name in names else 'restore'} {name}")
            if apply:
                if name in names:
                    owned[name] = {"original": original, "managed": desired}
                    write(state, json.dumps(owned)+"\n", 0o600)
                write(user_file(path), desired)
        if name not in names and apply and name in owned:
            del owned[name]
            write(state, json.dumps(owned)+"\n", 0o600)


def roles(home, desired, apply, write):
    state = home / ".local/state/anser/application-roles.json"
    previous = json.loads(state.read_text()) if state.is_file() else {}
    effective = dict.fromkeys(previous)
    effective.update(desired)
    cfg = home / ".config"

    def update(path, content):
        old = path.read_text() if path.is_file() else None
        if old == content:
            return False
        print(f"Application defaults in {path.name}: " + ", ".join(f"{r}={v or 'inherited'}" for r,v in effective.items()))
        if apply:
            write(user_file(path), content)
        return True

    if effective:
        if apply:
            write(state, json.dumps(previous | desired)+"\n", 0o600)
        for path in {cfg/"mimeapps.list", *cfg.glob("*-mimeapps.list")}:
            file_defaults(path, effective, update)
        if "terminal" in desired:
            set_defaults({"terminal": {"default": desired["terminal"]}}, cfg, None, None, writer=update)
        elif previous.get("terminal"):
            path = cfg/"xdg-terminals.list"
            if path.is_file():
                update(path, "".join(l for l in path.read_text().splitlines(True) if l.strip()!=previous["terminal"]))
        if "editor" in effective:
            update(home/".local/state/omarchy/defaults/editor", "nvim\n" if desired.get("editor") else None)
        if apply:
            write(state, json.dumps(desired)+"\n", 0o600)


def toml_option(value):
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{json.dumps(k)} = {toml_option(v)}" for k, v in value.items()) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(toml_option(v) for v in value) + "]"
    return json.dumps(value, ensure_ascii=False)


def edit_codex_table(contents, value):
    # Let mise locate the key, including inline and quoted tables. Edit a
    # private copy so a diff never changes the account's mise state.
    with tempfile.TemporaryDirectory() as work:
        source = Path(work) / "mise.toml"
        source.write_text(contents)
        marker = "anser_" + uuid.uuid4().hex
        command = (["config", "set", "--file", source, "--type", "string", "tools.codex", marker]
                   if value is not None else ["unuse", "--no-prune", "--path", source, "codex"])
        subprocess.run(["/usr/bin/mise", *command], cwd=work, check=True, capture_output=True,
                       env={"PATH": "/usr/bin:/bin", "HOME": work, "MISE_OFFLINE": "1",
                            "MISE_TRUSTED_CONFIG_PATHS": work})
        text = source.read_text()
    if value is None:
        if "codex" in tomllib.loads(text).get("tools", {}):
            raise ValueError("Cannot remove the managed Codex setting.")
        return text
    token = json.dumps(marker)
    if text.count(token) != 1:
        raise ValueError("Cannot locate the Codex setting in the edited mise configuration.")
    result = text.replace(token, toml_option(value))
    if tomllib.loads(result)["tools"]["codex"] != value:
        raise ValueError("Cannot verify the edited Codex configuration.")
    return result


def mise_policy(home, policy, apply, write):
    path = home / ".config/mise/config.override.toml"
    original = path.read_text() if path.is_file() else ""
    start, end = "# Anser Codex policy\n", "# End Anser Codex policy\n"
    base, marker, tail = original.partition(start)
    if marker:
        _, closed, rest = tail.partition(end)
        if not closed or start in rest:
            raise ValueError(f"Invalid managed Codex policy in {path}.")
        base += rest
    saved = "# Anser previous tools.codex = "
    lines = base.splitlines(keepends=True)
    records = [line for line in lines if line.startswith(saved)]
    if len(records) > 1:
        raise ValueError(f"Repeated Codex policy record in {path}.")
    if records:
        lines.remove(records[0])
        base = "".join(lines)
    current = tomllib.loads(base).get("tools", {}).get("codex")
    previous = json.loads(records[0][len(saved):]) if records else current
    content = base
    if policy:
        # A separate override outranks mise use -g. Keep the vendor options
        # (in particular its lazy installation and cooldown).
        options = {}
        configs = [Path("/etc/mise/config.toml"), *sorted(Path("/etc/mise/conf.d").glob("*.toml")),
                   *sorted((home / ".config/mise/conf.d").glob("*.toml")), home / ".config/mise/config.toml"]
        for file in configs:
            if not file.is_file():
                continue
            vendor = tomllib.loads(file.read_text()).get("tools", {}).get("codex")
            if isinstance(vendor, dict):
                options.update(vendor)
            elif isinstance(vendor, str):
                options["version"] = vendor
        if isinstance(previous, dict):
            options.update(previous)
        elif isinstance(previous, str):
            options["version"] = previous
        options.setdefault("version", "latest")
        options.update(policy)
        need_editor = bool(records) or previous is not None
        if not need_editor:
            content = base + ("" if not base or base.endswith("\n") else "\n") + start + "[tools.codex]\n"
            for key, value in options.items():
                content += f"{json.dumps(key)} = {toml_option(value)}\n"
            content += end
            try:
                tomllib.loads(content)
            except tomllib.TOMLDecodeError:
                # A pre-existing inline tools table cannot be reopened.
                need_editor = True
        if need_editor:
            content = edit_codex_table(base, options).rstrip("\n") + "\n" + saved + json.dumps(previous) + "\n"
    elif records:
        content = edit_codex_table(base, previous)
    if content != original:
        print(f"agents.codex: {policy or 'Omarchy defaults'}")
        if apply:
            write(user_file(path), content or None)
    version = policy.get("version", "latest")
    if version != "latest":
        result = subprocess.run(["mise","where",f"codex@{version}"], cwd=home, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, env=dict(os.environ, MISE_OFFLINE="1"))
        if result.returncode:
            print(f"Install Codex {version}")
            if apply:
                manifest = AGENT_ASSETS / "codex/seed.json"
                seed = json.loads(manifest.read_text()) if manifest.is_file() else {}
                if seed.get("version") == version:
                    restore(home, "codex", seed)
                else:
                    subprocess.run(["mise","install",f"codex@{version}"], cwd=home, check=True)


def reconcile(plan, home, upstream, apply, write):
    roles(home, plan.get("roles", {}), apply, write)
    launcher_entries(home, plan["menu"]["exclude"], apply, write)
    agent_panel(home, plan.get("agents", {}).get("panel"), upstream, apply, write)
    mise_policy(home, plan.get("codex_policy", {}), apply, write)
