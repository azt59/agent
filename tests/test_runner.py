"""Цикл раннера с фейковой моделью: переходы, ошибки, лимиты, control, восстановление."""

from agent import db, services
from agent.errors import LLMTransientError
from agent.events import EventType
from agent.runner import make_plan, run_task
from agent.runtime import project_workdir
from agent.states import transition_step, transition_task
from agent.worker import recover_interrupted
from tests.helpers import AgentTestCase, finish_step, plan, step


class SimpleFlowTest(AgentTestCase):
    def test_single_finish_step(self) -> None:
        task = self.run_with([plan(finish_step(1)), {"answer": "Привет!"}])
        self.assertEqual(task.status, "done")
        self.assertEqual(task.result, "Привет!")
        types = self.event_types(task.id)
        self.assertEqual(types[0], "task_created")
        self.assertIn("plan_created", types)
        self.assertEqual(types[-1], "task_finished")

    def test_tool_llm_finish(self) -> None:
        workdir = project_workdir(self.config, 1)
        (workdir / "prices.txt").write_text("молоко 90\nхлеб 50", encoding="utf-8")
        replies = [
            plan(
                step(1, "tool", tool="read_file", args={"path": "prices.txt"}),
                step(2, "llm", instruction="Посчитай сумму", uses=[1]),
                finish_step(3, ["step:2"]),
            ),
            {"result": "140", "outcome": "Сумма 140", "note": "цены в рублях"},
            {"answer": "Итого 140 рублей"},
        ]
        task = self.run_with(replies)
        self.assertEqual(task.status, "done")
        self.assertEqual(task.result, "Итого 140 рублей")
        self.assertEqual(task.notes, "цены в рублях")
        steps = self.steps(task.id)
        self.assertEqual([s.status for s in steps], ["done", "done", "done"])
        self.assertIn("молоко 90", steps[0].output)
        self.assertEqual(steps[1].outcome, "Сумма 140")
        step_prompt = self.llm.requests[1][1]["content"]
        self.assertIn('<data id="step:1" source="read_file">', step_prompt)
        self.assertIn("Посчитай сумму", step_prompt)

    def test_placeholder_substitution(self) -> None:
        workdir = project_workdir(self.config, 1)
        (workdir / "name.txt").write_text("out.txt", encoding="utf-8")
        replies = [
            plan(
                step(1, "tool", tool="read_file", args={"path": "name.txt"}),
                step(
                    2, "tool", tool="write_file", args={"path": "{{step.1.output}}", "content": "x"}
                ),
                finish_step(3),
            ),
            {"answer": "готово"},
        ]
        task = self.run_with(replies)
        self.assertEqual(task.status, "done")
        self.assertTrue((workdir / "out.txt").exists())

    def test_plan_without_finish_ends_with_last_output(self) -> None:
        (project_workdir(self.config, 1) / "a.txt").write_text("данные", encoding="utf-8")
        task = self.run_with([plan(step(1, "tool", tool="read_file", args={"path": "a.txt"}))])
        self.assertEqual(task.status, "done")
        self.assertEqual(task.result, "данные")


class ModelErrorsTest(AgentTestCase):
    def test_invalid_json_is_retried_once(self) -> None:
        task = self.run_with(["это не json", plan(finish_step(1)), {"answer": "ок"}])
        self.assertEqual(task.status, "done")
        retry_prompt = self.llm.requests[1][-1]["content"]
        self.assertIn("не прошёл проверку", retry_prompt)

    def test_plan_fails_after_two_bad_answers(self) -> None:
        task = self.run_with(["плохо", "снова плохо"])
        self.assertEqual(task.status, "failed")
        self.assertIn("не удалось составить план", task.error)

    def test_plan_with_unknown_tool_is_rejected(self) -> None:
        bad = plan(step(1, "tool", tool="nope", args={}))
        task = self.run_with([bad, plan(finish_step(1)), {"answer": "ок"}])
        self.assertEqual(task.status, "done")
        self.assertIn("неизвестный инструмент", self.llm.requests[1][-1]["content"])

    def test_transient_errors_are_retried_with_backoff(self) -> None:
        replies = [LLMTransientError("429"), LLMTransientError("503"), plan(finish_step(1))]
        task = self.run_with([*replies, {"answer": "ок"}])
        self.assertEqual(task.status, "done")
        self.assertEqual(self.sleeps, [1, 4])
        self.assertEqual(self.event_types(task.id).count("llm_error"), 2)

    def test_tokens_are_counted(self) -> None:
        task = self.run_with([plan(finish_step(1)), {"answer": "ок"}])
        self.assertEqual(task.tokens_used, 30)


