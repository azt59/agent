import tempfile
import unittest
from pathlib import Path

from agent import db
from agent.errors import NotFound, ValidationError
from agent.models import Chat, Message, Project, Task
from agent.util import now


class DatabaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = db.open_database(Path(self.tmp.name) / "agent.db")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def make_chat(self) -> Chat:
        project = db.create_project(self.store, Project(id=None, name="p", created_at=now()))
        return db.create_chat(
            self.store, Chat(id=None, project_id=project.id, title="c", created_at=now())
        )

    def test_default_project_exists(self) -> None:
        self.assertEqual(db.get_project(self.store, 1).name, "default")

    def test_migrations_are_applied_once(self) -> None:
        self.assertEqual(db.migrate(self.store), [])

    def test_json_and_bool_fields_round_trip(self) -> None:
        stamp = now()
        task = db.create_task(
            self.store,
            Task(
                id=None,
                project_id=1,
                goal="g",
                config={"a": [1, "б"]},
                pins=["step:1"],
                created_at=stamp,
                updated_at=stamp,
            ),
        )
        task = db.update_task(self.store, task.id, cancel_requested=True)
        self.assertEqual(task.config, {"a": [1, "б"]})
        self.assertEqual(task.pins, ["step:1"])
        self.assertIs(task.cancel_requested, True)

    def test_unknown_field_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            db.update_project(self.store, 1, nam="x")

    def test_not_found(self) -> None:
        with self.assertRaises(NotFound):
            db.get_chat(self.store, 999)

    def test_cascade_delete(self) -> None:
        chat = self.make_chat()
        stamp = now()
        task = db.create_task(
            self.store,
            Task(
                id=None,
                project_id=chat.project_id,
                chat_id=chat.id,
                goal="g",
                created_at=stamp,
                updated_at=stamp,
            ),
        )
        db.create_message(
            self.store,
            Message(
                id=None,
                chat_id=chat.id,
                role="user",
                text="t",
                task_id=task.id,
                created_at=stamp,
            ),
        )
        db.delete_project(self.store, chat.project_id)
        with self.assertRaises(NotFound):
            db.get_task(self.store, task.id)
        self.assertEqual(db.list_messages(self.store, chat.id), [])

    def test_transaction_rolls_back(self) -> None:
        with self.assertRaises(RuntimeError), self.store.transaction():
            db.update_project(self.store, 1, name="changed")
            raise RuntimeError("стоп")
        self.assertEqual(db.get_project(self.store, 1).name, "default")

    def test_archived_hidden_from_lists(self) -> None:
        chat = self.make_chat()
        db.update_chat(self.store, chat.id, archived_at=now())
        self.assertEqual(db.list_chats(self.store, chat.project_id), [])
        self.assertEqual(len(db.list_chats(self.store, chat.project_id, include_archived=True)), 1)
