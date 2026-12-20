from agent import db
from agent.errors import Conflict
from agent.states import transition_task
from tests.helpers import AgentTestCase


class StatesTest(AgentTestCase):
    def test_allowed_transition_writes_event(self) -> None:
        task = transition_task(self.store, self.new_task(), "planning", "тест")
        self.assertEqual(task.status, "planning")
        status_events = db.list_events_by_type(self.store, task.id, "status")
        self.assertEqual(
            status_events[-1].data, {"old": "queued", "new": "planning", "reason": "тест"}
        )

    def test_forbidden_transition(self) -> None:
        with self.assertRaises(Conflict):
            transition_task(self.store, self.new_task(), "done", "тест")
