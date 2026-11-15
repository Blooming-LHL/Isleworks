"""Default selection and legacy configuration compatibility tests."""

import tempfile
import unittest

from isleworks.domain import ScenarioConfig
from isleworks.runner import Runner
from isleworks.storage import ArchiveError, Store


class DefaultConfigTests(unittest.TestCase):
    def test_constructor_is_the_current_v03_default(self):
        config = ScenarioConfig()
        self.assertEqual(config.rules_version, "0.3.0")
        self.assertEqual(config.initial_fish_units, 1000)
        self.assertEqual(config.fishing_abundance_percent, 80)
        self.assertTrue(config.credit_enabled)
        self.assertEqual(ScenarioConfig().to_dict(), config.to_dict())
        self.assertEqual(ScenarioConfig.v02().rules_version, "0.2.0")

    def test_v02_factory_retains_executable_defaults_and_overrides(self):
        config = ScenarioConfig.v02()
        self.assertEqual(config.rules_version, "0.2.0")
        self.assertEqual(config.initial_fish_units, 1000)
        self.assertEqual(config.fishing_abundance_percent, 80)
        self.assertTrue(config.credit_enabled)
        self.assertEqual(ScenarioConfig.v02(days=1).days, 1)
        self.assertEqual(ScenarioConfig.v02(days=1).rules_version, "0.2.0")

    def test_from_dict_explicit_legacy_version_preserves_archive_hash(self):
        legacy = ScenarioConfig.v01()
        restored = ScenarioConfig.from_dict(legacy.to_dict())
        self.assertEqual(restored.to_dict(), legacy.to_dict())
        self.assertEqual(restored.config_hash, legacy.config_hash)

    def test_runner_create_rejects_legacy_config_but_uses_fresh_v03_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp + "/runs.sqlite3")
            legacy = ScenarioConfig.v01()
            store.register_config(legacy)
            runner = Runner(store)

            fresh_run = runner.create(review_enabled=False)
            self.assertEqual(store.run(fresh_run)["config"]["rules_version"], "0.3.0")

            with self.assertRaises(ArchiveError):
                runner.create(store.adopted_config(), review_enabled=False)


if __name__ == "__main__":
    unittest.main()
