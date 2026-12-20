import io
import json
import os
import unittest
from contextlib import redirect_stdout
from unittest import mock

from agent import db
from agent.__main__ import main
from tests.helpers import AgentTestCase, finish_step, plan


class CliTest(AgentTestCase):
    def cli(self, *args: str) -> str:
        env = {"AGENT_DATA_DIR": str(self.data_dir), "LLM_MODEL": "m"}
        output = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(output):
            self.assertEqual(main(list(args)), 0)
        return output.getvalue()

    def test_token_commands(self) -> None:
        self.assertIn("показывается один раз", self.cli("token", "create", "телефон"))
        self.assertIn("телефон", self.cli("token", "list"))
        self.cli("token", "revoke", "1")
        self.assertIsNotNone(db.get_api_token(self.store, 1).revoked_at)

    def test_dump_and_replay(self) -> None:
        task = self.run_with([plan(finish_step(1)), {"answer": "ответ из журнала"}])
        lines = self.cli("dump", str(task.id)).strip().splitlines()
        self.assertEqual(json.loads(lines[0])["type"], "task_created")
        self.assertIn("Итог: ответ из журнала", self.cli("replay", str(task.id)))


if __name__ == "__main__":
    unittest.main()
