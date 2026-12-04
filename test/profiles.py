import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "helpers/system"))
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
