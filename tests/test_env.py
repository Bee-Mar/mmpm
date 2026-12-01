import json
import os
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import mock_open, patch

from faker import Faker

from mmpm.constants import paths
from mmpm.env import MMPM_DEFAULT_ENV, EnvVar, MMPMEnv, write_env_file
from mmpm.singleton import Singleton

fake = Faker()


class TestEnvVar(unittest.TestCase):
    def setUp(self):
        self.key = random.choice([key for key in MMPM_DEFAULT_ENV])
        self.default_value = MMPM_DEFAULT_ENV[self.key]

    def generate_random_value(self, value_type):
        if isinstance(value_type, Path):
            return Path("/tmp") / fake.file_path()
        elif isinstance(value_type, str):
            return fake.pystr()
        elif isinstance(value_type, bool):
            return fake.pybool()

    @patch("mmpm.env.open", new_callable=mock_open)
    def test_get_existing_variable(self, mock_file):
        random_value = self.generate_random_value(self.default_value)
        env_var = EnvVar(name=self.key, default=self.default_value)

        primitive = random_value if isinstance(random_value, bool) else str(random_value)
        mock_file.return_value.read.return_value = json.dumps({self.key: primitive})

        self.assertEqual(env_var.get(), random_value)

    def test_get_nonexistent_variable_with_default(self):
        env_var = EnvVar(name="MMPM_NONEXISTENT_VAR", default=fake.pystr())

        with patch("mmpm.env.open", mock_open(read_data="{}")):
            value = env_var.get()
            self.assertEqual(value, env_var.default)

    @patch("mmpm.env.open", new_callable=mock_open)
    def test_modified_file_detection(self, mock_file):
        env_var = EnvVar(name=self.key, default=self.default_value)
        new_value = self.generate_random_value(self.default_value)

        primitive = new_value if isinstance(new_value, bool) else str(new_value)
        mock_file.return_value.read.return_value = json.dumps({self.key: primitive})

        with patch("mmpm.env.getmtime", return_value=12345):
            self.assertEqual(env_var.get(), new_value)


class TestMMPMEnv(unittest.TestCase):
    def setUp(self):
        Singleton._instances = {}

    def test_singleton_instance(self):
        env1 = MMPMEnv()
        env2 = MMPMEnv()
        self.assertIs(env1, env2)

    def test_environment_variable_loading(self):
        env = MMPMEnv()
        self.assertIsInstance(env.MMPM_MAGICMIRROR_ROOT, EnvVar)
        self.assertIsInstance(env.MMPM_MAGICMIRROR_URI, EnvVar)
        # Test other environment variables similarly

    def test_environment_variable_update(self):
        env = MMPMEnv()
        new_uri = "http://example.com:8080"
        with patch(
            "mmpm.env.open",
            mock_open(read_data=json.dumps({"MMPM_MAGICMIRROR_URI": new_uri})),
        ):
            self.assertEqual(env.MMPM_MAGICMIRROR_URI.get(), new_uri)

    def test_environment_file_error_handling(self):
        with patch("mmpm.env.open", mock_open(read_data="{invalid_json")):
            env = MMPMEnv()
            # Test default values are used in case of JSON error
            self.assertEqual(
                env.MMPM_MAGICMIRROR_ROOT.get(),
                MMPM_DEFAULT_ENV["MMPM_MAGICMIRROR_ROOT"],
            )


class TestMMPMEnvGet(unittest.TestCase):
    """Tests for MMPMEnv.get() method (lines 141-146)."""

    def setUp(self):
        from mmpm.singleton import Singleton

        Singleton._instances = {}

    def test_get_returns_dict(self):
        """MMPMEnv.get() reads the env file and returns a dict (lines 141-146)."""
        env = MMPMEnv()
        result = env.get()
        self.assertIsInstance(result, dict)

    def test_get_contains_expected_keys(self):
        """MMPMEnv.get() should return a dict with the MMPM env keys."""
        env = MMPMEnv()
        result = env.get()
        self.assertIn("MMPM_MAGICMIRROR_URI", result)

    def test_get_reads_from_file(self):
        """MMPMEnv.get() reads from the MMPM_ENV_FILE."""
        env = MMPMEnv()
        fake_env = {"MMPM_MAGICMIRROR_URI": "http://fake:9999"}

        with patch("mmpm.env.open", mock_open(read_data=json.dumps(fake_env))):
            result = env.get()
            self.assertEqual(result["MMPM_MAGICMIRROR_URI"], "http://fake:9999")


class TestEnvFileWrites(unittest.TestCase):
    """MMPMEnv() runs in every MMPM process at startup, so it must never leave a partly written env file behind."""

    def setUp(self):
        Singleton._instances = {}
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.env_file = Path(tmp_dir.name) / "mmpm-env.json"
        patcher = patch.object(paths, "MMPM_ENV_FILE", self.env_file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def complete_env(self, **overrides) -> dict:
        env = {key: str(value) if isinstance(value, Path) else value for key, value in MMPM_DEFAULT_ENV.items()}
        env.update(overrides)
        return env

    def other_files(self) -> list:
        return [path.name for path in self.env_file.parent.iterdir() if path != self.env_file]

    def test_unchanged_file_is_not_rewritten(self):
        self.env_file.write_text(json.dumps(self.complete_env(MMPM_MAGICMIRROR_PM2_PROCESS_NAME="mm"), indent=2), encoding="utf-8")
        os.utime(self.env_file, ns=(0, 0))  # any write moves the mtime away from the epoch
        contents = self.env_file.read_text(encoding="utf-8")

        MMPMEnv()

        self.assertEqual(self.env_file.stat().st_mtime_ns, 0)
        self.assertEqual(self.env_file.read_text(encoding="utf-8"), contents)

    def test_missing_keys_are_added_and_values_kept(self):
        self.env_file.write_text(json.dumps({"MMPM_MAGICMIRROR_PM2_PROCESS_NAME": "mm"}), encoding="utf-8")

        MMPMEnv()

        written = json.loads(self.env_file.read_text(encoding="utf-8"))
        self.assertEqual(written, self.complete_env(MMPM_MAGICMIRROR_PM2_PROCESS_NAME="mm"))
        self.assertEqual(self.other_files(), [])

    def test_write_env_file_renames_a_new_file_into_place(self):
        self.env_file.write_text("{}", encoding="utf-8")
        inode = self.env_file.stat().st_ino

        write_env_file('{"MMPM_LOG_LEVEL": "DEBUG"}')

        self.assertEqual(self.env_file.read_text(encoding="utf-8"), '{"MMPM_LOG_LEVEL": "DEBUG"}')
        self.assertNotEqual(self.env_file.stat().st_ino, inode)
        self.assertEqual(self.other_files(), [])

    def test_write_env_file_writes_in_place_when_the_file_cant_be_replaced(self):
        self.env_file.write_text("{}", encoding="utf-8")
        inode = self.env_file.stat().st_ino

        with patch("mmpm.env.os.replace", side_effect=OSError(16, "Device or resource busy")):
            write_env_file('{"MMPM_LOG_LEVEL": "DEBUG"}')

        self.assertEqual(self.env_file.read_text(encoding="utf-8"), '{"MMPM_LOG_LEVEL": "DEBUG"}')
        self.assertEqual(self.env_file.stat().st_ino, inode)
        self.assertEqual(self.other_files(), [])


if __name__ == "__main__":
    unittest.main()
