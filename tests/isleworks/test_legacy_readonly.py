import tempfile
import unittest
from pathlib import Path

from isleworks.domain import DailyIntent, ScenarioConfig
from isleworks.engine import init_world, step_day
from isleworks.runner import Runner
from isleworks.storage import ArchiveError, Store


class LegacyArchiveReadOnlyTests(unittest.TestCase):
    def make_archive(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        store = Store(Path(folder.name) / "archive.sqlite3")
        config = ScenarioConfig.v01(residents=1, days=1, initial_fish_units=2000)
        run_id = store.create_run(config, init_world(config), 7, "rules", {})
        return store, config, run_id

    def test_new_legacy_run_is_rejected(self):
        store, config, _ = self.make_archive()
        with self.assertRaisesRegex(ArchiveError, "仅支持历史归档"):
            Runner(store).create(config)

    def test_historical_archive_keeps_facts_but_cannot_advance_or_replay(self):
        store, config, run_id = self.make_archive()
        store.set_status(run_id, "completed")
        runner = Runner(store)
        facts = runner.summarize(run_id)
        self.assertEqual(facts["run_id"], run_id)
        self.assertEqual(runner.metrics(run_id)["facts"]["rules_version"], "0.1.0")
        with self.assertRaisesRegex(ArchiveError, "不支持续跑"):
            runner.advance(run_id)
        with self.assertRaisesRegex(ArchiveError, "不支持重放"):
            runner.replay(run_id)
        with self.assertRaisesRegex(ArchiveError, "不支持模型复盘"):
            runner.summarize(run_id, gateway=object())

    def test_web_rejects_legacy_resume_before_starting_worker(self):
        from isleworks.interfaces.server import Manager
        store, _, run_id = self.make_archive()
        store.set_status(run_id, "paused")
        manager = Manager(store)
        with self.assertRaisesRegex(ValueError, "仅支持只读查看"):
            manager.launch(run_id)
        self.assertEqual(store.run(run_id)["status"], "paused")
        self.assertEqual(manager.jobs, {})

    def test_custom_current_scenario_is_loaded_and_legacy_rejected(self):
        import json
        from isleworks.interfaces.cli import scenario
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "scenario.json"
            path.write_text(json.dumps(ScenarioConfig(days=2).to_dict()))
            self.assertEqual(scenario(str(path)).days, 2)
            path.write_text(json.dumps(ScenarioConfig.v01().to_dict()))
            with self.assertRaisesRegex(ValueError, "仅支持历史归档"):
                scenario(str(path))

    def test_engine_does_not_execute_legacy_state(self):
        _, config, _ = self.make_archive()
        state = init_world(config)
        with self.assertRaisesRegex(ValueError, "不支持执行"):
            step_day(state, (DailyIntent("r1", 1),), config)


if __name__ == "__main__":
    unittest.main()
