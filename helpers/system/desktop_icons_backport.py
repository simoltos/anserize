"""Install the floating desktop contribution on the supported Omarchy 4.5 image."""

import fcntl
import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path


ROOT = Path("/")
ASSET = Path("/usr/share/anser/desktop-icons-4.5.patch")
STATE = Path("/var/lib/anser/desktop-icons-backport.json")
MANIFEST = Path("usr/share/omarchy/shell/plugins/desktop-icons/manifest.json")
PRIVATE = Path("usr/share/omarchy/shell/plugins/anser-desktop-icons")
COMMAND = Path("usr/bin/omarchy-desktop-icons-anser")


def native_available():
    if not (ROOT / MANIFEST).is_file():
        return False
    result = subprocess.run(
        ["/usr/bin/anser", "_packages", "owner", "/" + str(MANIFEST)],
        stdout=subprocess.DEVNULL,
    )
    if result.returncode == 2:
        return False
    result.check_returncode()
    return True


def sections(patch):
    result = {}
    chunks = re.split(r"(?m)^diff --git ", patch)
    for chunk in chunks[1:]:
        a, b = chunk.splitlines()[0].split()
        path = Path(b.removeprefix("b/"))
        if a != "a/" + str(path) or b != "b/" + str(path) or path.is_absolute() or ".." in path.parts:
            raise ValueError(f"Invalid desktop backport path: {b}")
        result[path] = "diff --git " + chunk
    if not result:
        raise ValueError("The desktop backport has no files.")
    return result


def contents(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"Expected a regular desktop file at {path}.")
    if not path.exists():
        return None
    return path.read_bytes(), stat.S_IMODE(path.stat().st_mode)


def save(path, value):
    if value is None:
        path.unlink(missing_ok=True)
        return
    data, mode = value
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), mode)
            os.fsync(out.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def git_apply(stage, patch, *flags):
    return subprocess.run(
        ["git", "-c", "core.fileMode=true", "apply", "--whitespace=nowarn", *flags],
        cwd=stage, input=patch.encode(), capture_output=True,
    )


def plan(stage, previous, desired, native):
    changes = []
    for name in sorted(set(desired).union(*(p.keys() for p in previous))):
        private = name == COMMAND or name.is_relative_to(PRIVATE)
        if native and not private:
            # The newly installed Omarchy package owns its integration code.
            continue
        target = ROOT / name
        before = contents(target)
        staged = stage / name
        if before is not None:
            save(staged, before)
        new = desired.get(name)
        if new and git_apply(stage, new, "--reverse", "--check").returncode == 0:
            if private and before is not None:
                mode = 0o755 if "new file mode 100755\n" in new else 0o644
                if before[1] != mode:
                    changes.append((target, before, (before[0], mode)))
            continue
        old_versions = [p[name] for p in previous if name in p]
        for old in reversed(old_versions):
            if git_apply(stage, old, "--reverse", "--check").returncode == 0:
                git_apply(stage, old, "--reverse").check_returncode()
                break
        else:
            if not new and before is not None and not any(
                git_apply(stage, p, "--check").returncode == 0 for p in old_versions
            ):
                raise ValueError(f"Cannot release the locally changed desktop integration at {target}.")
        if new:
            if git_apply(stage, new).returncode:
                raise ValueError(f"Cannot apply the desktop integration to {target}. Check the installed version and local changes.")
        after = contents(staged)
        if before != after:
            changes.append((target, before, after))
    return changes


def _reconcile(enabled, apply):
    history = json.loads(STATE.read_text()) if STATE.is_file() else []
    if not enabled and not history:
        return
    native = native_available()
    patch = ASSET.read_text() if enabled and not native else None
    if patch:
        inventory = subprocess.check_output(["/usr/bin/anser", "_packages", "inventory"], text=True)
        version = json.loads(inventory).get("omarchy", "")
        if re.fullmatch(r"(?:[0-9]+:)?4\.6\.0-[0-9.]+", version):
            additions = [chunk for chunk in re.split(r"(?m)(?=^diff --git )", patch)
                         if chunk.startswith("diff --git ") and "\nnew file mode " in chunk]
            patch = "".join(additions) + ASSET.with_name("desktop-icons-4.6.patch").read_text()
        elif not re.fullmatch(r"(?:[0-9]+:)?4\.5\.0-[0-9.]+", version):
            raise ValueError(f"No desktop icons provider is available for Omarchy {version}.")
        if (ROOT / MANIFEST).exists():
            raise ValueError("A separate desktop icons preview is installed. Remove that preview before enabling the Anser backport.")
    if not patch and not history:
        return
    previous = [sections(p) for p in history]
    with tempfile.TemporaryDirectory(prefix="anser-icons-") as work:
        changes = plan(Path(work), previous, sections(patch) if patch else {}, native)
    if changes:
        action = "Install" if patch else "Remove"
        print(f"{action} the Omarchy desktop icons backport", flush=True)
    if not apply:
        return bool(changes)
    # Keep both patch versions during an upgrade. A retry can recognize a mixed installation.
    if patch and patch not in history:
        save(STATE, ((json.dumps([*history, patch]) + "\n").encode(), 0o644))
    for target, before, after in changes:
        if contents(target) != before:
            raise ValueError(f"The desktop file changed during apply: {target}. Retry the operation.")
        save(target, after)
    if patch:
        if history != [patch]:
            save(STATE, ((json.dumps([patch]) + "\n").encode(), 0o644))
    else:
        directory = ROOT / PRIVATE
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
        STATE.unlink(missing_ok=True)
    return bool(changes)


def ensure(enabled, apply=True):
    if not enabled and not STATE.exists():
        return False
    if not apply:
        return bool(_reconcile(enabled, False))
    STATE.parent.mkdir(parents=True, exist_ok=True)
    # The pacman hook and an independent Anser process can refresh the backport together.
    with STATE.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return bool(_reconcile(enabled, True))
