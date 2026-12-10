"""Check installation, ownership and removal without changing the host system."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helpers/system"))
import desktop_icons_backport as icons


class DesktopIconsBackportTest(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = work / "root"
        self.root.mkdir()
        source = work / "source"
        source.mkdir()
        self.shared = Path("usr/share/omarchy/default/shared")
        template = source / self.shared
        template.parent.mkdir(parents=True)
        template.write_text("first\nstock\nlast\n")
        subprocess.run(["git", "init", "-q", source], check=True)
        self.git = lambda *args: subprocess.check_output(["git", "-C", source, *args])
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-qm", "Stock file")
        self.state = work / "state" / "icons.json"
        self.asset = work / "feature.patch"
        command = source / icons.COMMAND
        command.parent.mkdir(parents=True)
        command.write_text("desktop icons\n")
        command.chmod(0o755)
        template.write_text("first\nfloating\nlast\n")
        self.git("add", ".")
        self.asset.write_bytes(self.git("diff", "--cached", "--full-index", "--src-prefix=a/", "--dst-prefix=b/"))
        self.installed = self.root / self.shared
        self.installed.parent.mkdir(parents=True)
        self.installed.write_text("first\nstock\nlast\n")
        self.command = self.root / icons.COMMAND
        self.enterContext(patch.multiple(icons, ROOT=self.root, STATE=self.state, ASSET=self.asset))
        self.native = self.enterContext(patch.object(icons, "native_available", return_value=False))
        self.inventory = self.enterContext(
            patch.object(icons.subprocess, "check_output", return_value='{"omarchy":"4.5.0-3"}')
        )

    def test_apply_refresh_and_release(self):
        self.assertTrue(icons.ensure(True, apply=False))
        self.assertFalse(self.state.exists())
        self.assertFalse(self.command.exists())
        self.assertTrue(icons.ensure(True))
        self.assertFalse(icons.ensure(True))
        self.command.chmod(0o644)
        self.installed.write_text("first\nstock\nlast\n")
        self.assertTrue(icons.ensure(True))
        self.assertTrue(os.access(self.command, os.X_OK))
        self.installed.write_text(self.installed.read_text() + "unrelated\n")
        self.assertTrue(icons.ensure(False))
        self.assertEqual(self.installed.read_text(), "first\nstock\nlast\nunrelated\n")
        self.assertFalse(self.command.exists())
        self.assertFalse(self.state.exists())

    def test_patch_release_reuses_the_46_integration(self):
        integration = self.asset.with_name("desktop-icons-4.6.patch")
        patch_46 = icons.sections(self.asset.read_text())[self.shared].replace("+floating\n", "+floating 4.6\n")
        integration.write_text(patch_46)
        self.inventory.return_value = '{"omarchy":"4.6.0-1"}'
        self.assertTrue(icons.ensure(True))
        self.assertEqual(self.installed.read_text(), "first\nfloating 4.6\nlast\n")

        # A package update overwrites its integration files, and retains the private provider.
        self.installed.write_text("first\nstock\nlast\n")
        self.inventory.return_value = '{"omarchy":"4.6.1-1"}'
        self.assertTrue(icons.ensure(True))
        self.assertEqual(self.command.read_text(), "desktop icons\n")
        self.assertEqual(self.installed.read_text(), "first\nfloating 4.6\nlast\n")
        self.assertFalse(icons.ensure(True))

        self.installed.write_text("incompatible new package file\n")
        with self.assertRaisesRegex(ValueError, "Cannot apply the desktop integration"):
            icons.ensure(True)
        self.assertEqual(self.installed.read_text(), "incompatible new package file\n")

    def test_local_edits_and_vendor_takeover(self):
        icons.ensure(True)
        self.command.write_text("personal edit\n")
        with self.assertRaises(ValueError):
            icons.ensure(False)
        self.assertEqual(self.command.read_text(), "personal edit\n")
        self.assertTrue(self.state.exists())
        self.command.write_text("desktop icons\n")
        self.installed.write_text("new vendor implementation\n")
        self.native.return_value = True
        self.assertTrue(icons.ensure(True))
        self.assertEqual(self.installed.read_text(), "new vendor implementation\n")
        self.assertFalse(self.command.exists())
        self.assertFalse(self.state.exists())
