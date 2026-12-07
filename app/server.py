from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from . import ai, domain, model, ports
from .adapters.sqlite_store import Store

STORE: ports.WorkbenchStore | None = None


def esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def fmt_time(value: str | None) -> str:
    if not value:
        return "—"
    try:
        moment = datetime.fromisoformat(str(value))
        if moment.tzinfo:
            moment = moment.astimezone(timezone(timedelta(hours=8)))
        return moment.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(value).replace("T", " ")[:16]


def status_pill(status: str) -> str:
    labels = {"draft": "草稿", "published": "已发布", "archived": "已归档"}
    return f'<span class="pill status-{esc(status)}">{esc(labels.get(status, status))}</span>'


def risk_pill(risk: str) -> str:
    labels = {"low": "低风险", "medium": "中风险", "high": "高风险"}
    return f'<span class="pill risk-{esc(risk)}">{esc(labels.get(risk, risk))}</span>'


def check_pill(status: str) -> str:
    labels = {"pass": "通过", "warn": "关注", "fail": "阻断"}
    return f'<span class="pill check-{esc(status)}">{esc(labels.get(status, status))}</span>'


def flash_block(message: str, kind: str = "info") -> str:
    if not message:
        return ""
    return f'<div class="flash flash-{esc(kind)}">{esc(message)}</div>'


def nav(active: str, settings: dict[str, Any]) -> str:
    links = [("dashboard", "/", "工作台"), ("new", "/new", "新建流程"), ("settings", "/settings", "设置"), ("help", "/help", "帮助")]
    items = "".join(
        f'<a class="{"active" if key == active else ""}" href="{href}">{label}</a>'
        for key, href, label in links
    )
    mode = "BYOK 模型" if settings.get("provider_mode") == "byok" else "本地草稿"
    return f'''<header class="topbar"><a class="brand" href="/">Flow Draft <small>v{esc(domain.VERSION)}</small></a>
<nav>{items}</nav><span class="mode">{esc(mode)}</span></header>'''


