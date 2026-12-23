# Dispatch 委派纪律

当前调用本 Skill 的 Harness（Antigravity / Claude Code / Codex / OpenCode）即为主控，负责需求澄清、任务拆解、测试验收与最终收口。委派必须赚回启动与上下文开销，常规小改直接由主控完成。

- **原生子代理优先、防自调拦截**：目标角色的模型家族与当前宿主一致（或不需要锁定异构模型家族）时，直接调用当前宿主的原生子代理工具（`writer`、`design-architect`、`visual-creator`、`slide-creator`、`quick-researcher`、`engineer`）；需要锁定其他模型家族或独立 CLI 工具链时，通过 `dispatch` skill 的 `delegate.py` 外派给 `agy`、`claude`、`codex` 或 `opencode`。`delegate.py` 会自动拦截「调到宿主自身 provider」的情况（exit 6）。
- **关键分工边界**：
  - 长文写作（论文、报告、文案、技术文档、PPT 逐页文字）优先交 Gemini：当前宿主就是 Antigravity/Gemini 时直接承接或调原生 `writer` 子代理；其他宿主通过 `--role writer`（`agy`）外派给 Gemini。
  - 高品质 PPT 采用两段流水线：先由 Claude（`design-architect` / `visual-creator`）定视觉规范与样板页，再交 Kimi（`slide-creator`）批量制作可编辑 `.pptx`。
  - 外派 `engineer`（Codex/GPT）时必须在 handoff 中列出严格的文件白名单与变更边界，禁止其写文档、自造测试、冒烟脚本、哈希校验或备份文件；测试由主控统一执行。
- **三档权限**：评审与批判用 `review`（只读）；资料调研用 `research`（项目只读，下载落盘到全局缓存目录，优先由主控下载后再把路径交给 worker）；代码实现与视觉/PPT 成品用 `build`（项目可写）。
- **单一事实源**：外部委派、模型路由与降级策略以 `dispatch` skill 配置和实时 Magpie 网关（`agy` 以 `agy models`）为准；主控始终复核 worker 产出的关键结论与文件改动后再交付用户。
