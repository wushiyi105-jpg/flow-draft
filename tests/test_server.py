import http.client
import json
import re
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from urllib.parse import urlencode

from app import domain, server
from app.store import Store


class ModelStub(BaseHTTPRequestHandler):
    requests: ClassVar[list] = []
    probes: ClassVar[int] = 0
    delay: ClassVar[float] = 0.0
    fail: ClassVar[bool] = False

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
        if type(self).delay:
            time.sleep(type(self).delay)
        if type(self).fail:
            return self._json(500, {"error": "synthetic failure"})
        task = json.loads(body["messages"][1]["content"])["task"]
        outputs = {
            "judge": {"verdict": "review", "reason": "合成端点判断", "evidence": ["合成证据"]},
            "explain": {"narrative": "合成解释", "bottleneck": "主管审批", "critical_path": ["提交退款申请"], "findings": []},
            "generate": {"checklist": ["核对订单"], "cases": [{"name": "超限", "input": "20000", "expected": "复核"}]},
            "observe": {"status": "partial", "passed": ["提交退款申请"], "failed": [], "notes": ["合成观察"]},
        }
        content = json.dumps(outputs.get(task, {"text": "ok"}), ensure_ascii=False)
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
        status, _, _ = self.request("POST", f"/flow/{flow_id}/act", {"action": "publish", "confirm": "1", "note": "首发"})
        self.assertEqual(status, 303)
        self.assertEqual(len(server.STORE.list_versions(flow_id)), 1)
        status, _, text = self.request("GET", f"/flow/{flow_id}")
        self.assertIn("已发布", text)
        status, _, export = self.request("GET", f"/flow/{flow_id}/export")
        self.assertEqual(status, 200)
        self.assertIn('"version": 1', export)
        self.assertNotIn("sk-test", export)
        status, _, _ = self.request("POST", f"/flow/{flow_id}/act", {"action": "publish", "confirm": "1"})
        self.assertEqual(status, 303)

    def test_revise_then_publish_new_version(self):
        flow_id = self.create_demo()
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
        self.request("POST", f"/flow/{flow_id}/act", {"action": "publish", "confirm": "1"})
        self.assertEqual(len(server.STORE.list_versions(flow_id)), 2)

    def test_local_capability_and_observe_updates_evidence(self):
        flow_id = self.create_demo()
        status, _, _ = self.request("POST", f"/flow/{flow_id}/cap/judge", {})
        self.assertEqual(status, 303)
        runs = server.STORE.list_runs(flow_id)
        self.assertEqual(runs[0]["provider"], "local")
        all_pass = "\n".join(f"PASS {name}" for name in server.STORE.get_flow(flow_id)["result"]["order"])
        status, _, _ = self.request("POST", f"/flow/{flow_id}/act", {"action": "observe", "output": all_pass})
        self.assertEqual(status, 303)
        self.assertEqual(server.STORE.get_flow(flow_id)["result"]["verification"]["status"], "passed")

    def test_byok_prepare_has_no_request_until_confirmed(self):
        flow_id = self.create_demo()
        self.byok_settings()
        location, pending_id = self.prepare(flow_id)
        self.assertEqual(ModelStub.requests, [])
        status, _, text = self.request("GET", location)
        self.assertIn("模型发送确认", text)
        status, _, _ = self.request("POST", f"/flow/{flow_id}/pending/{pending_id}/confirm", {})
        self.assertEqual(status, 303)
        self.assertEqual(len(ModelStub.requests), 1)
        self.assertTrue(ModelStub.requests[0]["auth"].startswith("Bearer sk-test"))
        runs = server.STORE.list_runs(flow_id)
        self.assertEqual(runs[0]["provider"], "byok")
        self.assertEqual(runs[0]["model"], "synthetic")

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
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/pending/{pending2}/confirm", {})
        self.assertEqual(status, 303)
        self.assertIn("不能重复确认", self.follow(headers))
        self.assertEqual(len(ModelStub.requests), 1)

    def test_key_change_invalidates_pending_and_falls_back(self):
        flow_id = self.create_demo()
        self.byok_settings()
        _, pending_id = self.prepare(flow_id)
        self.byok_settings(api_key="sk-new-key-0000")
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/pending/{pending_id}/confirm", {})
        self.assertEqual(status, 303)
        self.assertIn("Key", self.follow(headers))
        self.assertEqual(ModelStub.requests, [])
        runs = server.STORE.list_runs(flow_id)
        self.assertEqual(runs[0]["provider"], "local-fallback")

    def test_timeout_falls_back_to_local(self):
        flow_id = self.create_demo()
        self.byok_settings(timeout_seconds="1")
        ModelStub.delay = 1.4
        _, pending_id = self.prepare(flow_id)
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/pending/{pending_id}/confirm", {})
        self.assertEqual(status, 303)
        self.assertIn("回退", self.follow(headers))
        self.assertEqual(len(ModelStub.requests), 1)
        self.assertEqual(server.STORE.list_runs(flow_id)[0]["provider"], "local-fallback")

    def test_daily_budget_blocks_second_prepare(self):
        flow_id = self.create_demo()
        self.byok_settings(daily_run_limit="1")
        _, pending_id = self.prepare(flow_id)
        self.request("POST", f"/flow/{flow_id}/pending/{pending_id}/confirm", {})
        status, headers, _ = self.request("POST", f"/flow/{flow_id}/prepare/judge", {})
        self.assertEqual(status, 303)
        self.assertIn("预算", self.follow(headers))
        self.assertEqual(len(server.STORE.list_runs(flow_id)), 1)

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


if __name__ == "__main__":
    unittest.main()
