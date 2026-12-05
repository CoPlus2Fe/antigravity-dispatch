# 原生 CLI 运行时手册

`dispatch` 放弃了 ACPX 中间层，直接通过 `scripts/delegate.py` 调度本机已安装的原生 CLI：`codex exec`、`claude -p`、`opencode run`。

## 1. 环境诊断（先跑 doctor）

```bash
python3 <skill>/scripts/doctor.py
```

输出内容：
- `codex` / `claude` / `opencode` 是否可定位及版本号；
- Claude Code 的 `ANTHROPIC_BASE_URL` 是否已指向 Magpie 网关（未指向时给出提示，但不自动修改用户配置）；
- Magpie 网关 `http://127.0.0.1:3425/v1/models` 健康状态与可用模型数；
- 每个角色在当前网关下的最终路由落点（首选或降级后模型）。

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
  --model auto/gpt-6.1-sol \
  --profile review \
  --project /abs/path/to/project \
  --session direct-gpt \
  --prompt-file /tmp/brief.md
```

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
