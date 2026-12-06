# AI 能力与边界

Flow Draft 的四项能力都可以用本地确定性规则运行，也可以配置 BYOK OpenAI 兼容端点。

## 四项能力

| 能力 | 输入 | 输出 | 本地规则 |
| --- | --- | --- | --- |
| 判断 judge | 流程快照 | verdict、reason、evidence | 检查失败为 blocked；高风险为 review；有完整演练证据且低风险为 ready |
| 解释 explain | 流程快照 | 关键路径、瓶颈、发现 | 按依赖计算最长路径，取 SLA 最大节点为瓶颈 |
| 生成 generate | 流程快照 | 审批清单、演练用例 | 覆盖金额超限、审批分离、通知归档 |
| 观察 observe | 流程快照 + 演练输出 | 通过/失败/缺失节点 | 解析 `PASS 节点` 与 `FAIL 节点 - 原因` |

## 本地模式

默认 `local-simulation`，不联网。所有结果带 `provider=local`，页面标注「本地模拟」。

## BYOK 两阶段

1. **预览**：只构造消息、端点、模型、Key 指纹、超时和输出上限，写入 `pending_runs`，页面展示发送范围。
2. **确认**：原子领取待确认请求后调用 `/chat/completions`。预览后更换 Key 会让旧确认作废；请求配置使用预览时的快照，不读取后来修改的端点或模型。

## 安全

- Key 使用 AES-GCM 加密，AAD 为 `flow-draft/byok/v1`。
- 默认密钥文件 `.byok.key`；可用 32 字节 base64/hex 的 `FLOW_DRAFT_SECRET_KEY` 覆盖。
- 页面只显示末四位；JSON 导出不包含 Key、密文和 pending 请求。
- 拒绝跟随重定向；响应上限 1 MiB。

## 预算与恢复

- 超时 1–60 秒；输出 64–4000 tokens；每日 1–200 次。
- 待确认 10 分钟过期；running 超过 10 分钟标记失败。
- 模型失败会记录失败原因，并按本地规则生成 `local-fallback`，不自动重试。
- 已经发出的上游 HTTP 请求不能强制终止，页面和文档均不声称支持。

## 证据范围

CI 使用本地合成 OpenAI 兼容 HTTP 服务验证请求前零调用、确认后一次调用、取消、Key 变更、预算和超时回退。没有真实模型、真实 Key 或真实退款数据；这不是商用验收。
