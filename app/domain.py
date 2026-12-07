from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

TITLE = "Flow Draft"
TAGLINE = "把退款审批目标拆成可追溯的版本化流程，在发布前做拓扑、风险与演练校验。"
KIND = "refund_workflow"
VERSION = "0.5.1"
CAPABILITIES = [
    {"key": "judge", "label": "判断", "hint": "判断流程是否可以进入发布评审"},
    {"key": "explain", "label": "解释", "hint": "解释关键路径、瓶颈和风险来源"},
    {"key": "generate", "label": "生成", "hint": "生成审批清单和演练用例"},
    {"key": "observe", "label": "观察", "hint": "把演练结果回填为流程证据"},
]
KINDS = ("start", "action", "approval", "end", "notify")
KIND_LABEL = {
    "start": "起点",
    "action": "处理",
    "approval": "审批",
    "end": "终点",
    "notify": "通知",
}
DEFAULT_NODES = (
    "提交退款申请 | 客服 |  | 10 | start\n"
    "核对订单与金额 | 客服 | 提交退款申请 | 30 | action\n"
    "主管审批 | 客服主管 | 核对订单与金额 | 60 | approval\n"
    "财务复核 | 财务 | 主管审批 | 45 | approval\n"
    "通知客户并归档 | 客服 | 财务复核 | 10 | end"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def digest(value: Any) -> str:
    """Stable SHA-256 for snapshots and send payloads (no secret material)."""
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def core_digest(result: dict[str, Any]) -> str:
    """Digest of the business-defining fields a model judgment must bind.

    Runtime timestamps and transient prose are excluded so a fresh judgment is
    not invalidated by a harmless re-render, while any node, version, revision,
    goal, amount or verification change invalidates it.
    """
    verification = result.get("verification", {})
    projection = {
        "title": result.get("title", ""),
        "goal": result.get("goal", ""),
        "owner": result.get("owner", ""),
        "refund_ceiling": result.get("refund_ceiling", 0),
        "version": int(result.get("version", 0)),
        "revision": int(result.get("revision", 0)),
        "status": result.get("status", ""),
        "nodes": [
            {
                "name": node.get("name", ""),
                "role": node.get("role", ""),
                "depends_on": list(node.get("depends_on", [])),
                "sla_minutes": int(node.get("sla_minutes", 0)),
                "kind": node.get("kind", ""),
            }
            for node in result.get("nodes", [])
        ],
        "order": list(result.get("order", [])),
        "verification": {
            "status": verification.get("status", ""),
            "order": list(verification.get("order", [])),
            "flow_version": int(verification.get("flow_version", -1)),
            "flow_revision": int(verification.get("flow_revision", -1)),
            "model_supported": bool(verification.get("model_supported", False)),
        },
    }
    return digest(projection)


def _parse_int(raw: Any, label: str, default: int, low: int, high: int) -> int:
    text = str(raw if raw not in (None, "") else default).strip()
    try:
        value = int(text)
    except ValueError as exc:
        raise ValueError(f"{label}必须是整数") from exc
    if not low <= value <= high:
        raise ValueError(f"{label}必须在 {low} 到 {high} 之间")
    return value


def _parse_amount(raw: Any) -> float:
    text = str(raw if raw not in (None, "") else "0").strip().replace(",", "")
    try:
        value = float(text)
    except ValueError as exc:
        raise ValueError("单笔退款上限必须是数字") from exc
    if value < 0 or value > 1_000_000:
        raise ValueError("单笔退款上限必须在 0 到 1000000 之间")
    return round(value, 2)


def _parse_nodes(raw: str, *, legacy: bool = False) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    for line_no, line in enumerate(str(raw).splitlines(), 1):
        if not line.strip():
            continue
        parts = [part.strip() for part in line.split("|")]
        name = parts[0]
        if not name:
            raise ValueError(f"第 {line_no} 行缺少节点名称")
        if len(name) > 60:
            raise ValueError(f"节点名称过长：{name[:20]}…")
        if legacy:
            role, deps_raw, sla_raw, kind = "待指派", parts[1] if len(parts) > 1 else "", "30", ""
        else:
            role = parts[1] if len(parts) > 1 and parts[1] else "待指派"
            deps_raw = parts[2] if len(parts) > 2 else ""
            sla_raw = parts[3] if len(parts) > 3 else "30"
            kind = parts[4].lower() if len(parts) > 4 else ""
        if len(role) > 40:
            raise ValueError(f"节点角色过长：{role[:20]}…")
        deps = [item.strip() for item in deps_raw.split(",") if item.strip()]
        if name in deps:
            raise ValueError(f"节点不能依赖自己：{name}")
        if kind and kind not in KINDS:
            raise ValueError(f"未知节点类型：{kind}")
        nodes.append(
            {
                "name": name,
                "role": role,
                "depends_on": deps,
                "sla_minutes": _parse_int(sla_raw, f"{name} 的 SLA", 30, 1, 1440),
                "kind": kind,
            }
        )
    if len(nodes) < 2:
        raise ValueError("至少需要两个节点")
    names = [node["name"] for node in nodes]
    if len(names) != len(set(names)):
        raise ValueError("节点名称不能重复")
    known = set(names)
    for node in nodes:
        missing = [dep for dep in node["depends_on"] if dep not in known]
        if missing:
            raise ValueError(f"{node['name']} 依赖不存在：{', '.join(missing)}")
    _order(nodes)
    _assign_kinds(nodes)
    return nodes


def _order(nodes: list[dict[str, Any]]) -> list[str]:
    remaining = {node["name"]: set(node["depends_on"]) for node in nodes}
    order: list[str] = []
    while remaining:
        ready = sorted(name for name, deps in remaining.items() if not deps)
        if not ready:
            raise ValueError("检测到循环依赖，无法生成执行顺序")
        for name in ready:
            order.append(name)
            remaining.pop(name)
        for deps in remaining.values():
            deps.difference_update(ready)
    return order


def _assign_kinds(nodes: list[dict[str, Any]]) -> None:
    children: dict[str, int] = {node["name"]: 0 for node in nodes}
    for node in nodes:
        for dep in node["depends_on"]:
            children[dep] += 1
    explicit_start = [node for node in nodes if node["kind"] == "start"]
    explicit_end = [node for node in nodes if node["kind"] == "end"]
    if len(explicit_start) > 1:
        raise ValueError("只能标记一个起点")
    if len(explicit_end) > 1:
        raise ValueError("只能标记一个终点")
    roots = [node for node in nodes if not node["depends_on"]]
    terminals = [node for node in nodes if children[node["name"]] == 0]
    if len(roots) != 1:
        raise ValueError("流程必须只有一个起点；多个入口请用汇总节点合并")
    if len(terminals) != 1:
        raise ValueError("流程必须只有一个终点；多个出口请用汇总节点合并")
    for node in nodes:
        if node is roots[0] and not node["kind"]:
            node["kind"] = "start"
        if node is terminals[0] and not node["kind"]:
            node["kind"] = "end"
        if not node["kind"]:
            node["kind"] = "action"
    if roots[0]["kind"] != "start":
        raise ValueError("无依赖节点必须标记为起点")
    if terminals[0]["kind"] != "end":
        raise ValueError("无后续节点必须标记为终点")


def _metrics(nodes: list[dict[str, Any]], order: list[str]) -> dict[str, Any]:
    by_name = {node["name"]: node for node in nodes}
    finish: dict[str, int] = {}
    for name in order:
        node = by_name[name]
        start = max((finish[dep] for dep in node["depends_on"]), default=0)
        finish[name] = start + node["sla_minutes"]
    critical = max(finish.values(), default=0)
    approval_count = sum(1 for node in nodes if node["kind"] == "approval")
    return {
        "nodes": len(nodes),
        "edges": sum(len(node["depends_on"]) for node in nodes),
        "approval_count": approval_count,
        "roles": sorted({node["role"] for node in nodes}),
        "critical_path_minutes": critical,
        "total_sla_minutes": sum(node["sla_minutes"] for node in nodes),
    }


def _risk(metrics: dict[str, Any], refund_ceiling: float) -> tuple[str, list[str]]:
    score = 0
    findings: list[str] = []
    if refund_ceiling > 10_000:
        score += 2
        findings.append("单笔退款上限超过 10000，需要更高层级复核")
    elif refund_ceiling > 5_000:
        score += 1
        findings.append("单笔退款上限超过 5000，建议保留财务复核")
    if metrics["approval_count"] == 0:
        score += 3
        findings.append("没有审批节点，退款动作缺少人工把关")
    elif metrics["approval_count"] == 1:
        score += 1
        findings.append("只有一级审批，高金额场景可能需要升级")
    if "财务" not in metrics["roles"]:
        score += 1
        findings.append("没有财务角色参与，金额核对责任不清晰")
    if metrics["critical_path_minutes"] > 240:
        score += 1
        findings.append("关键路径超过 4 小时，客户等待时间偏长")
    if metrics["nodes"] > 10:
        score += 1
        findings.append("节点超过 10 个，建议合并低价值环节")
    risk = "high" if score >= 4 else "medium" if score >= 2 else "low"
    if not findings:
        findings.append("未发现结构性高风险，仍建议用真实订单演练")
    return risk, findings


def _checks(metrics: dict[str, Any], refund_ceiling: float, nodes: list[dict[str, Any]]) -> list[dict[str, str]]:
    roles = set(metrics["roles"])
    has_end = any(node["kind"] == "end" for node in nodes)
    return [
        {"key": "topology", "label": "拓扑与循环", "status": "pass", "detail": "依赖完整，已生成稳定执行顺序"},
        {"key": "start_end", "label": "起点与终点", "status": "pass" if has_end else "fail", "detail": "单起点、单终点"},
        {
            "key": "approval",
            "label": "审批把关",
            "status": "pass" if metrics["approval_count"] >= 2 else "warn",
            "detail": f"{metrics['approval_count']} 个审批节点",
        },
        {
            "key": "finance",
            "label": "财务角色",
            "status": "pass" if "财务" in roles else "warn",
            "detail": "财务参与金额核对" if "财务" in roles else "未发现财务角色",
        },
        {
            "key": "sla",
            "label": "关键路径时延",
            "status": "pass" if metrics["critical_path_minutes"] <= 240 else "warn",
            "detail": f"{metrics['critical_path_minutes']} 分钟",
        },
        {
            "key": "amount",
            "label": "退款金额上限",
            "status": "pass" if refund_ceiling <= 10_000 else "warn",
            "detail": f"¥{refund_ceiling:,.2f}",
        },
    ]


def create(payload: dict[str, Any], *, version: int = 0, status: str = "draft") -> dict[str, Any]:
    title = str(payload.get("title", "")).strip()
    goal = str(payload.get("goal", "")).strip()
    owner = str(payload.get("owner", "")).strip() or "未指派"
    if not title:
        raise ValueError("流程名称不能为空")
    if len(title) > 80:
        raise ValueError("流程名称不能超过 80 字")
    if not goal:
        raise ValueError("目标不能为空")
    if len(goal) > 240:
        raise ValueError("目标不能超过 240 字")
    raw_nodes = payload.get("nodes", "")
    legacy = not str(raw_nodes).strip() and bool(str(payload.get("steps", "")).strip())
    if legacy:
        raw_nodes = str(payload.get("steps", ""))
    nodes = _parse_nodes(str(raw_nodes), legacy=legacy)
    order = _order(nodes)
    refund_ceiling = _parse_amount(payload.get("refund_ceiling", 0))
    metrics = _metrics(nodes, order)
    risk, findings = _risk(metrics, refund_ceiling)
    checks = _checks(metrics, refund_ceiling, nodes)
    ready = all(check["status"] != "fail" for check in checks)
    decision = "ready" if risk == "low" and ready else "review"
    return {
        "title": title,
        "goal": goal,
        "owner": owner,
        "refund_ceiling": refund_ceiling,
        "version": max(0, int(version)),
        "status": status,
        "nodes": nodes,
        "order": order,
        "metrics": metrics,
        "risk": risk,
        "decision": decision,
        "findings": findings,
        "checks": checks,
        "revision": 0,
        "verification": {"status": "unverified", "passed": [], "failed": [], "notes": []},
        "summary": f"{title}: {len(nodes)} 节点，关键路径 {metrics['critical_path_minutes']} 分钟",
        "created_at": _now(),
        "updated_at": _now(),
    }


def revise(record: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    old = record["result"]
    new = create(payload, version=int(old.get("version", 0)), status="draft")
    new["revision"] = int(old.get("revision", 0)) + 1
    new["revision_of"] = old.get("version", 0)
    new["verification"] = {"status": "unverified", "passed": [], "failed": [], "notes": ["修订后旧演练证据失效"]}
    new["summary"] = f"{new['title']}: 第 {new['revision']} 次修订，待重新发布"
    return new


def simulate(result: dict[str, Any]) -> list[dict[str, Any]]:
    by_name = {node["name"]: node for node in result["nodes"]}
    elapsed = 0
    rows = []
    for seq, name in enumerate(result["order"], 1):
        node = by_name[name]
        elapsed += int(node["sla_minutes"])
        rows.append(
            {
                "seq": seq,
                "node": name,
                "role": node["role"],
                "kind": node["kind"],
                "sla_minutes": node["sla_minutes"],
                "cumulative_minutes": elapsed,
                "status": "planned",
            }
        )
    return rows


def observe(result: dict[str, Any], output: str) -> dict[str, Any]:
    """Recompute evidence from the authorized node list and actual PASS/FAIL text.

    Model prose is never an input here.  A node that is absent, unknown or both
    PASS and FAIL cannot contribute a passing observation.
    """
    order = [str(name) for name in result.get("order", [])]
    names = {str(node["name"]) for node in result.get("nodes", [])}
    pass_hits: set[str] = set()
    fail_hits: set[str] = set()
    notes: list[str] = []
    unknown: list[str] = []
    for line_no, line in enumerate(str(output).splitlines(), 1):
        text = line.strip()
        if not text:
            continue
        match = re.match(r"^(PASS|FAIL)\s+(.+)$", text, re.IGNORECASE)
        if not match:
            continue
        verb = match.group(1).upper()
        rest = match.group(2).strip()
        if verb == "FAIL":
            name, reason = (rest.split(" - ", 1) + [""])[:2]
            name = name.strip()
            reason = reason.strip()
        else:
            name = rest
            reason = ""
        if name not in names:
            unknown.append(name)
            notes.append(f"第 {line_no} 行节点不存在：{name}")
            continue
        if verb == "PASS":
            pass_hits.add(name)
        else:
            fail_hits.add(name)
            if reason:
                notes.append(f"{name}: {reason}")
        if name in pass_hits and name in fail_hits:
            notes.append(f"同一节点同时出现 PASS 和 FAIL：{name}")

    conflicts = [name for name in order if name in pass_hits and name in fail_hits]
    failed = [name for name in order if name in fail_hits]
    passed = [name for name in order if name in pass_hits and name not in fail_hits]
    missing = [name for name in order if name not in pass_hits and name not in fail_hits]
    if failed:
        status = "failed"
    elif passed and not missing and not unknown:
        status = "passed"
    elif passed:
        status = "partial"
    else:
        status = "unverified"
    return {
        "status": status,
        "passed": passed,
        "failed": failed,
        "missing": missing,
        "conflicts": conflicts,
        "unknown": unknown,
        "notes": notes,
        "order": order,
        "flow_version": int(result.get("version", 0)),
        "flow_revision": int(result.get("revision", 0)),
        "observed_at": _now(),
        "parser": "deterministic-local",
        "source": "deterministic-local-draft",
        "model_supported": False,
    }


def act(
    record: dict[str, Any],
    action: str,
    form: dict[str, Any],
    *,
    model_review: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result = {**record["result"]}
    business_digest = core_digest(result)
    result["updated_at"] = _now()
    if action == "publish":
        if str(form.get("confirm", "")) not in {"1", "true", "on", "yes"}:
            raise ValueError("发布前必须勾选确认")
        if result.get("status") == "published" and not int(result.get("revision", 0)):
            raise ValueError("当前版本已发布；修改内容请先修订，再发布新版本")
        verification = result.get("verification", {})
        if verification.get("status") != "passed":
            raise ValueError("演练证据未完整通过，不能发布")
        if not verification.get("model_supported"):
            raise ValueError("正式发布只接受经模型观察流程产生的证据；本地规则证据仅为草稿")
        if verification.get("order") != result.get("order"):
            raise ValueError("演练证据与当前节点顺序不一致，请重新观察")
        if int(verification.get("flow_version", -1)) != int(result.get("version", 0)):
            raise ValueError("演练证据属于旧版本，请重新观察")
        if int(verification.get("flow_revision", -1)) != int(result.get("revision", 0)):
            raise ValueError("演练证据属于旧修订，请重新观察")
        if not model_review:
            raise ValueError("发布前必须有当前流程的模型判断；请先运行「判断」能力")
        if str(model_review.get("verdict", "")) not in {"ready", "review"}:
            raise ValueError("模型判断为阻断或非法，不能发布")
        if str(model_review.get("core_digest", "")) != business_digest:
            raise ValueError("模型判断绑定的是旧流程摘要，请重新判断")
        if int(model_review.get("version", -1)) != int(result.get("version", 0)):
            raise ValueError("模型判断属于旧版本，请重新判断")
        if int(model_review.get("revision", -1)) != int(result.get("revision", 0)):
            raise ValueError("模型判断属于旧修订，请重新判断")
        result["publication_gate"] = {
            "provider": "model",
            "verdict": str(model_review["verdict"]),
            "reason": str(model_review.get("reason", ""))[:500],
            "model": str(model_review.get("model", ""))[:120],
            "run_id": str(model_review.get("run_id", ""))[:32],
            "request_digest": str(model_review.get("request_digest", ""))[:64],
            "core_digest": business_digest,
        }
        result["version"] = int(result.get("version", 0)) + 1
        result["status"] = "published"
        result["revision"] = 0
        result["published_at"] = _now()
        result["version_note"] = str(form.get("note", ""))[:500]
        result["summary"] = f"{result['title']} v{result['version']} 已发布"
        return result
    if action == "simulate":
        result["simulation"] = simulate(result)
        result["simulated_at"] = _now()
        result["summary"] = f"{result['title']}: 演练 {len(result['order'])} 个节点"
        return result
    if action == "observe":
        output = str(form.get("output", ""))
        if not output.strip():
            raise ValueError("请粘贴演练输出，例如 PASS 提交退款申请")
        result["verification"] = observe(result, output)
        result["simulation"] = simulate(result)
        result["simulated_at"] = _now()
        result["verification"]["notice"] = "本地确定性草稿证据，不能单独用于正式发布"
        result["summary"] = f"{result['title']}: 演练证据 {result['verification']['status']}"
        return result
    if action == "archive":
        if result.get("status") == "archived":
            raise ValueError("流程已归档")
        result["status"] = "archived"
        result["archived_at"] = _now()
        result["summary"] = f"{result['title']} 已归档"
        return result
    if action == "restore":
        result["status"] = "draft"
        result["summary"] = f"{result['title']} 已恢复为草稿"
        return result
    raise ValueError("未知操作")


def judge(result: dict[str, Any]) -> dict[str, Any]:
    checks = result.get("checks", [])
    failed = [check for check in checks if check["status"] == "fail"]
    warned = [check for check in checks if check["status"] == "warn"]
    if failed:
        verdict = "blocked"
        reason = "存在阻断项：" + "、".join(check["label"] for check in failed)
    elif result.get("risk") == "high":
        verdict = "review"
        reason = "结构可运行，但高风险项需要负责人复核后再发布"
    elif result.get("verification", {}).get("status") == "passed":
        verdict = "ready"
        reason = "拓扑、风险和演练证据均满足发布条件"
    else:
        verdict = "review"
        reason = "流程结构可发布，但尚缺完整演练证据"
    evidence = [f"{check['label']}：{check['detail']}" for check in checks]
    if warned:
        evidence.append("待关注：" + "、".join(check["label"] for check in warned))
    return {"verdict": verdict, "reason": reason, "evidence": evidence}


def govern_judge(candidate: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """The model may explain, but cannot make the deterministic gate more permissive."""
    baseline = judge(result)
    output = {
        "verdict": str(candidate.get("verdict", "")),
        "reason": str(candidate.get("reason", ""))[:500],
        "evidence": [str(item)[:300] for item in candidate.get("evidence", [])][:6],
    }
    if output["verdict"] not in {"ready", "review", "blocked"}:
        output["verdict"] = baseline["verdict"]
    rank = {"blocked": 0, "review": 1, "ready": 2}
    if rank[output["verdict"]] > rank[baseline["verdict"]]:
        output["verdict"] = baseline["verdict"]
        output["reason"] = (output["reason"] + "；" if output["reason"] else "") + baseline["reason"]
    return output


def explain(result: dict[str, Any]) -> dict[str, Any]:
    metrics = result["metrics"]
    by_name = {node["name"]: node for node in result["nodes"]}
    finish: dict[str, int] = {}
    path: dict[str, list[str]] = {}
    for name in result["order"]:
        node = by_name[name]
        parent = max(node["depends_on"], key=lambda dep: finish[dep], default="")
        finish[name] = (finish[parent] if parent else 0) + node["sla_minutes"]
        path[name] = (path[parent] if parent else []) + [name]
    end = max(finish, key=finish.get)
    bottleneck = max(result["nodes"], key=lambda node: node["sla_minutes"])
    return {
        "critical_path": path[end],
        "critical_minutes": metrics["critical_path_minutes"],
        "bottleneck": {"node": bottleneck["name"], "role": bottleneck["role"], "sla_minutes": bottleneck["sla_minutes"]},
        "risk": result["risk"],
        "findings": result["findings"],
        "narrative": (
            f"关键路径为 {' → '.join(path[end])}，共 {metrics['critical_path_minutes']} 分钟；"
            f"最慢节点是 {bottleneck['name']}（{bottleneck['role']}，{bottleneck['sla_minutes']} 分钟）。"
        ),
    }


def generate(result: dict[str, Any]) -> dict[str, Any]:
    checklist = [
        f"确认目标：{result['goal']}",
        f"核对单笔退款上限：¥{result['refund_ceiling']:,.2f}",
        "核对订单、支付流水与退款原因三者一致",
        "审批人不得与申请人相同",
        "退款执行后回写订单状态并通知客户",
    ]
    cases = []
    for node in result["nodes"]:
        cases.append(
            {
                "name": f"节点可用：{node['name']}",
                "input": f"进入 {node['name']}，角色 {node['role']}",
                "expected": f"{node['sla_minutes']} 分钟内完成并记录处理人",
            }
        )
    cases.append(
        {
            "name": "超限拦截",
            "input": f"退款金额 ¥{result['refund_ceiling'] + 1:,.2f}",
            "expected": "流程转人工复核，不直接执行退款",
        }
    )
    return {
        "checklist": checklist,
        "cases": cases,
        "handoff": "把用例逐条执行，用 PASS/FAIL 行粘贴到「观察」能力形成证据。",
    }


def capability(result: dict[str, Any], key: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    if key == "judge":
        return judge(result)
    if key == "explain":
        return explain(result)
    if key == "generate":
        return generate(result)
    if key == "observe":
        return observe(result, str((payload or {}).get("output", "")))
    raise ValueError("未知能力")


def demo() -> dict[str, Any]:
    record = {"result": create({"title": "客户退款审批", "goal": "核对订单并生成退款建议", "owner": "客服运营", "refund_ceiling": 3000, "nodes": DEFAULT_NODES})}
    simulated = {**record["result"], "simulation": simulate(record["result"])}
    text = "\n".join(f"PASS {name}" for name in simulated["order"])
    simulated["verification"] = observe(simulated, text)
    return {"created": simulated, "judge": judge(simulated), "explain": explain(simulated)}
