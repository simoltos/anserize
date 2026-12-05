from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "helpers/user"), str(ROOT / "helpers/system")]
import personal_policy
from manage import write


class ProfilePolicy(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_application_roles_release_only_managed_mime_types(self):
        target = self.home / ".config/mimeapps.list"
        write(target, "[Default Applications]\nvideo/mp4=local.desktop\n")
        personal_policy.roles(self.home, {"browser": "firefox.desktop"}, False, write)
        self.assertNotIn("firefox", target.read_text())
        personal_policy.roles(self.home, {"browser": "firefox.desktop"}, True, write)
        self.assertIn("x-scheme-handler/http=firefox.desktop", target.read_text())
        personal_policy.roles(self.home, {}, True, write)
        self.assertNotIn("firefox", target.read_text())
        self.assertIn("video/mp4=local.desktop", target.read_text())

    def test_hiding_a_shortcut_preserves_its_action_and_other_entries(self):
        target = self.home / ".local/share/applications/omarchy-terminal.desktop"
        original = "[Desktop Entry]\nName=Terminal\nExec=omarchy-launch-terminal\n"
        write(target, original)
        with patch.object(personal_policy, "present", return_value=True):
            personal_policy.launcher_entries(self.home, ["omarchy-terminal"], True, write)
            self.assertIn("NoDisplay=true", target.read_text())
            self.assertIn("Exec=omarchy-launch-terminal", target.read_text())
            personal_policy.launcher_entries(self.home, [], True, write)
            self.assertEqual(target.read_text(), original)
