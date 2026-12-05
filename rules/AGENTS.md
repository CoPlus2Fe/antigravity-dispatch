# Dispatch 委派纪律

Antigravity（Gemini）是唯一主控，负责需求澄清、任务拆解、文字/文档/论文写作、测试验收与最终收口。委派必须赚回启动与上下文开销，常规小改和纯写作任务直接由主控配对应写作 Skill 完成。

- **双路径原则**：不需要锁定特定模型家族时，优先调用 Antigravity 原生子代理（`design-architect`、`visual-creator`、`slide-creator`、`quick-researcher`、`engineer`）；必须锁定 GPT / Claude / Kimi 等特定模型家族或独立 CLI 工具链时，通过 `dispatch` skill 外派给 `codex`、`claude` 或 `opencode`。
- **关键分工边界**：
  - 写作（论文、报告、文案、技术文档、PPT 逐页文字）由主控 Gemini 直接承接，不外派给 GPT。
  - 高品质 PPT 采用两段流水线：先由 Claude（`design-architect` / `visual-creator`）定视觉规范与样板页，再交 Kimi（`slide-creator`）批量制作可编辑 `.pptx`。
  - 外派 `engineer`（Codex/GPT）时必须在 handoff 中列出严格的文件白名单与变更边界，禁止其写文档、自造测试、冒烟脚本、哈希校验或备份文件；测试由主控统一执行。
- **三档权限**：评审与批判用 `review`（只读）；资料调研用 `research`（项目只读，下载落盘到全局缓存目录，优先由主控下载后再把路径交给 worker）；代码实现与视觉/PPT 成品用 `build`（项目可写）。
- **单一事实源**：外部委派、模型路由与降级策略以 `dispatch` skill 配置和实时 Magpie 网关模型目录为准；主控始终复核 worker 产出的关键结论与文件改动后再交付用户。
