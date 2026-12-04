import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class InstallationTest(unittest.TestCase):
    @unittest.skipIf(os.geteuid() == 0, "The personal update runs with ordinary user permissions.")
    def test_unprivileged_update(self):
        destination = Path(self.enterContext(tempfile.TemporaryDirectory()))
        command = ["make", "--no-print-directory", "update", "DESTDIR="]
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True,
                                env={**os.environ, "XDG_DATA_HOME": str(destination)})
        self.assertIn("WARNING:", result.stderr)
        template = destination / "anser/user.profile.asr"
        self.assertEqual(template.read_bytes(), (ROOT / "user.profile.asr").read_bytes())
        before = template.stat().st_mtime_ns
        subprocess.run(command, cwd=ROOT, capture_output=True, check=True,
                       env={**os.environ, "XDG_DATA_HOME": str(destination)})
        self.assertEqual(template.stat().st_mtime_ns, before)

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
        make("install", check=True)
        profile = destination / "etc/anser/root.profile.asr"
        profile.write_text("# local profile\n")
        before = stamps()
        make("update", check=True)
        self.assertEqual(stamps(), before)
        helper = destination / "usr/lib/anser/handle-system.py"
        helper.write_text("# repair this helper")
        update = stamps()
        make("update", check=True)
        self.assertEqual({name for name, stamp in stamps().items() if update[name] != stamp},
                         {helper.relative_to(destination)})
        self.assertEqual(profile.read_text(), "# local profile\n")
        before = stamps()
        os.chmod(helper, 0o644)
        make("install", check=True)
        self.assertTrue(os.access(helper, os.X_OK))
        self.assertEqual(stamps()[profile.relative_to(destination)], before[profile.relative_to(destination)])
