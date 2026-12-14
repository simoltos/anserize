from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "helpers/user"), str(ROOT / "helpers/system")]
import defaults
import dictation
import manage
import shell_preferences as shell


class Cohere(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.executable = self.home / "Project files/recorder"
        self.model = self.home / "Project files/Nano"
        manage.write(self.executable, """#!/bin/sh
case "$1" in
    --list-languages) echo "auto, English (en), Italian (it)" ;;
    --help) echo "--stream --type" ;;
    *) exit 1 ;;
esac
""", 0o755)
        for name in ("model.safetensors", "tokenizer.json"):
            manage.write(self.model / name, "test")
        self.plan = {"default": "cohere-asr", "executable": "~/Project files/recorder",
                     "model": "~/Project files/Nano", "stream": True, "language": "auto"}

    def test_profile_syntax_and_scope(self):
        profile = self.home / "personal.asr"
        def check(text, scope="--user"):
            profile.write_text(text)
            return subprocess.run([ROOT / "anser", "check", scope, profile], capture_output=True, text=True)

        text = '''dictation {
  default = "cohere-asr";
  cohere_asr { executable = "~/Project files/recorder"; model = "~/Project files/Nano"; }
  language = "auto";
  stream = true;
}'''
        self.assertEqual(check(text).returncode, 0)
        self.assertIn("belongs in user.profile.asr", check(text, "--system").stderr)
        self.assertIn("dictation.language", check(text.replace('"auto"', '"xx"')).stderr)
        self.assertIn("executable", check('dictation.default = "cohere-asr";').stderr)
        self.assertIn("absolute path", check(text.replace("~/", "../")).stderr)
        self.assertEqual(check('dictation.default = "none"; menu.dictation = [];').returncode, 0)

    def test_preview_activation_language_reset_and_deactivation(self):
        state = self.home / dictation.SETTINGS
        command = self.home / ".local/bin/cohere-asr"
        adapter = self.home / ".local/bin/omarchy-dictation-cohere-asr"
        self.assertTrue(dictation.reconcile(self.home, self.plan, False))
        self.assertFalse(state.exists())
        self.assertFalse(adapter.is_symlink())
        dictation.reconcile(self.home, self.plan, True)
        self.assertEqual(command.readlink(), self.executable)
        self.assertEqual(adapter.readlink(), dictation.ADAPTER)
        self.assertFalse(dictation.reconcile(self.home, self.plan, True))
        with patch.object(Path, "home", return_value=self.home), patch.object(os, "geteuid", return_value=1000):
            dictation.main(["language", "it"])
            with self.assertRaises(ValueError):
                dictation.main(["language", "it;echo"])
        self.assertTrue(dictation.reconcile(self.home, self.plan, False))
        self.assertEqual(json.loads(state.read_text())["language"], "it")
        dictation.reconcile(self.home, self.plan, True)
        self.assertEqual(json.loads(state.read_text())["language"], "auto")
        command.unlink()
        command.write_text("personal replacement")
        with patch.object(dictation, "control"):
            dictation.reconcile(self.home, {"default": "none"}, True)
        self.assertFalse(state.exists())
        self.assertFalse(adapter.is_symlink())
        self.assertEqual(command.read_text(), "personal replacement")

    def test_invalid_assets_and_command_collisions_do_not_activate(self):
        with self.assertRaisesRegex(ValueError, "language"):
            dictation.reconcile(self.home, dict(self.plan, language="ar"), True)
        command = self.home / ".local/bin/cohere-asr"
        manage.write(command, "unrelated")
        with self.assertRaisesRegex(ValueError, "existing command"):
            dictation.reconcile(self.home, self.plan, True)
        self.assertEqual(command.read_text(), "unrelated")
        (self.model / "model.safetensors").unlink()
        with self.assertRaisesRegex(ValueError, "model"):
            dictation.reconcile(self.home, self.plan, True)
        self.assertFalse((self.home / dictation.SETTINGS).exists())

    def test_omarchy_commands_start_once_and_stop_gracefully(self):
        with patch.object(subprocess, "run") as run:
            run.return_value.returncode = 3
            dictation.control("stop", {})
            self.assertEqual(run.call_count, 1)
            settings = dict(self.plan, executable=str(self.executable), model=str(self.model))
            dictation.control("toggle", settings)
            command = run.call_args.args[0]
            self.assertIn("--property=KillSignal=SIGINT", command)
            self.assertEqual(command[command.index("--") + 1:],
                             [str(self.executable), "-d", str(self.model), "--language", "auto", "--type", "--stream"])
            run.reset_mock()
            run.return_value.returncode = 0
            dictation.control("start", settings)
            self.assertEqual(run.call_count, 1)
            dictation.control("toggle", settings)
            self.assertEqual(run.call_args.args[0][-2:], ["stop", dictation.UNIT])

    def test_menu_and_widget_follow_the_selected_profile(self):
        config = self.home / ".config"
        backend = config / "omarchy/defaults/dictation"
        menu = config / "omarchy/extensions/omarchy-menu.jsonc"
        section = "setup.default.dictation"
        upstream = self.home / "stock"
        manage.write(upstream / "default/omarchy/omarchy-menu.jsonc",
                     json.dumps({section: {}, section + ".voxtype": {}, section + ".hex": {}}))
        manage.write(backend, "voxtype\n")
        prefs = {"dictation": {"default": "none"}, "menu": {"dictation": []}}
        defaults.set_defaults(prefs, config, upstream, ROOT, manage.write)
        self.assertFalse(backend.exists())
        self.assertEqual(json.loads(menu.read_text())[section]["when"], "false")
        settings = config / "omarchy/shell.json"
        layout = [{"id": "omarchy.tray"}, {"id": "omarchy.audio"}]
        manage.write(settings, json.dumps({"bar": {"layout": {"right": layout}}}))
        def reconcile(enabled):
            shell.reconcile(self.home, {"cohere": enabled, "system_menu": False},
                            upstream, ROOT / "helpers/user", True, manage.write)
            return json.loads(settings.read_text())["bar"]["layout"]["right"]

        self.assertEqual(reconcile(True), [layout[0], {"id": shell.DICTATION}, layout[1]])
        self.assertEqual(len(reconcile(True)), 3)
        self.assertEqual(reconcile(False), layout)
        self.assertFalse((config / "omarchy/plugins" / shell.DICTATION).exists())
