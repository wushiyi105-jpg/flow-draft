TITLE = "Flow Draft"
TAGLINE = "把一句目标拆成有依赖关系的版本化工作流，并在发布前做拓扑校验。"
KIND = "workflow_draft"
FIELDS = [
    {"name": "title", "label": "流程名称", "type": "text", "required": True, "placeholder": "客户退款审批"},
    {"name": "goal", "label": "目标", "type": "text", "required": True, "placeholder": "自动核对订单并生成退款建议"},
    {"name": "steps", "label": "节点（每行：名称 | 依赖,依赖）", "type": "textarea", "required": True, "placeholder": "收集订单\n核对金额 | 收集订单\n生成建议 | 核对金额"},
]
ACTIONS = [{"value": "publish", "label": "发布新版本"}, {"value": "simulate", "label": "模拟运行顺序"}]


def _parse_steps(raw):
    nodes = []
    for line in str(raw).splitlines():
        if not line.strip():
            continue
        parts = [part.strip() for part in line.split("|", 1)]
        name = parts[0]
        deps = [d.strip() for d in (parts[1].split(",") if len(parts) > 1 else []) if d.strip()]
        nodes.append({"name": name, "depends_on": deps})
    if not nodes:
        raise ValueError("至少需要一个节点")
    names = [node["name"] for node in nodes]
    if len(names) != len(set(names)):
        raise ValueError("节点名称不能重复")
    known = set(names)
    for node in nodes:
        missing = [d for d in node["depends_on"] if d not in known]
        if missing:
            raise ValueError(f"依赖不存在: {', '.join(missing)}")
    return nodes


def _order(nodes):
    remaining = {node["name"]: set(node["depends_on"]) for node in nodes}
    order = []
    while remaining:
        ready = sorted(name for name, deps in remaining.items() if not deps)
        if not ready:
            raise ValueError("检测到循环依赖")
        for name in ready:
            order.append(name)
            remaining.pop(name)
        for deps in remaining.values():
            deps.difference_update(ready)
    return order


def create(p, existing=None):
    nodes = _parse_steps(p.get("steps", ""))
    order = _order(nodes)
    return {
        "title": p.get("title", ""),
        "goal": p.get("goal", ""),
        "version": 1,
        "status": "draft",
        "nodes": nodes,
        "order": order,
        "summary": f"{p.get('title', '')}: {len(nodes)} 节点，拓扑有效",
    }


def act(record, action, form):
    result = dict(record["result"])
    if action == "publish":
        result["version"] += 1
        result["status"] = "published"
        result["summary"] = f"{result['title']} v{result['version']} 已发布"
        return result
    if action == "simulate":
        result["simulation"] = [{"node": name, "status": "simulated"} for name in result["order"]]
        result["status"] = "simulated"
        result["summary"] = f"{result['title']}: 模拟 {len(result['order'])} 个节点"
        return result
    raise ValueError("未知操作")


def demo():
    created = create({"title": "客户退款审批", "goal": "核对订单并生成建议", "steps": "收集订单\n核对金额 | 收集订单\n生成建议 | 核对金额"})
    return {"created": created, "action": act({"result": created}, "simulate", {})}
