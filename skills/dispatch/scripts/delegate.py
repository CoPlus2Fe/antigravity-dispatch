#!/usr/bin/env python3
"""Dispatch a bounded task directly to codex exec, claude -p, opencode run, or agy -p."""
from __future__ import annotations

import argparse
import datetime
import fcntl
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from _common import (
    fetch_agy_models,
    fetch_gateway_models,
    find_cli,
    format_cli_model,
    load_config,
    load_role_persona,
    resolve_model,
)

PROVIDERS = ("codex", "claude", "opencode", "agy")
HOSTS = ("antigravity", "claude", "codex", "opencode", "none")
HOST_PROVIDER_MAP = {
    "antigravity": "agy",
    "claude": "claude",
    "codex": "codex",
    "opencode": "opencode",
}
PROFILES = ("review", "research", "build")
ACTIVE_ENV_VAR = "DISPATCH_ACTIVE"
HOST_SESSION_VARS = (
    "ANTIGRAVITY_AGENT",
    "ANTIGRAVITY_CONVERSATION_ID",
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
    "CODEX_THREAD_ID",
    "CODEX_CI",
    "CODEX_SANDBOX",
    "OPENCODE_CLIENT",
)
SNAPSHOT_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache"})
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
AUTH_ERROR_RE = re.compile(
    r"login|sign.?in|登录|authenticat|unauthori[sz]ed|api.?key|not logged in", re.I
)
ACCOUNT_BLOCK_RE = re.compile(r"violation of Terms|PERMISSION_DENIED", re.I)
DEFAULT_COOLDOWN_SECONDS = 300.0
DEFAULT_HEARTBEAT_SECONDS = 60.0
MAX_AGY_PROMPT_BYTES = 100000
MAX_INLINE_DIFF_BYTES = 60000
MAX_UNTRACKED_FILES = 50
LOGIN_HINTS = {
    "codex": "codex login",
    "claude": "claude auth login",
    "opencode": "check Magpie / provider credentials",
    "agy": "agy login",
}


def save_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)


def load_sessions(state_root: Path) -> dict[str, Any]:
    path = state_root / "sessions.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}


def update_session_record(state_root: Path, session_name: str, entry: dict[str, Any]) -> None:
    """Atomically reload and update sessions.json under an exclusive file lock."""
    state_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = state_root / "sessions.json.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            sessions = load_sessions(state_root)
            sessions[session_name] = entry
            save_json(state_root / "sessions.json", sessions)
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def load_failures(state_root: Path) -> dict[str, Any]:
    path = state_root / "failures.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def update_failures(
    state_root: Path,
    keys_to_set: dict[str, dict[str, Any]] | None = None,
    keys_to_clear: list[str] | None = None,
) -> None:
    """Atomically update cooldown state in failures.json under an exclusive file lock."""
    state_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = state_root / "sessions.json.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            failures = load_failures(state_root)
            for key in keys_to_clear or []:
                failures.pop(key, None)
            for key, value in (keys_to_set or {}).items():
                failures[key] = value
            save_json(state_root / "failures.json", failures)
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def get_float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        val = float(raw)
        return val if val >= 0 else default
    except ValueError:
        return default


def detect_host(explicit: str | None = None) -> str | None:
    """Identify the current host harness from --me or unambiguous runtime env vars."""
    if explicit is not None:
        return None if explicit == "none" else explicit
    if os.environ.get("ANTIGRAVITY_AGENT") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID"):
        return "antigravity"
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude"
    if os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_CI") or os.environ.get("CODEX_SANDBOX"):
        return "codex"
    if os.environ.get("OPENCODE_CLIENT"):
        return "opencode"
    return None


def build_child_env() -> dict[str, str]:
    """Strip host agent session vars and mark child as dispatched to prevent recursion."""
    env = os.environ.copy()
    for var in HOST_SESSION_VARS:
        env.pop(var, None)
    env[ACTIVE_ENV_VAR] = "1"
    return env


