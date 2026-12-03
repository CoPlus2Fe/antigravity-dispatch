# antigravity-dispatch

以 **Antigravity + Gemini** 为唯一主控的多模型与角色任务调度器，统一编排 **Antigravity 原生子代理** 与本机 **Codex CLI / Claude Code / OpenCode**，通过 **Magpie** 本地网关动态校验模型可用性并按降级链执行。

> 放弃 ACPX 中间层，直接调度原生 CLI；按任务分层权限（`review` / `research` / `build`）；配置脱敏分层，开箱即可用于个人环境或团队共享。

---

## 架构概览

```mermaid
flowchart TD
    U["用户（/dispatch 或自然语言）"] --> AG["Antigravity + Gemini<br/>主控 · 编排 · 验收"]

    AG -->|"同会话模型 · 轻量角色分工"| NAT["Antigravity 原生子代理<br/>design-architect · quick-researcher<br/>visual-creator · writing-specialist"]
    AG -->|"锁定模型家族 / 重工具链"| DEL["scripts/delegate.py<br/>review · research · build"]

    DEL -->|"GPT"| CX["codex exec"]
    DEL -->|"Claude"| CL["claude -p"]
    DEL -->|"国产模型 / 重工具链"| OC["opencode run"]

    CX --> MG["Magpie 网关 (127.0.0.1:3425)"]
    CL --> MG
    OC --> MG
    NAT --> MG
```

## 核心特性

- **双层统一路由**：默认按职能角色（架构评审、写作、视觉/PPT 成品、快查、工程实现、国产模型工具链）分派，同时保留按 `--provider` + `--model` 点名直连与续聊。
- **三档权限隔离**：
  - `review`：项目只读，无写入；
  - `research`：项目只读，下载与中间文件隔离在全局 `~/.cache/dispatch/research/<task>/`（不污染云同步项目目录）；
  - `build`：项目目录可读写，适合代码实现、构建与成品制作。
- **零 ACPX 依赖**：纯 Python 标准库编写，直接调用 `codex exec`、`claude -p`、`opencode run`，自动发现本机 CLI 路径。
- **Magpie 运行时感知**：调用前查 `GET /v1/models` 校验首选别名，不可用自动沿角色降级链切换并显式报告；自带 `doctor.py` 一键体检。
- **公开发布卫生**：仓库仅提交 `config.example.json`，个人中转前缀与模型映射放进被 `.gitignore` 忽略的 `config.local.json`。

---

## 安装方式

### 方式 1：通过 skills.sh 安装（仅装 `dispatch` Skill）

```bash
npx skills add <your-github-username>/antigravity-dispatch@dispatch -g -y
```

### 方式 2：作为 Antigravity 插件整包安装（Skill + 4 个原生子代理 + 委派规则）

```bash
git clone https://github.com/<your-github-username>/antigravity-dispatch.git ~/.gemini/config/plugins/dispatch
```

重启或下一轮对话即可自动加载 `dispatch` skill 与 4 个角色子代理（`design-architect`、`quick-researcher`、`visual-creator`、`writing-specialist`）。

### 方式 3：通过 Magpie Library 导入

在 Magpie 应用的 **Library → Skills** 中添加本 GitHub 仓库地址，即可同步 `skills/dispatch` 到各 Agent。

---

## 快速配置

1. 复制模板并填入你在 Magpie（或原生账号）中的模型 ID：

```bash
cp skills/dispatch/config.example.json skills/dispatch/config.local.json
```

2. 运行环境体检：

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
| `skills/dispatch/scripts/doctor.py` | 探测 `codex`/`claude`/`opencode`、Magpie 网关健康度与每个角色的模型落点 |
| `skills/dispatch/scripts/delegate.py` | 执行外派、会话续聊、查询结果与 `--dry-run` 预演 |
| `skills/dispatch/scripts/sync_roles.py` | 从 Magpie `~/.config/magpie/library.json` 同步 4 个角色正文到 `agents/*.md`（保留 Antigravity frontmatter） |

## 仓库结构

```text
antigravity-dispatch/
├── plugin.json                        # Antigravity 插件清单
├── agents/                            # 4 个 Antigravity 原生子代理（声明 tools，不含 model）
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
