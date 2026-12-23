# 原生 CLI 运行时手册

`dispatch` 放弃了 ACPX 中间层，直接通过 `scripts/delegate.py` 调度本机已安装的原生 CLI：`codex exec`、`claude -p`、`opencode run`、`agy -p`。

## 1. 环境诊断（先跑 doctor）

```bash
python3 <skill>/scripts/doctor.py
```

输出内容：
- `codex` / `claude` / `opencode` / `agy` 是否可定位及版本号；
- Claude Code / Codex / Antigravity 是否已指向 Magpie 网关；
- Magpie 网关 `http://127.0.0.1:3425/v1/models` 健康状态与 `agy models` 可用模型数；
- 每个角色在当前网关 / `agy` 下的最终路由落点（首选或降级后模型）。

## 2. 派工与预演

### 预演（零请求开销，推荐首次或复杂任务先跑）

```bash
python3 <skill>/scripts/delegate.py \
  --role design-architect \
  --profile review \
  --project /abs/path/to/project \
  --prompt-file /tmp/brief.md \
  --dry-run
```

### 按角色派工

```bash
python3 <skill>/scripts/delegate.py \
  --role engineer \
  --profile build \
  --project /abs/path/to/project \
  --session feat-auth \
  --prompt-file /tmp/brief.md \
  --output-file /tmp/result.md
```

传入 `--role <role>` 且仓库中存在 `agents/<role>.md` 时，`delegate.py` 会在新会话首轮自动剥离 YAML frontmatter 并将人设正文注入 worker prompt（权限契约优先级高于人设中的宽泛描述）。需要关闭注入时加 `--no-role-persona`；使用 `--resume` 续聊时自动跳过，避免重复消耗上下文。

### 按 Provider + 指定模型直连

```bash
python3 <skill>/scripts/delegate.py \
  --provider codex \
  --model auto/gpt-6.3-astra \
  --profile review \
  --project /abs/path/to/project \
  --session direct-gpt \
  --prompt-file /tmp/brief.md
```

### 审改动（可选自动附带 git diff）

```bash
# 附带未提交改动与新建未跟踪文件（git diff HEAD + untracked）
python3 <skill>/scripts/delegate.py \
  --role design-architect \
  --profile review \
  --project /abs/path/to/project \
  --diff \
  --prompt-file /tmp/brief.md

# 或指定对比基线（git diff main...HEAD）
python3 <skill>/scripts/delegate.py ... --diff main
```

超过 `60 KB` 时会自动落盘到 `<run_dir>/diff.patch` 并在 prompt 中引用其路径；未检测到改动或基线无效时直接报错退出（exit `2`）。

### 调研任务（自动创建全局缓存目录）

```bash
python3 <skill>/scripts/delegate.py \
  --role quick-researcher \
  --provider opencode \
  --profile research \
  --task lit-review-2026 \
  --project /abs/path/to/project \
  --prompt-file /tmp/brief.md
```

`delegate.py` 会自动创建 `~/.cache/dispatch/research/lit-review-2026/` 并把路径注入 worker 契约。

## 3. 会话续聊

`delegate.py` 会在 `state_dir`（默认 `~/.local/share/dispatch/runs/`）下维护轻量会话索引 `sessions.json`，记录逻辑 `--session` 对应的底层会话 ID（以及所用 provider 和 model）：

- 再次调用时传入相同的 `--session`（与 `--resume`）即可续聊：
  - **Codex**：自动转为 `codex exec resume <thread_id> ...`
  - **Claude Code**：自动追加 `--resume <session_id>`
  - **OpenCode**：自动追加 `--session <session_id>`
  - **Antigravity CLI (`agy`)**：自动追加 `--conversation <conversation_id>`
- 新任务请换新的 `--session` 名称，避免串上下文。

## 4. 查看历史结果

```bash
python3 <skill>/scripts/delegate.py --action result --session feat-auth
python3 <skill>/scripts/delegate.py --action list-sessions
```

## 5. Claude Code 接入 Magpie 网关说明

若 `doctor.py` 提示 Claude Code 当前未指向 `http://127.0.0.1:3425`：
1. 打开 **Magpie** 桌面应用；
2. 在 **Agents → Claude Code** 页面选择目标模型或路由组并点击应用（Apply），由 Magpie 写入网关地址与凭据；
3. 重新运行 `doctor.py` 确认变绿。

（`dispatch` 不会擅自改写 `~/.claude/settings.json`。）

## 6. 护栏、退出码与环境变量

### 退出码
- `0`：正常完成。
- `1`：执行失败或未返回有效回答（会记录冷却期；若命中认证/账号停用错误，stderr 会附带对应提示且不建议自动重试）。
- `2`：参数/配置错误、网关不可达、或处于失败冷却期内。
- `3`：已拿到回答，但触发事后护栏告警（如只读档位项目文件/`HEAD` 变动，或 Codex 实际运行参数与预期不符）；先核实再决定是否采纳。
- `5`：检测到 `DISPATCH_ACTIVE=1`，拦截递归派工。
- `6`：检测到目标 `provider` 与当前宿主一致，拦截自调（改用宿主原生子代理，或显式传 `--allow-self`）。
- `124` / `130`：超时 / 手动中断。

### 失败冷却与等待心跳
- **失败冷却**：同一 `provider:model` 失败后默认冷却 `300` 秒（记录在 `<state_dir>/failures.json`），期间拦截重复调用；可通过 `DISPATCH_RETRY_COOLDOWN=0` 关闭，或单次加 `--force` 强制绕过。
- **等待心跳**：运行期间默认每 `60` 秒向 stderr 输出一次存活提示，避免主控误判挂死而重派；可通过 `DISPATCH_HEARTBEAT=0` 关闭。
