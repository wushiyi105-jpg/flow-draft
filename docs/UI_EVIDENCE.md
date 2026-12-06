# UI 证据

`scripts/ui_evidence.py` 在 CI 中启动真实产品 HTTP 服务、临时 SQLite、合成 OpenAI 兼容端点和真实 Chromium。

## 覆盖

1. 工作台 1280
2. 新建页 1280
3. 流程详情 1280
4. 流程详情 768
5. 流程详情 390
6. 流程详情 360
7. BYOK 设置 1280
8. 发送确认 1280（完整初始消息、授权工具输入、流程/配置/发送摘要）
9. 版本快照 1280
10. 帮助 390
11. 发送确认 390
12. 模型工具轨迹 1280（展开 observe 的 2 步轨迹）
13. 模型工具轨迹 390

## 断言

- 截图前检查 `document.documentElement.scrollWidth <= window.innerWidth + 2`，横向溢出即失败。
- 每个 `input`（隐藏项除外）、`textarea`、`select` 必须有 `label` 或 `aria-label`；manifest 记录 `labelled_controls`。
- manifest 记录 viewport、PNG 实际像素、字节数、SHA-256，以及流程版本/摘要、发送摘要、观察状态、轨迹步数和合成模型调用次数。
- 流程通过 HTTP 创建、演练、发布；发送确认只生成预览。随后用合成端点确认一次 observe，由本机把全节点 PASS 重算为 `passed`，并截取轨迹页。

## 不覆盖

- 真实手机、Safari 或旧 Android
- 真实模型端点或真实 Key
- 视觉像素级人工签字
- 完整 WCAG 审计、读屏和键盘全流程
