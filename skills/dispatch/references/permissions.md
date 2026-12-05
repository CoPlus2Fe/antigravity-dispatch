# 三档权限边界与 CLI 参数映射

所有外部 CLI 调用都必须明确一个 `--profile`（`review` | `research` | `build`）。

## 1. 档位定义

| Profile | 项目目录权限 | 允许写入位置 | 网络访问 | 适用场景 |
| :--- | :--- | :--- | :--- | :--- |
| `review` | 只读 | 无 | 默认禁止 | 架构评审、代码审查、方案批判、只读分析 |
| `research` | 只读 | `~/.cache/dispatch/research/<task>/` | 允许 | 文献检索、文档抓取、外部资料整理 |
| `build` | 读写 | 项目目录内 | 按需 | 功能实现、Bug 修复、脚本编写、PPT/前端成品制作 |

## 2. 调研下载纪律（`research` 档）

1. **禁止往项目目录（尤其是云同步盘）散落下载文件**：缓存目录默认放在全局 `~/.cache/dispatch/research/<task>/`，防止触发 Nextcloud / iCloud / OneDrive 同步风暴。
2. **主控先下、worker 只读优先**：Antigravity 本身具备浏览器子代理与终端工具；凡涉及登录态、学术下载或大文件，优先由 Antigravity 下载至缓存目录，再将绝对路径写入 handoff 交给 worker 读取分析。
3. **单次资源护栏**：单次调研任务默认约束在约 200 MB、50 个文件、10 分钟超时内；超出时由主控拆分批次。

## 3. 各 Harness 参数映射

`delegate.py` 按以下规则组装命令行：

### Codex (`codex exec`)
- `review`：`-s read-only -C <project> --skip-git-repo-check -o <result_file>`
- `research`：`-s workspace-write -C <cache_dir> --add-dir <project> --skip-git-repo-check -o <result_file>`（工作区落在全局缓存，避免改写项目源码；同时在 prompt 契约中申明 `<project>` 只读）
- `build`：`-s workspace-write -C <project> --skip-git-repo-check -o <result_file>`

### Claude Code (`claude -p`)
- `review`：`--permission-mode plan --tools Read,Glob,Grep --allowedTools Read,Glob,Grep --strict-mcp-config`
- `research`：`--permission-mode acceptEdits --tools Read,Glob,Grep,WebFetch,WebSearch,Write --allowedTools Read,Glob,Grep,WebFetch,WebSearch,Write --add-dir <cache_dir> --strict-mcp-config`（prompt 契约限定仅允许写入 `<cache_dir>`）
- `build`：`--permission-mode acceptEdits --tools Read,Glob,Grep,Edit,Write,Bash --allowedTools Read,Glob,Grep,Edit,Write,Bash`

### OpenCode (`opencode run --standalone`)
使用 `--standalone` 启动隔离会话，并通过进程级 `OPENCODE_CONFIG_CONTENT` 注入 `agent.<profile>.permission` 最小权限 overlay：
- `review`：只允许 `read`、`glob`、`grep`、`list`（显式拒绝 `*.env`、`*.env.*` 与一切写/执行操作）。
- `research`：允许 `read`、`glob`、`grep`、`list`、`webfetch`，放行 `external_directory` 至 `<cache_dir>`，且仅允许对 `<cache_dir>/**` 写入。
- `build`：使用 `--auto` 允许项目内读写与命令执行（仍显式拒绝读取敏感 `.env` 文件）。

> 注意：CLI 工具权限是应用层约束而非内核级隔离；严禁把含密钥的文件路径或无关敏感目录塞进 handoff。
