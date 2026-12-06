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
8. 发送确认 1280（完整本次消息、授权工具输入、流程/配置/发送摘要）
9. 版本快照 1280
10. 帮助 390
11. 发送确认 390
12. 模型工具轨迹 1280（展开 observe 的 2 步轨迹）
13. 模型工具轨迹 390
14. 移动端新建 390
15. 移动端演练证据 390
16. 移动端发布 390
17. BYOK 观察第 2 次请求确认 390（含完整消息）
18. BYOK 观察第 2 次请求消息尾部 390（滚动到完整工具返回末端）
19. 键盘新建标题焦点 1280
20. 键盘发布按钮焦点 1280
21. 键盘导出链接焦点 390
22. 键盘确认发送按钮焦点 1280
23. `mobile-flow-export.json`（390 宽发布后的真实导出产物）
24. `keyboard-flow-export.json`（纯键盘发布后的真实导出产物）

## 断言

- 截图前检查 `document.documentElement.scrollWidth <= window.innerWidth + 2`，横向溢出即失败。
- 每个 `input`（隐藏项除外）、`textarea`、`select` 必须有 `label` 或 `aria-label`；manifest 记录 `labelled_controls`。
- manifest 记录 viewport、PNG 实际像素、字节数、SHA-256，以及流程版本/摘要、发送摘要、观察状态、逐请求确认次数和合成模型调用次数。
- 流程通过 HTTP 创建、演练、发布；BYOK 观察分两次确认：第 1 次返回工具结果，第 2 次携带完整工具返回并完成；第 2 次确认页必须显示 `TAIL-OBSERVE-MUST-BE-VISIBLE`，并单独截取滚动到末尾的消息尾部。
- 390 宽主流程通过 Chromium 表单完成新建、生成演练顺序、保存全 PASS、发布，并下载导出 JSON；导出文件单独记录 SHA-256。
- 键盘主流程只用 Tab/Enter/Space 完成新建、发布和导出；确认页只用键盘聚焦“确认发送”并截图，不实际发送。每个焦点断言 `:focus-visible` 且 outline 非 none/0，manifest 记录活动元素与 outline。

## 不覆盖

- 真实手机、Safari 或旧 Android
- 真实模型端点或真实 Key
- 视觉像素级人工签字
- 读屏软件、完整 WCAG 审计和所有浏览器/输入法组合
