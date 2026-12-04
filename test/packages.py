import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ANSER = Path(__file__).resolve().parents[1] / "anser"


class PackageTest(unittest.TestCase):
    def run_anser(self, *args):
        return subprocess.run([ANSER, *args], capture_output=True, text=True)

    def test_package_syntax(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = directory / "root.profile.asr"
        path.write_text('packages { install = ["cjson"]; }\napps { qemu.enable = true; voxtype.enable = true; }\n')
        result = self.run_anser("check", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        path.write_text('packages.extra = ["cjson"];\n')
        result = self.run_anser("check", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unknown option packages.extra", result.stderr)

    def test_invalid_installed_database(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (directory / "local").mkdir()
        (directory / "local/ALPM_DB_VERSION").write_text("999999\n")
        config = directory / "pacman.conf"
        config.write_text(f"[options]\nDBPath = {directory}\n")
        result = self.run_anser("_packages", "inventory", config)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("package database", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_missing_database_is_not_initialized_by_an_inventory_query(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = directory / "pacman.conf"
        database = directory / "database"
        database.mkdir()
        config.write_text(f"[options]\nDBPath = {database}\n")
        result = self.run_anser("_packages", "inventory", config)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("package database", result.stderr)
        self.assertEqual(list(database.iterdir()), [])

    @unittest.skipIf(os.geteuid() == 0, "Test inventory access as a desktop user.")
    def test_inaccessible_package_record(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        entry = root / "local/cjson-1-1"
        entry.mkdir(parents=True)
        (entry.parent / "ALPM_DB_VERSION").write_bytes(Path("/var/lib/pacman/local/ALPM_DB_VERSION").read_bytes())
        (entry / "desc").write_text("%NAME%\ncjson\n\n%VERSION%\n1-1\n\n")
        (entry / "files").touch()
        (entry / "desc").chmod(0)
        config = root / "pacman.conf"
        config.write_text(f"[options]\nDBPath = {root}\n")
        result = self.run_anser("_packages", "inventory", config)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("unreadable package database record", result.stderr)
