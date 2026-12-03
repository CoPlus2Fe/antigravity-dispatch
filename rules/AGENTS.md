# Dispatch 委派纪律

Antigravity 是唯一主控，负责需求澄清、任务拆分、最终落地与验收。委派必须赚回启动与上下文开销，常规小改直接完成。

- **双路径原则**：不需要锁定特定模型家族时，优先调用 Antigravity 原生子代理（`design-architect`、`quick-researcher`、`visual-creator`、`writing-specialist`）；必须锁定 GPT / Claude / 特定国产模型，或需要独立 CLI 重工具链时，通过 `dispatch` skill 外派给 `codex`、`claude` 或 `opencode`。
- **三档权限**：评审与批判用 `review`（只读）；资料调研用 `research`（项目只读，下载落盘到全局缓存目录，优先由主控下载后再把路径交给 worker）；代码实现、调试与 PPT/前端成品用 `build`（项目可写）。
- **单一事实源**：涉及外部委派、模型路由或降级策略时，以 `dispatch` skill 的配置与实时 Magpie 网关模型目录为准；主控始终复核 worker 产出的关键结论与文件改动后再交付用户。
