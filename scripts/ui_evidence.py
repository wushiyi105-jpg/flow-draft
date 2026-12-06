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
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.sync_api import sync_playwright

from app import server
from app.store import Store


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


def capture(page, base: str, path: str, filename: str, out: Path, width: int, height: int, manifest: list):
    page.set_viewport_size({"width": width, "height": height})
    page.goto(base + path, wait_until="networkidle")
    overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 2")
    if overflow:
        offenders = page.evaluate(
            """() => [...document.querySelectorAll('*')]
              .filter(el => el.getBoundingClientRect().right > window.innerWidth + 2)
              .slice(0, 8)
              .map(el => `${el.tagName}.${el.className}`.slice(0, 120))"""
        )
        raise AssertionError(f"horizontal overflow at {width}px: {path}; {offenders}")
    target = out / filename
    page.screenshot(path=str(target), full_page=True)
    data = target.read_bytes()
    manifest.append(
        {
            "file": filename,
            "path": path,
            "viewport": f"{width}x{height}",
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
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
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        port = httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"
        flow_id = ""
        version_id = ""
        pending_id = ""
        try:
            status, headers, _ = post(port, "/demo", {})
            assert status == 303, status
            flow_id = headers["Location"].split("/flow/")[1].split("?")[0][:12]
            assert len(flow_id) == 12, flow_id
            result = server.STORE.get_flow(flow_id)["result"]
            post(port, f"/flow/{flow_id}/act", {"action": "simulate"})
            all_pass = "\n".join(f"PASS {name}" for name in result["order"])
            post(port, f"/flow/{flow_id}/act", {"action": "observe", "output": all_pass})
            status, _, _ = post(port, f"/flow/{flow_id}/act", {"action": "publish", "confirm": "1", "note": "浏览器证据"})
            assert status == 303, status
            versions = server.STORE.list_versions(flow_id)
            assert versions, "expected a published version"
            version_id = versions[0]["id"]
            status, _, _ = post(
                port,
                "/settings",
                {
                    "provider_mode": "byok",
                    "base_url": "http://127.0.0.1:9/v1",
                    "model_name": "synthetic-model",
                    "api_key": "sk-evidence-only-9999",
                    "timeout_seconds": "5",
                    "max_output_tokens": "600",
                    "daily_run_limit": "5",
                    "note": "仅用于发送确认截图，不调用端点",
                },
            )
            assert status == 303, status
            status, headers, _ = post(port, f"/flow/{flow_id}/prepare/judge", {})
            assert status == 303, status
            pending_location = headers["Location"]
            pending_id = re.search(r"pending=([a-f0-9]{12})", pending_location).group(1)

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
                page.goto(base + "/", wait_until="networkidle")
                assert "退款流程，先演练再发布" in page.locator("body").inner_text()
                browser.close()
            (out / "manifest.json").write_text(
                json.dumps({"files": manifest, "flow_id": flow_id, "version_id": version_id}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            print(json.dumps({"files": len(manifest), "flow_id": flow_id, "version_id": version_id}, ensure_ascii=False))
        finally:
            if flow_id and pending_id:
                post(port, f"/flow/{flow_id}/pending/{pending_id}/cancel", {})
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    main()