class StepFailureTest(AgentTestCase):
    def test_idempotent_tool_retried_then_replanned(self) -> None:
        replies = [
            plan(step(1, "tool", tool="read_file", args={"path": "missing.txt"}), finish_step(2)),
            plan(finish_step(3)),
            {"answer": "файла нет"},
        ]
        task = self.run_with(replies)
        self.assertEqual(task.status, "done")
        self.assertEqual(task.replans, 1)
        steps = {s.n: s for s in self.steps(task.id)}
        self.assertEqual(steps[1].status, "failed")
        self.assertEqual(steps[1].attempts, 2)
        self.assertEqual(steps[2].status, "skipped")
        self.assertEqual(steps[3].status, "done")
        replan_prompt = self.llm.requests[1][1]["content"]
        self.assertIn("missing.txt", replan_prompt)
        self.assertIn("начиная с 3", replan_prompt)

    def test_replan_limit_fails_task(self) -> None:
        bad = step(1, "tool", tool="read_file", args={"path": "missing.txt"})
        task = self.new_task(max_replans=0)
        task = self.run_with([plan(bad, finish_step(2))], task)
        self.assertEqual(task.status, "failed")
        self.assertIn("не удался", task.error)


class UserInteractionTest(AgentTestCase):
    def test_ask_user_waits_and_resumes(self) -> None:
        run = self.make_run(
            [
                plan(step(1, "ask_user", instruction="Какой город?"), finish_step(2, [1])),
                {"answer": "Погода в Перми"},
            ]
        )
        task = run_task(run, self.new_task().id)
        self.assertEqual(task.status, "waiting_user")
        self.assertEqual(task.pending["kind"], "question")
        self.assertEqual(task.pending["text"], "Какой город?")
        task = services.reply_task(self.store, self.wake, task.id, "Пермь", None)
        self.assertEqual(task.status, "queued")
        task = run_task(run, task.id)
        self.assertEqual(task.status, "done")
        self.assertEqual(self.steps(task.id)[0].output, "Пермь")
        self.assertIn("Пермь", self.llm.requests[-1][1]["content"])

    def test_dangerous_tool_needs_approval(self) -> None:
        run = self.make_run(
            [
                plan(
                    step(1, "tool", tool="run_shell", args={"command": "echo hi"}),
                    finish_step(2),
                ),
                {"answer": "сделано"},
            ]
        )
        task = run_task(run, self.new_task().id)
        self.assertEqual(task.status, "waiting_user")
        self.assertEqual(task.pending["kind"], "approval")
        task = services.reply_task(self.store, self.wake, task.id, "", True)
        task = run_task(run, task.id)
        self.assertEqual(task.status, "done")
        shell_step = self.steps(task.id)[0]
        self.assertIn("hi", shell_step.output)
        self.assertEqual(shell_step.attempts, 1)

    def test_rejected_tool_leads_to_replan(self) -> None:
        run = self.make_run(
            [
                plan(
                    step(1, "tool", tool="run_shell", args={"command": "rm -rf x"}), finish_step(2)
                ),
                plan(finish_step(3)),
                {"answer": "не стал удалять"},
            ]
        )
        task = run_task(run, self.new_task().id)
        task = services.reply_task(self.store, self.wake, task.id, "нельзя", False)
        task = run_task(run, task.id)
        self.assertEqual(task.status, "done")
        self.assertEqual(self.steps(task.id)[0].status, "failed")
        self.assertEqual(self.steps(task.id)[0].attempts, 1)

    def test_cancel_waiting_task(self) -> None:
        run = self.make_run([plan(step(1, "ask_user", instruction="?"), finish_step(2))])
        task = run_task(run, self.new_task().id)
        task = services.cancel_task(self.store, task.id)
        self.assertEqual(task.status, "cancelled")

    def test_cancel_requested_stops_between_steps(self) -> None:
        task = self.new_task()
        db.update_task(self.store, task.id, cancel_requested=True)
        task = self.run_with([plan(finish_step(1))], task)
        self.assertEqual(task.status, "cancelled")