def snapshot_project(project: Path) -> tuple[str, dict[str, tuple[str, tuple[int, int] | None]]]:
    """Capture Git HEAD + dirty/untracked file stats, or full file stats for non-Git dirs."""
    def _stat(rel: str) -> tuple[int, int] | None:
        try:
            st = (project / rel).stat()
            return st.st_size, st.st_mtime_ns
        except OSError:
            return None

    git_base = ["git", "--no-optional-locks", "-C", str(project), "-c", "core.quotePath=false"]
    try:
        listed = subprocess.run(
            git_base + ["status", "--porcelain", "-uall", "-z"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        listed = None

    if listed is not None and listed.returncode == 0:
        head_proc = subprocess.run(
            git_base + ["rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=10,
        )
        head = head_proc.stdout.strip() if head_proc.returncode == 0 else ""
        entries: dict[str, tuple[str, tuple[int, int] | None]] = {}
        tokens = listed.stdout.split("\0")
        idx = 0
        while idx < len(tokens):
            entry = tokens[idx]
            idx += 1
            if len(entry) <= 3:
                continue
            status, rel = entry[:2], entry[3:]
            entries[rel] = (status, _stat(rel))
            if ("R" in status or "C" in status) and idx < len(tokens):
                old_rel = tokens[idx]
                idx += 1
                if old_rel:
                    entries[old_rel] = (status + "<-", _stat(old_rel))
        return head, entries

    files: dict[str, tuple[str, tuple[int, int] | None]] = {}
    for root, dirs, names in os.walk(project):
        dirs[:] = [d for d in dirs if d not in SNAPSHOT_SKIP_DIRS]
        for name in names:
            if name == ".DS_Store":
                continue
            full = Path(root) / name
            rel = str(full.relative_to(project))
            files[rel] = ("", _stat(rel))
    return "", files


def diff_snapshots(
    before: dict[str, tuple[str, tuple[int, int] | None]],
    after: dict[str, tuple[str, tuple[int, int] | None]],
) -> list[str]:
    return sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))


def classify_error(provider: str, message: str) -> tuple[str, str | None]:
    """Return (error_kind, hint) for auth or account-block errors."""
    if ACCOUNT_BLOCK_RE.search(message):
        return (
            "account_blocked",
            f"Account/permission block detected for '{provider}'. Do not retry automatically; check account status.",
        )
    if AUTH_ERROR_RE.search(message):
        login_hint = LOGIN_HINTS.get(provider, "check CLI authentication")
        return (
            "auth",
            f"Authentication error detected for '{provider}'. Ask the user to re-authenticate ({login_hint}).",
        )
    return "runtime", None


def check_codex_header(
    stderr: str,
    *,
    expected_sandbox: str | None,
    expected_model: str,
    expected_effort: str | None,
) -> list[str]:
    """Verify Codex reported runtime sandbox/model/effort match requested values."""
    header = ANSI_RE.sub("", stderr[:65536])
    warnings: list[str] = []
    checks = (
        ("sandbox", expected_sandbox),
        ("model", expected_model),
        ("reasoning effort", expected_effort),
    )
    for label, want in checks:
        if not want:
            continue
        m = re.search(rf"^{label}: (\S+)", header, re.M)
        if m and m.group(1) != want:
            warnings.append(f"Codex {label} mismatch: expected '{want}', got '{m.group(1)}'")
    return warnings


def _collect_untracked_diffs(project: Path, git_base: list[str]) -> str:
    """Build unified diffs for untracked non-ignored files so reviews do not miss new files."""
    listed = subprocess.run(
        git_base + ["ls-files", "--others", "--exclude-standard", "-z"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        timeout=15,
    )
    if listed.returncode != 0 or not listed.stdout:
        return ""
    chunks: list[str] = []
    skipped: list[str] = []
    total_bytes = 0
    for rel in [p for p in listed.stdout.split("\0") if p]:
        full = project / rel
        try:
            size = full.stat().st_size
        except OSError:
            continue
        if len(chunks) >= MAX_UNTRACKED_FILES or total_bytes + size > MAX_INLINE_DIFF_BYTES * 2:
            skipped.append(rel)
            continue
        diff_proc = subprocess.run(
            git_base + ["diff", "--no-index", "--", os.devnull, rel],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=15,
        )
        if diff_proc.stdout.strip():
            chunks.append(diff_proc.stdout.rstrip())
            total_bytes += len(diff_proc.stdout.encode("utf-8", errors="replace"))
    if skipped:
        preview = ", ".join(skipped[:20])
        chunks.append(f"# {len(skipped)} additional untracked file(s) omitted: {preview}")
    return "\n".join(chunks)


def collect_diff(
    project: Path,
    diff_base: str,
    folder: Path,
    *,
    write_file: bool,
) -> tuple[str, Path | None, int]:
    """Collect git diff for HEAD (+ untracked files) or <base>...HEAD. Returns (prompt_block, file_path, byte_len)."""
    git_base = ["git", "--no-optional-locks", "-C", str(project), "-c", "core.quotePath=false"]
    spec = ["diff", "HEAD"] if diff_base == "HEAD" else ["diff", f"{diff_base}...HEAD"]
    label = "git diff HEAD + untracked" if diff_base == "HEAD" else f"git diff {diff_base}...HEAD"
    proc = subprocess.run(
        git_base + spec,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        timeout=30,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()[:300]
        raise RuntimeError(f"Failed to collect diff ({' '.join(spec)}): {err}")
    combined = proc.stdout.rstrip()
    if diff_base == "HEAD":
        untracked = _collect_untracked_diffs(project, git_base)
        if untracked:
            combined = f"{combined}\n{untracked}".strip() if combined else untracked
    if not combined.strip():
        raise ValueError(f"No changes found for {label}.")

    byte_len = len(combined.encode("utf-8"))
    if byte_len <= MAX_INLINE_DIFF_BYTES:
        return f"# Attached Diff ({label})\n```diff\n{combined}\n```", None, byte_len

    diff_path = folder / "diff.patch"
    if write_file:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        diff_path.write_text(combined + "\n", encoding="utf-8")
        diff_path.chmod(0o600)
    return (
        f"# Attached Diff ({label})\n"
        f"Diff is large ({byte_len} bytes) and was saved to: {diff_path}\n"
        "Read that file to inspect all changes.",
        diff_path if write_file else None,
        byte_len,
    )


def build_prompt(
    task: str,
    *,
    role: str | None,
    persona: str | None,
    profile: str,
    project: Path,
    cache_dir: Path | None,
    diff_block: str | None = None,
) -> str:
    lines: list[str] = []
    if persona:
        header = f"# Role Persona ({role})" if role else "# Role Persona"
        lines.extend([header, persona, ""])
    lines.extend(["# Assigned Task", task, ""])
    if diff_block:
        lines.extend([diff_block, ""])
    lines.append("# Execution Contract")
    if role:
        lines.append(f"- Role: {role}")
    lines.append(f"- Project directory: {project}")
    lines.append(f"- Permission profile: {profile}")
    if persona:
        lines.append("- This execution contract and permission profile override any broader capabilities stated in the role persona.")
    if profile == "review":
        lines.append("- Read-only review. Do not modify or create project files. Return concise findings with evidence.")
    elif profile == "research":
        lines.append(
            f"- Project directory is read-only. If you must save downloaded files or notes, write ONLY under: {cache_dir}"
        )
        lines.append("- Respect budget: keep downloads bounded (<= 200 MB / 50 files). Do not re-fetch files already provided.")
    else:
        lines.append("- Build mode: edit only project files within the assigned scope in the project directory.")
        lines.append(
            "- Do not write extra documentation, smoke scripts, backup files, or unrequested tests; run only verification commands explicitly requested in the task brief and report exact results."
        )
    lines.append("- For non-Git directories, work without Git or worktrees.")
    lines.append("- Do not commit, push, open PRs, or re-dispatch this task to another agent.")
    lines.append("- State missing decisions or uncertainties plainly instead of guessing.")
    return "\n".join(lines) + "\n"


def build_invocation(
    *,
    config: dict[str, Any],
    provider: str,
    cli_bin: str,
    cli_model: str,
    profile: str,
    project: Path,
    cache_dir: Path | None,
    result_file: Path,
    effort: str | None,
    max_turns: int,
    backend_session_id: str | None,
) -> tuple[list[str], dict[str, str], Path]:
    env = build_child_env()
    cwd = project

    if provider == "codex":
        if backend_session_id:
            cmd = [
                cli_bin,
                "exec",
                "resume",
                "--skip-git-repo-check",
                "-m",
                cli_model,
                "--json",
                "-o",
                str(result_file),
            ]
            if effort:
                cmd += ["-c", f'model_reasoning_effort="{effort}"']
            cmd += [backend_session_id, "-"]
        else:
            cmd = [
                cli_bin,
                "exec",
                "--skip-git-repo-check",
                "-m",
                cli_model,
                "--json",
                "-o",
                str(result_file),
            ]
            if effort:
                cmd += ["-c", f'model_reasoning_effort="{effort}"']
            if profile == "review":
                cmd += ["-s", "read-only", "-C", str(project)]
            elif profile == "research":
                assert cache_dir is not None
                cmd += ["-s", "workspace-write", "-C", str(cache_dir), "--add-dir", str(project)]
                cwd = cache_dir
            else:
                cmd += ["-s", "workspace-write", "-C", str(project)]
            cmd.append("-")
        return cmd, env, cwd

    if provider == "claude":
        cmd = [
            cli_bin,
            "-p",
            "--output-format",
            "json",
            "--model",
            cli_model,
            "--max-turns",
            str(max_turns),
        ]
        if effort:
            cmd += ["--effort", effort]
        if backend_session_id:
            cmd += ["--resume", backend_session_id]

        if profile == "review":
            cmd += [
                "--permission-mode",
                "plan",
                "--tools",
                "Read,Glob,Grep",
                "--allowedTools",
                "Read,Glob,Grep",
                "--strict-mcp-config",
            ]
        elif profile == "research":
            assert cache_dir is not None
            cmd += [
                "--permission-mode",
                "acceptEdits",
                "--tools",
                "Read,Glob,Grep,WebFetch,WebSearch,Write",
                "--allowedTools",
                "Read,Glob,Grep,WebFetch,WebSearch,Write",
                "--add-dir",
                str(cache_dir),
                "--strict-mcp-config",
            ]
        else:
            cmd += [
                "--permission-mode",
                "acceptEdits",
                "--tools",
                "Read,Glob,Grep,Edit,Write,Bash",
                "--allowedTools",
                "Read,Glob,Grep,Edit,Write,Bash",
            ]
        return cmd, env, cwd

    if provider == "opencode":
        overlay: dict[str, Any] = {}
        existing_overlay = env.get("OPENCODE_CONFIG_CONTENT")
        if existing_overlay:
            try:
                overlay = json.loads(existing_overlay)
            except ValueError:
                overlay = {}

        cmd = [cli_bin, "run", "--standalone", "--model", cli_model, "--format", "json"]
        if backend_session_id:
            cmd += ["--session", backend_session_id]

        project_str = str(project)
        project_glob = f"{project_str}/*"
        project_deep = f"{project_str}/**"

        if profile == "review":
            perms: dict[str, Any] = {
                "*": "deny",
                "external_directory": {
                    "*": "deny",
                    project_str: "allow",
                    project_glob: "allow",
                    project_deep: "allow",
                },
                "read": {"*": "allow", "*.env": "deny", "*.env.*": "deny"},
                "glob": "allow",
                "grep": "allow",
                "list": "allow",
            }
            overlay.setdefault("agent", {})["dispatch-review"] = {
                "mode": "primary",
                "steps": max_turns,
                "permission": perms,
            }
            cmd += ["--agent", "dispatch-review"]
        elif profile == "research":
            assert cache_dir is not None
            cache_dir_str = str(cache_dir)
            cache_glob = f"{cache_dir_str}/*"
            cache_deep = f"{cache_dir_str}/**"
            perms = {
                "*": "deny",
                "external_directory": {
                    "*": "deny",
                    project_str: "allow",
                    project_glob: "allow",
                    project_deep: "allow",
                    cache_dir_str: "allow",
                    cache_glob: "allow",
                    cache_deep: "allow",
                },
                "read": {"*": "allow", "*.env": "deny", "*.env.*": "deny"},
                "glob": "allow",
                "grep": "allow",
                "list": "allow",
                "webfetch": "allow",
                "write": {"*": "deny", cache_glob: "allow", cache_deep: "allow"},
                "edit": {"*": "deny", cache_glob: "allow", cache_deep: "allow"},
            }
            overlay.setdefault("agent", {})["dispatch-research"] = {
                "mode": "primary",
                "steps": max_turns,
                "permission": perms,
            }
            cmd += ["--agent", "dispatch-research", "--auto"]
        else:
            perms = {
                "read": {"*": "allow", "*.env": "deny", "*.env.*": "deny"},
            }
            overlay.setdefault("agent", {})["dispatch-build"] = {
                "mode": "primary",
                "steps": max(max_turns, 24),
                "permission": perms,
            }
            cmd += ["--agent", "dispatch-build", "--auto"]

        env["OPENCODE_CONFIG_CONTENT"] = json.dumps(overlay, ensure_ascii=False)
        return cmd, env, cwd

    if provider == "agy":
        cmd = [
            cli_bin,
            "--output-format",
            "json",
            "--model",
            cli_model,
        ]
        # agy models using :effort suffixes or -<effort> names reject a separate --effort flag
        if effort and ":" not in cli_model and not re.search(r"-(none|low|medium|high|xhigh|max)$", cli_model):
            cmd += ["--effort", effort]
        if backend_session_id:
            cmd += ["--conversation", backend_session_id]
        if profile == "review":
            cmd += ["--mode", "plan", "--sandbox"]
        elif profile == "research":
            assert cache_dir is not None
            cmd += ["--mode", "accept-edits", "--sandbox", "--add-dir", str(cache_dir), "--add-dir", str(project)]
            cwd = cache_dir
        else:
            cmd += ["--mode", "accept-edits"]
        return cmd, env, cwd

    raise ValueError(f"Unsupported provider: {provider}")


def parse_output(
    provider: str, stdout: str, result_file: Path
) -> tuple[str, str | None, str | None]:
    """Return (answer_text, backend_session_id, error_detail)."""
    backend_sid: str | None = None
    error_detail: str | None = None

    if provider == "codex":
        last_agent_text = []
        for line in stdout.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            etype = ev.get("type")
            if etype == "thread.started" and ev.get("thread_id"):
                backend_sid = str(ev["thread_id"])
            elif etype in ("error", "turn.failed"):
                err = ev.get("error") or ev.get("message")
                if isinstance(err, dict):
                    error_detail = err.get("message") or json.dumps(err, ensure_ascii=False)
                elif err:
                    error_detail = str(err)
            elif etype == "item.completed":
                item = ev.get("item") or {}
                if item.get("type") == "agent_message" and item.get("text"):
                    last_agent_text.append(str(item["text"]))
        if result_file.exists():
            text = result_file.read_text(encoding="utf-8").strip()
            if text:
                return text, backend_sid, error_detail
        return "\n\n".join(last_agent_text).strip(), backend_sid, error_detail

    if provider == "claude":
        raw = stdout.strip()
        if raw:
            # --output-format json emits a single JSON object (or last JSON line)
            obj = None
            try:
                obj = json.loads(raw)
            except ValueError:
                for line in reversed(raw.splitlines()):
                    line = line.strip()
                    if line.startswith("{"):
                        try:
                            obj = json.loads(line)
                            break
                        except ValueError:
                            continue
            if isinstance(obj, dict):
                if obj.get("session_id"):
                    backend_sid = str(obj["session_id"])
                if obj.get("is_error"):
                    error_detail = str(obj.get("result") or obj.get("error") or "claude returned is_error=true")
                answer = str(obj.get("result") or "").strip()
                return answer, backend_sid, error_detail
        return raw, backend_sid, error_detail

    if provider == "opencode":
        chunks: list[str] = []
        for line in stdout.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("sessionID") and not backend_sid:
                backend_sid = str(ev["sessionID"])
            etype = ev.get("type")
            if etype == "text":
                part = ev.get("part") or {}
                if isinstance(part.get("text"), str):
                    chunks.append(part["text"])
            elif etype == "error":
                err = ev.get("error") or ev.get("message")
                error_detail = json.dumps(err, ensure_ascii=False) if isinstance(err, dict) else str(err)
        if chunks:
            return "".join(chunks).strip(), backend_sid, error_detail
        return stdout.strip(), backend_sid, error_detail

    if provider == "agy":
        raw = stdout.strip()
        if raw:
            obj = None
            try:
                obj = json.loads(raw)
            except ValueError:
                for line in reversed(raw.splitlines()):
                    line = line.strip()
                    if line.startswith("{"):
                        try:
                            obj = json.loads(line)
                            break
                        except ValueError:
                            continue
            if isinstance(obj, dict):
                if obj.get("conversation_id"):
                    backend_sid = str(obj["conversation_id"])
                status = str(obj.get("status") or "").upper()
                if status and status != "SUCCESS":
                    error_detail = str(obj.get("error") or f"agy returned status={status}")
                elif obj.get("error"):
                    error_detail = str(obj["error"])
                answer = str(obj.get("response") or "").strip()
                return answer, backend_sid, error_detail
        return raw, backend_sid, error_detail

    return stdout.strip(), None, None


def cmd_result(state_root: Path, session_name: str, as_json: bool) -> int:
    entries = []
    for p in state_root.glob("*/run.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if d.get("session") == session_name:
            entries.append((d.get("started_at", ""), p.parent, d))
    if not entries:
        print(f"dispatch: no runs found for session '{session_name}'", file=sys.stderr)
        return 1
    _, folder, record = max(entries, key=lambda x: x[0])
    result_path = folder / "result.md"
    if as_json:
        out = dict(record)
        out["result"] = result_path.read_text(encoding="utf-8") if result_path.exists() else None
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(record, ensure_ascii=False))
        if result_path.exists():
            print("\n" + result_path.read_text(encoding="utf-8"))
    return 0 if record.get("status") == "completed" else 1


def cmd_list_sessions(state_root: Path) -> int:
    sessions = load_sessions(state_root)
    print(json.dumps(sessions, ensure_ascii=False, indent=2))
    return 0


def run_task(args: argparse.Namespace) -> int:
    config, cfg_path = load_config(args.config)
    state_root = Path(config.get("state_dir", "~/.local/share/dispatch/runs")).expanduser()
    state_root.mkdir(parents=True, exist_ok=True, mode=0o700)

    if args.action == "result":
        if not args.session:
            raise ValueError("--action result requires --session")
        return cmd_result(state_root, args.session, args.json)
    if args.action == "list-sessions":
        return cmd_list_sessions(state_root)

    if not args.project:
        raise ValueError("--project is required for run")
    project = args.project.expanduser().resolve()
    if not project.is_dir():
        raise ValueError(f"Project directory does not exist: {project}")

    if not args.prompt_file:
        raise ValueError("--prompt-file is required for run")
    task = args.prompt_file.expanduser().resolve().read_text(encoding="utf-8").strip()
    if not task:
        raise ValueError("Prompt file is empty.")

    sessions = load_sessions(state_root)
    prior = sessions.get(args.session) if args.session else None

    role = args.role
    role_cfg = (config.get("roles") or {}).get(role) if role else None
    if role and role_cfg is None:
        raise ValueError(f"Unknown role '{role}'. Available: {', '.join((config.get('roles') or {}).keys())}")

    provider = args.provider
    if not provider and args.resume and prior:
        provider = prior.get("provider")
    if not provider and role_cfg:
        exec_target = role_cfg.get("execution")
        if exec_target in PROVIDERS:
            provider = exec_target
        else:
            raise ValueError(
                f"Role '{role}' defaults to host-native execution (execution='{exec_target}'). "
                "Invoke it via the host's native subagent tool, or pass --provider codex|claude|opencode|agy explicitly."
            )
    if not provider:
        raise ValueError("Specify --provider (codex|claude|opencode|agy) or an external --role.")

    host = detect_host(args.me)
    host_provider = HOST_PROVIDER_MAP.get(host) if host else None
    if host_provider and provider == host_provider and not args.allow_self:
        role_hint = f"role '{role}'" if role else "this task"
        print(
            f"dispatch: blocked self-dispatch (host='{host}' matches provider='{provider}'). "
            f"Invoke {role_hint} using {host}'s native subagent tool instead of shelling out to '{provider}', "
            "or pass --allow-self to force an isolated external session.",
            file=sys.stderr,
        )
        return 6

    profile = args.profile or (role_cfg.get("default_profile") if role_cfg else None) or "review"
    if profile not in PROFILES:
        raise ValueError(f"Invalid profile '{profile}'")

    cli_bin = find_cli(config, provider)
    if not cli_bin:
        raise RuntimeError(
            f"CLI for provider '{provider}' was not found. Run doctor.py or set DISPATCH_{provider.upper()}_BIN."
        )

    cli_cfg = (config.get("cli") or {}).get(provider) or {}
    effort = args.effort or cli_cfg.get("default_effort")
    max_turns = args.max_turns or int(cli_cfg.get("max_turns", 16))

    gateway_models: list[str] | None = None
    agy_models: list[str] | None = None
    if not args.skip_gateway_check and (config.get("gateway") or {}).get("enabled", True):
        if provider == "agy":
            ok_agy, ids_agy, err_agy = fetch_agy_models(config)
            if not ok_agy:
                raise RuntimeError(
                    f"agy models check failed: {err_agy}. Ensure Magpie is running or pass --skip-gateway-check."
                )
            agy_models = ids_agy
        else:
            ok, ids, err = fetch_gateway_models(config)
            if not ok:
                raise RuntimeError(
                    f"Magpie gateway check failed: {err}. Start Magpie or pass --skip-gateway-check."
                )
            gateway_models = ids

    explicit_model = args.model
    if not explicit_model and args.resume and prior and prior.get("provider") == provider:
        explicit_model = prior.get("resolved_model")

    resolution = resolve_model(
        config,
        role=role,
        provider=provider,
        explicit_model=explicit_model,
        gateway_models=gateway_models,
        skip_gateway_check=args.skip_gateway_check,
        agy_models=agy_models,
        effort=effort,
    )
    cli_model = format_cli_model(config, provider, resolution["resolved"])

    cooldown_key = f"{provider}:{resolution['resolved']}"
    cooldown_seconds = get_float_env("DISPATCH_RETRY_COOLDOWN", DEFAULT_COOLDOWN_SECONDS)
    if not args.dry_run and not args.force and cooldown_seconds > 0:
        recent_fail = load_failures(state_root).get(cooldown_key)
        if isinstance(recent_fail, dict):
            elapsed = time.time() - float(recent_fail.get("at", 0))
            if 0 <= elapsed < cooldown_seconds:
                reason = str(recent_fail.get("error", "unknown error"))
                raise RuntimeError(
                    f"Model '{cooldown_key}' failed {int(elapsed)}s ago ({reason}). "
                    f"Wait {int(cooldown_seconds - elapsed)}s, switch model/provider, or pass --force."
                )

    session_name = args.session or f"dispatch-{uuid.uuid4().hex[:10]}"
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", session_name):
        raise ValueError("Session name may contain only letters, digits, ., _, and -.")

    backend_sid = None
    if args.resume:
        if not prior or not prior.get("backend_session_id"):
            raise ValueError(f"Cannot resume session '{session_name}': no recorded backend session id.")
        if prior.get("provider") != provider:
            raise ValueError(
                f"Session '{session_name}' belongs to provider '{prior.get('provider')}', not '{provider}'."
            )
        backend_sid = prior["backend_session_id"]

    cache_dir: Path | None = None
    if profile == "research":
        task_slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", args.task or session_name).strip("-") or "task"
        cache_root = Path(config.get("research_cache_dir", "~/.cache/dispatch/research")).expanduser()
        cache_dir = cache_root / task_slug
        if not args.dry_run:
            cache_dir.mkdir(parents=True, exist_ok=True)

    run_id = uuid.uuid4().hex[:12]
    folder = state_root / f"{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}-{run_id}"
    result_file = folder / "result.md"

    diff_block: str | None = None
    diff_file: Path | None = None
    diff_bytes = 0
    if args.diff is not None:
        diff_block, diff_file, diff_bytes = collect_diff(
            project,
            args.diff,
            folder,
            write_file=not args.dry_run,
        )

    cmd, env, cwd = build_invocation(
        config=config,
        provider=provider,
        cli_bin=cli_bin,
        cli_model=cli_model,
        profile=profile,
        project=project,
        cache_dir=cache_dir,
        result_file=result_file,
        effort=effort,
        max_turns=max_turns,
        backend_session_id=backend_sid,
    )

    persona_text: str | None = None
    persona_path: Path | None = None
    if role and not args.no_role_persona and not backend_sid:
        persona_text, persona_path = load_role_persona(role)

    record: dict[str, Any] = {
        "run_id": run_id,
        "config_file": str(cfg_path),
        "role": role,
        "host": host,
        "persona_injected": bool(persona_text),
        "persona_file": str(persona_path) if persona_path else None,
        "provider": provider,
        "profile": profile,
        "requested_model": resolution["requested"],
        "resolved_model": resolution["resolved"],
        "cli_model": cli_model,
        "fallback_used": resolution["fallback_used"],
        "routing_reason": resolution["reason"],
        "effort": effort,
        "project": str(project),
        "cache_dir": str(cache_dir) if cache_dir else None,
        "diff_ref": args.diff,
        "diff_bytes": diff_bytes if args.diff is not None else None,
        "diff_file": str(diff_file) if diff_file else None,
        "session": session_name,
        "resumed_from": backend_sid,
        "backend_session_id": backend_sid,
        "command": cmd,
        "cwd": str(cwd),
        "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "status": "dry_run" if args.dry_run else "running",
    }

    if args.dry_run:
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 0

    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    save_json(folder / "run.json", record)

    prompt_text = build_prompt(
        task,
        role=role,
        persona=persona_text,
        profile=profile,
        project=project,
        cache_dir=cache_dir,
        diff_block=diff_block,
    )
    (folder / "prompt.md").write_text(prompt_text, encoding="utf-8")

    run_cmd = list(cmd)
    stdin_data: str | None = prompt_text
    if provider == "opencode":
        # opencode run takes the prompt as positional message argument
        run_cmd.append(prompt_text)
        stdin_data = None
    elif provider == "agy":
        # agy takes prompt via -p; fall back to a prompt file for very large briefs
        prompt_arg = prompt_text
        if len(prompt_text.encode("utf-8")) > MAX_AGY_PROMPT_BYTES:
            agy_prompt_file = folder / "agy-prompt.md"
            agy_prompt_file.write_text(prompt_text, encoding="utf-8")
            prompt_arg = (
                f"Read the full task instructions from {agy_prompt_file} "
                "and follow every requirement and output format strictly."
            )
        run_cmd += ["--print-timeout", f"{args.timeout_seconds}s", "-p", prompt_arg]
        stdin_data = None

    head_before = ""
    snapshot_before: dict[str, tuple[str, tuple[int, int] | None]] = {}
    check_readonly_integrity = profile in ("review", "research")
    if check_readonly_integrity:
        head_before, snapshot_before = snapshot_project(project)

    heartbeat_seconds = get_float_env("DISPATCH_HEARTBEAT", DEFAULT_HEARTBEAT_SECONDS)
    started_monotonic = time.monotonic()
    finished_event = threading.Event()

    def _heartbeat_loop() -> None:
        if heartbeat_seconds <= 0:
            return
        while not finished_event.wait(heartbeat_seconds):
            elapsed_min = int(time.monotonic() - started_monotonic) // 60
            elapsed_sec = int(time.monotonic() - started_monotonic) % 60
            print(
                f"dispatch: still waiting for {provider}/{resolution['resolved']} "
                f"({elapsed_min}m{elapsed_sec:02d}s / timeout {args.timeout_seconds}s)...",
                file=sys.stderr,
                flush=True,
            )

    if heartbeat_seconds > 0:
        threading.Thread(target=_heartbeat_loop, daemon=True).start()

    proc = subprocess.Popen(
        run_cmd,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )

    try:
        stdout, stderr = proc.communicate(input=stdin_data, timeout=args.timeout_seconds)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            stdout, stderr = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = proc.communicate()
        (folder / "stdout.log").write_text(stdout or "", encoding="utf-8")
        (folder / "stderr.log").write_text(stderr or "", encoding="utf-8")
        record["status"] = "timeout"
        record["error"] = f"Timed out after {args.timeout_seconds}s"
        record["finished_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        save_json(folder / "run.json", record)
        update_failures(
            state_root,
            keys_to_set={
                cooldown_key: {"at": time.time(), "kind": "timeout", "error": record["error"][:200]}
            },
        )
        print(f"dispatch: {record['error']} (record: {folder / 'run.json'})", file=sys.stderr)
        return 124
    except KeyboardInterrupt:
        proc.terminate()
        proc.wait(timeout=5)
        record["status"] = "cancelled"
        record["finished_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        save_json(folder / "run.json", record)
        return 130
    finally:
        finished_event.set()

    (folder / "stdout.log").write_text(stdout or "", encoding="utf-8")
    (folder / "stderr.log").write_text(stderr or "", encoding="utf-8")

    answer, new_sid, parsed_err = parse_output(provider, stdout or "", result_file)
    if new_sid:
        record["backend_session_id"] = new_sid

    record["exit_code"] = proc.returncode
    record["finished_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()

    if proc.returncode != 0 or parsed_err or not answer:
        record["status"] = "failed"
        err_msg = parsed_err or (stderr.strip().splitlines()[-1] if stderr.strip() else f"exit code {proc.returncode}")
        err_kind, err_hint = classify_error(provider, f"{err_msg}\n{stderr[-1000:]}")
        record["error"] = err_msg
        record["error_kind"] = err_kind
        save_json(folder / "run.json", record)
        update_failures(
            state_root,
            keys_to_set={
                cooldown_key: {"at": time.time(), "kind": err_kind, "error": err_msg[:200]}
            },
        )
        print(f"dispatch: failed ({record['error']})", file=sys.stderr)
        if err_hint:
            print(f"dispatch: {err_hint}", file=sys.stderr)
        print(json.dumps({"record": str(folder / "run.json"), "stderr_log": str(folder / "stderr.log")}, ensure_ascii=False), file=sys.stderr)
        return 1

    update_failures(state_root, keys_to_clear=[cooldown_key])

    guardrail_warnings: list[str] = []
    if provider == "codex":
        expected_sandbox = None
        if not backend_sid:
            expected_sandbox = "read-only" if profile == "review" else "workspace-write"
        guardrail_warnings.extend(
            check_codex_header(
                stderr or "",
                expected_sandbox=expected_sandbox,
                expected_model=cli_model,
                expected_effort=effort,
            )
        )

    if check_readonly_integrity:
        head_after, snapshot_after = snapshot_project(project)
        if head_after != head_before:
            guardrail_warnings.append(
                f"Git HEAD changed during {profile} run ({head_before[:8] or 'none'} -> {head_after[:8] or 'none'})"
            )
        changed_files = diff_snapshots(snapshot_before, snapshot_after)
        if changed_files:
            preview = ", ".join(changed_files[:20])
            suffix = f" (+{len(changed_files) - 20} more)" if len(changed_files) > 20 else ""
            guardrail_warnings.append(
                f"Project files changed during {profile} run: {preview}{suffix}"
            )

    result_file.write_text(answer + "\n", encoding="utf-8")
    result_file.chmod(0o600)
    if args.output_file:
        out_p = args.output_file.expanduser().resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(answer + "\n", encoding="utf-8")

    record["status"] = "completed_with_warnings" if guardrail_warnings else "completed"
    record["result_file"] = str(result_file)
    if guardrail_warnings:
        record["guardrail_warnings"] = guardrail_warnings
    save_json(folder / "run.json", record)

    update_session_record(
        state_root,
        session_name,
        {
            "provider": provider,
            "role": role,
            "resolved_model": resolution["resolved"],
            "cli_model": cli_model,
            "backend_session_id": record["backend_session_id"],
            "project": str(project),
            "last_run": str(folder / "run.json"),
            "updated_at": record["finished_at"],
        },
    )

    if args.json:
        summary = dict(record)
        summary["answer"] = answer
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        meta = {
            "provider": provider,
            "role": role,
            "model": resolution["resolved"],
            "fallback_used": resolution["fallback_used"],
            "profile": profile,
            "session": session_name,
            "backend_session_id": record["backend_session_id"],
            "record": str(folder / "run.json"),
        }
        if guardrail_warnings:
            meta["guardrail_warnings"] = guardrail_warnings
        print(json.dumps(meta, ensure_ascii=False), file=sys.stderr)
        print(answer)

    if guardrail_warnings:
        for w in guardrail_warnings:
            print(f"dispatch: GUARDRAIL WARNING: {w}", file=sys.stderr)
        print(
            "dispatch: inspect the changes/parameters above before trusting this result (exit 3).",
            file=sys.stderr,
        )
        return 3
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--action", choices=("run", "result", "list-sessions"), default="run")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--role", help="Role key from config (e.g. design-architect, engineer, visual-creator)")
    parser.add_argument("--provider", choices=PROVIDERS, help="Target CLI harness")
    parser.add_argument("--model", help="Explicit model ID (overrides role default)")
    parser.add_argument("--profile", choices=PROFILES, help="Permission profile: review, research, or build")
    parser.add_argument("--project", type=Path, help="Absolute or relative project directory")
    parser.add_argument("--session", help="Logical session name for tracking and resume")
    parser.add_argument("--resume", action="store_true", help="Resume the recorded backend session for --session")
    parser.add_argument("--task", help="Task slug for research cache subdirectory")
    parser.add_argument("--effort", help="Reasoning effort level for codex/claude/agy")
    parser.add_argument("--me", choices=HOSTS, help="Current host harness (auto-detected if omitted; pass 'none' to disable)")
    parser.add_argument("--allow-self", action="store_true", help="Allow dispatching to the same provider as the current host")
    parser.add_argument("--max-turns", type=int, help="Turn/step cap")
    parser.add_argument("--timeout-seconds", type=int, default=600)
    parser.add_argument("--prompt-file", type=Path)
    parser.add_argument("--output-file", type=Path)
    parser.add_argument("--no-role-persona", action="store_true", help="Do not inject agents/<role>.md persona into prompt")
    parser.add_argument(
        "--diff",
        nargs="?",
        const="HEAD",
        default=None,
        metavar="REF",
        help="Attach git diff (defaults to HEAD + untracked files; or <REF>...HEAD)",
    )
    parser.add_argument("--skip-gateway-check", action="store_true")
    parser.add_argument("--force", action="store_true", help="Bypass recent failure cooldown for the resolved model")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.action == "run" and os.environ.get(ACTIVE_ENV_VAR):
        print(
            f"dispatch: recursion blocked ({ACTIVE_ENV_VAR} is set). Complete the task directly instead of re-dispatching.",
            file=sys.stderr,
        )
        return 5
    if args.timeout_seconds <= 0:
        parser.error("--timeout-seconds must be positive")
    if args.max_turns is not None and args.max_turns <= 0:
        parser.error("--max-turns must be positive")
    return run_task(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"dispatch: {exc}", file=sys.stderr)
        sys.exit(2)
