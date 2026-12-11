#!/usr/bin/python3 -BE
"""Rehearse package changes requested by an Omarchy release migration."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import manage
import preflight
from transcript import run_recorded


STATE = Path("/var/lib/anser")
PENDING = STATE / "release-transaction.json"
REJECTED = STATE / "release-package-error"
PACMAN = "/usr/bin/pacman"


def pacman_arguments(argv):
    """Accept repository installs and normal removals against the active catalogs."""
    if not argv or not re.fullmatch(r"-(?:S[uy]*|R[nsu]*)", argv[0]):
        raise ValueError(f"Unrecognized release package transaction: {argv}")
    # pacman has already refreshed and locked these catalogs. Use the same
    # catalogs offline without repeating its network refresh.
    args = [argv[0].replace("y", "")]
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--ask" and argv[i+1:i+2] == ["4"]:
            args.extend(["--ask", "4"])
            i += 2
            continue
        if arg not in ("--", "--noconfirm", "--needed", "--ask=4", "--asdeps", "--asexplicit") and not re.fullmatch(
                r"[a-z0-9@+_][a-z0-9@+_.-]*(?:/[a-z0-9@+_][a-z0-9@+_.-]*)?", arg):
            raise ValueError(f"Unrecognized release package argument: {arg}")
        args.append(arg)
        i += 1
    return args


def caller():
    pid = os.getppid()
    while pid > 1:
        proc = Path("/proc") / str(pid)
        if os.path.samefile(proc / "exe", PACMAN):
            raw = (proc / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
            return pid, pacman_arguments([os.fsdecode(arg) for arg in raw[1:]])
        status = (proc / "status").read_text()
        pid = int(re.search(r"^PPid:\s*(\d+)$", status, re.M)[1])
    raise ValueError("Cannot identify the locked pacman transaction.")


def inventory(prefix=()):
    output = subprocess.check_output([*prefix, PACMAN, "-Q"], text=True)
    return dict(line.split(" ", 1) for line in output.splitlines())


def foreign_executables(targets):
    result = subprocess.run([PACMAN, "-Qqm"], capture_output=True, text=True)
    if result.returncode == 1 and not result.stdout and not result.stderr:
        return []
    result.check_returncode()
    foreign = sorted(set(result.stdout.splitlines()) - set(targets))
    if not foreign:
        return []
    files = subprocess.check_output([PACMAN, "-Qlq", "--", *foreign], text=True)
    return [path for path in files.splitlines() if path.startswith("/usr/bin/") and not path.endswith("/")]


def loadable(isolated, paths):
    if not paths:
        return set()
    result = subprocess.check_output([*isolated, "/usr/lib/anser/preflight.py", "loadable"],
                                     input=json.dumps(paths), text=True)
    return set(json.loads(result))


def protect(job, before, after):
    desired = job["system"]["package_apps"]
    required = {pkg for pkg, enabled in desired.items() if enabled} | set(job["packages"]["install"])
    absent = {pkg for pkg, enabled in desired.items() if not enabled} | set(job["packages"]["remove"])
    removed = (before.keys() - after.keys()) & required
    added = (after.keys() - before.keys()) & absent
    if removed or added:
        raise ValueError("The release transaction conflicts with the profile: " + ", ".join(sorted(removed | added)))


def run_candidate(argv):
    with tempfile.TemporaryFile() as errors:
        run_recorded(argv, errors, stderr_only=True, stdin=subprocess.DEVNULL).check_returncode()
        errors.seek(0)
        for line in errors:
            # Inspect a copy: pacman can decorate its error prefix on a tty.
            plain = re.sub(rb"\x1b\[[0-?]*[ -/]*[@-~]", b"", line)
            if any(part.startswith(b"error:") for part in plain.splitlines()):
                raise ValueError("A package hook reported an error during rehearsal.")


def prepare(pid, args, targets):
    if PENDING.exists():
        raise ValueError(f"A release transaction still needs verification: {PENDING}")
    job = json.loads((STATE / "update-job.json").read_text())
    if job["phase"] != "release":
        raise ValueError("No verified release update is in progress.")
    dbpath = subprocess.check_output(["pacman-conf", "DBPath"], text=True).strip()
    caches = subprocess.check_output(["pacman-conf", "CacheDir"], text=True).splitlines()
    plan = {"add": {}}
    if args[0].startswith("-S"):
        report = subprocess.check_output([PACMAN, "--print", "--print-format", "%n|%f|%h", *args], text=True)
        for line in report.splitlines():
            name, archive, digest = line.split("|")
            if not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
                raise ValueError(f"The catalog does not identify a verified archive for {name}.")
            plan["add"][name] = {"archive": archive, "sha256": digest}
    before = inventory()
    with preflight.trial_root() as (root, boot):
        preflight.prepare(root, {"database": dbpath, "caches": caches, "plan": plan, "packages": {}})
        isolated = [*preflight.sandbox(root, boot), "--"]
        # The candidate uses the installed hooks from disk. Our two private
        # bind-mounted hooks belong only to the caller's mount namespace.
        programs = foreign_executables(targets) if before.keys() & set(targets) else []
        working = loadable(isolated, programs)
        run_candidate([*isolated, PACMAN, "--noconfirm", *args])
        broken = working - loadable(isolated, sorted(working))
        if broken:
            raise ValueError("The release transaction broke installed executables: " + ", ".join(sorted(broken)))
        preflight.administrator_checks(isolated[:-1])
        after = inventory(isolated)
        protect(job, before, after)
        # Reinstalls can have no version change. Keep the hook targets as well.
        names = set(targets) | {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
        expected = {name: after.get(name) for name in names}
        manage.write(PENDING, json.dumps({"pid": pid, "expected": expected, "args": args}) + "\n", 0o600)


def clear_record(path):
    path.unlink()
    directory = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def finish(pid):
    record = json.loads(PENDING.read_text())
    current = inventory()
    if pid != record["pid"] or any(current.get(name) != version for name, version in record["expected"].items()):
        raise ValueError(f"The live package transaction differs from its trial. See {PENDING}.")
    clear_record(PENDING)


if __name__ == "__main__":
    try:
        # Keep test mounts private even when the distribution invokes pacman
        # in a systemd scope. Never enter a different process's namespace.
        if sys.argv[1:] == ["prepare"]:
            os.execv("/usr/bin/unshare", ["unshare", "--mount", "--propagation", "private", "--",
                                         __file__, "isolated"])
        pid, args = caller()
        if sys.argv[1:] == ["isolated"]:
            prepare(pid, args, sys.stdin.read().splitlines())
        elif sys.argv[1:] == ["finish"]:
            finish(pid)
        else:
            raise ValueError("Expected a release transaction hook.")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        if os.geteuid() == 0 and sys.argv[1:] in (["isolated"], ["finish"]):
            manage.write(REJECTED, str(error) + "\n", 0o600)
        sys.exit(f"Release package transaction: {error}")
