"""Offline installer checks. Only temporary folders are used."""
from pathlib import Path
import contextlib
import importlib.util
import io
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("installer", ROOT / "install.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name) / "Home with spaces"
        home.mkdir()
        self.src = Path(tmp.name) / "bundle" / "skills"
        shutil.copytree(ROOT / "skills", self.src,
                        ignore=shutil.ignore_patterns("local.md", ".DS_Store", "__pycache__"))
        self.target = home / ".gigacode" / "skills"
        self.backups = home / "backups"
        swap = patch.multiple(installer, SOURCE=self.src, TARGET=self.target, BACKUPS=self.backups)
        swap.start()
        self.addCleanup(swap.stop)

    def cli(self, *args):
        with patch.object(sys, "argv", ["install.py", *args]), contextlib.redirect_stdout(io.StringIO()):
            return installer.main()

    def legacy(self):
        for name in ("unit-tests", "integration-tests", "test-review", "openspec-explore", "other"):
            (self.target / name).mkdir(parents=True)
            (self.target / name / "SKILL.md").write_bytes(b"old")

    def test_preview_and_check_do_not_write(self):
        self.assertEqual(self.cli(), 0)
        self.assertEqual(self.cli("--check"), 1)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.backups.exists())

    def test_all_entry_points_require_manual_invocation(self):
        self.assertEqual(len(installer.NAMES), 9)
        for name in installer.NAMES:
            path = self.src / name / "SKILL.md"
            original = path.read_text()
            with self.subTest(name=name):
                path.write_text(original.replace("disable-model-invocation: true", "disable-model-invocation: false"))
                with self.assertRaisesRegex(ValueError, "/skills"):
                    self.cli("--apply")
                path.write_text(original)
        self.assertFalse(self.target.exists())

    def test_upgrade_preserves_old_and_unrelated_skills(self):
        self.legacy()
        old = self.target / "unit-tests" / "old.md"
        old.write_bytes(b"local edit")
        self.assertEqual(self.cli("--apply"), 0)
        self.assertEqual(self.cli("--check"), 0)
        self.assertFalse(old.exists())
        job, = self.backups.iterdir()
        self.assertEqual((job / "previous/unit-tests/old.md").read_bytes(), b"local edit")
        for name in ("openspec-explore", "other"):
            self.assertEqual((self.target / name / "SKILL.md").read_bytes(), b"old")
        self.assertEqual(self.cli("--apply"), 0)
        self.assertEqual([job], list(self.backups.iterdir()))

    def test_private_settings_survive_an_update(self):
        self.cli("--apply")
        profile = self.target / "qa-explore" / installer.PROFILE
        profile.write_bytes(b"custom")
        (self.target / "qa-explore/SKILL.md").write_bytes(b"old")
        self.assertEqual(self.cli("--check"), 1)
        self.cli("--apply")
        self.assertEqual(profile.read_bytes(), b"custom")
        self.assertEqual(self.cli("--check"), 0)
        (self.src / "qa-explore" / installer.PROFILE).write_bytes(b"different")
        with self.assertRaises(ValueError):
            self.cli("--apply")
        self.assertEqual(profile.read_bytes(), b"custom")

    def test_missing_property_checker_does_not_replace_an_installed_version(self):
        self.legacy()
        before = installer.files(self.target)
        helper = self.src / "test-review/scripts/property_review.py"
        helper.rename(self.src.parent / "missing-check.py")
        with self.assertRaises(ValueError):
            self.cli("--apply")
        self.assertEqual(installer.files(self.target), before)

    def test_incomplete_kit_cannot_replace_old_files(self):
        self.legacy()
        before = installer.files(self.target)
        original = self.src / "integration-tests/references/backend.md"
        original.rename(self.src.parent / "missing.md")
        with self.assertRaises(ValueError):
            self.cli("--apply")
        self.assertEqual(installer.files(self.target), before)

    @unittest.skipIf(sys.platform == "win32", "symlink permissions")
    def test_symlink_cannot_replace_external_files(self):
        self.legacy()
        (self.target / "qa-apply").symlink_to(self.target / "other", target_is_directory=True)
        with self.assertRaises(ValueError):
            self.cli("--apply")
        self.assertEqual((self.target / "other/SKILL.md").read_bytes(), b"old")

    def test_rollback_after_partial_install(self):
        self.legacy()
        before = installer.files(self.target)
        rename = Path.rename

        def fail_on_second(src, dest):
            if src.parent.name == "new" and src.name == "integration-tests":
                raise OSError("interrupted install")
            return rename(src, dest)

        with patch.object(Path, "rename", fail_on_second), self.assertRaises(OSError):
            self.cli("--apply")
        self.assertEqual(installer.files(self.target), before)


if __name__ == "__main__":
    unittest.main()
