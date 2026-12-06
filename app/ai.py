from __future__ import annotations

import json
import re
from typing import Any

from . import domain
from .model import ModelResult, endpoint

SYSTEM = (
    "你是 Flow Draft 的退款审批流程审阅助手。你只分析流程结构、风险和演练证据，"
    "不执行真实退款，不承诺业务结果。必须只返回一个 JSON 对象，不要 Markdown 代码围栏。"
)
INSTRUCTIONS = {
    "judge": (
        '返回 {"verdict":"ready|review|blocked","reason":"一句话依据",'
        '"evidence":["最多 4 条证据"]}。ready 只能在拓扑有效、无高风险且演练通过时给出。'
    ),
    "explain": (
        '返回 {"narrative":"不超过 120 字","bottleneck":"节点名","critical_path":["节点"],'
        '"findings":["最多 4 条"]}。'
    ),
    "generate": (
        '返回 {"checklist":["4 到 6 条"],"cases":[{"name":"","input":"","expected":""}]}，'
        "用例必须覆盖金额超限、审批分离和通知归档。"
    ),
    "observe": (
        '根据用户粘贴的演练输出返回 {"status":"passed|failed|partial|unverified",'
        '"passed":["节点"],"failed":["节点"],"notes":["说明"]}；不能编造未出现的 PASS。'
    ),
}


def snapshot(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": result["title"],
        "goal": result["goal"],
        "owner": result["owner"],
        "refund_ceiling": result["refund_ceiling"],
        "version": result["version"],
        "status": result["status"],
        "risk": result["risk"],
        "decision": result["decision"],
        "metrics": result["metrics"],
        "nodes": result["nodes"],
        "order": result["order"],
        "verification": result.get("verification", {}),
    }


def messages_for(result: dict[str, Any], capability: str, payload: dict[str, Any] | None = None) -> list[dict[str, str]]:
    if capability not in INSTRUCTIONS:
        raise ValueError("未知能力")
    user = {
        "task": capability,
        "instruction": INSTRUCTIONS[capability],
        "flow": snapshot(result),
    }
    if capability == "observe":
        user["observed_output"] = str((payload or {}).get("output", ""))[:12000]
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
    ]


def preview_text(result: dict[str, Any], capability: str, settings: dict[str, Any]) -> str:
    label = next(item["label"] for item in domain.CAPABILITIES if item["key"] == capability)
    return (
        f"将把流程《{result['title']}》的标题、目标、退款上限、{len(result['nodes'])} 个节点、"
        f"依赖、风险与演练状态发送给 {settings.get('model_name') or '模型'}，"
        f"执行「{label}」能力。不会发送 API Key、数据库或其他流程。确认前不会联网。"
    )


def request_for(settings: dict[str, Any], messages: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "endpoint": endpoint(settings["base_url"]),
        "model": settings["model_name"],
        "messages": messages,
        "max_tokens": int(settings["max_output_tokens"]),
        "timeout": int(settings["timeout_seconds"]),
    }


def run_local(store: Any, flow: dict[str, Any], capability: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    output = domain.capability(flow["result"], capability, payload)
    store.save_run(flow["id"], capability, payload or {}, output, provider="local")
    return output


def parse_remote(content: str, capability: str, result: dict[str, Any]) -> dict[str, Any]:
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        raise ValueError("模型没有返回 JSON 对象")
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise ValueError("模型返回的 JSON 无法解析") from exc
    names = {node["name"] for node in result["nodes"]}
    if capability == "judge":
        verdict = str(data.get("verdict", "")).strip()
        if verdict not in {"ready", "review", "blocked"}:
            raise ValueError("模型返回的 verdict 不合法")
        evidence = [str(item)[:300] for item in (data.get("evidence") or [])][:6]
        return {"verdict": verdict, "reason": str(data.get("reason", ""))[:500], "evidence": evidence}
    if capability == "explain":
        path = [str(item) for item in (data.get("critical_path") or [])]
        return {
            "narrative": str(data.get("narrative", ""))[:800],
            "bottleneck": str(data.get("bottleneck", ""))[:120],
            "critical_path": path[:30],
            "findings": [str(item)[:300] for item in (data.get("findings") or [])][:6],
        }
    if capability == "generate":
        cases = []
        for item in (data.get("cases") or [])[:20]:
            if not isinstance(item, dict):
                continue
            cases.append(
                {
                    "name": str(item.get("name", ""))[:160],
                    "input": str(item.get("input", ""))[:500],
                    "expected": str(item.get("expected", ""))[:500],
                }
            )
        return {
            "checklist": [str(item)[:300] for item in (data.get("checklist") or [])][:10],
            "cases": cases,
            "handoff": "模型建议仅作审阅参考，执行结果需用 PASS/FAIL 行回填。",
        }
    if capability == "observe":
        passed = [str(item) for item in (data.get("passed") or []) if str(item) in names]
        failed = [str(item) for item in (data.get("failed") or []) if str(item) in names]
        status = str(data.get("status", "")).strip()
        if status not in {"passed", "failed", "partial", "unverified"}:
            status = "failed" if failed else "partial" if passed else "unverified"
        return {
            "status": status,
            "passed": passed,
            "failed": failed,
            "missing": [name for name in result["order"] if name not in passed and name not in failed],
            "notes": [str(item)[:300] for item in (data.get("notes") or [])][:10],
        }
    raise ValueError("未知能力")


def result_from_model(model_result: ModelResult, capability: str, result: dict[str, Any]) -> dict[str, Any]:
    parsed = parse_remote(model_result.content, capability, result)
    parsed["_meta"] = {
        "provider": "byok",
        "input_tokens": model_result.input_tokens,
        "output_tokens": model_result.output_tokens,
        "latency_ms": model_result.latency_ms,
    }
    return parsed
