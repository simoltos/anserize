from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "helpers/system"))
sys.path.insert(0, str(ROOT / "helpers/user"))
spec = importlib.util.spec_from_file_location("personal", ROOT / "helpers/user/handle-user.py")
personal = importlib.util.module_from_spec(spec)
spec.loader.exec_module(personal)
from system_files import SystemFiles


class ProfileTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.profile = self.home / "profile.asr"

    def execute(self, *args):
        return subprocess.run([ROOT / "anser", *args], capture_output=True, text=True)

    def test_profile_pair_is_checked_before_apply(self):
        machine = self.home / "machine.asr"
        machine.write_text('packages.install = ["cjson"];')
        self.profile.write_text('dock.pins = ["firefox"];')
        for args in (("--system", machine, "--user", self.profile),
                     ("--user", self.profile, "--system", machine)):
            self.assertEqual(self.execute("check", *args).returncode, 0)
        self.profile.write_text("aur.unknown = true;")
        result = self.execute("apply", "--system", machine, "--user", self.profile)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(self.profile), result.stderr)

    def test_local_settings_distinguish_custom_input_and_manual_weather(self):
        upstream = self.home / "stock"
        stock = upstream / "config/hypr/input.lua"
        stock.parent.mkdir(parents=True)
        stock.write_text("-- example\n")
        settings = self.home / ".config/hypr/input.lua"
        settings.parent.mkdir(parents=True)
        settings.write_bytes(stock.read_bytes())
        with patch.object(personal.manage, "UPSTREAM", upstream):
            self.assertTrue(personal.local_preferences(self.home)["input.lua"]["stock"])
            settings.write_text('hl.config({ input = { kb_layout = "it" } })\n')
            before = personal.local_preferences(self.home)
            self.assertFalse(before["input.lua"]["stock"])
            weather = self.home / ".local/state/omarchy/settings/weather.json"
            weather.parent.mkdir(parents=True)
            weather.write_text('{"name":"Rome"}')
            self.assertEqual(personal.local_preferences(self.home)["input.lua"], before["input.lua"])
            self.assertNotIn("Rome", str(personal.local_preferences(self.home)))

    def test_codex_version_is_an_exact_release(self):
        for version in ("latest", "0.172.0", "0.172.0-alpha.1"):
            self.profile.write_text(f'agents.codex.version = "{version}";')
            self.assertEqual(self.execute("check", "--user", self.profile).returncode, 0)
        for version in ("0", "0.172", "0.172.x", "0.172.0-"):
            self.profile.write_text(f'agents.codex.version = "{version}";')
            self.assertNotEqual(self.execute("check", "--user", self.profile).returncode, 0)

    def test_neovim_completion_is_a_reversible_personal_setting(self):
        self.profile.write_text('apps.neovim.completion = "manual";\n')
        self.assertEqual(self.execute("check", "--user", self.profile).returncode, 0)
        self.assertIn("belongs in user.profile.asr", self.execute("check", "--system", self.profile).stderr)
        self.profile.write_text('apps.neovim.completion = "off";\n')
        self.assertIn("Use one of [automatic manual]", self.execute("check", "--user", self.profile).stderr)

        config = self.home / ".config"
        plugins = config / "nvim/lua/plugins"
        override = plugins / "anser-completion.lua"
        editor = {"cmdline": "bottom", "completion": "manual"}
        with redirect_stdout(io.StringIO()) as output:
            personal.neovim_preferences(config, editor, False)
        self.assertIn("Neovim default -> manual (Ctrl+Space)", output.getvalue())
        self.assertFalse(plugins.exists())
        with redirect_stdout(io.StringIO()):
            personal.neovim_preferences(config, editor, True)
        self.assertEqual(override.read_text(), personal.MANUAL_COMPLETION)
        cmdline = plugins / "anserize-cmdline.lua"
        self.assertEqual(cmdline.read_text(), personal.NOICE)
        with redirect_stdout(io.StringIO()) as output:
            personal.neovim_preferences(config, editor, True)
        self.assertEqual(output.getvalue(), "")
        with redirect_stdout(io.StringIO()) as output:
            personal.neovim_preferences(config, {"cmdline": "bottom"}, False)
        self.assertIn("manual (Ctrl+Space) -> Neovim default", output.getvalue())
        self.assertTrue(override.is_file())
        with redirect_stdout(io.StringIO()):
            personal.neovim_preferences(config, {"cmdline": "bottom"}, True)
        self.assertFalse(override.exists())
        self.assertEqual(cmdline.read_text(), personal.NOICE)

    def test_scopes_and_migration(self):
        self.profile.write_text(
            'apps { ghostty { enable = true; font_size_pt = 14; } }\n'
            'desktop.icons.enable = true;\npackages.install = ["cjson"];\n'
        )
        result = self.execute("_split", self.profile)
        self.assertEqual(result.returncode, 0, result.stderr)
        profiles = json.loads(result.stdout)
        self.assertIn("desktop.icons.provider = true;", profiles["root"])
        self.assertIn('packages.install = [ "cjson" ];', profiles["root"])
        self.assertIn("desktop.icons.enable = true;", profiles["user"])
        self.assertNotIn(".enable", profiles["user"].splitlines()[0])
        self.profile.write_text(profiles["root"])
        result = self.execute("check", "--user", self.profile)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("belongs in root.profile.asr", result.stderr)
        self.profile.write_text(profiles["user"])
        result = self.execute("check", "--system", self.profile)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("belongs in user.profile.asr", result.stderr)

    def test_hyprland_values_reconcile(self):
        initial = '-- account settings\nhl.config({ misc = { disable_hyprland_logo = true } })\n'
        config = {"dynamic_workspaces": True, "natural_scroll": True, "workspace_swipe": True}
        first = personal.hyprland_text(initial, config)
        self.assertIn('action = "workspace"', first)
        self.assertIn("natural_scroll = true", first)
        self.assertEqual(personal.hyprland_text(first, config), first)
        updated = personal.hyprland_text(first, {**config, "natural_scroll": False, "workspace_swipe": False})
        self.assertNotIn('action = "workspace"', updated)
        self.assertIn("natural_scroll = false", updated)
        self.assertIn(initial, updated)

    def test_dictation_preview_matches_apply(self):
        target = self.home / "dictation"
        target.write_text("voxtype\n")
        for desired, preview in (
            ("voxtype\n", ""),
            (None, "dictation.default: voxtype -> no backend selected (remove preference)"),
            ("voxtype\n", "dictation.default: no backend selected -> voxtype"),
            ("superwhisper\n", "dictation.default: voxtype -> superwhisper"),
        ):
            before = target.read_bytes() if target.exists() else None
            with redirect_stdout(io.StringIO()) as output:
                changed = personal.setting(target, desired, False, personal.user_diff.dictation)
            self.assertEqual(changed, bool(preview))
            self.assertEqual(output.getvalue().strip(), preview)
            self.assertEqual(target.read_bytes() if target.exists() else None, before)
            with redirect_stdout(io.StringIO()):
                personal.setting(target, desired, True)
            self.assertEqual(target.read_text() if target.exists() else None, desired)

    def test_workspace_and_touchpad_preview(self):
        layout = self.home / "default.lua"
        layout.write_text('o.workspace_mode({ default = "dwindle" })\n')
        config = self.home / "hyprland.lua"
        config.write_text("-- account settings\n")
        plan = {"dynamic_workspaces": True, "workspace_swipe": False, "natural_scroll": True}
        with patch.object(personal.user_diff, "running_option", side_effect=[False, True]):
            with redirect_stdout(io.StringIO()) as output:
                personal.setting(layout, 'o.workspace_mode({ default = "floating" })\n', False, personal.user_diff.layout)
                personal.hyprland_config(config, plan, False)
        text = output.getvalue()
        self.assertIn("desktop.workspace: dwindle -> floating", text)
        self.assertIn("natural_scroll: off in session -> on", text)
        self.assertIn("dynamic: on in session (make explicit)", text)
        self.assertIn("current value unknown -> off", text)
        self.assertEqual(config.read_text(), "-- account settings\n")
        self.assertIn("dwindle", layout.read_text())
        config.write_text(personal.hyprland_text(config.read_text(), plan))
        with redirect_stdout(io.StringIO()) as output:
            self.assertFalse(personal.hyprland_config(config, plan, False))
            personal.hyprland_config(config, {**plan, "workspace_swipe": True}, False)
        self.assertEqual(output.getvalue().splitlines(),
                         ["desktop.touchpad.workspace_swipe (3-finger horizontal swipe): off -> on"])

    def test_removed_machine_setting_restores_stock(self):
        state = self.home / "journal.json"
        target = self.home / "vendor.conf"
        target.write_text("stock\n")
        with SystemFiles(state, personal.manage.write, {"branding": True}, False) as files:
            files.write(target, "Anser\n")
        self.assertEqual(target.read_text(), "Anser\n")
        with SystemFiles(state, personal.manage.write, {}, False):
            pass
        self.assertEqual(target.read_text(), "stock\n")
