from __future__ import annotations

import json
import re
from collections.abc import Callable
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
        '先调用 read_validation_output 读取用户粘贴的演练文本，再把文本中的逐节点 PASS/FAIL '
        '解释为候选说明。不得创造未出现的 PASS，不得把模型判断当成已核验证据；'
        '最终只能返回 {"notes":["解释候选"]}，证据状态由本机按授权版本重算。'
    ),
}
MAX_MODEL_STEPS = 3
TOOL_CATALOG = [
    {"name": "read_flow", "description": "读取授权流程的标题、目标、上限、节点、依赖、顺序和指标"},
    {"name": "read_checks", "description": "读取拓扑、审批、财务、SLA、金额检查与风险发现"},
    {"name": "read_verification", "description": "读取当前流程的演练证据和模拟顺序"},
    {"name": "read_validation_output", "description": "读取用户为本次 observe 授权粘贴的演练文本"},
]
TOOL_NAMES = {item["name"] for item in TOOL_CATALOG}
STEP_SCHEMA = {
    "action": "tool 或 finish",
    "tool": "action=tool 时必须是 read_flow/read_checks/read_verification/read_validation_output",
    "arguments": "工具参数对象，当前只读工具不需要参数",
    "result": "action=finish 时放该能力的最终 JSON",
    "reason": "一句话说明为什么选这个工具或结束",
}
FINISH_SCHEMA = {
    "judge": '{"verdict":"ready|review|blocked","reason":"","evidence":[]}',
    "explain": '{"narrative":"","bottleneck":"","critical_path":[],"findings":[]}',
    "generate": '{"checklist":[],"cases":[{"name":"","input":"","expected":""}]}',
    "observe": '{"notes":["候选解释，不是证据状态"]}',
}


class ModelPlanError(ValueError):
    """The bounded model/tool loop could not reach a valid finish."""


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


def messages_for(
    result: dict[str, Any],
    capability: str,
    payload: dict[str, Any] | None = None,
    *,
    max_steps: int = MAX_MODEL_STEPS,
) -> list[dict[str, str]]:
    if capability not in INSTRUCTIONS:
        raise ValueError("未知能力")
    payload = payload or {}
    user: dict[str, Any] = {
        "task": capability,
        "instruction": INSTRUCTIONS[capability],
        "flow": snapshot(result),
        "tools": TOOL_CATALOG,
        "max_steps": max_steps,
        "step_schema": STEP_SCHEMA,
        "finish_schema": FINISH_SCHEMA[capability],
        "rules": [
            "每次只返回一步：先调用一个登记工具，读取真实观察后再决定下一步。",
            f"最多 {max_steps} 步；finish 前至少调用一次登记工具。",
            "observe 必须先调用 read_validation_output；模型不能创造 PASS/FAIL 证据。",
            "正式发布要求当前版本的模型观察证据和模型判断；本地规则结果只是草稿。",
            "不得请求 shell、文件写入、网络或任何有副作用的工具。",
        ],
    }
    if capability == "observe":
        text = str(payload.get("output", ""))
        user["observed_output_available"] = bool(text.strip())
        user["observed_output_chars"] = len(text)
        user["observed_output_digest"] = domain.digest(text) if text else ""
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
    ]


def preview_text(
    result: dict[str, Any],
    capability: str,
    settings: dict[str, Any],
    *,
    step: int = 1,
    max_steps: int = MAX_MODEL_STEPS,
) -> str:
    label = next(item["label"] for item in domain.CAPABILITIES if item["key"] == capability)
    return (
        f"这是第 {step}/{max_steps} 次模型请求：将把流程《{result['title']}》的已确认快照和完整消息发送给 "
        f"{settings.get('model_name') or '模型'}，执行「{label}」能力。"
        "每次后续请求都会单独生成确认页；确认前不会联网。"
    )


def continuation_preview(step: int, max_steps: int, tool: str) -> str:
    return (
        f"这是第 {step}/{max_steps} 次模型请求：上一步 {tool or '工具'} 的完整返回已加入消息，"
        "请核对下方完整消息后再确认发送。"
    )



def send_digest(messages: list[dict[str, str]]) -> str:
    return domain.digest(messages)


def request_for(settings: dict[str, Any], messages: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "endpoint": endpoint(settings["base_url"]),
        "model": settings["model_name"],
        "messages": messages,
        "max_tokens": int(settings["max_output_tokens"]),
        "timeout": int(settings["timeout_seconds"]),
        "max_steps": MAX_MODEL_STEPS,
    }


