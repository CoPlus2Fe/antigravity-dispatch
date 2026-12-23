---
name: dispatch
description: 宿主无关的多模型与角色任务调度器（谁调用谁做主控）。当任务需要按职能角色分工（长文写作、架构与视觉规范、前端页面实现、PPTX 批量制作、快速检索、定向代码实现与排障），或用户显式要求调用 /dispatch、切换/外派给 Gemini（agy）、Claude（Claude Code）、GPT（Codex）或 Kimi/国产模型（OpenCode），或需要做模型可用性检查与降级时激活。
---

# Dispatch — 多模型与角色调度（宿主无关）

**当前调用本 Skill 的 Harness（Antigravity / Claude Code / Codex / OpenCode）即为主控**，负责理解需求、拆解任务、测试验收与最终收口。小改动与常规问答直接完成，不为了外派而外派。

## 核心工作流

1. **判断路径（主控直做 vs 原生子代理 vs 外部 CLI）**
   - **目标角色与当前宿主同家族，或无需锁定异构模型家族**：直接调用当前宿主的**原生子代理工具**（角色已同步为 `writer`、`design-architect`、`visual-creator`、`slide-creator`、`quick-researcher`、`engineer`）。
   - **需要异构模型家族或独立 CLI 工具链**：通过 `scripts/delegate.py` 外派（自动注入 `agents/<role>.md` 人设；检测到调回当前宿主自身 provider 时默认拦截并返回 exit `6`，提醒改用原生子代理）：
     - 长文 / 论文 / 技术文档 / PPT 逐页文字 → `writer`（`agy` / Gemini；若当前宿主即 Antigravity 则直接写或调原生 `writer` 子代理）
     - 架构规划 / 独立评审 / 视觉设计规范 → `design-architect`（`claude` / Opus）
     - 前端 UI 设计与实现 / PPT 视觉样板 → `visual-creator`（`claude` / Sonnet）
     - PPTX 批量制作 → `slide-creator`（`opencode` / Kimi；高品质 PPT 先让 Claude 定视觉规范再交 Kimi 展开）
     - 快速检索与资料整理 → `quick-researcher`（`opencode` / DeepSeek 4.1 Flash，优先官方 API）
     - 定向核心代码实现与排障 → `engineer`（`codex` / GPT）
   - 详细映射与降级策略见 [routing.md](references/routing.md)。

2. **确定权限档位（三档选一）**
   - `review`：项目只读，无写入，适合架构评审、代码审查、方案批判与只读写作。
   - `research`：项目只读，仅允许写入全局缓存目录 `~/.cache/dispatch/research/<task>/`；**调研资料优先由主控先下载**，把本地路径交给 worker 只读分析，避免污染云同步目录。
   - `build`：项目内可读写，适合前端实现、PPTX 制作与定向代码修改。
   - 参数映射与安全约束见 [permissions.md](references/permissions.md)。

3. **确认模型可用性（Magpie 网关 / agy 模型清单）**
   - 优先读取同目录 `config.local.json`，不存在时回退 `config.example.json`。
   - `delegate.py` 调用前自动校验首选固定渠道（`codex`/`claude`/`opencode` 查 Magpie `GET /v1/models`；`agy` 查 `agy models`）；不可用时沿降级链切换并在返回结果中明确标注「已降级」。
   - 怀疑环境、人设漂移或网关异常时，先运行 `python3 <skill>/scripts/doctor.py`。

4. **起草严格 Handoff 并执行外派**
   - 按 [handoff.md](references/handoff.md) 写任务简报到临时文件，只传目标、文件白名单、已定约束与验收标准，不粘贴整段聊天历史。
   - **派给 `engineer`（Codex/GPT）必带护栏**：明确列出允许改动的文件清单与函数边界；重申「不写文档、不自造测试/冒烟脚本/哈希脚本/备份文件」；测试与验收由主控执行。
   - 按 [runtime.md](references/runtime.md) 调用 `scripts/delegate.py`（支持 `--dry-run` 零成本预演）。无法自动识别当前宿主时传 `--me <antigravity|claude|codex|opencode>`；确需同家族独立新会话时显式加 `--allow-self`。
   - 用户要求与某个模型**直接多轮对话**时，固定同一 `--provider`、`--model` 与 `--session`，忠实转达回答，直到用户收回主控权。

5. **验收与收口（完成标准）**
   - 复核 worker 产出的文本与代码 diff；由主控运行必要的测试或预览，未实测项如实标注。若返回退出码 `3`，先检查护栏告警（只读越界或参数不匹配）再决定是否采纳。
   - 简明交代：**当前主控、参与角色/模型、是否触发降级、产出路径或关键结论**。
   - 外部调用失败时直接暴露原因与排障建议，不静默切换其他家族冒充原模型。

## 日常高频场景速查

| 场景 | 默认角色 / 路径 | 默认权限 |
| :--- | :--- | :--- |
| 学术论文 / 报告 / 技术文档 / PPT 文案 | `writer`（`agy` Gemini；宿主即 Antigravity 则直做/原生子代理） | `review` |
| 架构设计 / 方案批判 / 独立评审 | `design-architect`（`claude` Opus；宿主即 Claude 则原生子代理） | `review` |
| 前端 UI 设计与实现 / 视觉重构 | `visual-creator`（`claude` Sonnet；宿主即 Claude 则原生子代理） | `build` |
| 高品质 PPTX 制作（两段流水线） | 先 `visual-creator`/`design-architect`（Claude）定视觉规范 → 再 `slide-creator`（`opencode` Kimi）批量生成 `.pptx` | `review` → `build` |
| 常规 PPTX 批量制作 / 模板填充 | `slide-creator`（`opencode` Kimi） | `build` |
| 文献检索 / 快速查证 / 资料整理 | `quick-researcher`（`opencode` DeepSeek 4.1 Flash，优先官方 API；主控先下大文件） | `research` |
| 核心代码实现 / 复杂 Bug 排查 | `engineer`（`codex` GPT，严格白名单，主控负责测试；宿主即 Codex 则原生子代理） | `build` / `review` |
| 国产模型专项工具链 | `cn-toolbox`（`opencode`） | `build` |

> 完成派工前核对：路径选对（同家族用原生子代理）、权限不越界、Codex 白名单与禁杂物约束已写清、模型已校验、最终结果已由主控验收。
