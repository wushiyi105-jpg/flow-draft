# 架构与数据流

`0.3.0` 仍是一个单进程、SQLite 持久化的本地工作台。领域、用例、端口和适配器在模块层分开，没有为了目录好看拆成独立包，也没有 Alembic、登录、多人权限或生产执行器。

## 分层对照

| 层 | 位置 | 职责 | 不做什么 |
| --- | --- | --- | --- |
| 领域 | `app/domain.py` | 节点解析、拓扑排序、指标、风险、检查、发布门禁、确定性 `PASS/FAIL` 观察、判断/解释/生成 | 不访问数据库、不发 HTTP、不读环境变量 |
| 用例 | `app/server.py` | HTTP 页面、预览、确认、取消、发布、修订、导出 | 不把模型 prose 当成证据 |
| 用例 | `app/ai.py` | 能力提示、完整消息、有界模型工具循环、结果校验、观察候选 | 不执行 shell、不写业务数据 |
| 用例 | `app/store.py` | 流程/版本/运行/待确认/设置的事务与快照比较 | 不解释业务规则 |
| 端口 | `Store` 方法 | 流程、配置、pending 的读取与条件写入 | — |
| 端口 | `model.complete` / `model.probe` | OpenAI 兼容 HTTP 调用、连接探测 | 不跟随重定向 |
| 端口 | `ai.run_model_loop(complete=...)` | 可注入的模型调用，便于合成 HTTP 测试 | 不允许任意工具 |
| 适配器 | SQLite | 流程、版本、运行、pending、设置 | 默认 `data/app.db` |
| 适配器 | OpenAI 兼容 HTTP | `/chat/completions`、`/models` | 只在确认后调用 |
| 适配器 | AES-GCM | Key 加密，AAD `flow-draft/byok/v1` | 页面/导出不返回明文或密文 |
| 适配器 | HTML/CSS | 工作台、详情、设置、版本、帮助 | 不宣称商用可访问性认证 |

## 确认与迟到响应

每次 BYOK 预览都会保存：

- `flow_snapshot`：授权时的完整流程结果；
- `flow_digest`：流程快照的 SHA-256；
- `config_snapshot` / `config_digest`：端点、模型、超时、输出上限、每日预算和 Key 指纹；
- `send_digest`：初始消息的 SHA-256；
- `flow_version` / `flow_revision`：授权版本与修订号。

确认时在 `BEGIN IMMEDIATE` 中同时比较流程、配置和发送摘要；任何一项变化都把 pending 标为 `failed` 并拒绝发送。模型调用结束后，`finalize_pending` 再在同一事务内比较流程摘要；不一致时只标失败，不写 `ai_runs`、不更新流程，避免迟到响应覆盖修订后的新流程。失败回退使用同一保护。

## 有界模型工具循环

`app/ai.py` 只注册四个只读工具：

1. `read_flow`
2. `read_checks`
3. `read_verification`
4. `read_validation_output`

模型每步返回一个 `tool` 或 `finish`；工具由本机代码执行，真实观察写入下一轮消息。最多 3 步，`finish` 前至少调用一个工具；`observe` 必须先调用 `read_validation_output`。轨迹记录每步输入摘要、工具、参数、观察摘要、决策、原因和终止原因。

## 观察证据

`domain.observe` 只接受授权快照的节点列表和用户粘贴的 `PASS/FAIL` 文本。未知节点、缺失节点、同一节点 PASS/FAIL 冲突都不会产生通过证据。发布门禁要求 `status=passed`、节点顺序一致、版本和修订号一致；模型返回的 `status` / `passed` 只保存为 `model_claim`，不进入 `verification`。

## 迁移与可复现

- `Store._init` 创建当前表；旧库通过 `_ensure_column` 为 `pending_runs` 补 `flow_version`、`flow_revision`、`flow_digest`、`config_digest`、`send_digest`、`flow_snapshot`、`config_snapshot`。
- 旧 `records(kind='workflow_draft')` 继续迁移为 `flows`。
- 依赖由 `uv.lock` 锁定；CI 使用 `uv sync --locked`。
- 同 SHA 构建 `uv build --wheel`，在源码树外安装并检查 CLI/模块导入。
- 双版本 JUnit 上传 `junit-3.10`、`junit-3.12`；UI 证据包含实际像素尺寸、标签覆盖和横向溢出检查。

## 明确未做

- 没有真实退款、支付、工单、风控系统。
- 没有 Alembic、独立 `ports/adapters` 包、账号、权限、多租户、团队协作。
- 没有生产执行器、队列、重试编排或上游请求强制终止。
- 没有真实模型或真实 Key；只有合成 OpenAI 兼容 HTTP 端点。