def layout(title: str, body: str, active: str = "", settings: dict[str, Any] | None = None) -> str:
    settings = settings or (STORE.get_settings() if STORE else {})
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)} · {esc(domain.TITLE)}</title>
<style>
:root{{--ink:#172033;--muted:#667085;--line:#e5e9f0;--bg:#f5f7fb;--card:#fff;--brand:#0f766e;--brand2:#115e59;--soft:#e7f5f3}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.6 system-ui,-apple-system,"Segoe UI","Noto Sans SC",sans-serif}}
a{{color:var(--brand);text-decoration:none}} a:hover{{text-decoration:underline}}
.topbar{{display:flex;align-items:center;gap:22px;padding:13px 28px;background:#fff;border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5;flex-wrap:wrap}}
.brand{{font-weight:800;font-size:18px;color:var(--ink)}} .brand small{{font-weight:500;color:var(--muted);font-size:12px}}
nav{{display:flex;gap:4px;flex:1;flex-wrap:wrap}} nav a{{padding:7px 11px;border-radius:8px;color:#475467}} nav a.active,nav a:hover{{background:var(--soft);color:var(--brand2);text-decoration:none}}
.mode{{font-size:12px;background:#f1f5f9;border:1px solid var(--line);padding:4px 9px;border-radius:999px;color:var(--muted)}}
.wrap{{max-width:1120px;margin:30px auto;padding:0 20px}} h1{{font-size:30px;line-height:1.25;margin:0 0 8px}} h2{{font-size:20px;margin:0 0 12px}} h3{{font-size:16px;margin:18px 0 8px}}
.lede{{color:var(--muted);max-width:760px;margin:0 0 22px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:20px;margin:16px 0;box-shadow:0 8px 24px #10182808}}
.hero{{background:linear-gradient(135deg,#ffffff 0%,#e9f7f4 100%);border:1px solid #cfe9e4}}
.grid{{display:grid;gap:14px}} .grid-4{{grid-template-columns:repeat(4,1fr)}} .grid-3{{grid-template-columns:repeat(3,1fr)}} .grid-2{{grid-template-columns:repeat(2,1fr)}}
.stat{{background:#fff;border:1px solid var(--line);border-radius:14px;padding:14px 16px}} .stat b{{display:block;font-size:26px;line-height:1.1}} .stat span{{font-size:12px;color:var(--muted)}}
.row{{display:flex;gap:10px;align-items:center;flex-wrap:wrap}} .spread{{justify-content:space-between}} .muted{{color:var(--muted)}} .small{{font-size:12px}}
.btn,button{{display:inline-block;border:0;border-radius:9px;background:var(--brand);color:#fff;padding:9px 14px;font:inherit;font-weight:650;cursor:pointer}} .btn:hover,button:hover{{background:var(--brand2);text-decoration:none}}
.btn.secondary,button.secondary{{background:#475467}} .btn.ghost,button.ghost{{background:#fff;color:var(--ink);border:1px solid var(--line)}} .btn.danger,button.danger{{background:#b42318}} .btn.small,button.small{{padding:5px 9px;font-size:12px;border-radius:7px}}
label{{display:block;margin:12px 0;font-weight:650}} input,textarea,select{{display:block;width:100%;margin-top:6px;padding:10px 11px;border:1px solid #cbd5e1;border-radius:9px;font:inherit;background:#fff;color:var(--ink)}} textarea{{min-height:120px;resize:vertical}} input:focus,textarea:focus,select:focus{{outline:2px solid #99d5cd;border-color:var(--brand)}} a:focus-visible,button:focus-visible,.btn:focus-visible{{outline:3px solid #0f766e;outline-offset:3px}}
.pill{{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:650;white-space:nowrap}} .status-draft{{background:#f2f4f7;color:#475467}} .status-published{{background:#dcfae6;color:#067647}} .status-archived{{background:#fee4e2;color:#b42318}}
.risk-low{{background:#dcfae6;color:#067647}} .risk-medium{{background:#fef0c7;color:#b54708}} .risk-high{{background:#fee4e2;color:#b42318}}
.check-pass{{background:#dcfae6;color:#067647}} .check-warn{{background:#fef0c7;color:#b54708}} .check-fail{{background:#fee4e2;color:#b42318}}
.flash{{padding:11px 14px;border-radius:10px;margin:14px 0;border:1px solid #b2ddff;background:#eff8ff;color:#175cd3}} .flash-error{{background:#fef3f2;border-color:#fecdca;color:#b42318}} .flash-success{{background:#ecfdf3;border-color:#abefc6;color:#067647}}
table{{width:100%;border-collapse:collapse}} th,td{{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line);vertical-align:top}} th{{font-size:12px;color:var(--muted);font-weight:650}} tr:last-child td{{border-bottom:0}}
pre{{white-space:pre-wrap;word-break:break-word;background:#101828;color:#e4e7ec;padding:14px;border-radius:11px;overflow:auto;font-size:12px;max-height:420px}}
.flow-list{{display:grid;gap:10px}} .flow-item{{display:flex;justify-content:space-between;gap:16px;padding:14px 0;border-bottom:1px solid var(--line)}} .flow-item:last-child{{border-bottom:0}} .flow-item h3{{margin:0 0 3px;font-size:17px}}
.path{{display:flex;gap:6px;flex-wrap:wrap;align-items:center}} .path span.node{{background:#f8fafc;border:1px solid var(--line);border-radius:8px;padding:5px 8px}} .path span.arrow{{color:#98a2b3}}
.cap{{border:1px solid var(--line);border-radius:12px;padding:14px;background:#fcfcfd}} .cap h3{{margin:0 0 4px}} .cap p{{margin:0 0 10px;color:var(--muted);font-size:13px}}
details{{margin-top:12px}} summary{{cursor:pointer;font-weight:650;color:var(--brand)}}
.empty{{text-align:center;padding:36px 18px;color:var(--muted)}} .mono{{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12px;overflow-wrap:anywhere;word-break:break-word}}
.kv{{display:grid;grid-template-columns:140px 1fr;gap:7px 12px}} .kv dt{{color:var(--muted)}} .kv dd{{margin:0}}
@media(max-width:900px){{.grid-4{{grid-template-columns:repeat(2,1fr)}} .grid-3{{grid-template-columns:1fr}} .grid-2{{grid-template-columns:1fr}}}}
@media(max-width:560px){{.topbar{{display:grid;grid-template-columns:1fr auto;align-items:center;padding:10px 14px;gap:8px}} .brand{{grid-column:1;grid-row:1}} .mode{{grid-column:2;grid-row:1}} nav{{grid-column:1/-1;grid-row:2;width:100%;justify-content:space-between;gap:0}} nav a{{padding:6px 5px}} .wrap{{margin:20px auto;padding:0 14px}} h1{{font-size:24px}} .grid-4{{grid-template-columns:1fr 1fr}} .flow-item{{display:block}} .kv{{grid-template-columns:1fr}} table,tbody,tr,td,th{{display:block;width:100%;white-space:normal}} thead{{display:none}} tr{{border:1px solid var(--line);border-radius:10px;margin:8px 0;padding:6px 8px}} td,th{{border:0;padding:4px 2px}} .card{{padding:15px}} form.row{{display:block}} form.row input:not([type=checkbox]){{max-width:100%!important;width:100%;margin:6px 0}} form.row button{{margin-top:6px}}}}
</style></head><body>{nav(active, settings)}<main class="wrap">{body}</main></body></html>'''


def model_notice(settings: dict[str, Any]) -> str:
    if ai.model_ready(settings):
        return ""
    if settings.get("provider_mode") != "byok":
        return (
            '<div class="flash flash-error"><b>本地规则模式</b>：四项能力只运行明确标注的草稿，'
            '不能生成正式模型证据，也不能发布。请到 <a href="/settings">设置</a> 配置 BYOK 模型。</div>'
        )
    return (
        '<div class="flash flash-error"><b>模型任务不可用，等待配置</b>：默认主路径要求 BYOK 模型。'
        '请到 <a href="/settings">设置</a> 填写 OpenAI 兼容端点、模型名和 API Key；未配置前不会生成正式计划或发布。</div>'
    )


def latest_model_judgment(flow: dict[str, Any]) -> dict[str, Any] | None:
    assert STORE
    result = flow["result"]
    expected = domain.core_digest(result)
    for run in STORE.list_runs(flow["id"], 50):
        meta = (run.get("output") or {}).get("_meta") or {}
        if (
            run.get("capability") == "judge"
            and run.get("provider") == "byok"
            and meta.get("core_digest") == expected
            and int(meta.get("version", -1)) == int(result.get("version", 0))
            and int(meta.get("revision", -1)) == int(result.get("revision", 0))
        ):
            output = run.get("output") or {}
            return {
                "verdict": output.get("verdict", ""),
                "reason": output.get("reason", ""),
                "model": run.get("model", ""),
                "run_id": run.get("id", ""),
                "request_digest": meta.get("request_digest", ""),
                "core_digest": expected,
                "version": int(result.get("version", 0)),
                "revision": int(result.get("revision", 0)),
            }
    return None


def page_dashboard(message: str = "", kind: str = "info") -> str:
    assert STORE
    stats = STORE.stats()
    flows = STORE.list_flows()
    settings = STORE.get_settings()
    if flows:
        items = "".join(
            f'''<div class="flow-item"><div><h3><a href="/flow/{esc(flow["id"])}">{esc(flow["result"]["title"])}</a></h3>
<div class="row small muted">{risk_pill(flow["result"]["risk"])}{status_pill(flow["result"]["status"])}
<span>{esc(flow["result"]["metrics"]["nodes"])} 节点</span><span>关键路径 {esc(flow["result"]["metrics"]["critical_path_minutes"])} 分钟</span>
<span>更新 {esc(fmt_time(flow["updated_at"]))}</span></div></div>
<div class="row"><a class="btn ghost small" href="/flow/{esc(flow["id"])}">打开</a></div></div>'''
            for flow in flows
        )
        body_list = f'<div class="flow-list">{items}</div>'
    else:
        body_list = '''<div class="empty"><p>还没有流程。可以先创建一份客户退款审批草稿。</p>
<form method="post" action="/demo"><button type="submit">载入示例并创建</button></form></div>'''
    body = f'''<section class="hero card"><div class="row spread"><div><h1>退款流程，先演练再发布</h1>
<p class="lede">把申请、核对、审批、复核和通知拆成有依赖的节点，做拓扑校验、关键路径测算和演练证据，再发布成不可变版本。</p></div>
<a class="btn" href="/new">新建流程</a></div></section>
{flash_block(message, kind)}
{model_notice(settings)}
<div class="grid grid-4">
<div class="stat"><b>{stats["flows"]}</b><span>流程总数</span></div>
<div class="stat"><b>{stats["published"]}</b><span>已发布</span></div>
<div class="stat"><b>{stats["versions"]}</b><span>版本快照</span></div>
<div class="stat"><b>{stats["high_risk"]}</b><span>高风险</span></div>
</div>
<div class="card"><div class="row spread"><h2>流程</h2><span class="muted small">共 {len(flows)} 个，本地持久化</span></div>{body_list}</div>
<div class="grid grid-2"><div class="card"><h2>能做什么</h2><p>拓扑校验会拦住重名、缺失依赖、循环和多个出入口；风险评分会检查审批层级、财务角色和关键路径。发布后保存版本快照。</p></div>
<div class="card"><h2>不做什么</h2><p>不连接真实退款系统，不执行资金动作，不把本地规则草稿说成真实模型结果。BYOK 只在确认发送后访问你填写的兼容端点。</p></div></div>'''
    return layout("工作台", body, "dashboard", settings)


def field(name: str, label: str, value: Any, *, kind: str = "text", placeholder: str = "", rows: int = 5) -> str:
    if kind == "textarea":
        control = f'<textarea name="{esc(name)}" rows="{rows}" placeholder="{esc(placeholder)}">{esc(value)}</textarea>'
    else:
        control = f'<input name="{esc(name)}" type="{esc(kind)}" value="{esc(value)}" placeholder="{esc(placeholder)}">'
    return f'<label>{esc(label)}{control}</label>'


def page_new(values: dict[str, Any] | None = None, error: str = "") -> str:
    values = values or {}
    data = {
        "title": values.get("title", ""),
        "goal": values.get("goal", "自动核对订单并给出退款建议"),
        "owner": values.get("owner", "客服运营"),
        "refund_ceiling": values.get("refund_ceiling", "3000"),
        "nodes": values.get("nodes", domain.DEFAULT_NODES),
    }
    body = f'''<h1>新建退款流程</h1><p class="lede">节点每行格式：<span class="mono">名称 | 角色 | 依赖1,依赖2 | SLA分钟 | 类型</span>。类型可选 start、action、approval、end、notify；留空时自动推断。</p>
{flash_block(error, "error")}
<div class="card"><form method="post" action="/flows">
{field("title", "流程名称", data["title"], placeholder="客户退款审批")}
{field("goal", "目标", data["goal"])}
<div class="grid grid-2">{field("owner", "负责人", data["owner"])}{field("refund_ceiling", "单笔退款上限（元）", data["refund_ceiling"], kind="number")}</div>
{field("nodes", "节点", data["nodes"], kind="textarea", rows=10, placeholder=domain.DEFAULT_NODES)}
<div class="row"><button type="submit">创建草稿</button><a class="btn ghost" href="/">取消</a></div>
</form></div>
<div class="card"><h2>示例说明</h2><p>流程必须单起点、单终点；多个入口或出口需要用汇总节点合并。审批节点建议至少两个，且保留财务角色。</p></div>'''
    return layout("新建流程", body, "new")


def nodes_table(result: dict[str, Any]) -> str:
    rows = "".join(
        f'''<tr><td>{esc(node["name"])}</td><td>{esc(domain.KIND_LABEL[node["kind"]])}</td><td>{esc(node["role"])}</td>
<td>{esc(", ".join(node["depends_on"]) or "—")}</td><td>{esc(node["sla_minutes"])} 分钟</td></tr>'''
        for node in result["nodes"]
    )
    return f'''<table><thead><tr><th>节点</th><th>类型</th><th>角色</th><th>依赖</th><th>SLA</th></tr></thead><tbody>{rows}</tbody></table>'''


def checks_block(result: dict[str, Any]) -> str:
    rows = "".join(
        f'<tr><td>{esc(check["label"])}</td><td>{check_pill(check["status"])}</td><td>{esc(check["detail"])}</td></tr>'
        for check in result["checks"]
    )
    return f'<table><thead><tr><th>检查</th><th>状态</th><th>说明</th></tr></thead><tbody>{rows}</tbody></table>'


def path_block(result: dict[str, Any]) -> str:
    parts = []
    for index, name in enumerate(result["order"]):
        if index:
            parts.append('<span class="arrow">→</span>')
        parts.append(f'<span class="node">{esc(name)}</span>')
    return f'<div class="path">{"".join(parts)}</div>'


def versions_block(flow: dict[str, Any]) -> str:
    assert STORE
    versions = STORE.list_versions(flow["id"])
    if not versions:
        return '<p class="muted">还没有发布版本。发布后保存不可变快照。</p>'
    rows = "".join(
        f'<tr><td><a href="/flow/{esc(flow["id"])}/version/{esc(v["id"])}">v{esc(v["version"])}</a></td>'
        f'<td>{esc(fmt_time(v["created_at"]))}</td><td>{esc(v["note"] or "—")}</td></tr>'
        for v in versions
    )
    return f'<table><thead><tr><th>版本</th><th>发布时间</th><th>备注</th></tr></thead><tbody>{rows}</tbody></table>'


def runs_block(flow: dict[str, Any]) -> str:
    assert STORE
    runs = STORE.list_runs(flow["id"], 12)
    if not runs:
        return '<p class="muted">还没有能力运行记录。</p>'
    rows = []
    traces = []
    for run in runs:
        output = run["output"]
        if run["capability"] == "judge":
            summary = f'{output.get("verdict", "")} · {output.get("reason", "")}'
        elif run["capability"] == "explain":
            summary = output.get("narrative", "")
        elif run["capability"] == "generate":
            summary = f'{len(output.get("checklist", []))} 条清单，{len(output.get("cases", []))} 条用例'
        else:
            summary = f'演练 {output.get("status", "unverified")}'
        rows.append(
            f'<tr><td>{esc(run["capability"])}</td><td>{esc(run["provider"])}</td>'
            f'<td>{esc(summary)[:220]}</td><td>{esc(fmt_time(run["created_at"]))}</td></tr>'
        )
        trace = output.get("_trace") or []
        if trace:
            lines = []
            for step in trace:
                lines.append(
                    f'#{step.get("step")} {step.get("decision")}'
                    f' tool={step.get("tool", "—")} reason={step.get("reason", "")}'
                    f' termination={step.get("termination", "")}'
                    f' observation={json.dumps(step.get("observation", {}), ensure_ascii=False)[:600]}'
                )
            traces.append(
                f'<details><summary>{esc(run["capability"])} · 模型工具轨迹（{len(trace)} 步）</summary>'
                f'<pre>{esc(chr(10).join(lines))}</pre></details>'
            )
    return (
        f'<table><thead><tr><th>能力</th><th>来源</th><th>摘要</th><th>时间</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table>{"".join(traces)}'
    )


def simulation_block(result: dict[str, Any]) -> str:
    simulation = result.get("simulation")
    verification = result.get("verification", {})
    if not simulation:
        return '<p class="muted">还没有演练。点击下方按钮生成计划顺序，再粘贴真实演练的 PASS/FAIL。</p>'
    rows = "".join(
        f'<tr><td>{esc(row["seq"])}</td><td>{esc(row["node"])}</td><td>{esc(row["role"])}</td>'
        f'<td>{esc(row["sla_minutes"])} 分钟</td><td>{esc(row["cumulative_minutes"])} 分钟</td></tr>'
        for row in simulation
    )
    evidence = (
        f'<p>证据状态：<b>{esc(verification.get("status", "unverified"))}</b>'
        f'，通过 {len(verification.get("passed", []))} / {len(result["nodes"])} 节点。</p>'
    )
    if verification.get("failed"):
        evidence += f'<p class="muted">失败：{esc(", ".join(verification["failed"]))}</p>'
    if verification.get("conflicts"):
        evidence += f'<p class="muted">冲突：{esc(", ".join(verification["conflicts"]))}</p>'
    if verification.get("missing"):
        evidence += f'<p class="muted">缺失：{esc(", ".join(verification["missing"]))}</p>'
    return evidence + f'<table><thead><tr><th>#</th><th>节点</th><th>角色</th><th>SLA</th><th>累计</th></tr></thead><tbody>{rows}</tbody></table>'


def pending_block(flow: dict[str, Any], pending: dict[str, Any] | None) -> str:
    if not pending:
        return ""
    status = pending["status"]
    if status != "pending":
        return f'<div class="card"><h2>发送确认</h2><p>状态：{esc(status)}</p><p class="muted">{esc(pending["error"] or "")}</p></div>'
    messages = json.dumps(pending.get("messages", []), ensure_ascii=False, indent=2)
    payload = json.dumps(pending.get("payload", {}), ensure_ascii=False, indent=2)
    loop = pending.get("request", {}).get("loop") or {}
    step = int(loop.get("step", pending.get("attempt_no", 1)))
    max_steps = int(loop.get("max_steps", ai.MAX_MODEL_STEPS))
    trace = loop.get("trace", []) or []
    return f'''<div class="card" style="border-color:#f7c948;background:#fffcf2"><div class="row spread"><h2>模型发送确认</h2><span class="pill risk-medium">待确认 · {esc(pending["model"])}</span></div>
<p>{esc(pending["preview"])}</p>
<p class="small mono">第 {step}/{max_steps} 次请求 · 流程 v{esc(pending["flow_version"])} · 修订 {esc(pending["flow_revision"])}<br>
流程摘要 {esc(pending["flow_digest"])}<br>
配置摘要 {esc(pending["config_digest"])}<br>
发送摘要 {esc(pending["send_digest"])}</p>
<p class="muted small">确认后才会发起本次网络请求；每次后续请求单独确认。过期时间 {esc(fmt_time(pending["expires_at"]))}。已发出的上游请求不能强制终止。</p>
<details open><summary>完整本次发送消息</summary><pre>{esc(messages)}</pre></details>
<details><summary>授权的工具输入（不会直接全部放进首条消息）</summary><pre>{esc(payload)}</pre></details>
<details><summary>已完成工具步骤（{len(trace)}）</summary><pre>{esc(json.dumps(trace, ensure_ascii=False, indent=2))}</pre></details>
<div class="row"><form method="post" action="/flow/{esc(flow["id"])}/pending/{esc(pending["id"])}/confirm"><button type="submit">确认发送</button></form>
<form method="post" action="/flow/{esc(flow["id"])}/pending/{esc(pending["id"])}/cancel"><button class="secondary" type="submit">取消</button></form></div></div>'''



def capability_forms(flow: dict[str, Any], settings: dict[str, Any]) -> str:
    remote = settings.get("provider_mode") == "byok"
    ready = ai.model_ready(settings)
    blocks = []
    for cap in domain.CAPABILITIES:
        action = f"/flow/{flow['id']}/prepare/{cap['key']}" if remote else f"/flow/{flow['id']}/cap/{cap['key']}"
        extra = ""
        if cap["key"] == "observe":
            extra = '<label>演练输出<textarea name="output" rows="4" placeholder="PASS 提交退款申请&#10;FAIL 主管审批 - 审批人请假"></textarea></label>'
        if remote:
            label = "生成发送预览（逐步确认）" if ready else "需先配置模型"
        else:
            label = "运行本地规则草稿（不能发布）"
        blocks.append(
            f'''<div class="cap"><h3>{esc(cap["label"])}</h3><p>{esc(cap["hint"])}</p>
<form method="post" action="{action}">{extra}<button class="small" type="submit">{label}</button></form></div>'''
        )
    return f'<div class="grid grid-2">{"".join(blocks)}</div>'


def page_flow(
    flow: dict[str, Any],
    *,
    pending: dict[str, Any] | None = None,
    message: str = "",
    kind: str = "info",
) -> str:
    result = flow["result"]
    settings = STORE.get_settings()  # type: ignore[union-attr]
    verification = result.get("verification", {})
    model_review = latest_model_judgment(flow)
    model_ready = ai.model_ready(settings)
    if result["status"] == "published" and not int(result.get("revision", 0)):
        publish = '<span class="pill status-published">已发布，修订后可发新版本</span>'
    elif not model_ready:
        publish = '<span class="pill risk-high">模型未配置，不能发布</span>'
    elif not verification.get("model_supported"):
        publish = '<span class="pill risk-medium">需模型观察证据</span>'
    elif not model_review:
        publish = '<span class="pill risk-medium">需模型判断当前版本</span>'
    else:
        verdict_label = {"ready": "模型可发布", "review": "模型建议复核"}.get(model_review["verdict"], "模型阻断")
        publish = f'''<form method="post" action="/flow/{esc(flow["id"])}/act" class="row">
<input type="hidden" name="action" value="publish">
<input name="note" aria-label="版本备注" placeholder="版本备注（可选）" style="max-width:240px;margin:0">
<label class="row small" style="margin:0"><input type="checkbox" name="confirm" value="1" style="width:auto;margin:0"> 确认发布（{esc(verdict_label)}）</label>
<button class="small" type="submit">发布</button></form>'''
    archive = (
        f'''<form method="post" action="/flow/{esc(flow["id"])}/act"><input type="hidden" name="action" value="restore"><button class="ghost small" type="submit">恢复草稿</button></form>'''
        if result["status"] == "archived"
        else f'''<form method="post" action="/flow/{esc(flow["id"])}/act"><input type="hidden" name="action" value="archive"><button class="ghost small" type="submit">归档</button></form>'''
    )
    nodes_value = "\n".join(
        f'{node["name"]} | {node["role"]} | {",".join(node["depends_on"])} | {node["sla_minutes"]} | {node["kind"]}'
        for node in result["nodes"]
    )
    body = f'''<div class="row spread"><div><div class="row"><a href="/">← 工作台</a>{status_pill(result["status"])}{risk_pill(result["risk"])}</div>
<h1>{esc(result["title"])}</h1><p class="lede">{esc(result["goal"])}</p></div>
<div class="row">{publish}{archive}<a class="btn ghost small" href="/flow/{esc(flow["id"])}/export">导出 JSON</a></div></div>
{flash_block(message, kind)}
{model_notice(settings)}
<div class="grid grid-4"><div class="stat"><b>{result["metrics"]["nodes"]}</b><span>节点</span></div>
<div class="stat"><b>{result["metrics"]["critical_path_minutes"]}</b><span>关键路径分钟</span></div>
<div class="stat"><b>{result["metrics"]["approval_count"]}</b><span>审批节点</span></div>
<div class="stat"><b>{esc({"ready": "可发布", "review": "待复核", "blocked": "阻断"}.get(result["decision"], result["decision"]))}</b><span>规则判断</span></div></div>
<div class="card"><h2>模型发布门禁</h2>
<p class="muted">正式发布要求当前版本同时具备<b>模型观察证据</b>和<b>模型判断</b>。规则只负责拓扑、金额、路径等确定性校验；本地规则结果只作草稿。</p>
<p>观察证据：{esc(verification.get("status", "unverified"))} · {("经模型观察流程" if verification.get("model_supported") else "非模型正式证据，不能发布")}<br>
模型判断：{esc(model_review["verdict"] + " · " + model_review["reason"]) if model_review else "尚无绑定当前摘要的模型判断"}</p></div>
{pending_block(flow, pending)}
<div class="card"><div class="row spread"><h2>流程结构</h2><span class="muted small">版本 v{esc(result["version"])} · 修订 {esc(result.get("revision", 0))} · 负责人 {esc(result["owner"])}</span></div>
<p>{path_block(result)}</p>{nodes_table(result)}</div>
<div class="grid grid-2"><div class="card"><h2>发布前检查</h2>{checks_block(result)}</div>
<div class="card"><h2>风险与建议</h2><p>单笔退款上限：<b>¥{result["refund_ceiling"]:,.2f}</b></p><ul>{''.join(f"<li>{esc(item)}</li>" for item in result["findings"])}</ul></div></div>
<div class="card"><div class="row spread"><h2>演练与证据</h2><span class="muted small">证据状态：{esc(verification.get("status", "unverified"))}</span></div>
{simulation_block(result)}
<div class="row"><form method="post" action="/flow/{esc(flow["id"])}/act"><input type="hidden" name="action" value="simulate"><button class="secondary small" type="submit">生成演练顺序</button></form></div>
<h3>回填演练结果（本地草稿）</h3><p class="small muted">此表单不调用模型，只生成本地规则草稿，不更新正式证据；正式发布请用下方「观察」模型能力。</p><form method="post" action="/flow/{esc(flow["id"])}/act"><input type="hidden" name="action" value="observe">
<label>每行一个结果<textarea name="output" rows="5" placeholder="PASS 提交退款申请&#10;FAIL 主管审批 - 审批人请假"></textarea></label>
<button class="small" type="submit">保存本地草稿证据</button></form></div>
<div class="card"><h2>能力</h2><p class="muted">默认主路径要求 BYOK 模型：每次请求展示完整消息与摘要，逐次确认后才发起一次只读工具请求。观察证据由本机按授权版本重算；正式发布还要求当前版本的模型判断。本地规则按钮只生成明确标注的草稿，不能发布。</p>{capability_forms(flow, settings)}</div>
<div class="grid grid-2"><div class="card"><h2>版本历史</h2>{versions_block(flow)}</div><div class="card"><h2>最近运行</h2>{runs_block(flow)}</div></div>
<div class="card"><details><summary>修订流程内容</summary><form method="post" action="/flow/{esc(flow["id"])}/edit">
{field("title", "流程名称", result["title"])}{field("goal", "目标", result["goal"])}
<div class="grid grid-2">{field("owner", "负责人", result["owner"])}{field("refund_ceiling", "单笔退款上限（元）", result["refund_ceiling"], kind="number")}</div>
{field("nodes", "节点", nodes_value, kind="textarea", rows=10)}
<button type="submit">保存修订并重新校验</button></form></details></div>'''
    return layout(result["title"], body, "dashboard", settings)


def page_version(flow: dict[str, Any], version: dict[str, Any]) -> str:
    result = version["result"]
    body = f'''<p><a href="/flow/{esc(flow["id"])}">← 返回流程</a></p><h1>{esc(result["title"])} · v{esc(version["version"])}</h1>
<p class="lede">发布于 {esc(fmt_time(version["created_at"]))}；备注：{esc(version["note"] or "—")}</p>
<div class="card"><h2>版本快照</h2>{path_block(result)}{nodes_table(result)}</div>
<div class="card"><h2>发布时检查</h2>{checks_block(result)}</div>
<div class="card"><pre>{esc(json.dumps(result, ensure_ascii=False, indent=2))}</pre></div>'''
    return layout(f"v{version['version']}", body, "dashboard")


def page_settings(message: str = "", kind: str = "info") -> str:
    assert STORE
    settings = STORE.get_settings()
    key_hint = settings.get("key_hint") or "未保存"
    byok = settings.get("provider_mode") == "byok"
    ready = ai.model_ready(settings)
    body = f'''<h1>设置</h1><p class="lede">默认主路径要求 BYOK 模型：模型负责判断与解释，并用受控只读工具读取流程或演练文本；正式发布依赖模型观察和模型判断。未配置时核心任务明确不可用，本地确定性规则只作草稿。</p>
{flash_block(message, kind)}
<div class="card"><h2>模型运行方式</h2><p class="small muted">当前状态：{"模型就绪" if ready else "未就绪/等待配置"} · 已有 Key：{esc(key_hint)}</p><form method="post" action="/settings">
<label>模式<select name="provider_mode"><option value="byok" {"selected" if byok else ""}>BYOK 模型（默认主路径，确认后联网）</option><option value="local-simulation" {"selected" if not byok else ""}>本地规则草稿（非模型正式结果，不能发布）</option></select></label>
{field("base_url", "兼容端点", settings.get("base_url", ""), placeholder="https://api.example.com/v1")}
{field("model_name", "模型名称", settings.get("model_name", ""), placeholder="provider-model")}
{field("api_key", "API Key（留空则保留已保存值）", "", kind="password", placeholder="仅写入，不回显")}
<div class="grid grid-3">{field("timeout_seconds", "单次超时（秒，1–60）", settings["timeout_seconds"], kind="number")}
{field("max_output_tokens", "输出上限（tokens，64–4000）", settings["max_output_tokens"], kind="number")}
{field("daily_run_limit", "每日 BYOK 次数（1–200）", settings["daily_run_limit"], kind="number")}</div>
{field("note", "备注", settings.get("note", ""), kind="textarea", rows=3)}
<p class="small muted">已保存 Key：<span class="mono">{esc(key_hint)}</span>。今天已用 BYOK {esc(STORE.remote_attempts_today())} 次。</p>
<label class="row small"><input type="checkbox" name="clear_key" value="1" style="width:auto;margin:0"> 清除已保存 Key</label>
<div class="row"><button type="submit">保存设置</button></div></form>
<form method="post" action="/settings/check"><button class="secondary" type="submit">检查连接（不发起对话）</button></form></div>
<div class="card"><h2>边界</h2><ul><li>Key 使用 AES-GCM 加密，密文和明文都不进入页面与导出。</li>
<li>发送确认展示完整本次消息、授权工具输入、已完成工具步骤和流程/配置/发送三个 SHA-256；每次后续请求单独确认。</li>
<li>待确认请求 10 分钟过期；已发出的上游请求不能强制终止。</li>
<li>模型失败会记录失败并按本地规则生成回退结果，不会静默重试；迟到结果不会覆盖已修订流程。</li></ul></div>'''
    return layout("设置", body, "settings", settings)


def page_help() -> str:
    body = '''<h1>帮助与边界</h1><div class="card"><h2>一条退款流程怎么走</h2>
<ol><li>配置 BYOK 模型并新建草稿，填写单起点、单终点和有依赖的节点。</li><li>看发布前检查与风险建议，必要时修订。</li><li>用「观察」模型能力读取授权演练文本，本机按 PASS/FAIL 重算证据。</li><li>用「判断」模型能力生成绑定当前摘要/版本/修订的判断；非 blocked 时勾选确认并发布。</li></ol></div>
<div class="card"><h2>节点格式</h2><p class="mono">名称 | 角色 | 依赖1,依赖2 | SLA分钟 | start/action/approval/end/notify</p>
<p>依赖留空表示起点；没有后续节点表示终点。系统要求恰好一个起点和一个终点，循环依赖会被阻断。</p></div>
<div class="card"><h2>不声称的能力</h2><ul><li>不连接真实退款、支付或工单系统。</li><li>不执行资金动作，也不替代真实审批。</li><li>本地规则只生成明确标注的草稿，不是大模型结果，不能发布。</li><li>BYOK 只验证了合成 HTTP 端点，不等于商用验收。</li><li>模型只能读取四个登记工具并解释候选；观察证据始终由本机按授权版本和 PASS/FAIL 文本重算。</li></ul></div>'''
    return layout("帮助", body, "help")


def page_not_found(message: str = "页面不存在") -> str:
    return layout("未找到", f'<div class="card"><h1>404</h1><p>{esc(message)}</p><a class="btn" href="/">回工作台</a></div>')


def _redirect(location: str) -> tuple[int, str, dict[str, str]]:
    return 303, "", {"Location": location}


def _flash_redirect(path: str, message: str, kind: str = "info") -> tuple[int, str, dict[str, str]]:
    sep = "&" if "?" in path else "?"
    return _redirect(path + sep + urlencode({"msg": message, "kind": kind}))


class Handler(BaseHTTPRequestHandler):
    server_version = "FlowDraft/0.3"

    def _send(self, code: int, body: str, headers: dict[str, str] | None = None) -> None:
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code: int, payload: Any) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_form(self) -> dict[str, str]:
        length = min(int(self.headers.get("Content-Length", "0")), 1_000_000)
        raw = self.rfile.read(length).decode("utf-8")
        return {key: values[-1] for key, values in parse_qs(raw, keep_blank_values=True).items()}

    def _query(self) -> dict[str, str]:
        return {key: values[-1] for key, values in parse_qs(urlparse(self.path).query).items()}

    def do_GET(self) -> None:
        assert STORE
        path = urlparse(self.path).path
        query = self._query()
        if path == "/":
            return self._send(200, page_dashboard(query.get("msg", ""), query.get("kind", "info")))
        if path == "/new":
            return self._send(200, page_new())
        if path == "/settings":
            return self._send(200, page_settings(query.get("msg", ""), query.get("kind", "info")))
        if path == "/help":
            return self._send(200, page_help())
        if path == "/health":
            return self._json(200, {"status": "ok", "product": domain.TITLE, "version": domain.VERSION})
        if path == "/api/flows":
            return self._json(200, {"flows": STORE.list_flows(), "stats": STORE.stats()})
        match = re.fullmatch(r"/api/flows/([a-f0-9]{12})", path)
        if match:
            flow = STORE.get_flow(match.group(1))
            if flow:
                return self._json(200, {**flow, "versions": STORE.list_versions(flow["id"]), "runs": STORE.list_runs(flow["id"])})
            return self._json(404, {"error": "not found"})
        match = re.fullmatch(r"/flow/([a-f0-9]{12})", path)
        if match:
            flow = STORE.get_flow(match.group(1))
            if not flow:
                return self._send(404, page_not_found("流程不存在"))
            pending = STORE.get_pending(query["pending"], flow["id"]) if query.get("pending") else None
            return self._send(200, page_flow(flow, pending=pending, message=query.get("msg", ""), kind=query.get("kind", "info")))
        match = re.fullmatch(r"/flow/([a-f0-9]{12})/export", path)
        if match:
            flow = STORE.get_flow(match.group(1))
            if not flow:
                return self._send(404, page_not_found("流程不存在"))
            payload = {"flow": flow, "versions": STORE.list_versions(flow["id"]), "runs": STORE.list_runs(flow["id"], 100)}
            data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="flow-{flow["id"]}.json"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return self.wfile.write(data)
        match = re.fullmatch(r"/flow/([a-f0-9]{12})/version/([a-f0-9]{12})", path)
        if match:
            flow = STORE.get_flow(match.group(1))
            version = STORE.get_version(match.group(2))
            if flow and version and version["flow_id"] == flow["id"]:
                return self._send(200, page_version(flow, version))
            return self._send(404, page_not_found("版本不存在"))
        return self._send(404, page_not_found())

    def do_POST(self) -> None:
        assert STORE
        path = urlparse(self.path).path
        form = self._read_form()
        try:
            if path == "/flows":
                result = domain.create(form)
                flow = STORE.save_flow(form, result)
                return self._send(*_flash_redirect(f'/flow/{flow["id"]}', "草稿已创建", "success"))
            if path == "/demo":
                demo = domain.demo()
                flow = STORE.save_flow({"title": "客户退款审批", "goal": "核对订单并生成退款建议", "nodes": domain.DEFAULT_NODES}, demo["created"])
                return self._send(*_flash_redirect(f'/flow/{flow["id"]}', "示例已创建；先演练再发布", "success"))
            match = re.fullmatch(r"/flow/([a-f0-9]{12})/act", path)
            if match:
                flow = STORE.get_flow(match.group(1))
                if not flow:
                    raise ValueError("流程不存在")
                if form.get("action") == "observe":
                    output = domain.observe(flow["result"], str(form.get("output", "")))
                    output["_meta"] = {
                        "provider": "local-draft",
                        "draft": True,
                        "formal": False,
                        "notice": "直填演练文本只生成本地规则草稿，不更新正式证据，不能发布",
                    }
                    output["draft"] = True
                    STORE.save_run(flow["id"], "observe", dict(form), output, provider="local-draft")
                    return self._send(
                        *_flash_redirect(
                            f'/flow/{flow["id"]}',
                            "本地规则草稿已保存；正式发布必须使用「观察」模型能力",
                            "success",
                        )
                    )
                model_review = latest_model_judgment(flow) if form.get("action") == "publish" else None
                result = domain.act(flow, form.get("action", ""), form, model_review=model_review)
                if form.get("action") == "publish":
                    STORE.publish_flow(
                        flow["id"],
                        flow["result"],
                        model_review or {},
                        result,
                        form.get("note", ""),
                    )
                    return self._send(*_flash_redirect(f'/flow/{flow["id"]}', f'v{result["version"]} 已发布并保存快照', "success"))
                STORE.update_flow(flow["id"], result)
                return self._send(*_flash_redirect(f'/flow/{flow["id"]}', "已更新", "success"))
            match = re.fullmatch(r"/flow/([a-f0-9]{12})/edit", path)
            if match:
                flow = STORE.get_flow(match.group(1))
                if not flow:
                    raise ValueError("流程不存在")
                result = domain.revise(flow, form)
                STORE.update_flow(flow["id"], result)
                return self._send(*_flash_redirect(f'/flow/{flow["id"]}', "修订已保存，旧演练证据已失效", "success"))
            match = re.fullmatch(r"/flow/([a-f0-9]{12})/cap/(\w+)", path)
            if match:
                flow = STORE.get_flow(match.group(1))
                if not flow:
                    raise ValueError("流程不存在")
                output = ai.run_local(STORE, flow, match.group(2), form)
                notice = "本地规则草稿已运行；不生成正式模型证据，也不能用于发布"
                if output.get("draft"):
                    notice += "（已标注 local-draft）"
                return self._send(*_flash_redirect(f'/flow/{flow["id"]}', notice, "success"))
            match = re.fullmatch(r"/flow/([a-f0-9]{12})/prepare/(\w+)", path)
            if match:
                flow = STORE.get_flow(match.group(1))
                if not flow:
                    raise ValueError("流程不存在")
                settings = STORE.get_settings()
                if settings.get("provider_mode") != "byok":
                    raise ValueError("当前是本地规则草稿模式，不能执行正式模型任务；请先到设置切换到 BYOK 并配置模型")
                if not ai.model_ready(settings):
                    raise ValueError("模型任务不可用，等待配置：请填写兼容端点、模型名并保存 API Key")
                key = STORE.get_api_key()
                result = flow["result"]
                messages = ai.messages_for(result, match.group(2), form)
                preview = ai.preview_text(result, match.group(2), settings, step=1)
                request = ai.request_for(settings, messages)
                request["base_url"] = settings["base_url"]
                request["key_fingerprint"] = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
                request["capability"] = match.group(2)
                request["flow_digest"] = STORE.flow_digest(result)
                request["messages_digest"] = ai.send_digest(messages)
                request["loop"] = {
                    "step": 1,
                    "max_steps": ai.MAX_MODEL_STEPS,
                    "trace": [],
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "latency_ms": 0,
                    "origin_id": "",
                }
                pending = STORE.create_pending(
                    flow["id"],
                    match.group(2),
                    form,
                    messages,
                    preview,
                    request,
                    provider="byok",
                    model=settings["model_name"],
                    daily_limit=int(settings["daily_run_limit"]),
                    flow_snapshot=result,
                    flow_version=int(result.get("version", 0)),
                    flow_revision=int(result.get("revision", 0)),
                    flow_digest_value=STORE.flow_digest(result),
                    config_digest=STORE.config_digest(),
                    config_snapshot=STORE.config_snapshot(),
                    send_digest_value=ai.send_digest(messages),
                )
                return self._send(*_redirect(f'/flow/{flow["id"]}?pending={pending["id"]}'))
            match = re.fullmatch(r"/flow/([a-f0-9]{12})/pending/([a-f0-9]{12})/cancel", path)
            if match:
                flow = STORE.get_flow(match.group(1))
                if not flow:
                    raise ValueError("流程不存在")
                if not STORE.cancel_pending(match.group(2), flow["id"]):
                    raise ValueError("只能取消待确认的发送")
                return self._send(*_flash_redirect(f'/flow/{flow["id"]}', "发送已取消", "success"))
            match = re.fullmatch(r"/flow/([a-f0-9]{12})/pending/([a-f0-9]{12})/confirm", path)
            if match:
                return self._confirm(match.group(1), match.group(2))
            if path == "/settings":
                STORE.save_settings(form)
                return self._send(*_flash_redirect("/settings", "设置已保存", "success"))
            if path == "/settings/check":
                settings = STORE.get_settings()
                if settings.get("provider_mode") != "byok":
                    return self._send(*_flash_redirect("/settings", "本地规则模式不发起模型连接检查", "info"))
                key = str(form.get("api_key", "")).strip() or STORE.get_api_key()
                base_url = str(form.get("base_url", "")).strip() or settings["base_url"]
                model.probe(base_url, key, int(settings["timeout_seconds"]))
                return self._send(*_flash_redirect("/settings", "连接检查通过（未发起对话）", "success"))
        except (ValueError, model.ModelError) as exc:
            target = "/" if path == "/flows" else "/settings" if path.startswith("/settings") else path.split("/pending/")[0].split("/cap/")[0].split("/prepare/")[0].split("/act")[0]
            if path == "/flows":
                return self._send(400, page_new(form, str(exc)))
            return self._send(*_flash_redirect(target, str(exc), "error"))
        except Exception as exc:  # noqa: BLE001 - last-resort page for unexpected storage/render errors
            return self._send(500, layout("运行失败", f'<div class="card"><h1>运行失败</h1><p>{esc(exc)}</p><a class="btn" href="/">回工作台</a></div>'))
        return self._send(404, page_not_found())

    def _confirm(self, flow_id: str, pending_id: str) -> None:
        assert STORE
        flow = STORE.get_flow(flow_id)
        if not flow:
            raise ValueError("流程不存在")
        settings = STORE.get_settings()
        pending = STORE.claim_pending(pending_id, flow_id, int(settings["daily_run_limit"]))
        request = pending["request"]
        snapshot = pending["flow_snapshot"]
        capability = pending["capability"]
        payload = pending["payload"]
        messages = pending["messages"]
        loop = request.get("loop") or {}
        step = int(loop.get("step", pending.get("attempt_no", 1)))
        max_steps = int(loop.get("max_steps", request.get("max_steps", ai.MAX_MODEL_STEPS)))
        trace = list(loop.get("trace") or [])
        totals = {
            "input_tokens": int(loop.get("input_tokens", 0)),
            "output_tokens": int(loop.get("output_tokens", 0)),
            "latency_ms": int(loop.get("latency_ms", 0)),
        }
        origin_id = str(loop.get("origin_id") or pending.get("origin_id") or pending_id)
        try:
            key = STORE.get_api_key()
            fingerprint = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
            if fingerprint != request.get("key_fingerprint"):
                raise ValueError("API Key 已在预览后更改，旧发送确认作废")
            if STORE.config_digest() != pending["config_digest"]:
                raise ValueError("模型配置在预览后更改，旧发送确认作废")
            sent_digest = ai.send_digest(messages)
            if not pending["send_digest"] or sent_digest != pending["send_digest"]:
                raise ValueError("发送内容与预览摘要不一致，已拒绝发送")
            if request.get("messages_digest") and request["messages_digest"] != sent_digest:
                raise ValueError("请求摘要与发送内容不一致，已拒绝发送")

            def complete(*, messages: list[dict[str, str]], max_tokens: int):
                return model.complete(
                    base_url=request["base_url"],
                    api_key=key,
                    model=request["model"],
                    messages=messages,
                    max_tokens=max_tokens,
                    timeout=float(request["timeout"]),
                )

            outcome = ai.run_model_step(
                snapshot,
                capability,
                payload,
                messages=messages,
                step=step,
                max_steps=max_steps,
                trace=trace,
                complete=complete,
                max_tokens=int(request["max_tokens"]),
            )
            response = outcome["response"]
            totals["input_tokens"] += response.input_tokens
            totals["output_tokens"] += response.output_tokens
            totals["latency_ms"] += response.latency_ms
            trace = outcome["trace"]

            if outcome["action"] == "tool":
                next_step = step + 1
                if next_step > max_steps:
                    raise ai.ModelPlanError("模型超过工具步数上限仍未 finish")
                next_messages = outcome["messages"]
                next_digest = ai.send_digest(next_messages)
                next_request = dict(request)
                next_request["messages_digest"] = next_digest
                next_request["loop"] = {
                    "step": next_step,
                    "max_steps": max_steps,
                    "trace": trace,
                    "input_tokens": totals["input_tokens"],
                    "output_tokens": totals["output_tokens"],
                    "latency_ms": totals["latency_ms"],
                    "origin_id": origin_id,
                }
                preview = ai.continuation_preview(
                    next_step, max_steps, str(outcome["record"].get("tool", ""))
                )
                try:
                    next_pending = STORE.create_continuation(
                        pending_id,
                        flow_id,
                        capability,
                        payload,
                        next_messages,
                        preview,
                        next_request,
                        provider="byok",
                        model=request["model"],
                        daily_limit=int(settings["daily_run_limit"]),
                        flow_snapshot=snapshot,
                        flow_version=pending["flow_version"],
                        flow_revision=pending["flow_revision"],
                        flow_digest_value=pending["flow_digest"],
                        config_digest=pending["config_digest"],
                        config_snapshot=pending["config_snapshot"],
                        send_digest_value=next_digest,
                    )
                except Exception as exc:  # noqa: BLE001 - keep the completed step visible
                    STORE.fail_pending(pending_id, str(exc))
                    return self._send(
                        *_flash_redirect(
                            f"/flow/{flow_id}",
                            f"下一步确认未创建：{exc}；未发送下一条请求",
                            "error",
                        )
                    )
                return self._send(
                    *_flash_redirect(
                        f'/flow/{flow_id}?pending={next_pending["id"]}',
                        f"第 {step} 步工具返回已加入消息；请核对第 {next_step} 次请求后确认",
                        "success",
                    )
                )

            loop_output = outcome["output"]
            loop_output["_trace"] = trace
            loop_output["_usage"] = {
                **totals,
                "steps": len(trace),
                "max_steps": max_steps,
            }
            usage = loop_output["_usage"]
            binding = {
                "provider": "byok",
                "model": request["model"],
                "core_digest": domain.core_digest(snapshot),
                "version": int(snapshot.get("version", 0)),
                "revision": int(snapshot.get("revision", 0)),
                "request_digest": pending["send_digest"],
            }
            verification = None
            if capability == "observe":
                actual = domain.observe(snapshot, str(payload.get("output", "")))
                actual["model_supported"] = True
                actual["source"] = "model-observation"
                actual["model"] = request["model"]
                actual["notice"] = "模型读取授权演练文本后，本机按授权快照重算；模型声明不进入证据"
                verification = dict(actual)
                output = {
                    **actual,
                    "authoritative": False,
                    "model_notes": loop_output.get("notes", []),
                    "model_claim": loop_output.get("model_claim", {}),
                    "_trace": loop_output.get("_trace", []),
                    "_usage": usage,
                    "_meta": binding,
                }
            elif capability == "judge":
                output = domain.govern_judge(loop_output, snapshot)
                output["_trace"] = loop_output.get("_trace", [])
                output["_usage"] = usage
                output["_meta"] = binding
            else:
                output = loop_output
                output["_meta"] = binding
            record = STORE.finalize_pending(
                pending_id,
                flow_id,
                flow_digest_value=pending["flow_digest"],
                capability=capability,
                payload=payload,
                output=output,
                provider="byok",
                model=request["model"],
                latency_ms=int(usage.get("latency_ms", 0)),
                input_tokens=int(usage.get("input_tokens", 0)),
                output_tokens=int(usage.get("output_tokens", 0)),
                verification=verification,
            )
            if record is None:
                return self._send(
                    *_flash_redirect(f"/flow/{flow_id}", "模型调用期间流程已变更，结果未写入；请重新预览", "error")
                )
        except Exception as exc:  # noqa: BLE001 - every provider/parse failure stays a labelled draft
            fallback = domain.capability(snapshot, capability, payload)
            fallback["_meta"] = {
                "provider": "local-draft",
                "draft": True,
                "formal": False,
                "notice": "模型失败后的本地规则草稿，不更新正式证据，不能用于发布",
            }
            fallback["draft"] = True
            wrote = STORE.fail_pending_with_fallback(
                pending_id,
                flow_id,
                error=str(exc),
                flow_digest_value=pending["flow_digest"],
                capability=capability,
                payload=payload,
                fallback=fallback,
                verification=None,
            )
            suffix = "" if wrote else "；流程已变更，草稿也未写入"
            return self._send(
                *_flash_redirect(
                    f"/flow/{flow_id}",
                    f"模型失败，未生成正式结果；已记录明确标注的本地草稿（不能发布）：{exc}{suffix}",
                    "error",
                )
            )
        return self._send(*_flash_redirect(f"/flow/{flow_id}", "模型调用完成，结果已保存", "success"))

    def log_message(self, fmt: str, *args: Any) -> None:
        return


def main(argv: list[str] | None = None) -> None:
    global STORE
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--db", default=None)
    args = parser.parse_args(argv)
    STORE = Store(args.db)
    server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    print(f"{domain.TITLE} v{domain.VERSION} running at http://127.0.0.1:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
