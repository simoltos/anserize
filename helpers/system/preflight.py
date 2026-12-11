#!/usr/bin/python3 -BI
"""Run the prepared libalpm transaction on a private copy of the Omarchy root."""

import fcntl
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile


WORK = Path("/var/lib/anser/preflight")
LOADER = "/usr/lib/ld-linux-x86-64.so.2"


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def copy(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    run("/usr/bin/cp", "--reflink=auto", "-a", "--", source, destination)


def inside(root, path):
    if not path.is_absolute():
        raise ValueError(f"Expected an absolute package path: {path}")
    result = root / path.relative_to("/")
    if not result.resolve().is_relative_to(root):
        raise ValueError(f"Path leaves the trial installation: {path}")
    return result


def archives(plan):
    for package in plan["add"].values():
        name = package.get("archive")
        if name:
            if Path(name).name != name or name in (".", ".."):
                raise ValueError(f"Invalid package archive name: {name}")
            yield name, package.get("sha256")


def prepare(root, request):
    db = Path(request["database"]).resolve(strict=True)
    dest = inside(root, db)
    dest.mkdir(parents=True, exist_ok=True)
    # libalpm holds the original lock until the trial and the live commit finish.
    # Only the copy of the lock may be removed.
    (dest / "db.lck").unlink(missing_ok=True)
    (dest / ".anser-db.lck").unlink(missing_ok=True)
    for name in ("local", "sync"):
        directory = db / name
        if not directory.is_dir():
            continue
        mount = run("/usr/bin/findmnt", "-n", "-o", "TARGET", "-T", directory,
                    capture_output=True, text=True).stdout.strip()
        if mount != "/" or not (dest / name).is_dir():
            target = inside(root, directory)
            if target.is_dir():
                shutil.rmtree(target)
            copy(directory, target)

    resolver = root / "etc/resolv.conf"
    resolver.unlink(missing_ok=True)
    if Path("/etc/resolv.conf").is_file():
        resolver.write_bytes(Path("/etc/resolv.conf").read_bytes())

    caches = [Path(path).resolve() for path in request["caches"]]
    if not caches:
        raise ValueError("The package configuration has no cache directory.")
    for cache in caches:
        inside(root, cache).mkdir(parents=True, exist_ok=True)
    for name, sha in archives(request["plan"]):
        for cache in caches:
            src_archive = cache / name
            if src_archive.is_file() and sha and checksum(src_archive).hex() != sha:
                # The snapshot can already contain the damaged cache entry.
                inside(root, src_archive).unlink(missing_ok=True)
                inside(root, cache / (name + ".sig")).unlink(missing_ok=True)
                continue
            for filename in (name, name + ".sig"):
                src = cache / filename
                dst = inside(root, src)
                if src.is_file() and not dst.is_file():
                    copy(src, dst)
    # Firmware variables belong to the running machine. The trial deploys the
    # actual EFI binaries to its private ESP. Leave NVRAM registration for the
    # platform's live boot verification.
    native = root / "usr/share/libalpm/hooks/80-limine-efi-deploy.hook"
    override = root / "etc/pacman.d/hooks" / native.name
    if native.is_file() and not override.exists():
        hook = native.read_text()
        if "Exec = /usr/bin/limine-install\n" in hook:
            override.parent.mkdir(parents=True, exist_ok=True)
            override.write_text(hook.replace("Exec = /usr/bin/limine-install\n",
                                             "Exec = /usr/bin/limine-install --no-efi-register\n"))
    for file in request["packages"].get("pinned_files", []):
        for path in (Path(file), Path(file + ".sig")):
            dest = inside(root, path)
            if not dest.is_file():
                copy(path, dest)
    return caches


@contextmanager
def trial_boot(root):
    if not os.path.ismount("/boot"):
        yield None
        return
    boot = inside(root, Path("/boot"))
    boot.mkdir(exist_ok=True)
    filesystem = run("/usr/bin/findmnt", "-n", "-o", "FSTYPE", "/boot", text=True, capture_output=True)
    if filesystem.stdout.strip() != "vfat":
        run("/usr/bin/cp", "--reflink=auto", "-a", "--", "/boot/.", boot)
        yield boot
        return
    # Limine and mkinitcpio check the mount and its filesystem type. Format only a
    # fresh sparse file. No block device from the running system enters the trial.
    image = WORK / "efi.img"
    usage = os.statvfs("/boot")
    with image.open("wb") as disk:
        disk.truncate(usage.f_frsize * usage.f_blocks)
    try:
        run("/usr/bin/mkfs.fat", "-F", "32", image)
        run("/usr/bin/mount", "-t", "vfat", "-o", "loop,nosuid,nodev", image, boot)
        try:
            run("/usr/bin/cp", "-r", "--preserve=timestamps", "--", "/boot/.", boot)
            yield boot
        finally:
            run("/usr/bin/umount", boot)
    finally:
        image.unlink(missing_ok=True)


def sandbox(root, boot, *, network=False):
    args = ["/usr/bin/bwrap", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--new-session",
            "--die-with-parent", "--bind", root, "/", "--proc", "/proc", "--dev", "/dev",
            "--ro-bind", "/sys", "/sys", "--tmpfs", "/run", "--perms", "0755", "--dir", "/run/lock", "--perms", "1777", "--tmpfs", "/tmp",
            "--tmpfs", "/home", "--tmpfs", "/root", "--dir", "/run/anser-trial", "--chdir", "/",
            "--clearenv", "--setenv", "PATH", "/usr/bin:/bin:/usr/share/omarchy/bin",
            "--setenv", "HOME", "/root", "--setenv", "LC_ALL", "C",
            "--setenv", "OMARCHY_PATH", "/usr/share/omarchy", "--setenv", "SYSTEMD_OFFLINE", "1",
            "--cap-drop", "ALL"]
    if not network:
        args.append("--unshare-net")
    for key in ("TERM", "COLORTERM", "NO_COLOR"):
        if key in os.environ:
            args.extend(("--setenv", key, os.environ[key]))
    if boot:
        args.extend(("--bind", boot, "/boot"))
    # libalpm changes file ownership, drops download privileges and runs chrooted hooks.
    for cap in ("CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "SETUID", "SETGID", "SETFCAP", "SYS_CHROOT"):
        args.extend(("--cap-add", "CAP_" + cap))
    return args


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def save_archives(root, caches, plan):
    for name, sha in archives(plan):
        for cache in caches:
            src = inside(root, cache / name)
            if not src.is_file() or (sha and checksum(src).hex() != sha):
                continue
            for filename in (name, name + ".sig"):
                src = inside(root, cache / filename)
                dst = caches[0] / filename
                if not src.is_file() or (dst.is_file() and checksum(src) == checksum(dst)):
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False) as out:
                    tmp = Path(out.name)
                    try:
                        with src.open("rb") as stream:
                            shutil.copyfileobj(stream, out)
                        out.flush()
                        os.fchmod(out.fileno(), 0o644)
                        os.fsync(out.fileno())
                        tmp.replace(dst)
                    finally:
                        tmp.unlink(missing_ok=True)
            break
        else:
            raise ValueError(f"Cannot find verified archive {name} in the trial cache.")


def loadable(paths):
    # Check the loader's result without starting the foreground application.
    working = []
    for path in paths:
        try:
            with open(path, "rb") as stream:
                elf = stream.read(5)
        except (FileNotFoundError, IsADirectoryError):
            continue
        if elf == b"\x7fELF\x02" and subprocess.run([LOADER, "--verify", path]).returncode == 0:
            check = subprocess.run([LOADER, "--list", path], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=10)
            if check.returncode == 0:
                working.append(path)
    return working


def verify(root, boot, request):
    caches = prepare(root, request)
    data = json.dumps(request).encode()
    run(*sandbox(root, boot, network=True), "--", "/usr/bin/anser", "_packages", "fetch", input=data)
    save_archives(root, caches, request["plan"])
    isolated = sandbox(root, boot)
    if request["packages"].get("update"):
        isolated.extend(("--setenv", "ANSER_UPDATE_TRANSACTION", "1"))
    probe = [*isolated, "--", "/usr/lib/anser/preflight.py", "loadable"]
    before = request["programs"]
    if before:
        before = json.loads(run(*probe, input=json.dumps(before).encode(), stdout=subprocess.PIPE).stdout)
    run(*isolated, "--", "/usr/bin/anser", "_packages", "candidate", input=data)
    if before:
        after = json.loads(run(*probe, input=json.dumps(before).encode(), stdout=subprocess.PIPE).stdout)
        broken = sorted(set(before) - set(after))
        if broken:
            raise ValueError("The trial broke installed executables: " + ", ".join(broken))
    update = request["packages"].get("update")
    if update:
        with trial_homes(root) as homes:
            run(*isolated, "--bind", homes, "/home", "--", "/usr/lib/anser/update.py", "_trial",
                input=json.dumps(update).encode())
    administrator_checks(isolated)


def administrator_checks(isolated):
    # Keep the administrator's probes independent of files changed by the trial.
    checks = Path("/etc/anser/checks.d")
    if checks.exists():
        mode = checks.lstat()
        if not stat.S_ISDIR(mode.st_mode) or mode.st_uid != 0 or mode.st_mode & 0o022:
            raise ValueError(f"Expected a root-owned check directory at {checks}.")
        for check in sorted(checks.iterdir()):
            info = check.lstat()
            if not info.st_mode & 0o111:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError(f"Expected a root-owned executable check at {check}.")
            try:
                run(*isolated, "--ro-bind", checks, "/run/anser-checks", "--",
                    "/run/anser-checks/" + check.name, stdin=subprocess.DEVNULL, timeout=30)
            except subprocess.CalledProcessError as error:
                raise ValueError(f"System check {check.name} rejected the candidate (exit {error.returncode}).") from error



@contextmanager
def trial_homes(root):
    # Subvolume snapshots are not recursive. Separate homes must never be
    # bound writable from the running system.
    if not os.path.ismount("/home"):
        yield inside(root, Path("/home"))
        return
    homes = WORK / "homes"
    if homes.exists():
        run("btrfs", "subvolume", "delete", "-R", homes)
    run("btrfs", "subvolume", "snapshot", "/home", homes)
    try:
        yield homes
    finally:
        run("btrfs", "subvolume", "delete", "-R", homes)


@contextmanager
def trial_root():
    WORK.mkdir(mode=0o700, parents=True, exist_ok=True)
    root = WORK / "root"
    with (WORK / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if root.exists():
            # A process killed during a previous preflight left a disposable subvolume.
            run("/usr/bin/btrfs", "subvolume", "delete", "-R", root)
        run("/usr/bin/btrfs", "subvolume", "snapshot", "/", root)
        try:
            with trial_boot(root) as boot:
                yield root, boot
        finally:
            run("/usr/bin/btrfs", "subvolume", "delete", "-R", root)


def check(request):
    if Path(request["root"]) != Path("/"):
        raise ValueError("Live transactions require the installed Omarchy system root.")
    with trial_root() as (root, boot):
        verify(root, boot, request)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["loadable"] and Path("/run/anser-trial").is_dir():
            print(json.dumps(loadable(json.load(sys.stdin))))
        elif sys.argv[1:] == ["check"] and os.geteuid() == 0:
            os.execv("/usr/bin/unshare", ["unshare", "--mount", "--propagation", "private", "--",
                                         __file__, "isolated"])
        elif sys.argv[1:] == ["isolated"] and os.geteuid() == 0:
            check(json.load(sys.stdin))
        else:
            sys.exit("Expected a validated Anser preflight.")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Package preflight: {error}")
