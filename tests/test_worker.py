import time

from agent import db
from agent.worker import Workers
from tests.helpers import AgentTestCase, finish_step, plan


class WorkersTest(AgentTestCase):
    def wait_for(self, task_id: int, status: str) -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if db.get_task(self.store, task_id).status == status:
                return
            time.sleep(0.02)
        self.fail(f"задача {task_id} не дошла до {status}")

    def test_signal_runs_task(self) -> None:
        workers = Workers(self.make_run([plan(finish_step(1)), {"answer": "ок"}]), 2, 0.05)
        workers.start()
        try:
            task = self.new_task()
            workers.submit(task.id)
            self.wait_for(task.id, "done")
        finally:
            workers.stop()

    def test_lost_signal_found_by_polling(self) -> None:
        workers = Workers(self.make_run([plan(finish_step(1)), {"answer": "ок"}]), 1, 0.05)
        task = self.new_task()
        workers.start()
        try:
            self.wait_for(task.id, "done")
        finally:
            workers.stop()

    def test_unexpected_error_fails_task_with_traceback(self) -> None:
        run = self.make_run([plan(finish_step(1))])
        run.llm.complete = None  # сломанная модель: TypeError при вызове
        workers = Workers(run, 1, 0.05)
        task = self.new_task()
        workers.start()
        try:
            self.wait_for(task.id, "failed")
        finally:
            workers.stop()
        errors = db.list_events_by_type(self.store, task.id, "error")
        self.assertIn("Traceback", errors[0].data["traceback"])
