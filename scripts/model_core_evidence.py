"""Synthetic HTTP proof that a model decision gates Flow Draft publication.

CI-only. Starts the real product with a synthetic SQLite database and a local
OpenAI-compatible stub, then drives the same HTTP endpoints a user uses. No real
key and no outbound network beyond 127.0.0.1.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import re
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import domain, server
from app.adapters.sqlite_store import Store


class StubModel(BaseHTTPRequestHandler):
    calls = 0
    variant = "review"

    def _json(self, code: int, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        type(self).calls += 1
        if type(self).variant == "fail":
            self._json(500, {"error": {"message": "synthetic outage"}})
            return
        prompt = json.dumps(body, ensure_ascii=False)
        judge = "ready|review|blocked" in prompt
        observe = "read_validation_output" in prompt
        if len(body.get("messages", [])) == 2:
            tool = "read_checks" if judge else ("read_validation_output" if observe else "read_flow")
            content = {"action": "tool", "tool": tool, "arguments": {}, "reason": "读取授权快照"}
        elif judge:
            verdict = type(self).variant if type(self).variant in {"ready", "review", "blocked"} else "ok"
            content = {
                "action": "finish",
                "result": {"verdict": verdict, "reason": "合成模型判断", "evidence": ["授权流程检查"]},
                "reason": "已读取检查",
            }
        elif observe:
            content = {"action": "finish", "result": {"notes": ["模型只解释，不提供证据状态"]}, "reason": "交回本机重算"}
        else:
            content = {"action": "finish", "result": {"summary": "合成候选", "notes": []}, "reason": "完成"}
        self._json(
            200,
            {
                "choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            },
        )

    def log_message(self, *args) -> None:
        return


def request(port: int, method: str, path: str, data: dict[str, str] | None = None) -> tuple[int, dict[str, str], str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    body = urlencode(data or {})
    conn.request(method, path, body=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    response = conn.getresponse()
    text = response.read().decode("utf-8")
    result = (response.status, dict(response.getheaders()), text)
    conn.close()
    return result


def pending(headers: dict[str, str]) -> str:
    match = re.search(r"pending=([a-f0-9]{12})", headers.get("Location", ""))
    if not match:
        raise AssertionError(f"missing pending id: {headers}")
    return match.group(1)


def create_demo(port: int) -> str:
    status, headers, _ = request(port, "POST", "/demo", {})
    assert status == 303, status
    flow_id = headers["Location"].split("/flow/")[1].split("?")[0][:12]
    assert len(flow_id) == 12, flow_id
    return flow_id


def configure(port: int, model_url: str) -> None:
    status, _, _ = request(
        port,
        "POST",
        "/settings",
        {
            "provider_mode": "byok",
            "base_url": model_url,
            "model_name": "synthetic-model",
            "api_key": "sk-synthetic-evidence-0001",
            "timeout_seconds": "5",
            "max_output_tokens": "600",
            "daily_run_limit": "40",
            "note": "仅 127.0.0.1 合成端点",
        },
    )
    assert status == 303, status


def confirm_all(port: int, flow_id: str, pending_id: str) -> None:
    for _ in range(8):
        status, headers, _ = request(port, "POST", f"/flow/{flow_id}/pending/{pending_id}/confirm", {})
        assert status == 303, status
        try:
            pending_id = pending(headers)
        except AssertionError:
            return
    raise AssertionError("tool loop exceeded evidence bound")


def prepare_and_confirm(port: int, flow_id: str, capability: str, data: dict[str, str] | None = None) -> None:
    status, headers, _ = request(port, "POST", f"/flow/{flow_id}/prepare/{capability}", data or {})
    assert status == 303, status
    confirm_all(port, flow_id, pending(headers))


def observe_and_judge(port: int, flow_id: str) -> None:
    result = server.STORE.get_flow(flow_id)["result"]
    prepare_and_confirm(
        port,
        flow_id,
        "observe",
        {"output": "\n".join(f"PASS {name}" for name in result["order"])},
    )
    prepare_and_confirm(port, flow_id, "judge")


def publish(port: int, flow_id: str, note: str = "") -> tuple[int, dict[str, str], str]:
    return request(port, "POST", f"/flow/{flow_id}/act", {"action": "publish", "confirm": "1", "note": note})


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="artifacts/model-core-evidence")
    parser.add_argument("--commit", default="")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    checks: list[dict] = []
    with tempfile.TemporaryDirectory() as tmp:
        server.STORE = Store(Path(tmp) / "evidence.db")
        stub = ThreadingHTTPServer(("127.0.0.1", 0), StubModel)
        threading.Thread(target=stub.serve_forever, daemon=True).start()
        model_url = f"http://127.0.0.1:{stub.server_address[1]}/v1"
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]

        try:
            # 1. Default BYOK is unconfigured: no formal model task and no publication.
            flow1 = create_demo(port)
            status, _, body = request(port, "GET", f"/flow/{flow1}")
            assert status == 200 and "模型任务不可用，等待配置" in body
            before = StubModel.calls
            status, headers, _ = request(port, "POST", f"/flow/{flow1}/prepare/judge", {})
            assert status == 303 and "msg=" in headers.get("Location", "")
            assert "模型任务不可用" in request(port, "GET", headers["Location"])[2]
            assert StubModel.calls == before
            assert server.STORE.list_runs(flow1) == []
            status, _, _ = request(port, "POST", f"/flow/{flow1}/cap/judge", {})
            assert status == 303
            draft_runs = server.STORE.list_runs(flow1)
            assert draft_runs[0]["provider"] == "local-draft" and draft_runs[0]["output"]["draft"] is True
            status, headers, _ = publish(port, flow1)
            assert status == 303
            assert server.STORE.list_versions(flow1) == []
            checks.append(
                {
                    "name": "unconfigured-model-writes-no-formal-run-or-version",
                    "passed": True,
                    "redirect": headers.get("Location", ""),
                    "local_draft_provider": draft_runs[0]["provider"],
                    "versions": 0,
                    "model_calls": 0,
                }
            )

            # 2. Model observation + model judgment gate publication and bind the result.
            configure(port, model_url)
            StubModel.variant = "review"
            observe_and_judge(port, flow1)
            status, headers, _ = publish(port, flow1, "合成证据首发")
            assert status == 303
            flow = server.STORE.get_flow(flow1)["result"]
            assert flow["status"] == "published" and flow["version"] == 1
            gate = flow["publication_gate"]
            assert gate["provider"] == "model" and gate["verdict"] == "review"
            assert flow["verification"]["model_supported"] is True
            judge_runs = [r for r in server.STORE.list_runs(flow1) if r["capability"] == "judge" and r["provider"] == "byok"]
            assert judge_runs and judge_runs[0]["output"]["_meta"]["core_digest"] == gate["core_digest"]
            status, _, export = request(port, "GET", f"/flow/{flow1}/export")
            assert status == 200 and '"publication_gate"' in export and "sk-synthetic" not in export
            checks.append(
                {
                    "name": "model-observation-and-judgment-gate-publication",
                    "passed": True,
                    "version": flow["version"],
                    "verdict": gate["verdict"],
                    "core_digest": gate["core_digest"],
                    "judge_run_id": gate["run_id"],
                    "model_supported": flow["verification"]["model_supported"],
                    "export_has_gate": True,
                }
            )

            # 3. Two compliant judgments on the same flow yield different business outcomes.
            flow2 = create_demo(port)
            StubModel.variant = "blocked"
            observe_and_judge(port, flow2)
            status, headers, _ = publish(port, flow2)
            assert status == 303 and server.STORE.list_versions(flow2) == []
            blocked_body = request(port, "GET", headers["Location"])[2]
            assert "阻断" in blocked_body
            StubModel.variant = "review"
            prepare_and_confirm(port, flow2, "judge")
            status, _, _ = publish(port, flow2)
            assert status == 303 and len(server.STORE.list_versions(flow2)) == 1
            checks.append(
                {
                    "name": "two-valid-judgments-change-publication",
                    "passed": True,
                    "blocked_verdict": "blocked",
                    "blocked_versions": 0,
                    "allowed_verdict": "review",
                    "allowed_versions": 1,
                }
            )

            # 4. Illegal output fails closed, leaves the old evidence intact, and retry recovers.
            flow3 = create_demo(port)
            observe_and_judge(port, flow3)
            verification_before = server.STORE.get_flow(flow3)["result"]["verification"]
            StubModel.variant = "invalid"
            status, headers, _ = request(port, "POST", f"/flow/{flow3}/prepare/judge", {})
            assert status == 303
            pid = pending(headers)
            last = headers
            for _ in range(8):
                status, headers, _ = request(port, "POST", f"/flow/{flow3}/pending/{pid}/confirm", {})
                assert status == 303
                last = headers
                try:
                    pid = pending(headers)
                except AssertionError:
                    break
            assert "不合法" in request(port, "GET", last["Location"])[2]
            verification_after = server.STORE.get_flow(flow3)["result"]["verification"]
            assert verification_after["status"] == verification_before["status"]
            assert verification_after["model_supported"] is True
            assert server.STORE.list_versions(flow3) == []
            StubModel.variant = "review"
            prepare_and_confirm(port, flow3, "judge")
            status, _, _ = publish(port, flow3)
            assert status == 303 and len(server.STORE.list_versions(flow3)) == 1
            checks.append(
                {
                    "name": "invalid-output-fails-closed-and-retry-recovers",
                    "passed": True,
                    "verification_preserved": verification_after["status"],
                    "versions_before_retry": 0,
                    "versions_after_retry": 1,
                }
            )

            # 5. Upstream failure never overwrites evidence or fakes a publication.
            flow4 = create_demo(port)
            StubModel.variant = "review"
            result4 = server.STORE.get_flow(flow4)["result"]
            prepare_and_confirm(
                port,
                flow4,
                "observe",
                {"output": "\n".join(f"PASS {name}" for name in result4["order"])},
            )
            evidence_before = server.STORE.get_flow(flow4)["result"]["verification"]
            StubModel.variant = "fail"
            status, headers, _ = request(port, "POST", f"/flow/{flow4}/prepare/judge", {})
            assert status == 303
            pid = pending(headers)
            status, headers, _ = request(port, "POST", f"/flow/{flow4}/pending/{pid}/confirm", {})
            assert status == 303
            failure_body = request(port, "GET", headers["Location"])[2]
            assert "不能发布" in failure_body
            evidence_after = server.STORE.get_flow(flow4)["result"]["verification"]
            assert evidence_after["status"] == evidence_before["status"]
            assert evidence_after["model_supported"] is True
            runs = server.STORE.list_runs(flow4)
            assert any(run["provider"] == "local-draft" for run in runs)
            status, headers, _ = publish(port, flow4)
            assert status == 303 and server.STORE.list_versions(flow4) == []
            checks.append(
                {
                    "name": "failure-keeps-evidence-and-no-publication",
                    "passed": True,
                    "verification_preserved": evidence_after["status"],
                    "local_draft_run": True,
                    "versions": 0,
                }
            )

            payload = {
                "check": "flow-draft-model-gate",
                "commit": args.commit,
                "version": domain.VERSION,
                "model": "synthetic-model",
                "provider": "byok-local-stub",
                "model_calls": StubModel.calls,
                "checks": checks,
            }
            data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            (out / "evidence.json").write_bytes(data)
            print(json.dumps({"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "checks": len(checks)}))
        finally:
            httpd.shutdown()
            httpd.server_close()
            stub.shutdown()
            stub.server_close()


if __name__ == "__main__":
    main()
