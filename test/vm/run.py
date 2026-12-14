#!/usr/bin/env python3
"""Run package recovery tests on writable snapshots inside a disposable QEMU guest."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import ctypes
import ctypes.util
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest

import repository


ROOT = Path(__file__).resolve().parents[2]
CONFIG = """[options]
Architecture = auto
GPGDir = /srv/anser-test/trust
SigLevel = Required
LocalFileSigLevel = Required
[lab]
Server = file:///srv/anser-test/mirror
Server = file:///srv/anser-test/second
"""


def btrfs(*args):
    subprocess.run(["btrfs", "subvolume", *args], check=True, stdout=subprocess.DEVNULL)


def fresh_dir(path):
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)


def build_template(work):
    source = work / "fixtures"
    source.mkdir(mode=0o700)
    repository.REPOSITORY = source
    repository.SIGNER = source / "signer"
    repository.TRUST = source / "trust"
    repository.setup_keys()
    repository.build()
    hook = source / "hook.c"
    hook.write_text('#include <stdio.h>\nint main(void) {\n'
                    ' FILE *out = fopen("/var/lib/lab-hook-ran", "w");\n'
                    ' if (!out) return 3;\n fputs("ran", out);\n fclose(out);\n'
                    ' FILE *in = fopen("/usr/share/anser-lab/hook-value", "r");\n'
                    " return in && fgetc(in) == 'g' ? 0 : 7;\n}\n")
    repository.command("cc", "-static", hook, "-o", source / "hook")
    repository.command("gpgconf", "--homedir", repository.SIGNER, "--kill", "all")
    repository.command("gpgconf", "--homedir", repository.TRUST, "--kill", "all")
    shutil.rmtree(repository.SIGNER)
    template = work / "template"
    btrfs("snapshot", "/", template)
    bundle = template / "srv/anser-test"
    shutil.copytree(source, bundle, ignore=shutil.ignore_patterns("signer", "build-*", "archives", "S.gpg*"))
    bundle.chmod(0o755)
    for path in ("etc/anser", "var/lib/anser", "var/lib/pacman", "etc/pacman.d/hooks",
                 "usr/share/libalpm/hooks", "var/cache/pacman/pkg"):
        fresh_dir(template / path)
    (template / "etc/pacman.conf").write_text(CONFIG)
    (template / "etc/anser/root.profile.asr").write_text("# package requests\npackages { install = []; }\n")
    (bundle / "mirror").symlink_to("v1")
    (bundle / "second").symlink_to("v1")
    sync = template / "var/lib/pacman/sync"
    sync.mkdir()
    # Model the package footprint of stock Omarchy in the small local database.
    # Unrelated packages stay available while the system profile is reconciled.
    local = template / "var/lib/pacman/local"
    local.mkdir()
    shutil.copyfile("/var/lib/pacman/local/ALPM_DB_VERSION", local / "ALPM_DB_VERSION")
    for name in ("chromium", "evince", "foot", "moonlight-qt", "nautilus", "neovim", "obsidian",
                 "papers", "superwhisper-bin", "omarchy-nvim"):
        entry = local / (name + "-1-1")
        entry.mkdir()
        (entry / "desc").write_text(f"%NAME%\n{name}\n\n%VERSION%\n1-1\n\n%ARCH%\nx86_64\n\n")
        (entry / "files").touch()
    for suffix in ("", ".sig"):
        shutil.copyfile(bundle / "v1" / ("lab.db" + suffix), sync / ("lab.db" + suffix))
    # Snapper requires the running system bus. This fixture already runs on a private
    # snapshot, and records the request. The real snapshot command is tested on the guest OS.
    snapshot = template / "usr/bin/omarchy-snapshot"
    snapshot.unlink()
    snapshot.write_text('#!/bin/sh\n[ "$OMARCHY_PATH" = /usr/share/omarchy ] || exit 1\n'
                        '[ "$1" = create ] && touch /var/lib/anser/snapshot-requested\n')
    snapshot.chmod(0o755)
    return template


def hold_package_lock():
    alpm = ctypes.CDLL(ctypes.util.find_library("alpm"))
    alpm.alpm_initialize.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
    alpm.alpm_initialize.restype = ctypes.c_void_p
    alpm.alpm_trans_init.argtypes = [ctypes.c_void_p, ctypes.c_int]
    alpm.alpm_trans_release.argtypes = [ctypes.c_void_p]
    alpm.alpm_release.argtypes = [ctypes.c_void_p]
    handle = alpm.alpm_initialize(b"/", b"/var/lib/pacman", ctypes.byref(ctypes.c_int()))
    if not handle or alpm.alpm_trans_init(handle, 0) != 0:
        sys.exit("Could not take the fixture database lock.")
    print("locked", flush=True)
    sys.stdin.readline()
    alpm.alpm_trans_release(handle)
    alpm.alpm_release(handle)


class PackageRecovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="anser-integration-", dir="/var/tmp")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.work = Path(cls.temp.name)
        cls.base = build_template(cls.work)
        cls.addClassCleanup(btrfs, "delete", "-R", cls.base)

    def setUp(self):
        self.root = self.work / "case"
        btrfs("snapshot", self.base, self.root)
        self.addCleanup(btrfs, "delete", "-R", self.root)
        self.profile = self.root / "etc/anser/root.profile.asr"
        self.repo = self.root / "srv/anser-test"
        self.state = self.root / "var/lib/anser"
        self.database = self.root / "var/lib/pacman"
        self.cache = self.root / "var/cache/pacman/pkg"
        self.sandbox = ["bwrap", "--unshare-pid", "--unshare-net", "--unshare-ipc", "--unshare-uts",
                        "--die-with-parent", "--bind", str(self.root), "/", "--proc", "/proc",
                        "--dev", "/dev", "--ro-bind", "/sys", "/sys", "--tmpfs", "/run",
                        "--perms", "1777", "--tmpfs", "/tmp",
                        "--chdir", "/", "--setenv", "LC_ALL", "C", "--cap-add", "ALL"]
        (self.root / "opt/anser-test").mkdir(parents=True)
        shutil.copy2(__file__, self.root / "opt/anser-test/run.py")
        shutil.copy2(Path(repository.__file__), self.root / "opt/anser-test/repository.py")

    def call(self, *args, ok=True, options=()):
        p = subprocess.run([*self.sandbox, *options, "--", *args], text=True, capture_output=True,
                           stdin=subprocess.DEVNULL, timeout=180)
        if ok:
            self.assertEqual(p.returncode, 0, f"{args}\n{p.stdout}\n{p.stderr}")
        return p

    def install(self, name, **kwargs):
        return self.call("anser", "install", name, **kwargs)

    def publish(self, primary, secondary=None):
        for link, target in (("mirror", primary), ("second", secondary or primary)):
            (self.repo / link).unlink()
            (self.repo / link).symlink_to(target)

    def inventory(self):
        return json.loads(self.call("anser", "_packages", "inventory").stdout)

    def checkpoint(self):
        files = []
        for directory in ("usr/lib", "usr/bin", "usr/share/anser-lab"):
            for path in (self.root / directory).glob("*"):
                if (directory.endswith("anser-lab") or path.name.startswith(("lab-", "libanserlab"))) and path.is_file():
                    files.append((str(path), hashlib.sha256(path.read_bytes()).digest()))
        return self.inventory(), files, self.profile.read_bytes()

    @contextmanager
    def locked(self):
        with subprocess.Popen([*self.sandbox, "--", "python3", "-B", "/opt/anser-test/run.py", "lock"],
                              text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            self.assertEqual(proc.stdout.readline().strip(), "locked")
            try:
                yield
            finally:
                proc.communicate("\n", timeout=10)
                self.assertEqual(proc.returncode, 0)

    def test_existing_dependency_and_profile_roundtrip(self):
        self.install("lab-panel")
        self.assertIn("lab-lib", self.call("pacman", "-Qqd").stdout.splitlines())
        self.assertNotIn("lab-lib", self.profile.read_text())
        self.publish("v2")
        self.install("lab-lib")
        self.assertIn("lab-lib", self.call("pacman", "-Qqe").stdout.splitlines())
        self.assertEqual(self.inventory()["lab-lib"], "1-1")
        before = self.checkpoint()
        self.install("lab-lib")
        self.assertEqual(self.checkpoint(), before)
        self.assertIn("# package requests", self.profile.read_text())
        self.profile.write_text('packages.install = ["lab-lib"];\n')
        self.call("anser", "apply", "--system")
        self.assertNotIn("lab-panel", self.inventory())
        self.profile.write_text("")
        self.call("anser", "apply", "--system")
        self.assertIn("lab-lib", self.inventory())

    def test_application_drift_and_repository_folio(self):
        self.call("pacman", "-R", "--noconfirm", "foot")
        self.call("anser", "apply", "--system")
        self.assertIn("foot", self.inventory())
        vendor = next(Path("/var/lib/pacman/local").glob("folio-*/mtree"))
        record = self.database / "local" / vendor.parent.name
        shutil.copytree(vendor.parent, record)
        self.profile.write_text("apps.folio.enable = true;\napps.nautilus.enable = false;\n")
        self.install("lab-panel")
        self.publish("v3")
        self.install("lab-new")
        self.assertEqual(self.inventory()["folio"], "99-1")

    def test_personal_profile_lifecycle(self):
        home = self.root / "home/tester"
        home.mkdir(parents=True, exist_ok=True)
        shutil.chown(home, user="tester", group="tester")
        user = ["runuser", "-u", "tester", "--"]
        self.call(*user, "anser", "apply", "--user")
        self.assertFalse((home / ".local/state/anser/profile-applied").exists())
        profile = home / ".config/anser/user.profile.asr"
        self.call(*user, "mkdir", "-p", "/home/tester/.config/anser")
        profile.write_text("apps.ghostty.font_size_pt = 14;\n")
        self.call(*user, "anser", "apply", "--user")
        font = home / ".config/ghostty/config"
        self.assertIn("font-size = 14", font.read_text())
        self.assertEqual(font.stat().st_uid, home.stat().st_uid)
        font.write_text("font-size = 18\n")
        profile.unlink()
        self.assertIn("apps.ghostty.font_size_pt: 18 pt -> 9 pt", self.call(*user, "anser", "diff", "--user").stdout)
        self.call(*user, "anser", "apply", "--user")
        self.assertIn("font-size = 9", font.read_text())
        self.assertFalse((home / ".local/state/anser/profile-applied").exists())

    def test_aligned_upgrade_and_undeclared_abi(self):
        for package in ("lab-panel", "lab-clock", "lab-reader", "lab-addon"):
            self.install(package)
        self.assertEqual(self.call("lab-reader").stdout, "1\n")
        self.publish("v2")
        before = self.checkpoint()
        p = self.install("lab-new", ok=False)
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn("lab-addon", p.stderr)
        self.assertEqual(self.checkpoint(), before)
        self.assertEqual(self.call("lab-addon").stdout, "1\n")
        self.publish("v3")
        self.call("anser", "retry")
        self.assertEqual(self.call("lab-reader").stdout, "2\n")
        self.assertEqual(self.call("lab-addon").stdout, "2\n")
        self.assertEqual(self.inventory()["lab-clock"], "2-1")
        self.assertIn("lab-tool", self.call("pacman", "-Qqd").stdout.splitlines())
        self.assertNotIn("lab-tool", self.profile.read_text())

    def test_partial_and_full_upgrade_controls(self):
        # Demonstrate what ALPM can infer from metadata alone, on another disposable root.
        self.call("pacman", "-S", "--noconfirm", "lab-panel", "lab-clock", "lab-reader", "lab-addon")
        self.publish("v2")
        # Both signed fixture releases may have been built in the same second.
        self.call("pacman", "-Syy")
        for targets in (("lab-new",), ("lab-new", "lab-tool")):
            p = self.call("pacman", "-S", "--noconfirm", *targets, ok=False)
            self.assertNotEqual(p.returncode, 0)
        self.call("pacman", "-S", "--noconfirm", "lab-new", "lab-tool", "lab-panel")
        self.assertIn("libanserlab.so.1", self.call("lab-reader", ok=False).stderr)
        self.call("pacman", "-Su", "--noconfirm")
        self.assertEqual(self.call("lab-reader").stdout, "2\n")
        self.assertIn("libanserlab.so.1", self.call("lab-addon", ok=False).stderr)

    def test_post_hook_failure_and_new_release(self):
        (self.root / "usr/share/libalpm/hooks/check-payload.hook").write_text(
            "[Trigger]\nOperation = Install\nType = Package\nTarget = lab-hooked\n"
            "[Action]\nWhen = PostTransaction\nExec = /srv/anser-test/hook\n")
        before = self.checkpoint()
        p = self.install("lab-hooked", ok=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.checkpoint(), before)
        self.assertFalse((self.root / "var/lib/lab-hook-ran").exists())
        self.publish("hook-fixed")
        self.call("anser", "retry")
        self.assertEqual(self.inventory()["lab-hooked"], "2-1")
        self.assertEqual((self.root / "var/lib/lab-hook-ran").read_text(), "ran")

    def test_native_post_hook_control(self):
        (self.root / "usr/share/libalpm/hooks/check-payload.hook").write_text(
            "[Trigger]\nOperation = Install\nType = Package\nTarget = lab-hooked\n"
            "[Action]\nWhen = PostTransaction\nExec = /srv/anser-test/hook\n")
        # A libalpm frontend can exit successfully after this hook reports an error.
        self.call("pacman", "-S", "--noconfirm", "lab-hooked")
        self.assertIn("lab-hooked", self.inventory())
        self.assertEqual((self.root / "var/lib/lab-hook-ran").read_text(), "ran")

    def test_live_only_hook_failure_remains_pending(self):
        (self.root / "usr/share/libalpm/hooks/live-only.hook").write_text(
            "[Trigger]\nOperation = Install\nType = Package\nTarget = lab-extra\n"
            "[Action]\nWhen = PostTransaction\nExec = /usr/bin/test -d /run/anser-trial\n")
        before = self.profile.read_bytes()
        failed = self.install("lab-extra", ok=False)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("lab-extra", self.inventory())
        self.assertEqual(before, self.profile.read_bytes())
        self.assertTrue((self.state / "interrupted-transaction.json").is_file())
        self.assertNotEqual(self.call("anser", "retry", ok=False).returncode, 0)
        self.assertTrue((self.state / "pending-packages.json").is_file())
        self.assertEqual(before, self.profile.read_bytes())

    def test_program_check_is_required_before_activation(self):
        checks = self.root / "etc/anser/checks.d"
        checks.mkdir()
        check = checks / "payload"
        check.write_text('#!/bin/sh\ntouch /var/lib/check-ran\ngrep -q good /usr/share/anser-lab/hook-value\n')
        check.chmod(0o755)
        before = self.checkpoint()
        self.assertNotEqual(self.install("lab-hooked", ok=False).returncode, 0)
        self.assertEqual(self.checkpoint(), before)
        self.publish("hook-fixed")
        self.call("anser", "retry")
        self.assertIn("lab-hooked", self.inventory())
        self.assertFalse((self.root / "var/lib/check-ran").exists())

    def test_catalog_and_package_signatures(self):
        for broken in ("bad-catalog", "bad-package"):
            self.publish(broken)
            before = self.checkpoint()
            catalog = (self.database / "sync/lab.db").read_bytes()
            p = self.install("lab-new", ok=False)
            self.assertNotEqual(p.returncode, 0)
            self.assertEqual(self.checkpoint(), before)
            self.assertEqual((self.database / "sync/lab.db").read_bytes(), catalog)
        self.publish("bad-catalog", "v2")
        self.call("anser", "retry")
        self.assertEqual(self.inventory()["lab-new"], "1-1")

    def test_offline_cache(self):
        self.publish("offline")
        archive = next((self.repo / "v1").glob("lab-extra-*.pkg.tar.gz"))
        shutil.copy2(archive, self.cache / archive.name)
        self.assertNotEqual(self.install("lab-extra", ok=False).returncode, 0)
        shutil.copy2(str(archive) + ".sig", self.cache / (archive.name + ".sig"))
        self.call("anser", "retry")
        self.assertIn("lab-extra", self.inventory())

    def test_mirror_recovery_and_damaged_cache(self):
        self.publish("offline", "v1")
        archive = next((self.repo / "v1").glob("lab-extra-*.pkg.tar.gz"))
        (self.cache / archive.name).write_bytes(b"corrupt")
        self.install("lab-extra")
        self.assertEqual((self.cache / archive.name).read_bytes(), archive.read_bytes())

    def test_bad_archive_from_first_mirror(self):
        shutil.copytree(self.repo / "v1", self.repo / "damaged")
        archive = next((self.repo / "damaged").glob("lab-extra-*.pkg.tar.gz"))
        with archive.open("r+b") as output:
            output.write(b"bad")
        self.publish("damaged", "v1")
        self.install("lab-extra")
        self.assertEqual((self.cache / archive.name).read_bytes(), (self.repo / "v1" / archive.name).read_bytes())

    def test_impossible_request_does_not_mask_other_work(self):
        self.publish("v2")
        self.assertNotEqual(self.install("lab-impossible", ok=False).returncode, 0)
        self.assertNotEqual(self.install("lab-not-published", ok=False).returncode, 0)
        self.profile.write_text('packages.install = ["lab-extra"];\n')
        result = self.call("anser", "apply", "--system", ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("System profile applied.", result.stdout)
        self.assertIn("lab-extra", self.inventory())
        self.assertEqual(set(json.loads((self.state / "pending-packages.json").read_text())),
                         {"lab-impossible", "lab-not-published"})

    def test_retry_after_repository_publication(self):
        before = self.checkpoint()
        self.assertNotEqual(self.install("lab-new", ok=False).returncode, 0)
        self.assertEqual(self.checkpoint(), before)
        self.publish("v2")
        self.call("anser", "retry")
        self.assertEqual(self.inventory()["lab-new"], "1-1")
        self.assertFalse((self.state / "pending-packages.json").exists())

    def test_unowned_file(self):
        path = self.root / "usr/share/anser-lab/lab-extra"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("personal\n")
        before = self.checkpoint()
        self.assertNotEqual(self.install("lab-extra", ok=False).returncode, 0)
        self.assertEqual(self.checkpoint(), before)
        self.assertEqual(path.read_text(), "personal\n")

    def test_lock_contention_and_replay(self):
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.locked():
                future = pool.submit(self.install, "lab-extra")
                time.sleep(0.35)
                self.assertFalse(future.done())
            future.result(timeout=100)
        with self.locked():
            before = self.checkpoint()
            self.assertNotEqual(self.install("lab-panel", ok=False).returncode, 0)
            self.assertTrue((self.database / "db.lck").exists())
            self.assertEqual(self.checkpoint(), before)
        self.call("anser", "retry")
        self.assertIn("lab-panel", self.inventory())

    def interrupt_rehearsal(self, signal_name):
        helper = self.root / "usr/lib/anser/preflight.py"
        original = helper.read_bytes()
        try:
            helper.write_text('#!/usr/bin/python3 -BI\nimport os, signal, sys\n'
                              'if __name__ == "__main__":\n'
                              '    print("Interrupting the lock owner", file=sys.stderr, flush=True)\n'
                              f'    os.kill(os.getppid(), signal.SIG{signal_name})\n'
                              '    sys.exit(1)\n')
            result = self.install("lab-extra", ok=False)
            self.assertIn("Interrupting the lock owner", result.stderr)
            self.assertNotEqual(result.returncode, 0)
        finally:
            helper.write_bytes(original)
        self.assertNotIn("lab-extra", self.inventory())

    def test_interrupted_rehearsal_releases_its_package_lock(self):
        self.interrupt_rehearsal("INT")
        self.assertFalse((self.database / "db.lck").exists())
        self.assertFalse((self.database / ".anser-db.lck").exists())
        self.call("anser", "retry")
        self.assertIn("lab-extra", self.inventory())

    def test_retry_recovers_only_the_proven_abandoned_lock(self):
        self.interrupt_rehearsal("KILL")
        lock = self.database / "db.lck"
        owned = self.database / ".anser-db.lck"
        self.assertTrue(lock.samefile(owned))
        recovery = self.state / "interrupted-transaction.json"
        recovery.write_text("{}")
        self.assertNotEqual(self.call("anser", "retry", ok=False).returncode, 0)
        self.assertTrue(lock.samefile(owned))
        recovery.unlink()
        result = self.call("anser", "retry")
        self.assertIn("Released the abandoned Anser lock", result.stderr)
        self.assertFalse(lock.exists())
        self.assertFalse(owned.exists())
        self.assertIn("lab-extra", self.inventory())

    def test_retry_preserves_replacement_pacman_lock(self):
        self.interrupt_rehearsal("KILL")
        lock = self.database / "db.lck"
        lock.unlink()
        with self.locked():
            inode = lock.stat().st_ino
            self.assertNotEqual(self.call("anser", "retry", ok=False).returncode, 0)
            self.assertEqual(lock.stat().st_ino, inode)
        self.call("anser", "retry")
        self.assertIn("lab-extra", self.inventory())

    def test_interruption_after_commit_and_concurrent_writers(self):
        # A read-only profile directory makes publication fail after the real package commit.
        p = self.install("lab-extra", ok=False, options=("--ro-bind", self.profile.parent, "/etc/anser"))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("lab-extra", self.inventory())
        self.assertNotIn("lab-extra", self.profile.read_text())
        self.profile.write_text("# edited while request was pending\n")
        desc = self.database / "local/lab-extra-1-1/desc"
        stamp = desc.stat().st_mtime_ns
        with ThreadPoolExecutor(max_workers=2) as pool:
            retry = pool.submit(self.call, "anser", "retry")
            second = pool.submit(self.install, "lab-panel")
            retry.result()
            second.result()
        self.assertEqual(desc.stat().st_mtime_ns, stamp)
        text = self.profile.read_text()
        self.assertTrue(text.startswith("# edited while request was pending\n"))
        self.assertEqual(text.count('"lab-extra"'), 1)
        self.assertEqual(text.count('"lab-panel"'), 1)
        self.assertFalse((self.state / "pending-packages.json").exists())

    def test_killed_request_resumes_after_the_package_worker_finishes(self):
        hook = self.root / "opt/anser-test/kill-client"
        hook.write_text('#!/bin/sh\nif test -f /run/request-pid; then kill -KILL "$(cat /run/request-pid)"; fi\n')
        hook.chmod(0o755)
        (self.root / "usr/share/libalpm/hooks/kill-client.hook").write_text(
            "[Trigger]\nOperation = Install\nType = Package\nTarget = lab-extra\n"
            "[Action]\nWhen = PostTransaction\nExec = /opt/anser-test/kill-client\n")
        script = '''anser install lab-extra & client=$!
echo "$client" > /run/request-pid
wait "$client"
status=$?
while test -e /var/lib/pacman/db.lck; do sleep .05; done
exit "$status"'''
        self.assertEqual(self.call("bash", "-c", script, ok=False).returncode, 137)
        self.assertIn("lab-extra", self.inventory())
        self.assertNotIn("lab-extra", self.profile.read_text())
        self.call("anser", "retry")
        self.assertIn("lab-extra", self.profile.read_text())

    def test_user_access_and_database_errors(self):
        self.install("lab-extra")
        user = ["runuser", "-u", "tester", "--"]
        self.call(*user, "pacman", "-Q", "lab-extra")
        self.assertNotEqual(self.call(*user, "touch", "/var/lib/pacman/direct-write", ok=False).returncode, 0)
        self.call(*user, "omarchy", "pkg", "add", "lab-extra")
        self.assertNotEqual(self.call(*user, "anser", "install", "lab-panel", ok=False).returncode, 0)
        version_file = self.database / "local/ALPM_DB_VERSION"
        version = version_file.read_bytes()
        version_file.write_text("999999\n")
        self.call(*user, "omarchy", "pkg", "missing", "lab-extra")
        failed = self.call("anser", "_packages", "inventory", ok=False)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("database", failed.stderr)
        version_file.write_bytes(version)
        for command in ("pacman", "omarchy-pkg-add"):
            (self.root / "usr/bin" / command).chmod(0)
        for args in (["pacman", "-Q", "lab-extra"], ["/usr/bin/pacman", "-Q", "lab-extra"],
                     ["/bin/pacman", "--version"], ["omarchy-pkg-add", "lab-extra"],
                     ["/usr/share/omarchy/bin/omarchy-pkg-add", "lab-extra"],
                     ["sh", "/usr/bin/omarchy-pkg-add", "lab-extra"], ["omarchy", "pkg", "add", "lab-extra"]):
            self.assertNotEqual(self.call(*user, *args, ok=False).returncode, 0, args)
        self.call(*user, "omarchy", "version", "--help")
        self.call(*user, "omarchy", "pkg", "missing", "lab-extra")
        sudoers = self.root / "etc/sudoers.d/anser-fixture"
        sudoers.write_text("tester ALL=(root) NOPASSWD: /usr/bin/anser install lab-panel\n")
        sudoers.chmod(0o440)
        # Bubblewrap sets no_new_privs. Use an ordinary mount namespace inside this
        # disposable VM to test the real setuid sudo boundary.
        script = '''root=$1
mount --make-rprivate /
mount --bind "$root" "$root"
mount -t proc proc "$root/proc"
mount --rbind /dev "$root/dev"
mount --rbind /sys "$root/sys"
mount -t tmpfs tmpfs "$root/run"
mount -t tmpfs tmpfs "$root/tmp"
exec chroot "$root" runuser -u tester -- sudo -n /usr/bin/anser install lab-panel
'''
        subprocess.run(["unshare", "--mount", "--pid", "--fork", "--net", "--kill-child",
                        "bash", "-eu", "-c", script, "test", self.root], check=True, timeout=100)
        self.assertIn("lab-panel", self.inventory())
        (self.root / "usr/bin/omarchy").chmod(0)
        self.assertNotEqual(self.call(*user, "omarchy", "version", "--help", ok=False).returncode, 0)


def host():
    sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location("anser_vm", ROOT / "try.py")
    vm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vm)
    return vm.with_disk(guest_action=guest_suite)


def guest_suite(ssh, work):
    def query(command):
        return subprocess.check_output([*ssh, command], cwd=work, text=True, timeout=12,
                                       stderr=subprocess.DEVNULL).strip()

    before = query("cat /proc/sys/kernel/random/boot_id")
    with tempfile.TemporaryFile() as archive:
        with tarfile.open(fileobj=archive, mode="w") as tar:
            def source(info):
                return None if "__pycache__" in Path(info.name).parts else info
            for path in sorted([*(ROOT.glob("*.c")), *(ROOT.glob("*.h")), *(ROOT.glob("*.asr")),
                                ROOT / "Makefile", ROOT / "helpers", ROOT / "test",
                                ROOT / "logo.txt", ROOT / "logo.png"]):
                tar.add(path, arcname=path.name, filter=source)
        archive.seek(0)
        script = ('set -eu; d=$(mktemp -d); tar -xf - -C "$d"; cd "$d"; make -s anser; '
                  'printf "%s\\n" 12 | sudo -S -p "" bash -ec '
                  "'touch /run/anser-vm-tests; make -s install; python3 -B test/vm/run.py guest; bash test/vm/desktop.sh'")
        subprocess.run([*ssh, script], stdin=archive, cwd=work, check=True, timeout=1500)
    subprocess.run([*ssh, "printf '%s\\n' 12 | sudo -S -p '' systemctl reboot"], cwd=work, timeout=15, check=True)
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        try:
            now = query("cat /proc/sys/kernel/random/boot_id")
            if now and now != before:
                break
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            pass
        time.sleep(2)
    else:
        raise RuntimeError("The installed system did not return after a UEFI reboot.")
    query('anser check --system && anser _packages inventory | jq -e \'has("cjson") and has("qemu-desktop") '
          'and (has("voxtype-bin") or has("superwhisper-bin") or has("hex-bin") | not)\'')
    print("PASS  UEFI reboot, package inventory and system profile", flush=True)
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["lock"]:
        hold_package_lock()
    elif sys.argv[1:] == ["guest"] and os.geteuid() == 0:
        subprocess.run(["systemd-detect-virt", "--vm", "--quiet"], check=True)
        unittest.main(argv=[sys.argv[0]], verbosity=2)
    elif not sys.argv[1:]:
        sys.exit(host())
    else:
        sys.exit("Run make test-vm from the Anser checkout.")
