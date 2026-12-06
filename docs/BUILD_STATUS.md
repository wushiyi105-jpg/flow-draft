# 构建状态

- 版本：`0.2.0`
- 分支：`codex/initial-build`
- 入口：`python -m app.cli serve --port 8080`
- 存储：SQLite `flows`、`flow_versions`、`ai_runs`、`pending_runs`、`settings`
- 旧数据：启动时把 `records(kind='workflow_draft')` 迁移为新的流程记录
- UI：工作台、新建、流程详情、版本快照、设置、帮助、404
- 能力：判断、解释、生成、观察；本地规则和 BYOK 两种运行方式
- 测试：领域、存储、AI 解析、BYOK 预览/确认/取消/预算/超时回退、HTTP 页面
- CI：`lint`、`test (3.10)`、`test (3.12)`、`ui-evidence`

## 未覆盖

- 真实退款/支付/工单系统
- 真实模型与真实 Key
- 多用户、权限、多租户
- 已发出上游请求的强制终止
- 生产部署和性能压测
