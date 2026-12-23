# 角色与模型路由规范

## 1. 双层架构（宿主无关主控 + 原生子代理优先）

**当前调用本 Skill 的 Harness 即为主控**（Antigravity / Claude Code / Codex / OpenCode）。`agents/*.md` 不固定 `model` 字段，运行时由各宿主原生加载。路由采用**单一角色库 + 双执行路径**：

1. **主控直做 / 原生子代理路径**：
   - 目标角色的模型家族与当前宿主一致（或不需要锁定异构模型家族）时，优先在当前宿主内直接完成或调用原生子代理工具（`writer`、`design-architect`、`visual-creator`、`slide-creator`、`quick-researcher`、`engineer`）。
   - `delegate.py` 会自动识别当前宿主（也可传 `--me`）；若目标 `provider` 与宿主相同，默认拦截并返回退出码 `6`，引导改用宿主原生子代理（确需独立外部会话时显式加 `--allow-self`）。
2. **外部 CLI 路径（`delegate.py`）**：当任务需要异构模型家族或独立 CLI 工具链时，通过 `delegate.py --role <role>` 派给对应 Harness，首轮自动注入 `agents/<role>.md` 人设：
   - **Gemini 家族** → `agy`（`agy -p`）：长文、论文、报告、技术文档与 PPT 逐页文字（`writer`）
   - **Claude 家族** → `claude`（`claude -p`）：架构评审（Opus）、前端视觉设计与实现（Sonnet）
   - **Kimi / DeepSeek / 国产模型工具链** → `opencode`（`opencode run`）：PPTX 批量制作（`slide-creator`）、快速检索（`quick-researcher`，优先 DeepSeek 官方 API）、国产模型兜底（`cn-toolbox`）
   - **GPT / Codex 家族** → `codex`（`codex exec`）：定向核心代码实现与排障（`engineer`）

## 2. 角色到默认路由的映射

实际模型 ID 与固定渠道优先级定义在 `config.local.json`（个人本地生效，不提交到 Git），公开模板见 `config.example.json`：

| 角色 key | 对应职责 | 默认执行路径 | 默认权限 | 推荐模型家族 / 降级思路 |
| :--- | :--- | :--- | :--- | :--- |
| `coordinator` | 主控、拆解、测试验收、收口 | 当前宿主（`host`） | — | 随当前 Harness |
| `writer` | 论文、报告、技术文档、文章与 PPT 文案 | `agy`（宿主即 Antigravity 时原生直做/子代理） | `review` | Gemini（固定直连 `:high` → `:medium` → `group/gemini` → 备用直连） |
| `design-architect` | 架构规划、产品/视觉规范、独立只读评审 | `claude`（宿主即 Claude 时原生子代理） | `review` | Claude Opus（固定直连 → 备用直连 → Sonnet） |
| `visual-creator` | 前端 UI/UX 设计与实现、PPT 视觉样板定稿 | `claude`（宿主即 Claude 时原生子代理） | `build` | Claude Sonnet（固定直连 → 备用直连 → Opus） |
| `slide-creator` | 按既定规范批量生成/美化 `.pptx` 与 `open-slide` | `opencode` | `build` | Kimi Pro（固定直连 → 路由组 → 备用直连） |
| `quick-researcher` | 事实检索、文档提取、摘要、对比整理 | `opencode`（也可原生子代理） | `research` | DeepSeek 4.1 Flash（官方 `deepseek/` → 备用直连 → `auto/*` → GLM Flash） |
| `engineer` | 白名单内核心代码实现与复杂排障（不写文档/测试） | `codex`（宿主即 Codex 时原生子代理） | `build` | GPT Codex（官方 `codex/` → 备用直连 → `auto/*`） |
| `cn-toolbox` | 依赖国产模型的多步工具链任务 | `opencode` | `build` | 国产模型路由组 → DeepSeek / GLM |

### 高品质 PPT 两段协作规范

1. **阶段 1（文案 + 视觉定稿）**：由 `writer`（Gemini / `agy`，宿主即 Antigravity 时直做）写好大纲与逐页文案；需要高审美视觉方案时，派 `visual-creator` 或 `design-architect`（Claude）产出配色 Token、字体层级、网格规范与样板页设计。
2. **阶段 2（批量成品）**：把文案 + 视觉规范交给 `slide-creator`（Kimi / OpenCode），批量生成可编辑 `.pptx` 并做逐页排版检查，兼顾视觉品质与成本。

## 3. 运行时校验与降级规则

1. **固定渠道优先，自动路由兜底**：长任务首选稳定直连渠道（如官方 `codex/*`、`deepseek/*` 或个人固定供应商前缀），将 `auto/*` 与 `group/*` 放在降级链后段，降低中途切号断流风险。
2. **探测与降级**：每次外派前（除非传入 `--skip-gateway-check`），`delegate.py` 对 `codex`/`claude`/`opencode` 请求 `GET <gateway.base_url>/v1/models`，对 `agy` 调用 `agy models`（自动兼容 `:high` / `:medium` 等推理深度后缀）：
   - 显式传入 `--model <id>`：校验存在性；不存在则报错并列出最相近可用候选，不偷换模型。
   - 按 `--role <role>` 路由：依次检查 `preferred` 与 `fallbacks`，命中首个可用项；若命中 fallback，明确标记 `fallback_used: true` 及原因。
3. **网关离线处理**：Magpie 或 `agy models` 不可用时报错提示，不静默继续。
