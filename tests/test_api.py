"""HTTP API поверх настоящего сервера на случайном порту."""

import json
import threading
import urllib.error
import urllib.request
from dataclasses import replace

from agent import auth, db
from agent.api import AgentServer, App
from agent.runner import run_task
from tests.helpers import AgentTestCase, finish_step, plan


class ApiTest(AgentTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.config = replace(self.config, port=0)
        app = App(store=self.store, config=self.config, wake=self.wake, busy_count=lambda: 0)
        self.server = AgentServer(app)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        _, self.token = auth.create_token(self.store, "тест")

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def call(
        self, method: str, path: str, body: dict | None = None, token: str | None = None
    ) -> tuple[int, dict, dict]:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        request.add_header("Authorization", f"Bearer {self.token if token is None else token}")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read()), dict(response.headers)
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read()), dict(error.headers)

    def test_health_and_page_are_public(self) -> None:
        status, payload, _ = self.call("GET", "/health", token="")
        self.assertEqual((status, payload["ok"]), (200, True))
        with urllib.request.urlopen(self.base + "/") as response:
            self.assertIn("text/html", response.headers["Content-Type"])

    def test_auth_required(self) -> None:
        status, payload, _ = self.call("GET", "/projects", token="")
        self.assertEqual(status, 401)
        self.assertEqual(
            payload,
            {
                "ok": False,
                "error": {"code": "unauthorized", "message": payload["error"]["message"]},
            },
        )
        status, _, _ = self.call("GET", "/projects", token="wrong")
        self.assertEqual(status, 401)

    def test_login_sets_cookie_and_limits_failures(self) -> None:
        status, _, headers = self.call("POST", "/login", {"token": self.token}, token="")
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        for _ in range(5):
            self.call("POST", "/login", {"token": "нет"}, token="")
        status, payload, _ = self.call("POST", "/login", {"token": self.token}, token="")
        self.assertEqual((status, payload["error"]["code"]), (429, "too_many_attempts"))

    def test_project_chat_message_flow(self) -> None:
        status, payload, _ = self.call(
            "POST", "/projects", {"name": "Дом", "instructions": "кратко"}
        )
        self.assertEqual(status, 201)
        project_id = payload["data"]["id"]
        _, payload, _ = self.call("POST", f"/projects/{project_id}/chats", {"title": "Покупки"})
        chat_id = payload["data"]["id"]
        status, payload, _ = self.call("POST", f"/chats/{chat_id}/messages", {"text": "Привет"})
        self.assertEqual(status, 201)
        task_id = payload["data"]["task_id"]
        self.assertEqual(self.woken, [task_id])
        status, payload, _ = self.call("POST", f"/chats/{chat_id}/messages", {"text": "Ещё"})
        self.assertEqual(status, 409)
        run_task(self.make_run([plan(finish_step(1)), {"answer": "Здравствуйте"}]), task_id)
        _, payload, _ = self.call("GET", f"/chats/{chat_id}")
        texts = [(m["role"], m["text"]) for m in payload["data"]["messages"]]
        self.assertEqual(texts, [("user", "Привет"), ("agent", "Здравствуйте")])
        _, payload, _ = self.call("GET", f"/tasks/{task_id}/events")
        self.assertEqual(payload["data"][0]["type"], "task_created")
        request_event = next(e for e in payload["data"] if e["type"] == "llm_request")
        self.assertNotIn("messages", request_event["data"])
        _, full, _ = self.call("GET", f"/events/{request_event['id']}")
        self.assertIn("messages", full["data"]["data"])
        _, summary, _ = self.call("GET", f"/tasks/{task_id}/summary")
        self.assertIn("Итог: Здравствуйте", summary["data"]["text"])

    def test_validation_errors(self) -> None:
        status, payload, _ = self.call("POST", "/projects", {"nam": "x"})
        self.assertEqual((status, payload["error"]["code"]), (400, "invalid"))
        status, _, _ = self.call("POST", "/projects", {"name": 5})
        self.assertEqual(status, 400)
        status, _, _ = self.call("POST", "/projects", {"name": "x", "config": {"max_stepz": 1}})
        self.assertEqual(status, 400)
        status, _, _ = self.call("GET", "/nowhere")
        self.assertEqual(status, 404)

    def test_delete_with_active_task_conflicts(self) -> None:
        _, payload, _ = self.call("POST", "/projects", {"name": "П"})
        project_id = payload["data"]["id"]
        _, payload, _ = self.call("POST", f"/projects/{project_id}/chats", {})
        chat_id = payload["data"]["id"]
        self.call("POST", f"/chats/{chat_id}/messages", {"text": "задача"})
        status, payload, _ = self.call("DELETE", f"/chats/{chat_id}")
        self.assertEqual(status, 409)
        status, _, _ = self.call("DELETE", f"/chats/{chat_id}?cancel=true")
        self.assertEqual(status, 200)
        self.assertIsNotNone(db.get_chat(self.store, chat_id).archived_at)
        status, _, _ = self.call("POST", f"/chats/{chat_id}/restore")
        self.assertIsNone(db.get_chat(self.store, chat_id).archived_at)
        status, _, _ = self.call("DELETE", f"/projects/{project_id}?hard=true")
        self.assertEqual(status, 200)
        status, _, _ = self.call("GET", f"/chats/{chat_id}")
        self.assertEqual(status, 404)

    def test_tokens(self) -> None:
        status, payload, _ = self.call("POST", "/tokens", {"name": "ноутбук"})
        self.assertEqual(status, 201)
        new_token, token_id = payload["data"]["token"], payload["data"]["id"]
        self.assertNotIn("token_hash", payload["data"])
        self.assertEqual(self.call("GET", "/projects", token=new_token)[0], 200)
        self.call("DELETE", f"/tokens/{token_id}")
        self.assertEqual(self.call("GET", "/projects", token=new_token)[0], 401)

    def test_stream_ends_for_finished_task(self) -> None:
        _, payload, _ = self.call("POST", "/tasks", {"goal": "привет"})
        task_id = payload["data"]["id"]
        run_task(self.make_run([plan(finish_step(1)), {"answer": "ок"}]), task_id)
        request = urllib.request.Request(f"{self.base}/tasks/{task_id}/stream")
        request.add_header("Authorization", f"Bearer {self.token}")
        with urllib.request.urlopen(request, timeout=5) as response:
            text = response.read().decode()
        self.assertIn("event: task_created", text)
        self.assertTrue(text.rstrip().endswith("data: {}"))

    def test_context_preview_and_meta(self) -> None:
        _, payload, _ = self.call("POST", "/tasks", {"goal": "привет"})
        status, preview, _ = self.call("GET", f"/tasks/{payload['data']['id']}/context")
        self.assertEqual(status, 200)
        self.assertEqual(preview["data"]["purpose"], "plan")
        _, meta, _ = self.call("GET", "/meta/event-types")
        self.assertEqual(meta["data"]["llm_request"]["sign"], "→ LLM")
