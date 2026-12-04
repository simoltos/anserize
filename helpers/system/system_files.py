"""Keep the stock contents of files managed by the system profile."""

import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat


def snapshot(path):
    if path.is_symlink():
        return {"link": os.readlink(path)}
    if path.is_file():
        return {"data": base64.b64encode(path.read_bytes()).decode(),
                "mode": stat.S_IMODE(path.stat().st_mode)}
    if path.exists():
        raise ValueError(f"Expected a regular system file at {path}.")
    return None


def digest(value):
    data = json.dumps(value, sort_keys=True).encode()
    return hashlib.sha256(data).hexdigest()


class SystemFiles:
    def __init__(self, path, write, policy, refreshed):
        self.path = path
        self.store = write
        self.policy = digest(policy)
        self.refreshed = refreshed

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = (self.path.parent / "system-files.lock").open("a")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX)
            saved = json.loads(self.path.read_text()) if self.path.is_file() else {}
            self.old_policy = saved.get("profile")
            self.files = saved.get("files", {})
            if self.refreshed:
                # Package hooks run after new copies of package files have been extracted.
                for name, record in list(self.files.items()):
                    current = snapshot(Path(name))
                    if "applied" in record and record["applied"] != digest(current):
                        del self.files[name]
                self.save()
            if self.old_policy != self.policy:
                self.restore()
            return self
        except BaseException:
            self.lock.close()
            raise

    def __exit__(self, kind, value, trace):
        try:
            if kind is None:
                self.old_policy = self.policy
                self.save()
        finally:
            self.lock.close()

    def save(self):
        data = {"profile": self.old_policy, "files": self.files}
        self.store(self.path, json.dumps(data, sort_keys=True) + "\n", 0o600)

    def restore(self):
        for name, record in list(self.files.items()):
            path = Path(name)
            original = record["original"]
            current = snapshot(path)
            if current == original:
                continue
            # A package may have removed the already-restored stock file.
            if current is None and record.get("applied", digest(None)) != digest(None):
                continue
            if original is None:
                path.unlink(missing_ok=True)
            elif "link" in original:
                path.unlink(missing_ok=True)
                path.symlink_to(original["link"])
            else:
                self.store(path, base64.b64decode(original["data"]), original["mode"])
        self.files.clear()
        self.save()

    def write(self, path, data, mode=None):
        before = snapshot(path)
        if isinstance(data, str):
            data = data.encode()
        if data is None and before is None:
            return False
        if data is not None and before and "data" in before:
            if before["data"] == base64.b64encode(data).decode() and (mode is None or before["mode"] == mode):
                return False
        name = str(path)
        if name not in self.files:
            self.files[name] = {"original": before}
            self.save()
        if data is None:
            path.unlink()
            changed = True
        else:
            changed = self.store(path, data, mode)
        self.files[name]["applied"] = digest(snapshot(path))
        self.save()
        return changed
