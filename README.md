# antigravity-dispatch

**宿主无关**的多模型与角色任务调度器：**哪个 Harness 调用它，哪个就是主控**（Antigravity / Claude Code / Codex / OpenCode）。同家族角色优先走宿主原生子代理，跨家族角色直接调度本机 **Antigravity CLI (`agy`) / Claude Code / Codex CLI / OpenCode**，通过 **Magpie** 本地网关动态校验模型可用性并按降级链执行。

> 放弃 ACPX 中间层，直接调度原生 CLI；防自调拦截 + 防递归护栏；按任务分层权限（`review` / `research` / `build`）；配置脱敏分层，开箱即可用于个人环境或团队共享。

---

## 架构概览

```mermaid
flowchart TD
    U["用户（/dispatch 或自然语言）"] --> HOST["当前宿主 Harness<br/>Antigravity / Claude Code / Codex / OpenCode"]

    HOST -->|"同家族 / 无需锁定异构模型"| NAT["宿主原生子代理<br/>writer · design-architect · visual-creator<br/>slide-creator · quick-researcher · engineer"]
    HOST -->|"跨家族 / 独立工具链（防自调拦截 exit 6）"| DEL["scripts/delegate.py<br/>自动注入 agents/&lt;role&gt;.md · review / research / build"]

    DEL -->|"Gemini (长文 / 文档 / PPT 文案)"| AGY["agy -p"]
    DEL -->|"Claude (架构评审 / 前端视觉)"| CL["claude -p"]
    DEL -->|"Kimi / 国产 (PPTX 批量制作 / 检索)"| OC["opencode run"]
    DEL -->|"GPT (白名单核心代码实现)"| CX["codex exec"]

    AGY --> MG["Magpie 网关 (127.0.0.1:3425)"]
    CX --> MG
    CL --> MG
    OC --> MG
```

## 角色分工与模型策略

6 个专职角色覆盖长文写作、检索、架构评审、前端视觉、PPT 批量制作与定向代码实现。目标角色与当前宿主同家族时直接走原生子代理；跨家族时由 `delegate.py` 外派：

| 角色 | 核心职责 | 默认路径 | 默认权限 | 推荐模型家族 |
| :--- | :--- | :--- | :--- | :--- |
| `writer` | 论文、报告、技术文档、文章与 PPT 逐页文案 | `agy` | `review` | Gemini |
| `design-architect` | 系统架构、产品/视觉规范（含 PPT 规范）、独立只读评审 | `claude` | `review` | Claude Opus |
| `visual-creator` | 前端 UI/UX 设计与页面实现、高品质 PPT 样板页设计 | `claude` | `build` | Claude Sonnet |
| `slide-creator` | 按既定视觉规范批量生成/美化可编辑 `.pptx` 与 `open-slide` | `opencode` | `build` | Kimi Pro |
| `quick-researcher` | 事实查证、文档提取、摘要、对比与去重归类 | `opencode` | `research` | DeepSeek 4.1 Flash（官方优先） |
| `engineer` | 白名单内定向代码实现与排障（不写文档、不自造测试与备份） | `codex` | `build` | GPT Codex |

- **高品质 PPT 两段流水线**：先由 `writer`（Gemini）整理大纲与文案、Claude（`visual-creator` / `design-architect`）定视觉规范与样板页，再由 Kimi（`slide-creator`）批量展开可编辑 `.pptx`，兼顾审美与成本。
- **Codex 护栏**：外派 `engineer` 时必须在 handoff 明确文件白名单，禁止顺手写文档、造冒烟脚本/哈希脚本/备份文件，测试与验收由主控统一执行。

## 核心特性

- **三档权限隔离**：
  - `review`：项目只读，无写入；
  - `research`：项目只读，下载与中间文件隔离在全局 `~/.cache/dispatch/research/<task>/`（不污染云同步项目目录）；
  - `build`：项目目录可读写，适合前端实现、PPTX 制作与定向代码修改。
- **零 ACPX 依赖**：纯 Python 标准库编写，直接调用 `codex exec`、`claude -p`、`opencode run`，自动发现本机 CLI 路径。
- **Magpie 运行时感知**：调用前查 `GET /v1/models` 校验首选固定渠道，不可用自动沿角色降级链切换并显式报告；自带 `doctor.py` 一键体检与配置一致性检查。
- **公开发布卫生**：仓库仅提交 `config.example.json`，个人渠道前缀与模型映射放进被 `.gitignore` 忽略的 `config.local.json`。

---

## 安装方式

### 方式 1：通过 skills.sh 安装（仅装 `dispatch` Skill）

```bash
npx skills add CoPlus2Fe/antigravity-dispatch@dispatch -g -y
```

### 方式 2：作为 Antigravity 插件整包安装（Skill + 5 个子代理 + 委派规则）

```bash
git clone https://github.com/CoPlus2Fe/antigravity-dispatch.git ~/.gemini/config/plugins/dispatch
```

重启或新开对话即可自动加载 `dispatch` skill 与 5 个角色子代理。