def run_local(store: Any, flow: dict[str, Any], capability: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Explicit local-rule draft. It is never a formal model result or publish gate."""
    output = domain.capability(flow["result"], capability, payload)
    output["_meta"] = {
        "provider": "local-draft",
        "draft": True,
        "formal": False,
        "notice": "本地确定性规则草稿，不调用模型，不作为正式发布依据",
    }
    output["draft"] = True
    store.save_run(flow["id"], capability, payload or {}, output, provider="local-draft")
    return output


def model_ready(settings: dict[str, Any]) -> bool:
    return bool(
        settings.get("provider_mode") == "byok"
        and str(settings.get("base_url", "")).strip()
        and str(settings.get("model_name", "")).strip() not in {"", "flow-draft-local"}
        and settings.get("has_api_key")
    )


def _extract_json(content: str) -> dict[str, Any]:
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
    if not isinstance(data, dict):
        raise TypeError("模型返回的 JSON 必须是对象")
    return data


def parse_payload(data: dict[str, Any], capability: str, result: dict[str, Any]) -> dict[str, Any]:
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
        claimed_passed = [str(item)[:60] for item in (data.get("passed") or []) if str(item) in names]
        claimed_failed = [str(item)[:60] for item in (data.get("failed") or []) if str(item) in names]
        return {
            "status": "unverified",
            "passed": [],
            "failed": [],
            "missing": list(result["order"]),
            "conflicts": [],
            "unknown": [],
            "notes": [str(item)[:300] for item in (data.get("notes") or [])][:10],
            "order": list(result["order"]),
            "flow_version": int(result.get("version", 0)),
            "flow_revision": int(result.get("revision", 0)),
            "authoritative": False,
            "model_claim": {
                "status": str(data.get("status", ""))[:40],
                "passed": claimed_passed,
                "failed": claimed_failed,
            },
        }
    raise ValueError("未知能力")


def parse_remote(content: str, capability: str, result: dict[str, Any]) -> dict[str, Any]:
    return parse_payload(_extract_json(content), capability, result)


def result_from_model(model_result: ModelResult, capability: str, result: dict[str, Any]) -> dict[str, Any]:
    parsed = parse_remote(model_result.content, capability, result)
    parsed["_meta"] = {
        "provider": "byok",
        "input_tokens": model_result.input_tokens,
        "output_tokens": model_result.output_tokens,
        "latency_ms": model_result.latency_ms,
    }
    return parsed


def _observation_preview(value: Any, limit: int = 400) -> Any:
    if isinstance(value, str):
        return value[:limit] + ("…" if len(value) > limit else "")
    if isinstance(value, list):
        return value[:20]
    if isinstance(value, dict):
        return {key: _observation_preview(item, limit) for key, item in list(value.items())[:20]}
    return value


def execute_tool(name: str, result: dict[str, Any], payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Execute only the four registered read-only tools against the authorized snapshot."""
    if name not in TOOL_NAMES:
        raise ModelPlanError(f"未登记的模型工具：{name}")
    payload = payload or {}
    if name == "read_flow":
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
            "order": result["order"],
            "nodes": result["nodes"],
        }
    if name == "read_checks":
        return {
            "checks": result.get("checks", []),
            "findings": result.get("findings", []),
            "risk": result.get("risk"),
            "decision": result.get("decision"),
        }
    if name == "read_verification":
        return {
            "verification": result.get("verification", {}),
            "simulation": result.get("simulation", []),
        }
    if name == "read_validation_output":
        text = str(payload.get("output", ""))
        return {
            "characters": len(text),
            "digest": domain.digest(text) if text else "",
            "text": text,
        }
    raise ModelPlanError(f"未登记的模型工具：{name}")


def parse_step(content: str) -> dict[str, Any]:
    data = _extract_json(content)
    action = str(data.get("action", "")).strip()
    if not action:
        if "tool" in data:
            action = "tool"
        elif "result" in data:
            action = "finish"
    reason = str(data.get("reason", ""))[:500]
    if action == "tool":
        tool = str(data.get("tool", "")).strip()
        if tool not in TOOL_NAMES:
            raise ModelPlanError(f"未登记的模型工具：{tool}")
        arguments = data.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise ModelPlanError("模型工具参数必须是对象")
        return {"action": "tool", "tool": tool, "arguments": arguments, "reason": reason}
    if action == "finish":
        final = data.get("result")
        if not isinstance(final, dict):
            final = {key: value for key, value in data.items() if key not in {"action", "reason"}}
        if not final:
            raise ModelPlanError("模型 finish 缺少 result")
        return {"action": "finish", "result": final, "reason": reason}
    raise ModelPlanError("模型步骤必须是 action=tool 或 action=finish")


