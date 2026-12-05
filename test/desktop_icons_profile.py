import contextlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import time
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "helpers/system"))
import desktop_icons as icons
import desktop_session
import manage


class DesktopIconsProfile(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "user"
        self.config = self.home / ".config/omarchy/shell.json"
        self.state = self.home / ".local/state/anser/desktop-icons.json"
        self.default = Path(tmp.name) / "defaults.json"
        self.default.write_text(json.dumps({"bar": {"position": "top"}, "plugins": []}))
        context = patch.object(icons, "DEFAULTS", self.default)
        context.start()
        self.addCleanup(context.stop)

    def sync(self, policy, apply=True):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            changed = icons.preferences(policy, self.home, self.state, apply, manage.write)
        return changed, output.getvalue()

    def test_explicit_and_unmanaged_settings(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps({"plugins": [{"id": "third.party", "other": 1}],
                                          "disabledPlugins": ["a", icons.PLUGIN, "b"],
                                          "desktopIcons": {"iconSize": 56, "custom": "keep"}}))
        policy = {"enable": True, "size": 32, "spacing": 16}
        before = self.config.read_bytes()
        self.assertTrue(self.sync(policy, False)[0])
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse(self.state.exists())
        self.assertTrue(self.sync(policy)[0])
        configured = json.loads(self.config.read_text())
        self.assertEqual(configured["disabledPlugins"], ["a", "b"])
        self.assertEqual(configured["desktopIcons"], {"iconSize": 32, "custom": "keep", "spacing": 16})
        self.assertEqual(self.sync(policy), (False, ""))
        configured["desktopIcons"]["spacing"] = 4
        self.config.write_text(json.dumps(configured))
        self.sync({})
        restored = json.loads(self.config.read_text())
        self.assertEqual(restored["desktopIcons"], {"custom": "keep", "iconSize": 56, "spacing": 4})
        self.assertCountEqual(restored["disabledPlugins"], ["a", icons.PLUGIN, "b"])
        self.assertEqual(restored["plugins"], [{"id": "third.party", "other": 1}])
        self.assertFalse(self.state.exists())

    def test_empty_profile_and_vendor_defaults(self):
        self.assertEqual(self.sync({}), (False, ""))
        self.assertFalse(self.config.exists())
        self.assertFalse(self.state.exists())
        self.sync({"enable": False, "size": 40})
        self.assertEqual(json.loads(self.config.read_text())["disabledPlugins"], [icons.PLUGIN])
        self.sync({"size": 40})
        self.assertNotIn("disabledPlugins", json.loads(self.config.read_text()))
        self.sync({})
        self.assertFalse(self.config.exists())
        self.assertFalse(self.state.exists())

    def test_user_deleted_or_changed_file(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps({"disabledPlugins": [icons.PLUGIN]}))
        self.sync({"enable": True})
        self.config.unlink()
        self.sync({})
        self.assertFalse(self.config.exists())
        self.sync({"size": 32})
        current = json.loads(self.config.read_text())
        current["other"] = "keep"
        self.config.write_text(json.dumps(current))
        self.sync({})
        self.assertEqual(json.loads(self.config.read_text()),
                         {"bar": {"position": "top"}, "plugins": [], "other": "keep"})

    def test_preserve_linked_shell_configuration(self):
        target = self.home.parent / "dotfiles.json"
        target.write_text('{"desktopIcons": {}}')
        self.config.parent.mkdir(parents=True)
        self.config.symlink_to(target)
        self.sync({"size": 56})
        self.sync({})
        self.assertTrue(self.config.is_symlink())
        self.assertEqual(json.loads(target.read_text()), {"desktopIcons": {}})

    def test_interrupted_write_can_be_retried(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text('{"desktopIcons":{"iconSize":56}}')

        def fail_write(path, data, mode=None):
            if path == self.config:
                raise OSError("interrupted")
            return manage.write(path, data, mode)

        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(OSError):
            icons.preferences({"size": 32}, self.home, self.state, True, fail_write)
        self.sync({"size": 32})
        self.sync({})
        self.assertEqual(json.loads(self.config.read_text())["desktopIcons"]["iconSize"], 56)

    def start_sessions(self, count=1):
        runtime = self.home.parent / "run"
        self.displays = []
        generation = runtime / "generation"
        instances = []
        markers = []
        for number in range(count):
            signature = f"instance-{number}"
            directory = runtime / "hypr" / signature
            directory.mkdir(parents=True)
            server = socket.socket(socket.AF_UNIX)
            self.addCleanup(server.close)
            server.bind(str(directory / ".socket.sock"))
            display = socket.socket(socket.AF_UNIX)
            self.addCleanup(display.close)
            display.bind(str(runtime / f"wayland-{number}"))
            display.listen()
            self.displays.append(display)
            markers.append(directory / "anser-desktop-icons-restarted-generation")
            instances.append({"instance": signature, "wl_socket": f"wayland-{number}"})
        generation.write_text(str(time.time_ns()))
        self.enterContext(patch.dict(os.environ, XDG_RUNTIME_DIR=str(runtime)))
        self.enterContext(patch.object(icons, "GENERATION", generation))
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.lock_status = 1  # Omarchy reports 1 for an unlocked session.
        self.commands = []

        def command(args, env, **options):
            self.commands.append(args)
            if args == ["hyprctl", "-j", "instances"]:
                return subprocess.CompletedProcess(args, 0, stdout=json.dumps(instances))
            self.assertIn({"instance": env["HYPRLAND_INSTANCE_SIGNATURE"], "wl_socket": env["WAYLAND_DISPLAY"]},
                          instances)
            if args == ["omarchy-hyprland-session-locked"]:
                return subprocess.CompletedProcess(args, self.lock_status)
            return subprocess.CompletedProcess(args, 0)

        self.enterContext(patch.object(subprocess, "run", command))
        return instances, markers

    def test_release_restart_uses_the_desktop_of_the_account(self):
        self.start_sessions()
        with patch.dict(os.environ, WAYLAND_DISPLAY="wayland-7", HYPRLAND_INSTANCE_SIGNATURE="stale"):
            desktop_session.restart_for_update([])
        self.assertEqual(self.commands, [["hyprctl", "-j", "instances"], ["omarchy-hyprland-session-locked"],
                                         ["/usr/bin/omarchy-restart-shell"]])

    def test_release_restart_after_the_last_compositor_exits(self):
        self.start_sessions()
        result = subprocess.CompletedProcess(["hyprctl", "-j", "instances"], 0, stdout="\n]\n\n")
        with patch.object(subprocess, "run", return_value=result) as run:
            desktop_session.restart_for_update([])
        self.assertEqual(run.call_count, 1)
        self.assertIn("no Hyprland session", self.output.getvalue())

    def test_release_restart_defers_without_a_single_usable_display(self):
        instances, _ = self.start_sessions(2)
        restart = ["/usr/bin/omarchy-restart-shell"]
        desktop_session.restart_for_update([])
        instances.pop()
        self.lock_status = 0
        desktop_session.restart_for_update([])
        self.lock_status = 1
        self.displays[0].close()  # The socket path survives its compositor.
        desktop_session.restart_for_update([])
        instances.clear()
        desktop_session.restart_for_update([])
        self.assertNotIn(restart, self.commands)
        for reason in ("multiple Hyprland sessions", "locked", "display is unavailable", "no Hyprland session"):
            self.assertIn(reason, self.output.getvalue())

    def test_live_session_refresh(self):
        _, (marker,) = self.start_sessions()
        restart = ["omarchy-restart-shell"]
        reload_config = ["omarchy-shell", "shell", "reloadConfig"]
        # A previous manifest rescan recorded this generation while the running
        # background still held its old QML.
        marker.with_name("anser-desktop-icons-generation").write_text(icons.GENERATION.read_text())
        icons.refresh_sessions(False, False)
        self.assertNotIn(restart, self.commands)
        self.assertFalse(marker.exists())
        self.commands.clear()
        icons.refresh_sessions(True, True)
        self.assertEqual(self.commands[-2:], [["hyprctl", "reload"], restart])
        self.assertEqual(marker.read_text(), icons.GENERATION.read_text())
        self.commands.clear()
        icons.refresh_sessions(False, True)
        self.assertEqual(self.commands, [["hyprctl", "-j", "instances"]])
        self.commands.clear()
        icons.refresh_sessions(True, True)
        self.assertEqual(self.commands[-1], reload_config)
        self.assertNotIn(restart, self.commands)
        self.assertNotIn(["hyprctl", "reload"], self.commands)

    def test_multiple_sessions_defer_and_retry(self):
        instances, markers = self.start_sessions(2)
        icons.refresh_sessions(True, True)
        self.assertEqual(self.commands.count(["omarchy-shell", "shell", "reloadConfig"]), 2)
        self.assertNotIn(["omarchy-restart-shell"], self.commands)
        self.assertTrue(all(not marker.exists() for marker in markers))
        self.assertIn("multiple Hyprland sessions", self.output.getvalue())
        instances.pop()
        icons.refresh_sessions(False, True)
        self.assertTrue(markers[0].is_file())
        self.assertEqual(self.commands.count(["omarchy-restart-shell"]), 1)

    def test_locked_or_unknown_session_defers_and_retries(self):
        _, (marker,) = self.start_sessions()
        for self.lock_status in (0, 2):
            icons.refresh_sessions(False, True)
            self.assertFalse(marker.exists())
            self.assertNotIn(["omarchy-restart-shell"], self.commands)
            self.assertNotIn(["hyprctl", "reload"], self.commands)
        self.assertIn("locked", self.output.getvalue())
        self.lock_status = 1
        icons.refresh_sessions(False, True)
        self.assertTrue(marker.exists())

    def test_failed_restart_retries(self):
        _, (marker,) = self.start_sessions()
        run = subprocess.run

        def fail_restart(args, **options):
            if args == ["omarchy-restart-shell"]:
                self.assertTrue(options["check"])
                raise subprocess.CalledProcessError(1, args)
            return run(args, **options)

        with patch.object(subprocess, "run", fail_restart), self.assertRaises(subprocess.CalledProcessError):
            icons.refresh_sessions(False, True)
        self.assertFalse(marker.exists())
        icons.refresh_sessions(False, True)
        self.assertTrue(marker.exists())

    def test_parser(self):
        for size in (32, 40, 56):
            path = self.home.parent / "valid.asr"
            path.write_text(f"desktop.icons {{ enable = true; size = {size}; spacing = 4; }}")
            result = subprocess.run([ROOT / "anser", "check", "--user", path], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        for setting in ('size = 33', 'spacing = 5', 'size = "40"', 'enable = 1'):
            path.write_text("desktop.icons." + setting + ";")
            result = subprocess.run([ROOT / "anser", "check", "--user", path], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("desktop.icons.", result.stderr)
        path.write_text("desktop.icons.spacing = 16;")
        subprocess.run([ROOT / "anser", "check", "--user", path], capture_output=True, check=True)


if __name__ == "__main__":
    unittest.main()
