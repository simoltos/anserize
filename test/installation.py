import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class InstallationTest(unittest.TestCase):
    def test_selective_update(self):
        destination = Path(self.enterContext(tempfile.TemporaryDirectory()))

        def make(target, **options):
            return subprocess.run(
                ["make", "--no-print-directory", target, f"DESTDIR={destination}"],
                cwd=ROOT, capture_output=True, text=True, **options,
            )

        def stamps():
            return {
                path.relative_to(destination): (path.stat().st_ino, path.stat().st_mtime_ns)
                for path in destination.rglob("*")
                if path.is_file()
            }

        self.assertNotEqual(make("update").returncode, 0)
        self.assertIn("Anser installed.", make("install", check=True).stdout)
        self.assertEqual((destination / "etc/sudoers.d/50-anser-update").stat().st_mode & 0o777, 0o440)
        profile = destination / "etc/anser/profile.asr"
        self.assertFalse(profile.exists())
        profile.write_text("# local profile\n")
        before = stamps()
        make("install", check=True)
        self.assertEqual(stamps(), before)
        helper = destination / "usr/lib/anser/handle-system.py"
        helper.write_text("# repair this helper")
        update = stamps()
        make("install", check=True)
        self.assertEqual({name for name, stamp in stamps().items() if update[name] != stamp},
                         {helper.relative_to(destination)})
        self.assertEqual(profile.read_text(), "# local profile\n")
        before = stamps()
        os.chmod(helper, 0o644)
        make("install", check=True)
        self.assertTrue(os.access(helper, os.X_OK))
        self.assertEqual(stamps()[profile.relative_to(destination)], before[profile.relative_to(destination)])
