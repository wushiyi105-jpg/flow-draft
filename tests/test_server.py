import http.client
import json
import re
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from urllib.parse import urlencode

from app import ai, domain, server
from app.store import Store


class ModelStub(BaseHTTPRequestHandler):
    requests: ClassVar[list] = []
    probes: ClassVar[int] = 0
    delay: ClassVar[float] = 0.0
    fail: ClassVar[bool] = False
    judge_variant: ClassVar[str] = "review"
    hold: ClassVar[threading.Event | None] = None
    entered: ClassVar[threading.Event | None] = None

    def _json(self, code, payload):
        data = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.endswith("/models"):
            type(self).probes += 1
            return self._json(200, {"data": [{"id": "synthetic"}]})
        return self._json(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        type(self).requests.append({"body": body, "auth": self.headers.get("Authorization", "")})
        if type(self).entered:
            type(self).entered.set()
        if type(self).hold:
            type(self).hold.wait(5)
        if type(self).delay:
            time.sleep(type(self).delay)
        if type(self).fail:
            return self._json(500, {"error": "synthetic failure"})
        task = json.loads(body["messages"][1]["content"]).get("task", "judge")
        initial = len(body["messages"]) == 2
        if initial:
            tool = {
                "judge": "read_checks",
                "observe": "read_validation_output",
                "explain": "read_flow",
                "generate": "read_flow",
            }.get(task, "read_flow")
            content = json.dumps(
                {"action": "tool", "tool": tool, "arguments": {}, "reason": "合成端点先读授权观察"},
                ensure_ascii=False,
            )
        else:
            results = {
                "judge": (
                    {"verdict": "ok", "reason": "非法枚举", "evidence": []}
                    if type(self).judge_variant == "invalid"
                    else {
                        "verdict": type(self).judge_variant,
                        "reason": "合成端点判断",
                        "evidence": ["合成证据"],
                    }
                ),
                "explain": {
                    "narrative": "合成解释",
                    "bottleneck": "主管审批",
                    "critical_path": ["提交退款申请"],
                    "findings": [],
                },
                "generate": {
                    "checklist": ["核对订单"],
                    "cases": [{"name": "超限", "input": "20000", "expected": "复核"}],
                },
                "observe": {
                    "status": "passed",
                    "passed": ["提交退款申请"],
                    "failed": [],
                    "notes": ["模型声称通过，但本机应重算"],
                },
            }
            content = json.dumps(
                {"action": "finish", "result": results.get(task, {"notes": []}), "reason": "合成端点完成"},
                ensure_ascii=False,
            )
        return self._json(
            200,
            {
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 7},
            },
        )

    def log_message(self, *args):
        return


class FlowDraftServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = ThreadingHTTPServer(("127.0.0.1", 0), ModelStub)
        cls.stub_thread = threading.Thread(target=cls.stub.serve_forever, daemon=True)
        cls.stub_thread.start()
        cls.stub_url = f"http://127.0.0.1:{cls.stub.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.stub.shutdown()
        cls.stub.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "app.db"
        server.STORE = Store(self.db)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.host = "127.0.0.1"
        self.port = self.httpd.server_address[1]
        ModelStub.requests = []
        ModelStub.probes = 0
        ModelStub.delay = 0.0
        ModelStub.fail = False
        ModelStub.judge_variant = "review"
        ModelStub.hold = None
        ModelStub.entered = None

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def request(self, method, path, data=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=8)
        body = None
        headers = {}
        if data is not None:
            body = urlencode(data)
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        text = response.read().decode("utf-8")
        result = (response.status, dict(response.getheaders()), text)
        conn.close()
        return result

    def location_id(self, location):
        match = re.search(r"/flow/([a-f0-9]{12})", location)
        self.assertIsNotNone(match)
        return match.group(1)

    def follow(self, headers):
        location = headers["Location"]
        status, _, text = self.request("GET", location)
        self.assertEqual(status, 200)
        return text

    def create_demo(self):
        status, headers, _ = self.request("POST", "/demo", {})
        self.assertEqual(status, 303)
        return self.location_id(headers["Location"])

    def byok_settings(self, **overrides):
        data = {
            "provider_mode": "byok",
            "base_url": self.stub_url,
            "model_name": "synthetic",
            "api_key": "sk-test-secret-9999",
            "timeout_seconds": "5",
            "max_output_tokens": "600",
            "daily_run_limit": "5",
            "note": "合成端点",
        }
        data.update(overrides)
        status, _, _ = self.request("POST", "/settings", data)
        self.assertEqual(status, 303)

    def prepare(self, flow_id, capability="judge", **data):
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/prepare/{capability}", data)
        self.assertEqual(status, 303)
        match = re.search(r"pending=([a-f0-9]{12})", headers["Location"])
        self.assertIsNotNone(match)
        return headers["Location"], match.group(1)

    def confirm(self, flow_id, pending_id):
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/pending/{pending_id}/confirm", {})
        self.assertEqual(status, 303)
        return headers

    def next_pending_id(self, headers):
        match = re.search(r"pending=([a-f0-9]{12})", headers.get("Location", ""))
        return match.group(1) if match else None

    def confirm_capability(self, flow_id, capability="judge", **data):
        _, pending_id = self.prepare(flow_id, capability, **data)
        for _ in range(ai.MAX_MODEL_STEPS):
            headers = self.confirm(flow_id, pending_id)
            next_id = self.next_pending_id(headers)
            if not next_id:
                return headers
            pending_id = next_id
        self.fail("模型工具循环超过测试预期步数")

    def model_gate(self, flow_id):
        self.confirm_capability(flow_id, "observe", output=self.flow_pass_text(flow_id))
        self.confirm_capability(flow_id, "judge")

    def flow_pass_text(self, flow_id):
        flow = server.STORE.get_flow(flow_id)
        return "\n".join(f"PASS {name}" for name in flow["result"]["order"])

    def test_dashboard_new_and_health(self):
        status, _, text = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("退款流程，先演练再发布", text)
        status, _, text = self.request("GET", "/new")
        self.assertEqual(status, 200)
        self.assertIn("节点每行格式", text)
        status, _, text = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertIn('"status": "ok"', text)
        self.assertEqual(self.request("GET", "/nope")[0], 404)

    def test_create_publish_export_and_version_snapshot(self):
        flow_id = self.create_demo()
        status, _, text = self.request("GET", f"/flow/{flow_id}")
        self.assertEqual(status, 200)
        self.assertIn("客户退款审批", text)
        self.assertIn("模型未配置，不能发布", text)
        self.byok_settings()
        self.model_gate(flow_id)
        status, _, _ = self.request("POST", f"/flow/{flow_id}/act", {"action": "publish", "confirm": "1", "note": "首发"})
        self.assertEqual(status, 303)
        self.assertEqual(len(server.STORE.list_versions(flow_id)), 1)
        gate = server.STORE.get_flow(flow_id)["result"]["publication_gate"]
        self.assertEqual(gate["provider"], "model")
        self.assertEqual(gate["verdict"], "review")
        status, _, text = self.request("GET", f"/flow/{flow_id}")
        self.assertIn("已发布", text)
        status, _, export = self.request("GET", f"/flow/{flow_id}/export")
        self.assertEqual(status, 200)
        self.assertIn('"version": 1', export)
        self.assertNotIn("sk-test", export)
        status, _, _ = self.request("POST", f"/flow/{flow_id}/act", {"action": "publish", "confirm": "1"})
        self.assertEqual(status, 303)
        self.assertEqual(len(server.STORE.list_versions(flow_id)), 1)

    def test_revise_then_publish_new_version(self):
        flow_id = self.create_demo()
        self.byok_settings(daily_run_limit="20")
        self.model_gate(flow_id)
        self.request("POST", f"/flow/{flow_id}/act", {"action": "publish", "confirm": "1"})
        payload = {
            "title": "客户退款审批",
            "goal": "新的目标",
            "owner": "客服运营",
            "refund_ceiling": "3000",
            "nodes": domain.DEFAULT_NODES,
        }
        status, _, _ = self.request("POST", f"/flow/{flow_id}/edit", payload)
        self.assertEqual(status, 303)
        flow = server.STORE.get_flow(flow_id)
        self.assertEqual(flow["result"]["revision"], 1)
        self.assertEqual(flow["result"]["version"], 1)
        status, _, _ = self.request("POST", f"/flow/{flow_id}/act", {"action": "publish", "confirm": "1"})
        self.assertEqual(status, 303)
        self.assertEqual(len(server.STORE.list_versions(flow_id)), 1)
        self.model_gate(flow_id)
        self.request("POST", f"/flow/{flow_id}/act", {"action": "publish", "confirm": "1"})
        self.assertEqual(len(server.STORE.list_versions(flow_id)), 2)

    def test_local_capability_is_draft_and_cannot_publish(self):
        flow_id = self.create_demo()
        status, _, _ = self.request("POST", f"/flow/{flow_id}/cap/judge", {})
        self.assertEqual(status, 303)
        runs = server.STORE.list_runs(flow_id)
        self.assertEqual(runs[0]["provider"], "local-draft")
        self.assertTrue(runs[0]["output"]["draft"])
        all_pass = self.flow_pass_text(flow_id)
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/act", {"action": "observe", "output": all_pass})
        self.assertEqual(status, 303)
        self.assertIn("模型", self.follow(headers))
        self.assertEqual(server.STORE.get_flow(flow_id)["result"]["verification"]["status"], "passed")
        self.assertFalse(server.STORE.get_flow(flow_id)["result"]["verification"]["model_supported"])
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/act", {"action": "publish", "confirm": "1"})
        self.assertEqual(status, 303)
        self.assertIn("证据", self.follow(headers))
        self.assertEqual(server.STORE.list_versions(flow_id), [])

    def test_default_model_unavailable_prepare_is_blocked(self):
        flow_id = self.create_demo()
        status, _, text = self.request("GET", f"/flow/{flow_id}")
        self.assertEqual(status, 200)
        self.assertIn("模型任务不可用，等待配置", text)
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/prepare/judge", {})
        self.assertEqual(status, 303)
        self.assertIn("模型任务不可用", self.follow(headers))
        self.assertEqual(ModelStub.requests, [])
        self.assertEqual(server.STORE.list_runs(flow_id), [])

    def test_two_valid_judgments_change_publish_outcome(self):
        first = self.create_demo()
        second = self.create_demo()
        self.byok_settings(daily_run_limit="20")
        self.confirm_capability(first, "observe", output=self.flow_pass_text(first))
        ModelStub.judge_variant = "review"
        self.confirm_capability(first, "judge")
        self.confirm_capability(second, "observe", output=self.flow_pass_text(second))
        ModelStub.judge_variant = "blocked"
        self.confirm_capability(second, "judge")
        status, _, _ = self.request("POST", f"/flow/{first}/act", {"action": "publish", "confirm": "1"})
        self.assertEqual(status, 303)
        self.assertEqual(server.STORE.get_flow(first)["result"]["status"], "published")
        status, headers, _ = self.request("POST", f"/flow/{second}/act", {"action": "publish", "confirm": "1"})
        self.assertEqual(status, 303)
        self.assertIn("阻断", self.follow(headers))
        self.assertEqual(server.STORE.get_flow(second)["result"]["status"], "draft")
        self.assertEqual(server.STORE.list_versions(second), [])

    def test_invalid_judgment_rejected_and_retry_succeeds(self):
        flow_id = self.create_demo()
        self.byok_settings(daily_run_limit="20")
        self.confirm_capability(flow_id, "observe", output=self.flow_pass_text(flow_id))
        ModelStub.judge_variant = "invalid"
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/prepare/judge", {})
        self.assertEqual(status, 303)
        pending_id = self.next_pending_id(headers)
        self.assertIsNotNone(pending_id)
        headers = self.confirm(flow_id, pending_id)
        next_id = self.next_pending_id(headers)
        self.assertIsNotNone(next_id)
        headers = self.confirm(flow_id, next_id)
        self.assertIn("不合法", self.follow(headers))
        kinds = {(run["capability"], run["provider"]) for run in server.STORE.list_runs(flow_id)}
        self.assertIn(("judge", "local-draft"), kinds)
        ModelStub.judge_variant = "review"
        self.confirm_capability(flow_id, "judge")
        status, _, _ = self.request("POST", f"/flow/{flow_id}/act", {"action": "publish", "confirm": "1"})
        self.assertEqual(status, 303)
        self.assertEqual(server.STORE.get_flow(flow_id)["result"]["status"], "published")

    def test_judge_failure_keeps_observation_and_blocks_publish(self):
        flow_id = self.create_demo()
        self.byok_settings(daily_run_limit="20")
        self.confirm_capability(flow_id, "observe", output=self.flow_pass_text(flow_id))
        ModelStub.fail = True
        _, pending_id = self.prepare(flow_id, "judge")
        headers = self.confirm(flow_id, pending_id)
        self.assertIsNone(self.next_pending_id(headers))
        self.assertIn("不能发布", self.follow(headers))
        verification = server.STORE.get_flow(flow_id)["result"]["verification"]
        self.assertEqual(verification["status"], "passed")
        self.assertTrue(verification["model_supported"])
        runs = server.STORE.list_runs(flow_id)
        self.assertTrue(any(run["provider"] == "local-draft" for run in runs))
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/act", {"action": "publish", "confirm": "1"})
        self.assertEqual(status, 303)
        self.assertIn("模型判断", self.follow(headers))
        self.assertEqual(server.STORE.list_versions(flow_id), [])

    def test_byok_prepare_has_no_request_until_confirmed(self):
        flow_id = self.create_demo()
        self.byok_settings()
        location, pending_id = self.prepare(flow_id)
        self.assertEqual(ModelStub.requests, [])
        _status, _, text = self.request("GET", location)
        self.assertIn("模型发送确认", text)
        headers = self.confirm(flow_id, pending_id)
        self.assertEqual(len(ModelStub.requests), 1)
        next_id = self.next_pending_id(headers)
        self.assertIsNotNone(next_id)
        _status, _, text = self.request("GET", f"/flow/{flow_id}?pending={next_id}")
        self.assertIn("第 2/3 次请求", text)
        self.confirm(flow_id, next_id)
        self.assertEqual(len(ModelStub.requests), 2)
        self.assertTrue(ModelStub.requests[0]["auth"].startswith("Bearer sk-test"))
        runs = server.STORE.list_runs(flow_id)
        self.assertEqual(runs[0]["provider"], "byok")
        self.assertEqual(runs[0]["model"], "synthetic")
        self.assertEqual(runs[0]["output"]["_trace"][0]["tool"], "read_checks")

    def test_continuation_shows_full_tool_output_and_matches_sent_messages(self):
        flow_id = self.create_demo()
        self.byok_settings()
        _, pending_id = self.prepare(flow_id, "judge")
        headers = self.confirm(flow_id, pending_id)
        next_id = self.next_pending_id(headers)
        self.assertIsNotNone(next_id)
        self.assertEqual(len(ModelStub.requests), 1)
        pending = server.STORE.get_pending(next_id, flow_id)
        self.assertEqual(pending["attempt_no"], 2)
        self.assertEqual(len(pending["messages"]), 4)
        self.assertIn("checks", pending["messages"][-1]["content"])
        self.assertIn("findings", pending["messages"][-1]["content"])
        self.assertEqual(pending["send_digest"], ai.send_digest(pending["messages"]))
        status, _, text = self.request("GET", f"/flow/{flow_id}?pending={next_id}")
        self.assertEqual(status, 200)
        self.assertIn("第 2/3 次请求", text)
        self.assertIn("完整本次发送消息", text)
        self.assertIn("已完成工具步骤（1）", text)
        self.confirm(flow_id, next_id)
        self.assertEqual(len(ModelStub.requests), 2)
        self.assertEqual(ModelStub.requests[1]["body"]["messages"], pending["messages"])
        self.assertEqual(len(server.STORE.list_runs(flow_id)), 1)

    def test_send_boundary_rejects_tampered_messages(self):
        flow_id = self.create_demo()
        self.byok_settings()
        _, pending_id = self.prepare(flow_id, "judge")
        with sqlite3.connect(self.db) as conn:
            row = conn.execute("SELECT messages FROM pending_runs WHERE id=?", (pending_id,)).fetchone()
            messages = json.loads(row[0])
            messages[-1]["content"] = "tampered after preview"
            conn.execute("UPDATE pending_runs SET messages=? WHERE id=?", (json.dumps(messages), pending_id))
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/pending/{pending_id}/confirm", {})
        self.assertEqual(status, 303)
        text = self.follow(headers)
        self.assertIn("摘要", text)
        self.assertEqual(ModelStub.requests, [])
        self.assertEqual(server.STORE.get_pending(pending_id, flow_id)["status"], "failed")

    def test_cancel_continuation_prevents_next_request(self):
        flow_id = self.create_demo()
        self.byok_settings()
        _, pending_id = self.prepare(flow_id, "judge")
        headers = self.confirm(flow_id, pending_id)
        next_id = self.next_pending_id(headers)
        self.assertIsNotNone(next_id)
        self.request("POST", f"/flow/{flow_id}/pending/{next_id}/cancel", {})
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/pending/{next_id}/confirm", {})
        self.assertEqual(status, 303)
        self.assertIn("cancelled", self.follow(headers))
        self.assertEqual(len(ModelStub.requests), 1)
        self.assertEqual(server.STORE.list_runs(flow_id), [])

    def test_continuation_rejects_config_change_before_next_request(self):
        flow_id = self.create_demo()
        self.byok_settings()
        _, pending_id = self.prepare(flow_id, "judge")
        headers = self.confirm(flow_id, pending_id)
        next_id = self.next_pending_id(headers)
        self.assertIsNotNone(next_id)
        self.byok_settings(api_key="sk-new-key-0000")
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/pending/{next_id}/confirm", {})
        self.assertEqual(status, 303)
        self.assertIn("配置", self.follow(headers))
        self.assertEqual(len(ModelStub.requests), 1)

    def test_cancel_and_duplicate_confirm(self):
        flow_id = self.create_demo()
        self.byok_settings()
        _, pending_id = self.prepare(flow_id)
        self.request("POST", f"/flow/{flow_id}/pending/{pending_id}/cancel", {})
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/pending/{pending_id}/confirm", {})
        self.assertEqual(status, 303)
        self.assertIn("cancelled", self.follow(headers))
        self.assertEqual(ModelStub.requests, [])
        _, pending2 = self.prepare(flow_id)
        self.request("POST", f"/flow/{flow_id}/pending/{pending2}/confirm", {})
        count = len(ModelStub.requests)
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/pending/{pending2}/confirm", {})
        self.assertEqual(status, 303)
        self.assertIn("不能重复确认", self.follow(headers))
        self.assertEqual(len(ModelStub.requests), count)

    def test_key_change_invalidates_pending_before_any_request(self):
        flow_id = self.create_demo()
        self.byok_settings()
        _, pending_id = self.prepare(flow_id)
        self.byok_settings(api_key="sk-new-key-0000")
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/pending/{pending_id}/confirm", {})
        self.assertEqual(status, 303)
        self.assertIn("配置", self.follow(headers))
        self.assertEqual(ModelStub.requests, [])
        self.assertEqual(server.STORE.list_runs(flow_id), [])
        self.assertEqual(server.STORE.get_pending(pending_id, flow_id)["status"], "failed")

    def test_timeout_falls_back_to_local(self):
        flow_id = self.create_demo()
        self.byok_settings(timeout_seconds="1")
        ModelStub.delay = 1.4
        _, pending_id = self.prepare(flow_id)
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/pending/{pending_id}/confirm", {})
        self.assertEqual(status, 303)
        self.assertIn("草稿", self.follow(headers))
        self.assertIn("不能发布", self.follow(headers))
        self.assertEqual(len(ModelStub.requests), 1)
        self.assertEqual(server.STORE.list_runs(flow_id)[0]["provider"], "local-draft")

    def test_daily_budget_blocks_second_prepare(self):
        flow_id = self.create_demo()
        self.byok_settings(daily_run_limit="2")
        _, pending_id = self.prepare(flow_id)
        headers = self.confirm(flow_id, pending_id)
        next_id = self.next_pending_id(headers)
        self.assertIsNotNone(next_id)
        self.confirm(flow_id, next_id)
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/prepare/judge", {})
        self.assertEqual(status, 303)
        self.assertIn("预算", self.follow(headers))
        self.assertEqual(len(server.STORE.list_runs(flow_id)), 1)

    def test_cross_day_preview_consumes_budget_on_actual_send_day(self):
        flow_id = self.create_demo()
        self.byok_settings(daily_run_limit="1")
        _, pending_id = self.prepare(flow_id)
        yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat()
        with sqlite3.connect(server.STORE.path) as conn:
            conn.execute(
                "UPDATE pending_runs SET created_at=? WHERE id=?",
                (f"{yesterday}T23:59:59+00:00", pending_id),
            )
        self.assertEqual(server.STORE.remote_attempts_today(), 0)
        self.confirm(flow_id, pending_id)
        today = datetime.now(timezone.utc).date().isoformat()
        self.assertEqual(len(ModelStub.requests), 1)
        self.assertEqual(server.STORE.remote_attempts_today(), 1)
        self.assertTrue(server.STORE.get_pending(pending_id, flow_id)["attempted_at"].startswith(today))
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/prepare/judge", {})
        self.assertEqual(status, 303)
        self.assertIn("预算", self.follow(headers))

    def test_cancelled_preview_spends_no_budget_and_can_reprepare(self):
        flow_id = self.create_demo()
        self.byok_settings(daily_run_limit="1")
        _, pending_id = self.prepare(flow_id)
        status, _headers, _ = self.request("POST", f"/flow/{flow_id}/pending/{pending_id}/cancel", {})
        self.assertEqual(status, 303)
        self.assertEqual(ModelStub.requests, [])
        self.assertEqual(server.STORE.remote_attempts_today(), 0)
        _, second_id = self.prepare(flow_id)
        self.confirm(flow_id, second_id)
        self.assertEqual(len(ModelStub.requests), 1)
        self.assertEqual(server.STORE.remote_attempts_today(), 1)

    def test_failed_request_keeps_budget_attempt(self):
        flow_id = self.create_demo()
        self.byok_settings(daily_run_limit="1")
        ModelStub.fail = True
        _, pending_id = self.prepare(flow_id)
        self.confirm(flow_id, pending_id)
        self.assertEqual(len(ModelStub.requests), 1)
        self.assertEqual(server.STORE.remote_attempts_today(), 1)
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/prepare/judge", {})
        self.assertEqual(status, 303)
        self.assertIn("预算", self.follow(headers))

    def test_different_pending_concurrent_confirm_respects_budget(self):
        flow_id = self.create_demo()
        self.byok_settings(daily_run_limit="1")
        _, first_id = self.prepare(flow_id)
        _, second_id = self.prepare(flow_id)
        barrier = threading.Barrier(2)
        results = []

        def worker(pending_id):
            barrier.wait()
            results.append(self.request("POST", f"/flow/{flow_id}/pending/{pending_id}/confirm", {}))

        threads = [
            threading.Thread(target=worker, args=(first_id,), daemon=True),
            threading.Thread(target=worker, args=(second_id,), daemon=True),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(8)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(ModelStub.requests), 1)
        self.assertEqual(server.STORE.remote_attempts_today(), 1)
        bodies = [self.follow(headers) for _, headers, _ in results]
        self.assertTrue(any("预算" in body for body in bodies))

    def test_connection_check_is_probe_only(self):
        self.byok_settings()
        status, headers, _ = self.request("POST", "/settings/check", {})
        self.assertEqual(status, 303)
        self.assertIn("连接检查通过", self.follow(headers))
        self.assertEqual(ModelStub.probes, 1)
        self.assertEqual(ModelStub.requests, [])

    def test_settings_never_render_plaintext_key(self):
        self.byok_settings()
        status, _, text = self.request("GET", "/settings")
        self.assertEqual(status, 200)
        self.assertIn("••••9999", text)
        self.assertNotIn("sk-test-secret-9999", text)

    def test_confirmation_shows_complete_send_and_digests(self):
        flow_id = self.create_demo()
        self.byok_settings()
        location, _ = self.prepare(flow_id, "judge")
        status, _, text = self.request("GET", location)
        self.assertEqual(status, 200)
        self.assertIn("完整本次发送消息", text)
        self.assertIn("授权的工具输入", text)
        self.assertIn("第 1/3 次请求", text)
        self.assertIn("流程摘要", text)
        self.assertIn("发送摘要", text)
        self.assertIn("核对订单", text)

    def test_prepare_then_flow_edit_invalidates_before_send(self):
        flow_id = self.create_demo()
        self.byok_settings()
        _, pending_id = self.prepare(flow_id)
        payload = {
            "title": "客户退款审批",
            "goal": "预览后修改的目标",
            "owner": "客服运营",
            "refund_ceiling": "3000",
            "nodes": domain.DEFAULT_NODES,
        }
        self.request("POST", f"/flow/{flow_id}/edit", payload)
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/pending/{pending_id}/confirm", {})
        self.assertEqual(status, 303)
        self.assertIn("作废", self.follow(headers))
        self.assertEqual(ModelStub.requests, [])
        self.assertEqual(server.STORE.get_pending(pending_id, flow_id)["status"], "failed")
        self.assertEqual(server.STORE.get_flow(flow_id)["result"]["goal"], "预览后修改的目标")

    def test_observe_preview_shows_authorized_text(self):
        flow_id = self.create_demo()
        self.byok_settings()
        location, _ = self.prepare(flow_id, "observe", output="PASS 提交退款申请\nTAIL-OBSERVE-TEXT")
        status, _, text = self.request("GET", location)
        self.assertEqual(status, 200)
        self.assertIn("TAIL-OBSERVE-TEXT", text)
        self.assertEqual(ModelStub.requests, [])

    def test_byok_observe_recomputes_and_ignores_model_claim(self):
        flow_id = self.create_demo()
        self.byok_settings()
        _, pending_id = self.prepare(flow_id, "observe", output="PASS 提交退款申请")
        headers = self.confirm(flow_id, pending_id)
        next_id = self.next_pending_id(headers)
        self.assertIsNotNone(next_id)
        self.confirm(flow_id, next_id)
        flow = server.STORE.get_flow(flow_id)
        verification = flow["result"]["verification"]
        self.assertEqual(verification["status"], "partial")
        self.assertEqual(verification["passed"], ["提交退款申请"])
        self.assertTrue(verification["missing"])
        run = server.STORE.list_runs(flow_id)[0]
        self.assertFalse(run["output"]["authoritative"])
        self.assertEqual(run["output"]["model_claim"]["status"], "passed")
        self.assertEqual(len(run["output"]["_trace"]), 2)

    def test_byok_observe_full_pass_is_evidence(self):
        flow_id = self.create_demo()
        self.byok_settings()
        _, pending_id = self.prepare(flow_id, "observe", output=self.flow_pass_text(flow_id))
        headers = self.confirm(flow_id, pending_id)
        next_id = self.next_pending_id(headers)
        self.assertIsNotNone(next_id)
        self.confirm(flow_id, next_id)
        verification = server.STORE.get_flow(flow_id)["result"]["verification"]
        self.assertEqual(verification["status"], "passed")
        self.assertEqual(verification["missing"], [])
        self.assertEqual(verification["conflicts"], [])
        self.assertTrue(verification["model_supported"])
        self.assertEqual(verification["source"], "model-observation")

    def test_concurrent_confirm_only_one_request(self):
        flow_id = self.create_demo()
        self.byok_settings()
        _, pending_id = self.prepare(flow_id)
        ModelStub.entered = threading.Event()
        ModelStub.hold = threading.Event()
        results = []

        def worker():
            results.append(
                self.request("POST", f"/flow/{flow_id}/pending/{pending_id}/confirm", {})
            )

        threads = [threading.Thread(target=worker, daemon=True) for _ in range(2)]
        for thread in threads:
            thread.start()
        self.assertTrue(ModelStub.entered.wait(5), "model stub was not reached")
        ModelStub.hold.set()
        for thread in threads:
            thread.join(8)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(ModelStub.requests), 1)
        self.assertEqual(server.STORE.remote_attempts_today(), 1)
        statuses = sorted(item[0] for item in results)
        self.assertEqual(statuses, [303, 303])

    def test_concurrent_flow_edit_during_model_call_does_not_write(self):
        flow_id = self.create_demo()
        self.byok_settings()
        _, pending_id = self.prepare(flow_id)
        ModelStub.entered = threading.Event()
        ModelStub.hold = threading.Event()
        result = {}

        def worker():
            result["response"] = self.request("POST", f"/flow/{flow_id}/pending/{pending_id}/confirm", {})

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        self.assertTrue(ModelStub.entered.wait(5), "model stub was not reached")
        payload = {
            "title": "客户退款审批",
            "goal": "调用期间修改的目标",
            "owner": "客服运营",
            "refund_ceiling": "3000",
            "nodes": domain.DEFAULT_NODES,
        }
        self.request("POST", f"/flow/{flow_id}/edit", payload)
        ModelStub.hold.set()
        thread.join(8)
        self.assertFalse(thread.is_alive())
        status, headers, _ = result["response"]
        self.assertEqual(status, 303)
        self.assertIn("未写入", self.follow(headers))
        self.assertEqual(server.STORE.list_runs(flow_id), [])
        self.assertEqual(server.STORE.get_flow(flow_id)["result"]["goal"], "调用期间修改的目标")

    def test_failure_during_model_call_does_not_overwrite(self):
        flow_id = self.create_demo()
        self.byok_settings()
        _, pending_id = self.prepare(flow_id)
        ModelStub.entered = threading.Event()
        ModelStub.hold = threading.Event()
        ModelStub.fail = True
        result = {}

        def worker():
            result["response"] = self.request("POST", f"/flow/{flow_id}/pending/{pending_id}/confirm", {})

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        self.assertTrue(ModelStub.entered.wait(5), "model stub was not reached")
        payload = {
            "title": "客户退款审批",
            "goal": "失败期间修改的目标",
            "owner": "客服运营",
            "refund_ceiling": "3000",
            "nodes": domain.DEFAULT_NODES,
        }
        self.request("POST", f"/flow/{flow_id}/edit", payload)
        ModelStub.hold.set()
        thread.join(8)
        self.assertFalse(thread.is_alive())
        status, headers, _ = result["response"]
        self.assertEqual(status, 303)
        self.assertIn("未写入", self.follow(headers))
        self.assertEqual(server.STORE.list_runs(flow_id), [])
        self.assertEqual(server.STORE.get_flow(flow_id)["result"]["goal"], "失败期间修改的目标")


if __name__ == "__main__":
    unittest.main()
