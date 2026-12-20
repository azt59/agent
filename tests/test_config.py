import unittest
from pathlib import Path

from agent.config import TaskSettings, config_from_env, merge_task_settings
from agent.errors import ConfigError, ValidationError


class ConfigTest(unittest.TestCase):
    def test_defaults_and_types(self) -> None:
        config = config_from_env(
            {
                "AGENT_DATA_DIR": "/tmp/x",
                "AGENT_PORT": "9000",
                "LLM_JSON_MODE": "true",
                "LLM_EXTRA": '{"temperature": 0}',
                "AGENT_TASK_MAX_STEPS": "5",
            }
        )
        self.assertEqual(config.data_dir, Path("/tmp/x"))
        self.assertEqual(config.port, 9000)
        self.assertTrue(config.llm_json_mode)
        self.assertEqual(config.llm_extra, {"temperature": 0})
        self.assertEqual(config.task_defaults.max_steps, 5)
        self.assertEqual(config.db_path, Path("/tmp/x/agent.db"))

    def test_unknown_variable_fails_at_start(self) -> None:
        with self.assertRaises(ConfigError):
            config_from_env({"AGENT_PROT": "1"})

    def test_bad_value_fails_at_start(self) -> None:
        with self.assertRaises(ConfigError):
            config_from_env({"AGENT_PORT": "abc"})
        with self.assertRaises(ConfigError):
            config_from_env({"AGENT_TASK_AUTONOMY": '"wild"'})

    def test_merge_task_settings_checks_names_and_types(self) -> None:
        merged = merge_task_settings(TaskSettings(), {"max_steps": 3, "autonomy": "strict"})
        self.assertEqual((merged.max_steps, merged.autonomy), (3, "strict"))
        with self.assertRaises(ValidationError):
            merge_task_settings(TaskSettings(), {"max_stepz": 3})
        with self.assertRaises(ValidationError):
            merge_task_settings(TaskSettings(), {"max_steps": "3"})
        with self.assertRaises(ValidationError):
            merge_task_settings(TaskSettings(), {"max_steps": True})
