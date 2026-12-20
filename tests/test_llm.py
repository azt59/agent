"""OpenAI-совместимый адаптер против локального фейкового сервера."""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from agent.errors import LLMOutputError, LLMRequestError, LLMTransientError
from agent.llm import OpenAICompatibleLLM


class FakeProvider(BaseHTTPRequestHandler):
    responses: list[tuple[int, dict]] = []
    received: list[dict] = []

    def do_POST(self) -> None:  # noqa: N802 - имя задаёт http.server
        length = int(self.headers["Content-Length"])
        body = json.loads(self.rfile.read(length))
        FakeProvider.received.append({"body": body, "auth": self.headers["Authorization"]})
        status, payload = FakeProvider.responses.pop(0)
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: object) -> None:
        pass


def ok_payload(text: str, finish_reason: str = "stop") -> dict:
    return {
        "model": "m-1",
        "choices": [{"message": {"content": text}, "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3},
    }


class OpenAIAdapterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeProvider)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        FakeProvider.received.clear()
        self.llm = OpenAICompatibleLLM(
            self.base_url, "secret", "m", json_mode=True, extra={"temperature": 0}
        )

    def complete(self, status: int, payload: dict) -> object:
        FakeProvider.responses = [(status, payload)]
        return self.llm.complete([{"role": "user", "content": "hi"}], json_mode=True)

    def test_success(self) -> None:
        completion = self.complete(200, ok_payload('{"answer": "ok"}'))
        self.assertEqual(completion.text, '{"answer": "ok"}')
        self.assertEqual((completion.input_tokens, completion.output_tokens), (7, 3))
        sent = FakeProvider.received[0]
        self.assertEqual(sent["auth"], "Bearer secret")
        self.assertEqual(sent["body"]["response_format"], {"type": "json_object"})
        self.assertEqual(sent["body"]["temperature"], 0)

    def test_error_mapping(self) -> None:
        cases = [
            (429, {"error": "rate"}, LLMTransientError),
            (503, {"error": "down"}, LLMTransientError),
            (401, {"error": "key"}, LLMRequestError),
            (200, ok_payload(""), LLMOutputError),
            (200, ok_payload("обрезано", "length"), LLMOutputError),
            (200, {"unexpected": True}, LLMOutputError),
        ]
        for status, payload, error in cases:
            with self.subTest(status=status, error=error.__name__), self.assertRaises(error):
                self.complete(status, payload)

    def test_describe_request_has_no_key(self) -> None:
        described = self.llm.describe_request([], json_mode=True)
        self.assertNotIn("secret", json.dumps(described))

    def test_network_error_is_transient(self) -> None:
        broken = OpenAICompatibleLLM("http://127.0.0.1:1/v1", "k", "m", timeout=2)
        with self.assertRaises(LLMTransientError):
            broken.complete([{"role": "user", "content": "hi"}])
