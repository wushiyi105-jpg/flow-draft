# 构建状态

- 版本：`0.5.0`
- 分支：`codex/initial-build`
- 入口：`uv run python -m app.cli serve --port 8080`
- 依赖：`uv.lock`；CI `uv sync --locked`
- 存储：SQLite `flows`、`flow_versions`、`ai_runs`、`pending_runs`、`settings`、`schema_migrations`
- 迁移：`app/migrations.py` 版本化迁移，`LATEST=4`；`0004` 增加 `attempted_at` 发送授权账本
- 端口/适配器：`app/ports.py` 协议；`app/adapters/sqlite_store.py` SQLite 适配器；`app/store.py` 兼容导入
- UI：工作台、新建、流程详情、版本快照、设置、帮助、404；每次 BYOK 请求展示完整消息、完整工具返回和三个摘要
- 能力：判断、解释、生成、观察；默认 BYOK，本地规则只作 `local-draft` 草稿
- 模型：BYOK 最多 3 步只读工具，逐请求确认；轨迹记录输入摘要、工具、观察、决策和终止原因
- 证据：观察状态由本机按授权版本重算，模型只提供 `model_claim`；发布要求模型观察证据 + 绑定核心摘要的模型判断
- 测试：领域、存储、AI 单步/循环、逐请求确认、篡改摘要、并发/取消/配置变化、跨日预算、合成 HTTP
- CI：`lint`、`test (3.10)`、`test (3.12)`、`wheel`、`model-core-evidence`、`ui-evidence`；JUnit、wheel、模型证据、UI 可下载
- 同 SHA 证据：`7ca781f17af300727f57965839e17d1f79253ace` / run `47924730006`，6 job success；3.10/3.12 各 83 测试 0 失败；UI 24 项（22 图 + 2 导出）
- 关键 artifact：`junit-3.10` `16107875572`、`junit-3.12` `16106277072`、`flow-draft-wheel` `16105888631`、`model-core-evidence` `16106637030`、`ui-evidence` `16107017839`
- JUnit：3.10 SHA-256 `0ebf76bccafeb38de7e374d2ce902894864d13d44a52e868f45a86835e81d248`；3.12 SHA-256 `feaae7ef67aa1cfd4cc81765477d035269049b76003c98eed0d720c05c514ff6`
- 键盘证据：`18-keyboard-new-title-1280.png`、`19-keyboard-publish-1280.png`、`20-keyboard-export-390.png`、`21-keyboard-confirm-1280.png`；焦点均 `:focus-visible=true`，outline `solid 2px/3px`
- 说明：0.5.0 只覆盖退款审批流程切片；真实系统、真实模型、真机、读屏与完整 WCAG 未验证

## 未覆盖

- 真实退款/支付/工单系统
- 真实模型与真实 Key
- 多用户、权限、多租户
- 生产执行器、分布式锁、回滚迁移
- 已发出上游请求的强制终止
- 生产部署、性能压测和完整 WCAG 审计