def run_model_step(
    result: dict[str, Any],
    capability: str,
    payload: dict[str, Any] | None,
    *,
    messages: list[dict[str, str]],
    step: int,
    max_steps: int,
    trace: list[dict[str, Any]],
    complete: Callable[..., ModelResult],
    max_tokens: int,
) -> dict[str, Any]:
    """Run exactly one model request.

    The caller persists the returned ``messages`` for a tool step and must obtain
    a new human confirmation before sending that exact list. No hidden loop exists
    at the network boundary.
    """
    if capability not in INSTRUCTIONS:
        raise ValueError("未知能力")
    response = complete(messages=messages, max_tokens=max_tokens)
    parsed = parse_step(response.content)
    record: dict[str, Any] = {
        "step": step,
        "max_steps": max_steps,
        "input_digest": domain.digest(messages),
        "decision": parsed["action"],
        "reason": parsed["reason"],
        "termination": "",
    }
    if parsed["action"] == "tool":
        tool = parsed["tool"]
        observation = execute_tool(tool, result, payload)
        record.update(
            {
                "tool": tool,
                "arguments": parsed["arguments"],
                "observation_digest": domain.digest(observation),
                "observation": _observation_preview(observation),
                "termination": "continue",
            }
        )
        next_messages = messages + [
            {"role": "assistant", "content": response.content},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "step": step,
                        "max_steps": max_steps,
                        "observation": observation,
                        "next": "根据真实观察选择下一个登记工具，或 finish",
                    },
                    ensure_ascii=False,
                ),
            },
        ]
        return {
            "action": "tool",
            "record": record,
            "trace": trace + [record],
            "messages": next_messages,
            "response": response,
        }

    next_trace = trace + [record]
    tool_steps = [item for item in trace if item.get("tool")]
    if not tool_steps:
        record["termination"] = "finish_without_observation"
        error = ModelPlanError("模型在读取登记工具前就结束")
        error.trace = next_trace
        raise error
    if capability == "observe" and not any(item.get("tool") == "read_validation_output" for item in trace):
        record["termination"] = "finish_without_validation_observation"
        error = ModelPlanError("模型在读取演练文本前就结束")
        error.trace = next_trace
        raise error
    output = parse_payload(parsed["result"], capability, result)
    record["termination"] = "finish"
    return {
        "action": "finish",
        "record": record,
        "trace": next_trace,
        "output": output,
        "response": response,
    }


def run_model_loop(
    result: dict[str, Any],
    capability: str,
    payload: dict[str, Any] | None,
    *,
    complete: Callable[..., ModelResult],
    max_tokens: int,
    max_steps: int = MAX_MODEL_STEPS,
) -> dict[str, Any]:
    """In-process bounded loop used by tests and embedding callers.

    The HTTP workbench uses :func:`run_model_step` and persists a separate pending
    confirmation between steps; this helper keeps the same bounded semantics for
    direct API users.
    """
    if capability not in INSTRUCTIONS:
        raise ValueError("未知能力")
    messages = messages_for(result, capability, payload, max_steps=max_steps)
    trace: list[dict[str, Any]] = []
    input_tokens = 0
    output_tokens = 0
    latency_ms = 0
    for step in range(1, max_steps + 1):
        outcome = run_model_step(
            result,
            capability,
            payload,
            messages=messages,
            step=step,
            max_steps=max_steps,
            trace=trace,
            complete=complete,
            max_tokens=max_tokens,
        )
        response = outcome["response"]
        input_tokens += response.input_tokens
        output_tokens += response.output_tokens
        latency_ms += response.latency_ms
        trace = outcome["trace"]
        if outcome["action"] == "tool":
            messages = outcome["messages"]
            continue
        output = outcome["output"]
        output["_trace"] = trace
        output["_usage"] = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "latency_ms": latency_ms,
            "steps": len(trace),
            "max_steps": max_steps,
        }
        return output
    trace.append(
        {
            "step": max_steps + 1,
            "max_steps": max_steps,
            "decision": "max_steps",
            "reason": "达到模型工具步数上限仍未 finish",
            "termination": "max_steps",
        }
    )
    error = ModelPlanError("模型超过工具步数上限仍未 finish")
    error.trace = trace
    raise error
