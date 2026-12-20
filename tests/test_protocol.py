import unittest

from agent.errors import LLMOutputError
from agent.protocol import extract_json, parse_control, parse_plan, parse_step_reply
from agent.tools import build_tools
from tests.helpers import finish_step, plan, step


class ProtocolTest(unittest.TestCase):
    tools = build_tools()

    def test_extract_json_from_fence(self) -> None:
        self.assertEqual(extract_json('Вот:\n```json\n{"a": 1}\n```'), {"a": 1})

    def test_extract_json_errors(self) -> None:
        for text in ("без json", "{сломано}", "[1, 2]"):
            with self.assertRaises(LLMOutputError):
                extract_json(text)

    def test_plan_ok(self) -> None:
        parsed = parse_plan(
            plan(step(1, "tool", tool="http_get", args={"url": "https://x"}), finish_step(2, [1])),
            self.tools,
            1,
        )
        self.assertEqual(parsed.steps[1].uses, ["step:1"])

    def test_plan_errors(self) -> None:
        cases = {
            "нумеруются": plan(finish_step(2)),
            "description": plan({"n": 1, "title": "t", "kind": "finish"}),
            "kind": plan(step(1, "magic")),
            "instruction": plan(step(1, "llm")),
            "аргумент": plan(step(1, "tool", tool="http_get", args={})),
            "uses": plan(step(1, "finish", uses=["bad"])),
            "пуст": plan(),
        }
        for expected, data in cases.items():
            with self.subTest(expected), self.assertRaisesRegex(LLMOutputError, expected):
                parse_plan(data, self.tools, 1)

    def test_long_description_rejected(self) -> None:
        data = plan(step(1, "finish", description="x" * 301))
        with self.assertRaises(LLMOutputError):
            parse_plan(data, self.tools, 1)

    def test_control_requires_reason(self) -> None:
        with self.assertRaisesRegex(LLMOutputError, "reason"):
            parse_control({"action": "replan"}, self.tools, 5)
        control = parse_control(
            {"action": "skip_steps", "reason": "r", "steps": [3]}, self.tools, 5
        )
        self.assertEqual(control.skip, [3])

    def test_step_reply(self) -> None:
        reply = parse_step_reply({"result": {"x": 1}, "outcome": "o"}, self.tools, 3)
        self.assertEqual(reply.result, '{"x": 1}')
        need = parse_step_reply({"need_context": [1, "file:a.txt"]}, self.tools, 3)
        self.assertEqual(need.need_context, ["step:1", "file:a.txt"])
