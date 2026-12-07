# 交付标准对照

本文件对照原批设计与商用标准，逐项说明已实现、证据和待做。它不把定向切片说成整仓验收。

| 标准 | 状态 | 已实现 | 证据 | 待做 / 边界 |
| --- | --- | --- | --- | --- |
| 领域/用例/端口/适配器 | 已实现（独立模块） | `app/domain.py` 纯领域；`app/server.py`/`app/ai.py` 用例；`app/ports.py` 协议；`app/adapters/sqlite_store.py` SQLite 适配器；`app/store.py` 兼容导入 | `docs/ARCHITECTURE.md` 分层表；导入测试与 wheel 安装 | 没有依赖注入容器、独立进程或生产消息队列 |
| 依赖锁定 | 已实现 | `pyproject.toml` 固定 dev/ui 版本；`uv.lock` 覆盖 12 个包 | `uv lock --check`；CI `uv sync --locked` | 上游仍可能撤回版本；锁文件不等于漏洞扫描 |
| 数据库迁移 | 已实现（版本化） | `app/migrations.py` 的 `schema_migrations`；`0001` 基础表、`0002` pending 快照列、`0003` attempt/origin 列、`0004` `attempted_at` 发送授权账本；旧 `records` 迁移 | `test_store.py` 旧表补列与 `schema_version=4`；同 SHA migration 证据 | 没有回滚脚本、在线双写或生产迁移编排 |
| 同 SHA 可复现构建 | 已实现 | CI `uv build --wheel`，源码树外安装并检查模块/CLI | wheel artifact 与同 SHA run | 只构建 Linux wheel；没有 sdist/多平台矩阵 |
| 版本与产物导出 | 已实现 | 发布写不可变版本快照；`/flow/<id>/export` 导出流程、版本、运行 JSON | 版本页、导出测试、390 宽移动导出 JSON | 没有真实业务 PDF/CSV 产物；导出不含 pending/Key |
| 双版本 JUnit | 已实现 | 3.10/3.12 用 `xmlrunner` 生成 JUnit 并上传 | `junit-3.10`、`junit-3.12` artifact | 测试覆盖是切片，不是全产品回归 |
| UI 四档与像素 | 已实现 | 1280/768/390/360 截图；manifest 写入实际 PNG 像素、字节和 SHA-256 | `ui-evidence` artifact 与 manifest | 不是人工视觉验收；字体渲染随 runner 变化 |
| 可访问性基础 | 已实现（基础） | 每个表单控件有 `label` 或 `aria-label`；截图脚本逐页断言覆盖数 | manifest `labelled_controls` | 没有完整 WCAG 审计、键盘/读屏实测 |
| 真实移动主流程 | 已实现（浏览器模拟） | 390 宽从新建、模型观察/判断、发布到导出 JSON；导出文件有 SHA-256 | `14-mobile-new-390.png`、`15-mobile-observe-390.png`、`16-mobile-published-390.png`、`mobile-flow-export.json` | 不是真机 Safari/旧 Android；触摸键盘未测 |
| 真实业务一致性 | 部分 | 退款审批节点、金额上限、审批/财务角色、PASS/FAIL 观察、版本发布 | 领域/HTTP 测试 | 没有真实退款/支付/工单系统或真实用户 |
| 模型工具规划 | 已实现（有界逐请求） | 4 个只读工具、最多 3 步、finish 前必须观察、逐请求确认、轨迹记录；正式发布要求模型观察 + 模型判断 | `test_ai.py`；`test_server.py` 模型门禁、两组合规判断、失败关闭；`model-core-evidence` | 没有真实模型质量评估；模型仍可能选错工具并触发草稿回退 |
| 观察证据真实性 | 已实现 | 模型 `status/passed` 只作 `model_claim`；本机按授权快照重算并标记 `model_supported`；本地直存证据只是草稿 | `test_domain.py`、`test_server.py` | 解析只支持 `PASS/FAIL` 行，不支持自然语言演练报告 |
| 确认范围与竞态 | 已实现（逐请求） | 每次请求完整消息 + 完整工具返回 + 三个摘要；claim/finalize/continuation 事务内比较 | 确认页截图、篡改摘要、配置/流程变化、并发确认测试 | 已发出的上游请求不能强制终止；没有分布式锁 |
| 预算/超时/取消 | 已实现 | 每日 pending 计数、单次超时、取消、10 分钟过期；失败只写 `local-draft` 草稿 | 合成 HTTP 测试 | 多步确认的总耗时可能超过单次超时；预算按请求次数计 |
| 安全 | 已实现（切片） | Key AES-GCM、只写、掩码、拒绝重定向、1 MiB 上限 | 设置页与存储测试 | 没有密钥轮换、审计日志、权限隔离 |

## 结论口径

- 可以说：Flow Draft 0.5.0 的退款审批流程切片、版本快照、逐请求确认、独立 ports/adapters、版本化 SQLite 迁移、模型观察 + 模型判断发布门禁、观察证据重算和键盘/移动主流程已实现，并以同 SHA 远端 CI 送审。
- 不能说：真实退款系统已验证、真实模型质量已验收、整仓商用标准已通过、可访问性已认证。
