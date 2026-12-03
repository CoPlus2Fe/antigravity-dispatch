---
name: dispatch
description: 多模型与角色任务调度器（以 Antigravity + Gemini 为主控）。当任务需要按职能角色分工（架构评审、文字写作、PPT/前端视觉制作、快速检索、工程实现、运维排障、数据分析），或用户显式要求调用 /dispatch、切换/外派给 GPT（Codex）、Claude（Claude Code）或国产模型（DeepSeek/Kimi/GLM/MiniMax），或需要通过 Magpie 网关做模型可用性检查与降级时激活。
---

# Dispatch — Antigravity 多模型与角色调度

Antigravity（Gemini）是唯一主控，负责理解需求、拆解任务、执行本地整合与最终验收。小改动、常规问答与单步操作直接完成，不为了外派而外派。

## 核心工作流

1. **判断路径（原生子代理 vs 外部 CLI）**
   - 仅需要角色专长、不要求锁定特定模型家族（或需要快速并行）→ 直接调用 Antigravity 原生子代理：`design-architect`、`quick-researcher`、`visual-creator`、`writing-specialist`。
   - 必须锁定特定模型家族（GPT / Claude / 指定国产模型）、用户点名某模型直聊、或需要外部重型工具链 → 用 `scripts/delegate.py` 外派。
   - 角色、场景与默认通路的映射见 [routing.md](references/routing.md)。

2. **确定权限档位（三档选一）**
   - `review`：项目只读，无写入，适合架构评审、代码审查、方案批判。
   - `research`：项目只读，仅允许写入全局缓存目录 `~/.cache/dispatch/research/<task>/`；**调研资料优先由主控先下载**，把本地路径交给 worker 只读分析，避免污染云同步目录。
   - `build`：项目内可读写，适合代码实现、调试、PPT/前端成品制作与自测。
   - 参数映射与安全约束见 [permissions.md](references/permissions.md)。

3. **确认模型可用性（Magpie 网关优先）**
   - 优先读取同目录 `config.local.json`，不存在时回退 `config.example.json`。
   - `delegate.py` 调用前自动查询 Magpie 网关 `GET /v1/models` 校验首选别名；不可用时沿该角色降级链选首个可用项，并在返回结果中明确标注「已降级」。
   - 怀疑环境或网关异常时，先运行 `python3 <skill>/scripts/doctor.py` 诊断，再决定是否外派。

4. **起草简明 Handoff 并执行外派**
   - 按 [handoff.md](references/handoff.md) 写任务简报到临时文件，只传目标、约束、关键文件路径与验收标准，不粘贴整段聊天历史。
   - 按 [runtime.md](references/runtime.md) 调用 `scripts/delegate.py`（支持 `--dry-run` 预演命令与路由落点，不产生请求开销）。
   - 用户要求与某个模型**直接多轮对话**时，固定同一 `--provider`、`--model` 与 `--session`，忠实转达回答，不擅自加戏，直到用户收回主控权。

5. **验收与收口（完成标准）**
   - 检查 worker 返回的文本或文件改动是否满足用户目标与事实约束；未实测的构建/预览如实标注。
   - 在回复中简明交代：**参与的角色/模型、是否触发降级、产出路径或关键结论**。
   - 若外部调用失败，直接暴露错误原因与排障建议，不静默切换其他家族冒充原模型完成。

## 日常高频场景速查

| 场景 | 默认角色 / 路径 | 默认权限 |
| :--- | :--- | :--- |
| 学术论文 / 报告写作与润色 | `writing-specialist`（原生子代理） | `build` / 文本交付 |
| PPT / 前端视觉成品制作 | `visual-creator`（原生子代理；重渲染/锁定模型走 `opencode`） | `build` |
| 架构设计 / 方案批判 / 独立评审 | `design-architect`（需 Claude 走 `claude`；否则原生子代理） | `review` |
| 文献检索 / 资料提取整理 | `quick-researcher`（主控先下载至缓存，worker 只读分析） | `research` |
| 前端/全栈重型实现 / 代码调试 / 审查 | `codex`（GPT 家族） | `build` / `review` |
| 服务器 / 环境运维排障 | 主控直做；复杂脚本或根因分析派 `codex` | `review` → `build` |
| 数据分析与可视化脚本 | 主控直做或 `codex` 写脚本、`visual-creator` 做展示 | `build` |

> 完成本 skill 的任何一次派工前，确认：路径已选定、权限档位不越界、模型已校验或已告知降级、最终结果已经主控核对。
