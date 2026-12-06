# 构建状态

- 版本：`0.4.0`
- 分支：`codex/initial-build`
- 入口：`uv run python -m app.cli serve --port 8080`
- 依赖：`uv.lock`；CI `uv sync --locked`
- 存储：SQLite `flows`、`flow_versions`、`ai_runs`、`pending_runs`、`settings`、`schema_migrations`
- 迁移：`app/migrations.py` 版本化迁移，`LATEST=3`；旧库按序补列，旧 `records(kind='workflow_draft')` 迁移为流程
- 端口/适配器：`app/ports.py` 协议；`app/adapters/sqlite_store.py` SQLite 适配器；`app/store.py` 兼容导入
- UI：工作台、新建、流程详情、版本快照、设置、帮助、404；每次 BYOK 请求展示完整消息、完整工具返回和三个摘要
- 能力：判断、解释、生成、观察；本地规则和 BYOK 两种运行方式
- 模型：BYOK 最多 3 步只读工具，逐请求确认；轨迹记录输入摘要、工具、观察、决策和终止原因
- 证据：观察状态由本机按授权版本重算，模型只提供 `model_claim`；发布要求完整 `passed`
- 测试：领域、存储、AI 单步/循环、逐请求确认、篡改摘要、并发/取消/配置变化、合成 HTTP
- CI：`lint`、`test (3.10)`、`test (3.12)`、`wheel`、`ui-evidence`；JUnit、migration、wheel、UI 可下载
- 同 SHA 证据：`19ae0a8cd8a2e658854ac2567e4945b5122f8b5f` / run `47661298362`，5 job success；3.10/3.12 各 69 测试 0 失败；UI 19 项
- 关键 artifact：`junit-3.10` `15991904780`、`junit-3.12` `15991834946`、`flow-draft-wheel` `15992501955`、`ui-evidence` `15992029150`
- 说明：0.4.0 只覆盖退款审批流程切片；真实系统、真实模型、真机与完整 WCAG 未验证

## 未覆盖

- 真实退款/支付/工单系统
- 真实模型与真实 Key
- 多用户、权限、多租户
- 生产执行器、分布式锁、回滚迁移
- 已发出上游请求的强制终止
- 生产部署、性能压测和完整 WCAG 审计
