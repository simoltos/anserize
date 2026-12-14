from contextlib import redirect_stdout
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import anserize
import iso


class VmInstallation(unittest.TestCase):
    def test_only_the_vm_seed_receives_the_luks_credentials(self):
        spec = importlib.util.spec_from_file_location("vm", ROOT / "try.py")
        vm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(vm)
        with patch.object(vm, "run") as run:
            run.return_value.stdout = "hashed-password\n"
            config, credentials = vm.install_answers("linux-omarchy", True)
            legacy, old_credentials = vm.install_answers("linux-omarchy", False)
        disk = config["disk_config"]
        root = next(part for part in disk["device_modifications"][0]["partitions"] if part["fs_type"] == "btrfs")
        self.assertEqual(disk["disk_encryption"]["partitions"], [root["obj_id"]])
        self.assertEqual(credentials["encryption_password"], vm.VM_PASSWORD)
        self.assertEqual(disk["disk_encryption"]["encryption_password"], vm.VM_PASSWORD)
        self.assertNotIn("disk_encryption", legacy["disk_config"])
        self.assertNotIn("encryption_password", old_credentials)
        template = json.loads((ROOT / "helpers/try-install.json").read_text())
        self.assertNotIn("disk_encryption", template["disk_config"])


class IsoReleases(unittest.TestCase):
    def setUp(self):
        project = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.images = project / "iso"
        self.images.mkdir()
        state = project / "state"
        self.enterContext(patch.multiple(iso, DIRECTORY=self.images, LOCAL=project, STATE=state,
                                         JOURNAL=state / "operation.json"))
        self.enterContext(patch.object(anserize, "CACHE", project / "cache"))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.old = "omarchy-4.5.0-x86.iso"
        self.new = "omarchy-4.6.1-x86.iso"
        self.releases = {name: hashlib.sha256(name.encode()).hexdigest() for name in (self.old, self.new)}
        self.enterContext(patch.object(anserize, "RELEASES", self.releases))
        self.enterContext(patch.object(anserize, "snapshot_inputs", return_value=(project, "input-digest")))
        self.fetch = self.enterContext(patch.object(anserize, "original", return_value=project / "base.iso"))
        self.build = self.enterContext(patch.object(anserize, "remaster", side_effect=self.remaster))
        self.old_image = self.images / self.old.replace(".iso", "-anserized.iso")
        self.old_image.write_bytes(b"previous verified ISO")
        iso.save_record(state / "images" / (iso.digest(self.old_image) + ".json"),
                        {"origin": self.releases[self.old], "inputs": "earlier"})
        iso.write_checksum(self.old_image, iso.digest(self.old_image), None)

    def remaster(self, base, work, inputs, rebrand, origin):
        image = work / "result.iso"
        image.write_bytes(b"new ISO based on " + origin.encode())
        return image

    def test_selects_signed_source_for_new_release_and_retires_old_iso_on_success(self):
        anserize.prepare(self.new, True)
        self.assertEqual(self.fetch.call_args.args[0:2], (self.old_image, False))
        self.assertEqual(self.fetch.call_args.args[-1], self.new)
        output = self.images / self.new.replace(".iso", "-anserized.iso")
        self.assertEqual(iso.images(), [output.name])
        self.assertFalse(Path(str(self.old_image) + ".sha256").exists())
        self.assertEqual(Path(str(output) + ".sha256").read_text(), f"{iso.digest(output)}  {output.name}\n")
        anserize.prepare(output.name, True)
        self.assertEqual(self.build.call_count, 1)

    def test_failed_upgrade_keeps_previous_image_and_checksum(self):
        self.build.side_effect = ValueError("candidate failed")
        before = iso.identity(self.old_image), iso.sidecars(self.old_image)
        with self.assertRaisesRegex(ValueError, "candidate failed"):
            anserize.prepare(self.new, True)
        self.assertEqual(iso.images(), [self.old_image.name])
        self.assertEqual((iso.identity(self.old_image), iso.sidecars(self.old_image)), before)

    def test_unrecognized_active_image_is_preserved(self):
        self.old_image.write_bytes(b"unrelated installation medium")
        with patch.object(anserize, "marker", return_value=None), self.assertRaisesRegex(ValueError, "origin"):
            anserize.prepare(self.new, True)
        self.fetch.assert_not_called()
        self.assertEqual(self.old_image.read_bytes(), b"unrelated installation medium")


class IsoPersonalProfile(unittest.TestCase):
    def test_activating_the_profile_changes_the_build_inputs(self):
        project = Path(self.enterContext(tempfile.TemporaryDirectory()))
        helpers = project / "helpers"
        cache = project / "cache"
        helpers.mkdir()
        cache.mkdir()
        for path in (cache / "runtime.tar", project / "root.profile.asr", helpers / "prepare-root.sh",
                     helpers / "prepare-image-user.py"):
            path.write_bytes(path.name.encode())
        self.enterContext(patch.object(anserize, "HELPERS", helpers))
        self.enterContext(patch.object(anserize, "CACHE", cache))
        self.enterContext(patch.object(iso, "PROJECT", project))
        self.enterContext(patch.object(anserize, "run"))
        first, second = project / "template", project / "activate"
        first.mkdir()
        second.mkdir()
        template, before = anserize.snapshot_inputs(first, False, "origin", False)
        activated, after = anserize.snapshot_inputs(second, False, "origin", True)
        self.assertNotEqual(before, after)
        self.assertFalse((template / "prepare-image-user.py").exists())
        self.assertTrue((activated / "prepare-image-user.py").is_file())
