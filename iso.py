#!/usr/bin/env -S python3 -B
"""List and delete installation images in the project ISO directory."""

from contextlib import contextmanager
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

PROJECT = Path(__file__).resolve().parent
DIRECTORY = PROJECT / "iso"
LOCAL = PROJECT / ".local"
STATE = LOCAL / "state"
JOURNAL = STATE / "iso-operation.json"


def name(value):
    if (Path(value).name != value or value.startswith(".") or "\\" in value
            or not value.lower().endswith(".iso")
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError(f"Use an ISO file name without a directory: {value!r}")
    return value


def images():
    with os.scandir(DIRECTORY) as entries:
        return sorted(name(entry.name) for entry in entries
                      if entry.name.lower().endswith(".iso") and entry.is_file(follow_symlinks=False))


def select(requested=None):
    names = images()
    if len(names) > 1:
        raise ValueError("Keep one ISO in iso/. Use ./iso.py list and ./iso.py delete NAME.iso.")
    if requested is not None and name(requested) not in names:
        raise ValueError(f"ISO file not found in iso/: {requested}")
    return names[0] if names else None


def identity(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Use a regular file: {path}")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(path, data):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, filename = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(filename, path)
        sync_dir(path.parent)
    finally:
        Path(filename).unlink(missing_ok=True)


def save_record(path, data):
    save(path, (json.dumps(data, sort_keys=True) + "\n").encode())


def sidecars(path):
    return {ext: identity(Path(str(path) + ext)) for ext in (".sha256", ".sig")}


def remove_known(path, stamp):
    if stamp is None:
        return
    current = identity(path)
    if current is None:
        return
    if current != stamp:
        raise ValueError(f"The file changed during the operation: {path}")
    path.unlink()


def write_checksum(path, checksum, previous):
    side = Path(str(path) + ".sha256")
    data = f"{checksum}  {path.name}\n".encode()
    existing = identity(side)
    if existing is not None and side.read_bytes() == data:
        return
    if existing is not None and existing != previous:
        raise ValueError(f"The checksum file changed: {side}")
    save(side, data)


def finish(job):
    source = DIRECTORY / name(job["source"]) if job["source"] else None
    if job["action"] == "publish":
        target = DIRECTORY / name(job["target"])
        if identity(target) != job["published"]:
            if (source is not None and identity(source) != job["before"]
                    or source != target and identity(target) is not None):
                raise ValueError("The active ISO changed during publication.")
            # The rename did not happen. The previous ISO is still active.
            return
        write_checksum(target, job["sha256"], job["sides"].get(".sha256") if target == source else None)
    elif job["action"] == "delete":
        target = None
    else:
        raise ValueError("Invalid ISO operation record.")
    if source is not None:
        if source != target:
            remove_known(source, job["before"])
        for ext, stamp in job["sides"].items():
            if ext not in (".sig", ".sha256"):
                raise ValueError("Invalid ISO companion file.")
            if source != target or ext != ".sha256":
                remove_known(Path(str(source) + ext), stamp)
    sync_dir(DIRECTORY)


def recover():
    if identity(JOURNAL) is not None:
        finish(json.loads(JOURNAL.read_bytes()))
        JOURNAL.unlink()
        sync_dir(STATE)


@contextmanager
def locked():
    DIRECTORY.mkdir(exist_ok=True)
    fd = os.open(DIRECTORY, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        recover()
        yield fd
    finally:
        os.close(fd)


def publish(candidate, target, source, before, sides, checksum):
    if source is not None and (identity(source) != before or sidecars(source) != sides):
        raise ValueError("The selected ISO or a companion file changed during preparation.")
    if source != target and (identity(target) is not None or any(sidecars(target).values())):
        raise ValueError(f"The output or a companion file already exists: {target.name}")
    with candidate.open("rb") as stream:
        os.fsync(stream.fileno())
    job = dict(action="publish", source=source.name if source else None, before=before,
               sides=sides, target=target.name, published=identity(candidate), sha256=checksum)
    save_record(JOURNAL, job)
    if source == target:
        os.replace(candidate, target)
    else:
        os.link(candidate, target)
    sync_dir(DIRECTORY)
    recover()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("list")
    commands.add_parser("delete").add_argument("isoname")
    args = parser.parse_args()
    with locked():
        if args.action == "list":
            for item in images():
                print(item)
        else:
            path = DIRECTORY / name(args.isoname)
            stamp = identity(path)
            if stamp is None:
                raise ValueError(f"ISO file not found in iso/: {path.name}")
            save_record(JOURNAL, dict(action="delete", source=path.name, before=stamp, sides=sidecars(path)))
            recover()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"Error: {error}")
