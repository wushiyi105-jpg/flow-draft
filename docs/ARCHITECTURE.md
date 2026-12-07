# 架构与数据流

`0.5.0` 是单进程、SQLite 持久化的本地工作台。模型通过只读工具参与判断和观察，正式发布由模型判断 + 模型观察双门禁控制。领域、用例、端口和适配器已经拆到独立模块：`app/ports.py` 定义协议，`app/adapters/sqlite_store.py` 实现 SQLite 适配器，`app/store.py` 只保留兼容导入。

## 分层对照

| 层 | 位置 | 职责 | 不做什么 |
| --- | --- | --- | --- |
| 领域 | `app/domain.py` | 节点解析、拓扑排序、指标、风险、检查、发布门禁、确定性 `PASS/FAIL` 观察、判断/解释/生成 | 不访问数据库、不发 HTTP、不读环境变量 |
| 用例 | `app/server.py` | HTTP 页面、逐请求预览、确认、取消、发布、修订、导出 | 不把模型 prose 当成证据 |
| 用例 | `app/ai.py` | 能力提示、完整消息、单步模型请求、工具执行、结果校验、观察候选 | 不执行 shell、不写业务数据 |
| 端口 | `app/ports.py` | `WorkbenchStore`、`FlowRepository`、`PendingRepository`、`SettingsRepository`、`ModelGateway` | 不绑定 SQLite 或 HTTP |
| 适配器 | `app/adapters/sqlite_store.py` | 流程、版本、运行、pending、设置、版本化迁移 | 不解释业务规则 |
| 适配器 | OpenAI 兼容 HTTP | `/chat/completions`、`/models` | 只在确认后调用 |
| 适配器 | AES-GCM | Key 加密，AAD `flow-draft/byok/v1` | 页面/导出不返回明文或密文 |
| 适配器 | HTML/CSS | 工作台、详情、设置、版本、帮助 | 不宣称商用可访问性认证 |

## 逐请求确认与外发摘要

每次 BYOK 预览都会保存：

- `flow_snapshot`、`flow_digest`、`flow_version`、`flow_revision`；
- `config_snapshot` / `config_digest`：端点、模型、超时、输出上限、每日预算和 Key 指纹；
- `messages`：本次请求将逐字发送的完整消息；
- `send_digest`：`messages` 的 SHA-256；
- `request.loop`：当前步号、最大步数、已完成轨迹、累计 usage 和 `origin_id`；
- `attempt_no` / `origin_id`：第几次请求、同一条工具链的起点。

首次确认只发送一条模型请求。模型返回 `tool` 后，本机执行工具，把完整工具返回追加到消息；`Store.create_continuation` 在一个事务内创建下一条 pending 并把上一条标记完成。下一条 pending 继续展示完整消息和摘要，用户再次确认后才会发下一次请求。因此不会出现“一次确认内隐式外发多步工具返回”。

确认边界会再次计算 `ai.send_digest(pending["messages"])`，与 `send_digest`、`request.messages_digest` 同时比较；不一致直接拒绝。`claim_pending` 还会在 `BEGIN IMMEDIATE` 中比较流程摘要、配置摘要和发送摘要。模型返回后，`finalize_pending` 再比较流程摘要；不一致时只标失败，不写 `ai_runs`、不更新流程。失败回退使用同一保护。

## 有界模型工具

`app/ai.py` 只注册四个只读工具：

1. `read_flow`
2. `read_checks`
3. `read_verification`
4. `read_validation_output`

`run_model_step` 每次只发一条请求；HTTP 层用它实现逐请求确认，`run_model_loop` 仍保留给直接调用者和测试，用同一单步函数组成最多 3 步循环。`finish` 前至少调用一个工具；`observe` 必须先调用 `read_validation_output`。工具返回不再截断，完整内容进入下一轮消息；轨迹只保存展示摘要和摘要值。

## 观察证据

`domain.observe` 只接受授权快照的节点列表和用户粘贴的 `PASS/FAIL` 文本。未知节点、缺失节点、同一节点 PASS/FAIL 冲突都不会产生通过证据。发布门禁要求 `status=passed`、节点顺序一致、版本和修订号一致；模型返回的 `status` / `passed` 只保存为 `model_claim`，不进入 `verification`。

## 版本化迁移与可复现

- `app/migrations.py` 维护 `schema_migrations`，当前 `LATEST=4`；`attempted_at` 是发送授权账本。
- `0001` 建基础表；`0002` 为旧 `pending_runs` 补流程/配置/发送摘要与快照列；`0003` 补 `attempt_no` / `origin_id`。
- 旧 `records(kind='workflow_draft')` 继续迁移为 `flows`。
- 依赖由 `uv.lock` 锁定；CI 使用 `uv sync --locked`。
- 同 SHA 构建 `uv build --wheel`，在源码树外安装并检查 CLI/模块导入。
- 双版本 JUnit 上传 `junit-3.10`、`junit-3.12`；UI 证据包含实际像素、标签覆盖、横向溢出，以及 390 宽从新建到导出 JSON 的主流程产物。

## 明确未做

- 没有真实退款、支付、工单、风控系统。
- 没有账号、权限、多租户、团队协作、生产执行器、队列或分布式锁。
- 没有真实模型或真实 Key；只有合成 OpenAI 兼容 HTTP 端点。
- 已发出的上游请求不能强制终止；移动端证据是 Chromium 模拟，不是真机 Safari/旧 Android。
