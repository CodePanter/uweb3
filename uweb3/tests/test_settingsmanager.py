import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from uweb3.model import SettingsManager


class SettingsManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "config.ini"
        self.path.write_text("[main]\nx = 1\ny = 2\n", encoding="utf-8")
        self.manager = SettingsManager("config", self.root)

    def test_explicit_name(self):
        with self.assertRaises(ValueError):
            SettingsManager("", self.root)
        with self.assertRaises(NotImplementedError):
            SettingsManager.TableName()

    def test_implicit_name(self):
        class LocalSettings(SettingsManager):
            pass

        manager = LocalSettings(path=self.root)
        self.assertEqual(manager.filename, "localSettings.ini")
        self.assertTrue((self.root / manager.filename).is_file())

    def test_implicit_name_no_path(self):
        class LocalSettings(SettingsManager):
            pass

        with patch("uweb3.model.os.getcwd", return_value=str(self.root)):
            manager = LocalSettings()
        self.assertEqual(manager.file_location, str(self.root / "localSettings.ini"))

    def test_unchanged(self):
        self.assertFalse(self.manager.Read())

    def test_reload_and_removed_keys(self):
        options = self.manager.options
        self.path.write_text("[main]\nx = 3\n", encoding="utf-8")
        self.assertTrue(self.manager.Read())
        self.assertIs(self.manager.options, options)
        self.assertEqual(options, {"main": {"x": "3"}})
        self.assertFalse(self.manager.Read())

    def test_atomic_external_replacement_same_mtime(self):
        old = self.path.stat()
        new = self.root / "new.ini"
        new.write_text("[main]\nx = 3\ny = 2\n", encoding="utf-8")
        os.utime(new, ns=(old.st_atime_ns, old.st_mtime_ns))
        os.replace(new, self.path)
        self.assertTrue(self.manager.Read())
        self.assertEqual(self.manager.options["main"]["x"], "3")

    def test_parse_failure_retains_options(self):
        self.path.write_text("broken", encoding="utf-8")
        with self.assertRaises(Exception):
            self.manager.Read()
        self.assertEqual(self.manager.options["main"]["x"], "1")

    def test_create_in_empty_section_and_duplicate_empty_option(self):
        self.path.write_text("[empty]\n", encoding="utf-8")
        self.manager.Create("empty", "x", "")
        with self.assertRaises(ValueError):
            self.manager.Create("empty", "x", "another")
        self.assertEqual(self.manager.options["empty"]["x"], "")

    def test_create_update_delete(self):
        options = self.manager.options
        self.manager.Create("extra", "z", "before")
        self.manager.Update("extra", "z", "after")
        self.assertEqual(options["extra"]["z"], "after")
        self.manager.Delete("extra", "z")
        self.assertEqual(options["extra"], {})
        self.manager.Delete("extra")
        self.assertNotIn("extra", options)
        self.assertFalse(self.manager.Read())

    def test_external_changes_before_write(self):
        self.path.write_text("[main]\nx = 7\n", encoding="utf-8")
        self.manager.Update("main", "y", "new")
        self.assertEqual(self.manager.options["main"], {"x": "7", "y": "new"})

    def test_failed_replace_does_not_publish(self):
        before = self.path.read_bytes()
        with patch("uweb3.model.os.replace", side_effect=OSError("failure")):
            with self.assertRaises(OSError):
                self.manager.Update("main", "x", "new")
        self.assertEqual(self.manager.options["main"]["x"], "1")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.root.glob(".settings-*")), [])

    def test_permissions(self):
        os.chmod(self.path, 0o640)
        self.manager.Update("main", "x", "new")
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)

    def test_explicit_case_and_missing_file(self):
        manager = SettingsManager("Other.conf", self.root)
        path = self.root / "Other.conf"
        self.assertTrue(path.is_file())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(manager.options, {})

    def test_absolute_filename(self):
        manager = SettingsManager(self.path, self.root / "elsewhere")
        self.assertEqual(manager.options["main"]["x"], "1")

    def test_symlink_write(self):
        symlink = self.root / "link.ini"
        symlink.symlink_to(self.path)
        manager = SettingsManager(symlink)
        manager.Update("main", "x", "new")
        self.assertTrue(symlink.is_symlink())
        self.assertTrue(self.manager.Read())
        self.assertEqual(self.manager.options["main"]["x"], "new")

    def test_read_only_file(self):
        os.chmod(self.path, 0o400)
        manager = SettingsManager(self.path)
        self.assertEqual(manager.options["main"]["x"], "1")


if __name__ == "__main__":
    unittest.main()
