from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import termios
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "helpers/system"))
import release_packages
from transcript import run_recorded

spec = importlib.util.spec_from_file_location("system_release", ROOT / "helpers/system/update.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseTest(unittest.TestCase):
    def worker(self, code, **options):
        def run(argv, log):
            return run_recorded([sys.executable, "-c", code], log, **options)
        self.enterContext(patch.object(release, "run_recorded", side_effect=run))

    def test_update_surfaces_the_native_boot_warning(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.worker(f"print({release.BOOT_WARNING!r})")
        with (patch.object(release, "STATE", state), patch.object(release.os, "geteuid", return_value=0),
              patch.object(release, "reboot_required", return_value=False),
              tempfile.TemporaryFile(mode="w+") as out, redirect_stdout(out),
              tempfile.TemporaryFile(mode="w+") as err, redirect_stderr(err)):
            self.assertEqual(release.logged([]), 0)
            out.seek(0)
            self.assertIn(release.BOOT_WARNING, out.read())
            err.seek(0)
            self.assertIn(f"Review {state / 'update.log'} before rebooting.", err.read())

    def test_failed_preflight_surfaces_the_desktop_hook_error(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        problem = "Cannot apply the Anser desktop rules: Incompatible desktop icons integration."
        errors = (f"{problem}\nPackage preflight: Command '(... candidate)' returned non-zero exit status 1.\n"
                  "Error: Command '[... upgrade]' returned non-zero exit status 1.\n"
                  "Error: /usr/lib/anser/handle-system.py failed.\n")
        self.worker(f"import sys; sys.stderr.write({errors!r}); sys.exit(23)")
        with (patch.object(release, "STATE", state), patch.object(release.os, "geteuid", return_value=0),
              tempfile.TemporaryFile(mode="w+") as out, redirect_stdout(out),
              tempfile.TemporaryFile(mode="w+") as err, redirect_stderr(err)):
            self.assertEqual(release.logged([]), 23)
            out.seek(0)
            self.assertEqual(out.read(), "")
            err.seek(0)
            self.assertEqual(err.read(), errors + f"{problem} See {state / 'update.log'}.\n")

    def test_update_displays_partial_output_before_the_worker_finishes(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        reader, writer = os.pipe()
        pipe = self.enterContext(os.fdopen(reader, "rb", buffering=0))
        terminal = self.enterContext(os.fdopen(writer, "w"))
        progress = b"downloading\r50%"
        # The child can finish only after its partial output reaches the caller.
        self.worker(f"""import os, select
from pathlib import Path
assert not os.isatty(1)
os.write(1, {progress!r})
assert select.select([{reader}], [], [], 3)[0]
assert os.read({reader}, 4096) == {progress!r}
assert Path({str(state / 'update.log')!r}).read_bytes() == {progress!r}
os.write(2, b'\\r100%\\n')
""", pass_fds=(reader,))
        with (patch.object(release, "STATE", state), patch.object(release.os, "geteuid", return_value=0),
              patch.object(release, "reboot_required", return_value=False),
              redirect_stdout(terminal), redirect_stderr(terminal)):
            self.assertEqual(release.logged([]), 0)
        terminal.close()
        transcript = (state / "update.log").read_bytes()
        self.assertEqual(transcript, progress + b"\r100%\nUpdate complete.\n")
        self.assertEqual(progress + pipe.read(), transcript)

    def test_terminal_formatting_and_size_reach_the_child(self):
        master, slave = os.openpty()
        screen = self.enterContext(os.fdopen(master, "rb", buffering=0))
        terminal = self.enterContext(os.fdopen(slave, "w"))
        termios.tcsetwinsize(slave, (29, 117))
        raw = b"\x1b[32mfirst\rsecond\x1b[0m\xff\n"
        command = [sys.executable, "-c", f"""import os
assert os.isatty(1) and os.ttyname(1) == os.ttyname(2)
assert os.get_terminal_size(2) == (117, 29)
os.write(1, {raw[:8]!r})
os.write(2, {raw[8:]!r})
"""]
        with tempfile.TemporaryFile() as log, redirect_stdout(terminal), redirect_stderr(terminal):
            self.assertEqual(run_recorded(command, log).returncode, 0)
            log.seek(0)
            self.assertEqual(log.read(), raw)
        self.assertTrue(select.select([screen], [], [], 1)[0])
        self.assertEqual(screen.read(4096), raw.replace(b"\n", b"\r\n"))

    def test_closed_output_pipe_keeps_the_log_and_reboot_notice(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        reader, writer = os.pipe()
        os.close(reader)
        terminal = self.enterContext(os.fdopen(writer, "w"))
        self.worker("import os; os.write(1, b'package work finished')")
        with (patch.object(release, "STATE", state), patch.object(release.os, "geteuid", return_value=0),
              patch.object(release, "reboot_required", return_value=True),
              redirect_stdout(terminal), redirect_stderr(terminal)):
            self.assertEqual(release.logged([]), 0)
        transcript = (state / "update.log").read_bytes()
        self.assertTrue(transcript.endswith(b"package work finished\nUpdate complete.\nSYSTEM REBOOT REQUIRED\n"))

    def test_native_pacman_stderr_is_forwarded_and_still_checked(self):
        error = b"100%\r\x1b[2K\x1b[31merror:\x1b[0m hook failed\n"
        with (tempfile.TemporaryFile() as out, redirect_stdout(out),
              tempfile.TemporaryFile() as err, redirect_stderr(err)):
            release_packages.run_candidate([sys.executable, "-c", "print('error: text from stdout')"])
            with self.assertRaisesRegex(ValueError, "package hook reported an error"):
                release_packages.run_candidate([sys.executable, "-c", f"import os; os.write(2, {error!r})"])
            err.seek(0)
            self.assertEqual(err.read(), error)
            out.seek(0)
            self.assertEqual(out.read(), b"error: text from stdout\n")

    def test_btrfs_tuning_keeps_the_same_encrypted_root_and_subvolume(self):
        old = "UUID=abcd / btrfs rw,relatime,compress=zstd:3,subvol=/@ 0 0"
        new = old.replace("relatime,compress=zstd:3", "noatime,compress=zstd:1")
        self.assertEqual(release.mount_layout(old), release.mount_layout(new))
        for changed in (new.replace("abcd", "other"), new.replace("subvol=/@", "subvol=/@old"),
                        new.replace("rw", "ro")):
            self.assertNotEqual(release.mount_layout(old), release.mount_layout(changed))

    def test_only_replay_installed_catalogs_and_supported_actions(self):
        for args in (["-Syu", "--noconfirm"], ["-S", "--ask", "4", "omarchy/voxtype-bin"],
                     ["-Rns", "--noconfirm", "--", "exempi"]):
            self.assertEqual(release_packages.pacman_arguments(args), [args[0].replace("y", ""), *args[1:]])
        for args in (["-U", "x.pkg.tar.zst"], ["-S", "--config", "/tmp/local.conf"],
                     ["-Rdd", "linux"], ["-S", "../archive"]):
            with self.assertRaises(ValueError):
                release_packages.pacman_arguments(args)

    def test_migrations_cannot_undo_a_package_declaration(self):
        job = {"system": {"package_apps": {"voxtype-bin": True, "papers": False}},
               "packages": {"install": ["cjson"], "remove": ["yay"]}}
        before = {"voxtype-bin": "1", "cjson": "1"}
        release_packages.protect(job, before, before | {"rtkit": "2"})
        for after in ({"cjson": "1"}, {"voxtype-bin": "1"}, before | {"yay": "1"}, before | {"papers": "1"}):
            with self.assertRaises(ValueError):
                release_packages.protect(job, before, after)

    def test_aur_step_inherits_omarchy_or_skips_the_disabled_route(self):
        import pwd
        account = pwd.getpwuid(0)
        user = {"name": account.pw_name, "uid": account.pw_uid, "home": account.pw_dir}
        for policy, enabled in (({}, True), ({"aur": {"enable": True}}, True), ({"aur": {"enable": False}}, False)):
            with self.subTest(policy=policy):
                job = {"system": policy, "phase": "aur", "users": [user], "admin": user["name"]}
                with patch.object(release, "account_command") as run, patch.object(release, "save") as save:
                    release.run_release(job, {})
                    if enabled:
                        run.assert_called_once_with(account, ["/usr/bin/omarchy-update-aur-pkgs"], check=True)
                    else:
                        run.assert_not_called()
                    save.assert_called_once_with(job, "boot")

    def test_failed_live_verification_keeps_its_receipt(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        receipt = folder / "transaction.json"
        receipt.write_text(json.dumps({"pid": 42, "expected": {"rtkit": "2", "obsolete": None}}))
        with patch.object(release_packages, "PENDING", receipt), patch.object(release_packages, "inventory") as db:
            db.return_value = {"rtkit": "1"}
            with self.assertRaises(ValueError):
                release_packages.finish(42)
            db.return_value = {"rtkit": "2"}
            with self.assertRaises(ValueError):
                release_packages.finish(43)
            self.assertTrue(receipt.exists())
            release_packages.finish(42)
            self.assertFalse(receipt.exists())

    def test_user_tools_resume_without_repeating_the_system_upgrade(self):
        import pwd
        account = pwd.getpwuid(0)
        user = {"name": account.pw_name, "uid": account.pw_uid, "home": account.pw_dir, "plan": {}}
        request = {"include_users": True, "requested_packages": ["cjson"], "plan": {}, "user_profile": {}}
        job = {"include_users": True, "requested": ["cjson"], "system": {}, "users": [user],
               "phase": "tools", "tools_done": []}
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder / "update-job.json"
        path.write_text(json.dumps(job))
        with (patch.object(release, "JOB", path), patch.object(release, "STATE", folder),
              patch.object(release_packages, "PENDING", folder / "release-transaction.json"),
              patch.object(release.manage, "desktop_users", return_value=[account]),
              patch.object(release, "package_worker") as worker,
              patch.object(release, "account_command") as run):
            run.side_effect = subprocess.CalledProcessError(1, ["mise"])
            with self.assertRaises(subprocess.CalledProcessError):
                release.system_update(request, {})
            self.assertTrue(path.exists())
            run.side_effect = None
            release.system_update(request, {})
            self.assertFalse(path.exists())
            worker.assert_not_called()