### 方式 3：通过 Magpie Library 导入

在 Magpie 应用的 **Library → Skills** 中添加本 GitHub 仓库地址，即可同步 `skills/dispatch` 到各 Agent。

---

## 快速配置

1. 复制模板并填入你在 Magpie（或原生账号）中的模型 ID（长任务建议首选固定直连渠道，`auto/*` 放降级链后段）：

```bash
cp skills/dispatch/config.example.json skills/dispatch/config.local.json
```

2. 运行环境与一致性体检：

```bash
python3 skills/dispatch/scripts/doctor.py
```

3. 零成本预演一次派工（不发任何模型请求）：

```bash
printf '列出当前目录的一级文件，不要修改任何内容。\n' > /tmp/test-brief.md
python3 skills/dispatch/scripts/delegate.py \
  --role engineer \
  --profile review \
  --project "$(pwd)" \
  --prompt-file /tmp/test-brief.md \
  --dry-run
```

## 常用脚本

| 脚本 | 作用 |
| :--- | :--- |
| `skills/dispatch/scripts/doctor.py` | 探测 CLI、Magpie 网关健康度、角色人设状态、模型落点与仓库/Magpie 一致性 |
| `skills/dispatch/scripts/delegate.py` | 执行外派、首轮自动注入角色人设、会话续聊、查询结果与 `--dry-run` 预演 |
| `skills/dispatch/scripts/sync_roles.py` | 双向同步 `agents/*.md` 与 Magpie `~/.config/magpie/library.json`（支持 `--to-magpie`、`--prune`、`--dry-run`、`--check`） |

---

## 角色人设与同步管理

### 存放位置与 Git 策略

- 角色人设文件存放在仓库的 `agents/<role>.md`，**会随仓库提交到 Git**。
- 仅本地模型路由 `skills/dispatch/config.local.json` 被 `.gitignore` 忽略，不会上传。
- **双路径统一生效**：
  - **Antigravity 原生子代理**：插件安装（或软链接至 `~/.gemini/config/plugins/dispatch`）后，Antigravity 直接加载 `agents/*.md`。
  - **外部 CLI（`codex` / `claude` / `opencode`）**：通过 `delegate.py --role <role>` 发起首次派工时，脚本会自动读取对应的 `agents/<role>.md` 正文（去除 YAML frontmatter）并注入 prompt，同时声明当前 `--profile` 权限契约优先于人设中的宽泛描述。传入 `--no-role-persona` 可关闭自动注入；使用 `--resume` 续聊时自动跳过。

### 双向同步（仓库 ⇄ Magpie）

Magpie 的子代理库保存在 `~/.config/magpie/library.json` 与 `~/.config/magpie/library/subagents/*.md`。建议选定一边作为主维护源头，通过 `sync_roles.py` 显式同步：

#### 方式 A：以 Git 仓库为主源头，推送到 Magpie（推荐）

1. 在仓库中增、删、改 `agents/<role>.md`（保留顶部 YAML frontmatter，包含 `name`、`description`、`subagent: true`、`mainAgent: false`、`tools: [...]`，不声明 `model`）。
2. 若增删角色，同步更新 `skills/dispatch/scripts/sync_roles.py` 中的 `ROLE_TOOLS` / `ROLE_SKILLS`、`skills/dispatch/config.local.json`（及 `config.example.json`）的 `roles`、以及 `SKILL.md` / `routing.md` / `rules/AGENTS.md`。
3. 预览并写回 Magpie（写入前会自动在 `~/.config/magpie/backups/` 生成时间戳备份）：

```bash
python3 skills/dispatch/scripts/sync_roles.py --to-magpie --prune --dry-run
python3 skills/dispatch/scripts/sync_roles.py --to-magpie --prune
```

> 写回 `library.json` 后，若需要将更新后的子代理分发到 Claude Code / Codex / OpenCode 原生配置目录，在 Magpie 桌面端的 **Library → Subagents** 点击应用（Apply）即可。

#### 方式 B：在 Magpie 中修改，拉取回 Git 仓库

```bash
python3 skills/dispatch/scripts/sync_roles.py --prune --dry-run
python3 skills/dispatch/scripts/sync_roles.py --prune
```

每次调整完角色或路由后，运行 `python3 skills/dispatch/scripts/doctor.py` 确认 `Consistency` 项全绿；新开 Antigravity 对话或重启后，原生子代理列表即刷新。

---

## 仓库结构

```text
antigravity-dispatch/
├── plugin.json                        # Antigravity 插件清单
├── agents/                            # 5 个角色人设（声明 tools，不含 model）
├── rules/AGENTS.md                    # 插件级委派纪律
└── skills/dispatch/
    ├── SKILL.md                       # Skill 主入口
    ├── config.example.json            # 公开配置模板
    ├── config.local.json              # 本地个人配置（已 gitignore）
    ├── references/                    # routing / permissions / runtime / handoff
    └── scripts/                       # delegate.py / doctor.py / sync_roles.py
```

## License

MIT
