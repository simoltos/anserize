from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "helpers/user"), str(ROOT / "helpers/system")]
import manage
import shell_preferences as shell
import defaults


class PersonalShell(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = work / "home"
        self.home.mkdir()
        self.upstream = work / "omarchy"
        self.stock = self.upstream / "config/omarchy/shell.json"
        self.config = self.home / ".config/omarchy/shell.json"
        self.assets = ROOT / "helpers/user"
        self.stock_config = {
            "bar": {"layout": {"left": ["omarchy.menu", {"id": shell.NUMBERS, "keep": True}],
                               "right": [{"id": "omarchy.power"}]}, "background": "none"},
            "dock": {"pinned": ["firefox"]},
        }
        manage.write(self.stock, json.dumps(self.stock_config))
        self.plan = {"workspace_style": "dots", "system_menu": True}

    def apply_bar(self, apply=True):
        with redirect_stdout(io.StringIO()) as output:
            shell.bar_preferences(self.home, self.plan, self.upstream, self.assets, apply, manage.write)
        return output.getvalue()

    def test_widget_preview_apply_and_restore(self):
        preview = self.apply_bar(False)
        self.assertIn("bar.workspaces.style: numbers -> dots", preview)
        self.assertIn("bar.system_menu.enable: false -> true", preview)
        self.assertFalse(self.config.exists())
        self.assertFalse((self.config.parent / "plugins").exists())
        self.assertEqual(preview, self.apply_bar())
        saved = self.config.read_bytes()
        config = json.loads(saved)
        self.assertEqual(config["bar"]["layout"]["left"], ["omarchy.menu", {"id": shell.DOTS, "keep": True}])
        self.assertEqual(config["bar"]["layout"]["right"], [{"id": "omarchy.power"}, {"id": shell.SYSTEM_MENU}])
        self.assertEqual(config["dock"], self.stock_config["dock"])
        self.assertEqual(self.apply_bar(), "")
        self.assertEqual(self.config.read_bytes(), saved)
        widget = self.config.parent / "plugins/anser.workspaces/Workspaces.qml"
        widget.unlink()
        self.assertIn("refresh bundled widget", self.apply_bar(False))
        self.assertFalse(widget.exists())
        self.apply_bar()
        self.assertTrue(widget.is_file())
        self.plan = {"workspace_style": "numbers", "system_menu": False}
        self.assertIn("bar.system_menu.enable: true -> false", self.apply_bar())
        self.assertEqual(json.loads(self.config.read_text()), self.stock_config)

    def test_icon_selection_retries_a_failed_redraw_and_restores_default(self):
        icon_selector = self.home / "omarchy-icons-set"
        icon_selector.touch()
        current = "papercraft"
        failed = True
        selections = []

        def omarchy(args, **options):
            nonlocal current, failed
            if args[2] == "current":
                return subprocess.CompletedProcess(args, 0, stdout=current + "\n")
            current = args[3]
            selections.append(current)
            if failed:
                failed = False
                raise subprocess.CalledProcessError(1, args)
            return subprocess.CompletedProcess(args, 0)

        def run(selected, apply):
            with redirect_stdout(io.StringIO()) as output:
                shell.icon_set(self.home, selected, self.upstream, apply, manage.write)
            return output.getvalue()

        with patch.object(shell, "ICONS_SELECTOR", icon_selector), patch.object(shell.subprocess, "run", omarchy):
            self.assertEqual(run("original", False), "desktop.icon_set: papercraft -> original\n")
            self.assertEqual(selections, [])
            with self.assertRaises(subprocess.CalledProcessError):
                run("original", True)
            self.assertEqual(run("original", False), "desktop.icon_set: redraw original\n")
            run("original", True)
            self.assertEqual(run("original", True), "")
            run(None, True)
            self.assertEqual(selections, ["original", "original", "papercraft"])
            self.assertFalse((self.home / ".local/state/anser/icon-set").exists())

    def test_asr_shell_preferences_require_the_user_scope(self):
        profile = self.home / "preview.asr"
        profile.write_text('bar.workspaces.style = "dots";\nbar.system_menu.enable = true;\n'
                           'desktop.icon_set = "original";\n')
        command = [ROOT / "anser", "check"]
        self.assertEqual(subprocess.run([*command, "--user", profile], capture_output=True).returncode, 0)
        wrong_scope = subprocess.run([*command, "--system", profile], capture_output=True, text=True)
        self.assertIn("belongs in user.profile.asr", wrong_scope.stderr)
        profile.write_text('bar.workspaces.style = "fixed";\n')
        invalid = subprocess.run([*command, "--user", profile], capture_output=True, text=True)
        self.assertIn("Use one of [numbers dots]", invalid.stderr)

    def test_system_awake_uses_the_stock_indicator_layout_and_restores_the_menu(self):
        widgets = self.upstream / "shell/plugins/bar/widgets"
        manage.write(widgets / "Indicators.qml", 'source: Qt.resolvedUrl("../indicators/" + indicatorSlot.indicatorId + ".qml")')
        manage.write(widgets / "Indicators.manifest.json", json.dumps({"id": shell.INDICATORS}))
        entry = {"id": shell.INDICATORS, "items": ["Dnd", "StayAwake"]}
        self.stock_config["bar"]["layout"]["centerBegin"] = [entry]
        manage.write(self.stock, json.dumps(self.stock_config))
        menu = self.home / ".config/omarchy/extensions/omarchy-menu.jsonc"
        original = {defaults.AWAKE_ON: {"icon": "local"}, "test.item": {"action": "test-command"}}
        manage.write(menu, json.dumps(original))
        stock_menu = {key: {} for key in (defaults.AWAKE_ON, defaults.AWAKE_OFF)}
        manage.write(self.upstream / "default/omarchy/omarchy-menu.jsonc", json.dumps(stock_menu))

        def reconcile(enabled, apply):
            with redirect_stdout(io.StringIO()) as output:
                shell.reconcile(self.home, {"system_awake": enabled, "system_menu": False},
                                self.upstream, self.assets, apply, manage.write)
                def writer(path, content):
                    if apply:
                        return manage.write(path, content)
                    return True
                defaults.set_defaults({"menu": {"system_awake": enabled}}, self.home / ".config",
                                      self.upstream, self.assets, writer)
            return output.getvalue()

        preview = reconcile(True, False)
        self.assertIn("keep the computer awake with the lid closed", preview)
        self.assertFalse(self.config.exists())
        self.assertEqual(json.loads(menu.read_text()), original)
        self.assertEqual(preview, reconcile(True, True))
        config = json.loads(self.config.read_text())
        self.assertEqual(config["bar"]["layout"]["centerBegin"], [dict(entry, id=shell.ANSER_INDICATORS)])
        self.assertEqual(json.loads(menu.read_text())[defaults.AWAKE_ON]["action"], "anser stay-awake on")
        clone = self.config.parent / "plugins" / shell.ANSER_INDICATORS
        self.assertIn((self.assets / "shell-plugins/anser.indicators/StayAwake.qml").as_uri(),
                      (clone / "Indicators.qml").read_text())
        self.assertEqual(reconcile(True, True), "")
        # A manual edit can restore the stock layout while the clone is still present.
        manage.write(self.config, json.dumps(self.stock_config))
        self.assertIn("keep the computer awake with the lid closed", reconcile(True, False))
        reconcile(True, True)
        reconcile(False, True)
        self.assertEqual(json.loads(self.config.read_text()), self.stock_config)
        self.assertEqual(json.loads(menu.read_text()), original)
        self.assertFalse(clone.exists())

    def test_stay_awake_profile_scope_and_values(self):
        profile = self.home / "awake.asr"
        for value in ("system", "omarchy"):
            profile.write_text(f'desktop.stay_awake.mode = "{value}";\n')
            self.assertEqual(subprocess.run([ROOT / "anser", "check", "--user", profile],
                                            capture_output=True).returncode, 0)
        wrong_scope = subprocess.run([ROOT / "anser", "check", "--system", profile], capture_output=True, text=True)
        self.assertIn("belongs in user.profile.asr", wrong_scope.stderr)
        profile.write_text('desktop.stay_awake.mode = "always";\n')
        invalid = subprocess.run([ROOT / "anser", "check", "--user", profile], capture_output=True, text=True)
        self.assertIn("Use one of [omarchy system]", invalid.stderr)
