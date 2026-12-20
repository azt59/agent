from agent import db
from agent.errors import ToolError
from agent.runtime import project_workdir, task_settings
from agent.tools import (
    ListDir,
    Note,
    Pin,
    ReadFile,
    Recall,
    ToolContext,
    WriteFile,
    safe_path,
    validate_args,
)
from tests.helpers import AgentTestCase


class ToolsTest(AgentTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.task = self.new_task(pin_limit=1)
        self.workdir = project_workdir(self.config, 1)

    def context(self) -> ToolContext:
        task = db.get_task(self.store, self.task.id)
        return ToolContext(self.store, task, self.workdir, task_settings(task))

    def test_safe_path(self) -> None:
        self.assertEqual(safe_path(self.workdir, "a/b.txt"), self.workdir.resolve() / "a/b.txt")
        for bad in ("../x", "/etc/passwd", "a/../../x"):
            with self.subTest(bad), self.assertRaises(ToolError):
                safe_path(self.workdir, bad)

    def test_files(self) -> None:
        WriteFile().run({"path": "d/a.txt", "content": "1\n2\n3"}, self.context())
        self.assertEqual(
            ReadFile().run({"path": "d/a.txt", "start_line": 2}, self.context()), "2\n3"
        )
        self.assertIn("d/", ListDir().run({}, self.context()))
        with self.assertRaises(ToolError):
            ReadFile().run({"path": "nope.txt"}, self.context())

    def test_validate_args(self) -> None:
        tool = ReadFile()
        self.assertEqual(validate_args(tool, {"path": "a"}), "")
        self.assertIn("неизвестные", validate_args(tool, {"path": "a", "x": 1}))
        self.assertIn("обязательного", validate_args(tool, {}))
        self.assertIn("int", validate_args(tool, {"path": "a", "start_line": "1"}))
        self.assertEqual(validate_args(tool, {"path": "{{step.1.output}}"}, True), "")

    def test_notes_and_recall(self) -> None:
        Note().run({"text": "API отдаёт XML"}, self.context())
        Note().run({"text": "общий факт", "scope": "project"}, self.context())
        self.assertEqual(db.get_task(self.store, self.task.id).notes, "API отдаёт XML")
        self.assertEqual(db.get_project(self.store, 1).notes, "общий факт")
        (self.workdir / "x.txt").write_text("тут XML", encoding="utf-8")
        found = Recall().run({"query": "xml"}, self.context())
        self.assertIn("note:*", found)
        self.assertIn("file:x.txt", found)

    def test_pin_limit(self) -> None:
        Pin().run({"id": "step:1"}, self.context())
        with self.assertRaises(ToolError):
            Pin().run({"id": "step:2"}, self.context())
