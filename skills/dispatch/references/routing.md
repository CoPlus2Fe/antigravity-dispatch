# 角色与模型路由规范

## 1. 双层架构（角色优先，模型直连兜底）

Antigravity 原生子代理（`agents/*.md`）不支持在 frontmatter 中固定 `model` 字段，运行时始终继承当前会话模型。因此路由采用**单一角色库 + 双执行路径**：

1. **原生子代理路径**：当任务核心需要的是角色方法论、无需锁定异构模型家族时，直接用 Antigravity 的 `invoke_subagent` 调用 4 个角色（`design-architect`、`quick-researcher`、`visual-creator`、`writing-specialist`）。优势是上下文切换轻、可并行、无外部进程冷启动。
2. **外部 CLI 路径（`delegate.py`）**：当任务必须锁定特定模型家族（GPT / Claude / 特定国产模型），或需要独立 CLI 的沙箱/构建/渲染工具链时，通过 `delegate.py` 派给对应 Harness：
   - **GPT 家族** → `codex`（`codex exec`）
   - **Claude 家族** → `claude`（`claude -p`）
   - **国产模型（DeepSeek / Kimi / GLM / MiniMax）重工具链** → `opencode`（`opencode run`）

## 2. 角色到默认路由的映射

实际模型 ID 定义在 `config.local.json`（个人本地生效，不提交到 Git）或 `config.example.json`（公开模板）：

| 角色 key | 对应职责 | 默认执行路径 | 默认权限 |
| :--- | :--- | :--- | :--- |
| `coordinator` | 主控、拆解、本地整合、验收 | Antigravity 本体（Gemini） | — |
| `design-architect` | 架构设计、UI/UX 提案、独立评审 | `claude`（或原生子代理） | `review` |
| `writing-specialist` | 论文/报告/文案/PPT 逐页文字 | 原生子代理 | `build` |
| `visual-creator` | PPTX / 前端原型 / 视觉重构成品 | 原生子代理或 `opencode` | `build` |
| `quick-researcher` | 信息检索、摘要、分类整理 | 原生子代理（锁定便宜模型时走 `opencode`） | `research` |
| `engineer` | 重型代码实现、调试、代码审查 | `codex` | `build` / `review` |
| `cn-toolbox` | 依赖国产模型的多步工具链任务 | `opencode` | `build` |

## 3. 运行时校验与降级规则

1. **探测**：每次外派前（除非传入 `--skip-gateway-check`），`delegate.py` 请求 `GET <gateway.base_url>/v1/models`。
2. **匹配与降级**：
   - 用户显式传入 `--model <id>`：优先校验该 ID 是否在网关目录中；若不存在，报错并列出最相近的可用候选，不擅自偷换模型。
   - 按 `--role <role>` 路由：依次检查 `preferred` 与 `fallbacks`，选中第一个在网关目录中存在的 ID；若命中 fallback，在运行记录与输出中标记 `fallback_used: true` 及原因。
3. **网关离线处理**：若 Magpie 网关未启动或超时，不静默继续，明确提示启动 Magpie 或显式加 `--skip-gateway-check` 走 CLI 原生账号。
4. **长任务稳定性**：对于耗时较长的任务，优先选固定供应商前缀的模型，避开易中途切号的 `auto/*` 路由组以减少断流风险。