class ControlTest(AgentTestCase):
    def test_insert_steps(self) -> None:
        inserted = step(4, "llm", instruction="ещё обработка", uses=[2])
        control = {"action": "insert_steps", "reason": "нужно ещё", "after": 2, "steps": [inserted]}
        replies = [
            plan(step(1, "llm", instruction="а"), step(2, "llm", instruction="б"), finish_step(3)),
            {"result": "1"},
            {"result": "2", "control": control},
            {"result": "4"},
            {"answer": "итог"},
        ]
        task = self.run_with(replies)
        self.assertEqual(task.status, "done")
        order = [s.n for s in self.steps(task.id)]
        self.assertEqual(order, [1, 2, 4, 3])
        self.assertEqual(task.inserted_steps, 1)
        self.assertIn("control_applied", self.event_types(task.id))

    def test_skip_done_step_is_rejected(self) -> None:
        control = {"action": "skip_steps", "reason": "лишний", "steps": [1]}
        replies = [
            plan(step(1, "llm", instruction="а"), step(2, "llm", instruction="б"), finish_step(3)),
            {"result": "1"},
            {"result": "2", "control": control},
            {"answer": "итог"},
        ]
        task = self.run_with(replies)
        self.assertEqual(task.status, "done")
        self.assertIn("control_rejected", self.event_types(task.id))

    def test_finish_early(self) -> None:
        control = {"action": "finish", "reason": "уже ясно", "answer": "ответ сразу"}
        replies = [
            plan(step(1, "llm", instruction="а"), finish_step(2)),
            {"result": "x", "control": control},
        ]
        task = self.run_with(replies)
        self.assertEqual(task.status, "done")
        self.assertEqual(task.result, "ответ сразу")
        self.assertEqual(self.steps(task.id)[1].status, "pending")

    def test_strict_autonomy_asks_before_applying(self) -> None:
        control = {"action": "fail", "reason": "невозможно"}
        run = self.make_run(
            [
                plan(step(1, "llm", instruction="а"), finish_step(2)),
                {"result": "x", "control": control},
                {"answer": "итог"},
            ]
        )
        task = run_task(run, self.new_task(autonomy="strict").id)
        self.assertEqual(task.status, "waiting_user")
        self.assertEqual(task.pending["kind"], "control")
        task = services.reply_task(self.store, self.wake, task.id, "", False)
        task = run_task(run, task.id)
        self.assertEqual(task.status, "done")
        self.assertIn("control_rejected", self.event_types(task.id))

    def test_need_context_adds_uses(self) -> None:
        replies = [
            plan(step(1, "llm", instruction="а"), step(2, "llm", instruction="б"), finish_step(3)),
            {"result": "первый"},
            {"need_context": ["step:1"]},
            {"result": "второй"},
            {"answer": "итог"},
        ]
        task = self.run_with(replies)
        self.assertEqual(task.status, "done")
        self.assertEqual(self.steps(task.id)[1].uses, ["step:1"])
        self.assertIn("первый", self.llm.requests[3][1]["content"])


class LimitsAndModesTest(AgentTestCase):
    def test_max_steps(self) -> None:
        task = self.new_task(max_steps=1)
        replies = [
            plan(step(1, "llm", instruction="а"), step(2, "llm", instruction="б")),
            {"result": "1"},
        ]
        task = self.run_with(replies, task)
        self.assertEqual(task.status, "failed")
        self.assertIn("лимит шагов", task.error)

    def test_max_tokens(self) -> None:
        task = self.new_task(max_tokens=10)
        task = self.run_with([plan(step(1, "llm", instruction="а"))], task)
        self.assertEqual(task.status, "failed")
        self.assertIn("лимит токенов", task.error)

    def test_step_mode_pauses_after_each_step(self) -> None:
        run = self.make_run(
            [
                plan(step(1, "llm", instruction="а"), finish_step(2)),
                {"result": "1"},
                {"answer": "итог"},
            ]
        )
        task = run_task(run, self.new_task(step_mode=True).id)
        self.assertEqual(task.status, "paused")
        task = services.resume_task(self.store, self.wake, task.id)
        task = run_task(run, task.id)
        self.assertEqual(task.status, "done")

    def test_large_output_goes_to_file(self) -> None:
        workdir = project_workdir(self.config, 1)
        (workdir / "big.txt").write_text("x" * 9000, encoding="utf-8")
        task = self.run_with(
            [
                plan(
                    step(1, "tool", tool="read_file", args={"path": "big.txt"}), finish_step(2, [1])
                ),
                {"answer": "ок"},
            ]
        )
        self.assertTrue((workdir / f".outputs/task_{task.id}_step_1.txt").exists())
        self.assertIn("урезано", self.llm.requests[-1][1]["content"])


class RecoveryTest(AgentTestCase):
    def test_interrupted_idempotent_step_is_requeued(self) -> None:
        task = self.new_task()
        run = self.make_run([plan(step(1, "llm", instruction="а"), finish_step(2))])
        task = db.get_task(self.store, task.id)
        task = transition_task(self.store, task, "planning", None, {})
        task = make_plan(run, task)
        first = self.steps(task.id)[0]
        transition_step(self.store, first, "running", EventType.STEP_STARTED, {}, {"attempts": 1})
        self.assertEqual(recover_interrupted(run), [task.id])
        self.assertEqual(db.get_task(self.store, task.id).status, "queued")
        self.assertEqual(self.steps(task.id)[0].status, "pending")

    def test_interrupted_shell_step_asks_user(self) -> None:
        run = self.make_run([plan(step(1, "tool", tool="run_shell", args={"command": "ls"}))])
        task = transition_task(self.store, self.new_task(), "planning", None, {})
        task = make_plan(run, task)
        first = self.steps(task.id)[0]
        transition_step(self.store, first, "running", EventType.STEP_STARTED, {}, {"attempts": 1})
        recover_interrupted(run)
        task = db.get_task(self.store, task.id)
        self.assertEqual(task.status, "waiting_user")
        self.assertIn("прерван", task.pending["text"])
