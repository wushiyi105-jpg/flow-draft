# 构建状态

- 版本：`0.3.0`
- 分支：`codex/initial-build`
- 入口：`uv run python -m app.cli serve --port 8080`
- 依赖：`uv.lock`；CI `uv sync --locked`
- 存储：SQLite `flows`、`flow_versions`、`ai_runs`、`pending_runs`、`settings`
- 迁移：`Store._init` 建表；`_ensure_column` 为旧 `pending_runs` 补流程/配置/发送摘要与快照列；旧 `records(kind='workflow_draft')` 迁移为流程
- UI：工作台、新建、流程详情、版本快照、设置、帮助、404；BYOK 确认页展示完整初始消息、授权工具输入和三个摘要
- 能力：判断、解释、生成、观察；本地规则和 BYOK 两种运行方式
- 模型：BYOK 最多 3 步只读工具循环；轨迹记录输入摘要、工具、观察、决策和终止原因
- 证据：观察状态由本机按授权版本重算，模型只提供 `model_claim`；发布要求完整 `passed`
- 测试：领域、存储、AI 工具循环、观察重算、确认/配置/版本竞态、合成 HTTP 页面
- CI：`lint`、`test (3.10)`、`test (3.12)`、`wheel`、`ui-evidence`；JUnit 与 wheel 可下载
- 同 SHA 证据：`cbfde75fffa1d8e0bee3680e51e31971eacd793a` / run `47632819411`，5 job success；3.10/3.12 各 62 测试 0 失败；UI 13 张
- 关键 artifact：`junit-3.10` `15980358382`、`junit-3.12` `15981005030`、`flow-draft-wheel` `15980057878`、`ui-evidence` `15980207674`
- 说明：0.3.0 只覆盖退款审批流程切片；真实系统、真实模型、真机与完整 WCAG 未验证

## 未覆盖

- 真实退款/支付/工单系统
- 真实模型与真实 Key
- 多用户、权限、多租户
- Alembic、独立 ports/adapters 包、生产执行器
- 已发出上游请求的强制终止
- 生产部署、性能压测和完整 WCAG 审计
