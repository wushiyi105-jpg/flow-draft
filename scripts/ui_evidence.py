"""Generate browser evidence against a real local HTTP server and synthetic SQLite.

Run in CI only: it starts the product on an ephemeral port, creates a flow through
HTTP, publishes it, and screenshots the same pages at four viewport widths.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import re
import struct
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.sync_api import sync_playwright

from app import server
from app.adapters.sqlite_store import Store


class EvidenceModel(BaseHTTPRequestHandler):
    """Small synthetic OpenAI-compatible endpoint used only for UI evidence."""

    calls = 0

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
        prompt = json.dumps(body, ensure_ascii=False)
        judge = "ready|review|blocked" in prompt
        observe = "read_validation_output" in prompt
        initial = len(body.get("messages", [])) == 2
        if initial:
            content = {
                "action": "tool",
                "tool": "read_checks" if judge else ("read_validation_output" if observe else "read_flow"),
                "arguments": {},
                "reason": "先读取用户授权的只读快照",
            }
        elif judge:
            content = {
                "action": "finish",
                "result": {"verdict": "review", "reason": "合成端点只给候选判断，不覆盖本机规则", "evidence": ["合成证据"]},
                "reason": "快照已经读取，交回本机规则治理",
            }
        elif observe:
            content = {
                "action": "finish",
                "result": {"notes": ["合成端点只解释候选，不提供证据状态"]},
                "reason": "文本已经读取，交回本机重算",
            }
        else:
            content = {
                "action": "finish",
                "result": {"summary": "合成端点候选解释", "notes": ["需人工复核"]},
                "reason": "快照已经读取",
            }
        self._json(
            200,
            {
                "choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8},
            },
        )

    def log_message(self, *args) -> None:
        return


def post(port: int, path: str, data: dict[str, str]) -> tuple[int, dict[str, str], str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    body = urlencode(data)
    conn.request("POST", path, body=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    response = conn.getresponse()
    text = response.read().decode("utf-8")
    result = (response.status, dict(response.getheaders()), text)
    conn.close()
    return result


def get(port: int, path: str) -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", path)
    response = conn.getresponse()
    text = response.read().decode("utf-8")
    status = response.status
    conn.close()
    return status, text


def pending_from(headers: dict[str, str]) -> str:
    match = re.search(r"pending=([a-f0-9]{12})", headers.get("Location", ""))
    if not match:
        raise AssertionError(f"no pending id in redirect: {headers.get('Location')}")
    return match.group(1)


def configure_byok(port: int, model_url: str) -> None:
    status, _, _ = post(
        port,
        "/settings",
        {
            "provider_mode": "byok",
            "base_url": model_url,
            "model_name": "evidence-synthetic",
            "api_key": "sk-evidence-only-9999",
            "timeout_seconds": "5",
            "max_output_tokens": "600",
            "daily_run_limit": "30",
            "note": "UI 证据使用合成端点",
        },
    )
    assert status == 303, status


def confirm_all(port: int, flow_id: str, pending_id: str) -> None:
    for _ in range(8):
        status, headers, _ = post(port, f"/flow/{flow_id}/pending/{pending_id}/confirm", {})
        assert status == 303, status
        try:
            pending_id = pending_from(headers)
        except AssertionError:
            return
    raise AssertionError("model tool loop exceeded UI evidence bound")


def model_gate(port: int, flow_id: str) -> None:
    result = server.STORE.get_flow(flow_id)["result"]
    all_pass = "\n".join(f"PASS {name}" for name in result["order"])
    status, headers, _ = post(port, f"/flow/{flow_id}/prepare/observe", {"output": all_pass})
    assert status == 303, status
    confirm_all(port, flow_id, pending_from(headers))
    status, headers, _ = post(port, f"/flow/{flow_id}/prepare/judge", {})
    assert status == 303, status
    confirm_all(port, flow_id, pending_from(headers))


def mobile_main_flow(page, base: str, out: Path, manifest: list[dict], port: int) -> tuple[str, dict]:
    """Exercise create -> model observe/judge -> publish -> export at 390px."""
    page.set_viewport_size({"width": 390, "height": 900})
    page.goto(base + "/new", wait_until="networkidle")
    capture(page, base, "/new", "14-mobile-new-390.png", out, 390, 900, manifest)
    page.fill('input[name="title"]', "移动端退款流程")
    page.fill('input[name="goal"]', "390 宽从新建到导出")
    page.get_by_role("button", name="创建草稿").click()
    page.wait_for_load_state("networkidle")
    match = re.search(r"/flow/([a-f0-9]{12})", page.url)
    if not match:
        raise AssertionError(f"mobile flow did not open: {page.url}")
    flow_id = match.group(1)
    flow = server.STORE.get_flow(flow_id)
    if not flow:
        raise AssertionError("mobile flow missing from store")
    model_gate(port, flow_id)
    page.reload(wait_until="networkidle")
    capture(page, base, f"/flow/{flow_id}", "15-mobile-observe-390.png", out, 390, 900, manifest)
    page.locator('input[name="note"]').fill("390 宽移动端证据")
    page.locator('input[name="confirm"]').check()
    page.get_by_role("button", name="发布").click()
    page.wait_for_load_state("networkidle")
    body = page.locator("body").inner_text()
    if "已发布" not in body:
        raise AssertionError("mobile publish did not complete")
    capture(page, base, f"/flow/{flow_id}", "16-mobile-published-390.png", out, 390, 900, manifest)
    with page.expect_download() as download_info:
        page.get_by_role("link", name="导出 JSON").click()
    target = out / "mobile-flow-export.json"
    download_info.value.save_as(str(target))
    data = target.read_bytes()
    exported = json.loads(data)
    if "sk-" in data.decode("utf-8", errors="ignore"):
        raise AssertionError("export leaked a key-like string")
    manifest.append(
        {
            "file": target.name,
            "path": f"/flow/{flow_id}/export",
            "viewport": "390x900",
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "flow_version": exported["flow"]["result"]["version"],
            "mobile_flow": True,
        }
    )
    return flow_id, {
        "mobile_flow_export": target.name,
        "mobile_flow_export_sha256": hashlib.sha256(data).hexdigest(),
        "mobile_flow_version": exported["flow"]["result"]["version"],
        "mobile_flow_status": exported["flow"]["result"]["status"],
    }


def focus_info(page) -> dict:
    return page.evaluate(
        """() => {
          const el = document.activeElement;
          const style = getComputedStyle(el);
          return {
            tag: el.tagName,
            name: el.getAttribute('name') || '',
            type: el.getAttribute('type') || '',
            text: (el.innerText || el.value || '').trim().slice(0, 80),
            focusVisible: el.matches(':focus-visible'),
            outlineStyle: style.outlineStyle,
            outlineWidth: style.outlineWidth,
          };
        }"""
    )


def tab_to(page, predicate, max_steps: int = 40) -> dict:
    seen = []
    for _ in range(max_steps):
        page.keyboard.press("Tab")
        info = focus_info(page)
        seen.append(f"{info['tag']}:{info['name'] or info['text']}")
        if predicate(info):
            if not info["focusVisible"]:
                raise AssertionError(f"focused but :focus-visible is false: {info}")
            if info["outlineStyle"] == "none" or info["outlineWidth"] == "0px":
                raise AssertionError(f"focus outline is not visible: {info}")
            return info
    raise AssertionError(f"keyboard target not reached; seen={seen}")


def capture_focused(page, path: str, filename: str, out: Path, width: int, manifest: list):
    overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 2")
    if overflow:
        raise AssertionError(f"horizontal overflow at {width}px: {path}")
    target = out / filename
    page.screenshot(path=str(target), full_page=True)
    data = target.read_bytes()
    pixel_width, pixel_height = png_size(data)
    info = focus_info(page)
    manifest.append(
        {
            "file": filename,
            "path": path,
            "viewport": f"{width}x900",
            "pixels": f"{pixel_width}x{pixel_height}",
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "keyboard_focus": info,
        }
    )


def keyboard_main_flow(page, base: str, out: Path, manifest: list, port: int) -> dict:
    """Create, publish and export through keyboard navigation only.

    Scope: Chromium keyboard focus and activation. A screen reader and a full
    WCAG audit are intentionally out of scope for this artifact.
    """
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(base + "/new", wait_until="networkidle")
    title = tab_to(page, lambda info: info["name"] == "title")
    capture_focused(page, "/new", "18-keyboard-new-title-1280.png", out, 1280, manifest)
    page.keyboard.type("键盘退款流程")
    tab_to(page, lambda info: info["name"] == "goal")
    page.keyboard.type("只用键盘创建、发布并导出")
    tab_to(page, lambda info: info["tag"] == "BUTTON" and "创建草稿" in info["text"])
    page.keyboard.press("Enter")
    page.wait_for_url(re.compile(r"/flow/[a-f0-9]{12}"), timeout=10000)
    page.wait_for_load_state("networkidle")
    match = re.search(r"/flow/([a-f0-9]{12})", page.url)
    if not match:
        raise AssertionError(f"keyboard flow did not open: {page.url}")
    flow_id = match.group(1)
    if not server.STORE.get_flow(flow_id):
        raise AssertionError("keyboard flow missing from store")

    model_gate(port, flow_id)
    page.goto(base + f"/flow/{flow_id}", wait_until="networkidle")
    tab_to(page, lambda info: info["name"] == "note")
    page.keyboard.type("键盘发布证据")
    tab_to(page, lambda info: info["name"] == "confirm")
    page.keyboard.press("Space")
    checked = page.locator('input[name="confirm"]').is_checked()
    if not checked:
        raise AssertionError("keyboard did not check publish confirmation")
    tab_to(page, lambda info: info["tag"] == "BUTTON" and info["text"] == "发布")
    capture_focused(page, f"/flow/{flow_id}", "19-keyboard-publish-1280.png", out, 1280, manifest)
    page.keyboard.press("Enter")
    page.get_by_text("已发布").first.wait_for(timeout=10000)
    body = page.locator("body").inner_text()
    if "已发布" not in body:
        raise AssertionError("keyboard publish did not complete")

    page.set_viewport_size({"width": 390, "height": 900})
    page.goto(base + f"/flow/{flow_id}", wait_until="networkidle")
    tab_to(page, lambda info: info["tag"] == "A" and "导出 JSON" in info["text"])
    capture_focused(page, f"/flow/{flow_id}", "20-keyboard-export-390.png", out, 390, manifest)
    with page.expect_download() as download_info:
        page.keyboard.press("Enter")
    target = out / "keyboard-flow-export.json"
    download_info.value.save_as(str(target))
    data = target.read_bytes()
    exported = json.loads(data)
    if "sk-" in data.decode("utf-8", errors="ignore"):
        raise AssertionError("keyboard export leaked a key-like string")
    manifest.append(
        {
            "file": target.name,
            "path": f"/flow/{flow_id}/export",
            "viewport": "390x900",
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "flow_version": exported["flow"]["result"]["version"],
            "keyboard_flow": True,
        }
    )
    return {
        "keyboard_flow_id": flow_id,
        "keyboard_flow_version": exported["flow"]["result"]["version"],
        "keyboard_flow_status": exported["flow"]["result"]["status"],
        "keyboard_export": target.name,
        "keyboard_export_sha256": hashlib.sha256(data).hexdigest(),
        "keyboard_title_focus": title,
        "screen_reader_tested": False,
    }


def keyboard_confirmation_focus(page, base: str, location: str, out: Path, manifest: list) -> dict:
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(base + location, wait_until="networkidle")
    info = tab_to(page, lambda item: item["tag"] == "BUTTON" and "确认发送" in item["text"])
    capture_focused(page, location, "21-keyboard-confirm-1280.png", out, 1280, manifest)
    return info


def png_size(data: bytes) -> tuple[int, int]:
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return 0, 0
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


def capture(
    page,
    base: str,
    path: str,
    filename: str,
    out: Path,
    width: int,
    height: int,
    manifest: list,
    *,
    expand_trace: bool = False,
):
    page.set_viewport_size({"width": width, "height": height})
    page.goto(base + path, wait_until="networkidle")
    if expand_trace:
        page.evaluate(
            """() => {
              for (const item of document.querySelectorAll('details')) {
                const summary = item.querySelector('summary');
                if (summary && summary.innerText.includes('模型工具轨迹')) item.open = true;
              }
            }"""
        )
    overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 2")
    if overflow:
        offenders = page.evaluate(
            """() => [...document.querySelectorAll('*')]
              .filter(el => el.getBoundingClientRect().right > window.innerWidth + 2)
              .slice(0, 8)
              .map(el => `${el.tagName}.${el.className}`.slice(0, 120))"""
        )
        raise AssertionError(f"horizontal overflow at {width}px: {path}; {offenders}")
    controls = page.locator("input:not([type=hidden]), textarea, select").count()
    labelled = page.locator(
        "label input, label textarea, label select, "
        "input[aria-label], textarea[aria-label], select[aria-label]"
    ).count()
    if controls != labelled:
        raise AssertionError(f"unlabelled form control at {width}px: {path}; {labelled}/{controls}")
    target = out / filename
    page.screenshot(path=str(target), full_page=True)
    data = target.read_bytes()
    pixel_width, pixel_height = png_size(data)
    manifest.append(
        {
            "file": filename,
            "path": path,
            "viewport": f"{width}x{height}",
            "pixels": f"{pixel_width}x{pixel_height}",
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "labelled_controls": f"{labelled}/{controls}",
        }
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="artifacts/ui-evidence")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "evidence.db"
        server.STORE = Store(db)
        model_stub = ThreadingHTTPServer(("127.0.0.1", 0), EvidenceModel)
        model_thread = threading.Thread(target=model_stub.serve_forever, daemon=True)
        model_thread.start()
        model_url = f"http://127.0.0.1:{model_stub.server_address[1]}/v1"
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        port = httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"
        flow_id = ""
        version_id = ""
        pending_id = ""
        observe_pending_id = ""
        mobile_flow_id = ""
        mobile_meta: dict = {}
        try:
            status, headers, _ = post(port, "/demo", {})
            assert status == 303, status
            flow_id = headers["Location"].split("/flow/")[1].split("?")[0][:12]
            assert len(flow_id) == 12, flow_id
            result = server.STORE.get_flow(flow_id)["result"]
            all_pass = "\n".join(f"PASS {name}" for name in result["order"])
            configure_byok(port, model_url)
            model_gate(port, flow_id)
            status, _, _ = post(port, f"/flow/{flow_id}/act", {"action": "publish", "confirm": "1", "note": "浏览器证据"})
            assert status == 303, status
            versions = server.STORE.list_versions(flow_id)
            assert versions, "expected a published version"
            version_id = versions[0]["id"]
            status, headers, _ = post(port, f"/flow/{flow_id}/prepare/judge", {})
            assert status == 303, status
            pending_location = headers["Location"]
            pending_id = re.search(r"pending=([a-f0-9]{12})", pending_location).group(1)
            judge_pending = server.STORE.get_pending(pending_id, flow_id)
            assert judge_pending and judge_pending["send_digest"]

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page(viewport={"width": 1280, "height": 900})
                manifest: list[dict] = []
                capture(page, base, "/", "01-dashboard-1280.png", out, 1280, 900, manifest)
                capture(page, base, "/new", "02-new-flow-1280.png", out, 1280, 900, manifest)
                capture(page, base, f"/flow/{flow_id}", "03-flow-detail-1280.png", out, 1280, 900, manifest)
                capture(page, base, f"/flow/{flow_id}", "04-flow-detail-768.png", out, 768, 900, manifest)
                capture(page, base, f"/flow/{flow_id}", "05-flow-detail-390.png", out, 390, 900, manifest)
                capture(page, base, f"/flow/{flow_id}", "06-flow-detail-360.png", out, 360, 900, manifest)
                capture(page, base, "/settings", "07-settings-byok-1280.png", out, 1280, 900, manifest)
                capture(page, base, pending_location, "08-send-confirmation-1280.png", out, 1280, 900, manifest)
                capture(page, base, f"/flow/{flow_id}/version/{version_id}", "09-version-1280.png", out, 1280, 900, manifest)
                capture(page, base, "/help", "10-help-390.png", out, 390, 900, manifest)
                capture(page, base, pending_location, "11-send-confirmation-390.png", out, 390, 900, manifest)
                mobile_flow_id, mobile_meta = mobile_main_flow(page, base, out, manifest, port)
                keyboard_meta = keyboard_main_flow(page, base, out, manifest, port)
                keyboard_confirm = keyboard_confirmation_focus(page, base, pending_location, out, manifest)
                page.goto(base + pending_location, wait_until="networkidle")
                assert "TAIL-OBSERVE" not in page.locator("body").inner_text()
                browser.close()
            (out / "manifest.json").write_text(
                json.dumps(
                    {
                        "files": manifest,
                        "flow_id": flow_id,
                        "version_id": version_id,
                        **keyboard_meta,
                        "keyboard_confirmation_focus": keyboard_confirm,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )

            post(port, f"/flow/{flow_id}/pending/{pending_id}/cancel", {})
            pending_id = ""
            observe_text = all_pass + "\nTAIL-OBSERVE-MUST-BE-VISIBLE"
            before_tail = EvidenceModel.calls
            status, headers, _ = post(port, f"/flow/{flow_id}/prepare/observe", {"output": observe_text})
            assert status == 303, status
            observe_pending_id = pending_from(headers)
            status, headers, _ = post(port, f"/flow/{flow_id}/pending/{observe_pending_id}/confirm", {})
            assert status == 303, status
            continuation_id = pending_from(headers)
            continuation_location = f"/flow/{flow_id}?pending={continuation_id}"
            assert EvidenceModel.calls - before_tail == 1, EvidenceModel.calls - before_tail

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page(viewport={"width": 390, "height": 900})
                page.goto(base + continuation_location, wait_until="networkidle")
                body = page.locator("body").inner_text()
                assert "第 2/3 次请求" in body
                assert "TAIL-OBSERVE-MUST-BE-VISIBLE" in body
                capture(
                    page,
                    base,
                    continuation_location,
                    "17-observe-continuation-390.png",
                    out,
                    390,
                    900,
                    manifest,
                )
                message = page.locator("details[open] pre").first
                message.evaluate("(el) => { el.scrollTop = el.scrollHeight; }")
                message.scroll_into_view_if_needed()
                tail = out / "17b-observe-continuation-tail-390.png"
                page.screenshot(path=str(tail))
                tail_data = tail.read_bytes()
                tail_width, tail_height = png_size(tail_data)
                assert tail_data.startswith(b"\x89PNG\r\n\x1a\n") and tail_width == 390, tail_width
                manifest.append(
                    {
                        "file": tail.name,
                        "path": continuation_location,
                        "viewport": "390x900",
                        "pixels": f"{tail_width}x{tail_height}",
                        "bytes": len(tail_data),
                        "sha256": hashlib.sha256(tail_data).hexdigest(),
                        "tail_visible": True,
                    }
                )
                browser.close()

            status, _, _ = post(port, f"/flow/{flow_id}/pending/{continuation_id}/confirm", {})
            assert status == 303, status
            assert EvidenceModel.calls - before_tail == 2, EvidenceModel.calls - before_tail
            flow_after = server.STORE.get_flow(flow_id)
            assert flow_after["result"]["verification"]["status"] == "passed"
            run = server.STORE.list_runs(flow_id)[0]
            trace = run["output"].get("_trace", [])
            assert len(trace) == 2 and trace[0]["tool"] == "read_validation_output"

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page(viewport={"width": 1280, "height": 900})
                capture(
                    page,
                    base,
                    f"/flow/{flow_id}",
                    "12-observe-trace-1280.png",
                    out,
                    1280,
                    900,
                    manifest,
                    expand_trace=True,
                )
                capture(
                    page,
                    base,
                    f"/flow/{flow_id}",
                    "13-observe-trace-390.png",
                    out,
                    390,
                    900,
                    manifest,
                    expand_trace=True,
                )
                page.goto(base + "/", wait_until="networkidle")
                assert "退款流程，先演练再发布" in page.locator("body").inner_text()
                browser.close()
            assert any(item["file"] == "17b-observe-continuation-tail-390.png" for item in manifest)
            (out / "manifest.json").write_text(
                json.dumps(
                    {
                        "files": manifest,
                        "flow_id": flow_id,
                        "version_id": version_id,
                        "flow_version": flow_after["result"]["version"],
                        "flow_digest": server.STORE.flow_digest(flow_after["result"]),
                        "judge_send_digest": judge_pending["send_digest"],
                        "observe_status": flow_after["result"]["verification"]["status"],
                        "observe_trace_steps": len(trace),
                        "observe_confirmation_requests": 2,
                        "model_calls": EvidenceModel.calls,
                        "full_pass_tail": "TAIL-OBSERVE-MUST-BE-VISIBLE",
                        "mobile_flow_id": mobile_flow_id,
                        **mobile_meta,
                        **keyboard_meta,
                        "keyboard_confirmation_focus": keyboard_confirm,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            print(
                json.dumps(
                    {
                        "files": len(manifest),
                        "flow_id": flow_id,
                        "version_id": version_id,
                        "trace_steps": len(trace),
                        "mobile_flow_id": mobile_flow_id,
                    },
                    ensure_ascii=False,
                )
            )
        finally:
            if flow_id and pending_id:
                post(port, f"/flow/{flow_id}/pending/{pending_id}/cancel", {})
            httpd.shutdown()
            httpd.server_close()
            model_stub.shutdown()
            model_stub.server_close()


if __name__ == "__main__":
    main()
