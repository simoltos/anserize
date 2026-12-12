from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "helpers/user"), str(ROOT / "helpers/system")]
import personal_policy
from agents import panel_changes
from manage import write


class ProfilePolicy(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_exact_codex_release_uses_only_a_matching_image_seed(self):
        assets = self.home / "assets"
        manifest = assets / "codex/seed.json"
        policy = {"version": "0.172.0"}
        write(manifest, json.dumps(policy))
        with (patch.object(personal_policy, "AGENT_ASSETS", assets),
              patch.object(personal_policy, "restore") as restore,
              patch.object(personal_policy.subprocess, "run") as mise):
            mise.return_value.returncode = 1
            personal_policy.mise_policy(self.home, policy, True, write)
            restore.assert_called_once_with(self.home, "codex", policy)
            self.assertFalse(any(call.args[0][:2] == ["mise", "install"] for call in mise.call_args_list))
            write(manifest, '{"version":"0.171.0"}')
            personal_policy.mise_policy(self.home, policy, True, write)
            mise.assert_called_with(["mise", "install", "codex@0.172.0"], cwd=self.home, check=True)
            self.assertEqual(restore.call_count, 1)

    def test_existing_mise_override_keeps_its_other_options(self):
        target = self.home / ".config/mise/config.override.toml"
        original = {"version": "latest", "lazy": True}
        write(target, '[tools]\ngo = "1"\ncodex = { version = "latest", lazy = true }\n')
        selected = {"minimum_release_age": "3d"}
        personal_policy.mise_policy(self.home, selected, False, write)
        self.assertEqual(tomllib.loads(target.read_text())["tools"]["codex"], original)
        personal_policy.mise_policy(self.home, selected, True, write)
        first = target.read_text()
        self.assertEqual(tomllib.loads(first)["tools"]["codex"]["minimum_release_age"], "3d")
        personal_policy.mise_policy(self.home, selected, True, write)
        self.assertEqual(target.read_text(), first)
        target.write_text(first.replace('go = "1"', 'go = "2"'))
        personal_policy.mise_policy(self.home, {}, True, write)
        self.assertEqual(tomllib.loads(target.read_text())["tools"], {"go": "2", "codex": original})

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

    def test_system_panel_option_keeps_working_after_omarchy_renames_the_choices(self):
        plugin = self.home / "shell/plugins/agents"
        panel = plugin / "Panel.qml"
        main = plugin / "Main.qml"
        check = "  function providerEnabled(id) {\n    return true\n  }\n"
        for choices in ("addProviders", "signInProviders"):
            with self.subTest(choices=choices):
                picker = (f"  readonly property var {choices}: [\n"
                          '    { providerId: "claude", providerName: "Claude", group: "subscription" },\n'
                          '    { providerId: "codex", providerName: "Codex", group: "subscription" }\n'
                          "  ]\n")
                write(panel, picker)
                write(main, check)
                edits = dict(panel_changes(self.home, ["claude"]))
                self.assertIn('// Anser panel: { providerId: "claude"', edits[panel])
                self.assertIn('    { providerId: "codex"', edits[panel])
                self.assertIn('["claude"].includes(id)', edits[main])
                for path, content in edits.items():
                    write(path, content)
                self.assertEqual(list(panel_changes(self.home, ["claude"])), [])
                self.assertEqual(dict(panel_changes(self.home, [])), {panel: picker, main: check})
