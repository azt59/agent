from agent import db
from agent.errors import Conflict
from agent.events import EventType
from agent.states import transition_task
from tests.helpers import AgentTestCase, finish_step, plan


class StatesTest(AgentTestCase):
    def test_transition_writes_one_meaningful_event(self) -> None:
        task = transition_task(
            self.store, self.new_task(), "planning", EventType.TASK_PAUSED, {"reason": "тест"}
        )
        self.assertEqual(task.status, "planning")
        event = db.list_events(self.store, task.id)[-1]
        self.assertEqual(event.type, "task_paused")
        self.assertEqual(event.data, {"reason": "тест", "status": "planning"})

    def test_transition_without_event(self) -> None:
        task = self.new_task()
        before = len(db.list_events(self.store, task.id))
        transition_task(self.store, task, "planning", None, {})
        self.assertEqual(len(db.list_events(self.store, task.id)), before)

    def test_forbidden_transition(self) -> None:
        with self.assertRaises(Conflict):
            transition_task(self.store, self.new_task(), "done", None, {})

    def test_simple_task_log_has_no_duplicates(self) -> None:
        task = self.run_with([plan(finish_step(1)), {"answer": "ок"}])
        self.assertEqual(
            self.event_types(task.id),
            [
                "task_created",
                "llm_request",
                "llm_response",
                "plan_created",
                "step_started",
                "llm_request",
                "llm_response",
                "step_finished",
                "task_finished",
            ],
        )
