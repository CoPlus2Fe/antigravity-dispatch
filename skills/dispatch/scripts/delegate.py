#!/usr/bin/env python3
"""Dispatch a bounded task directly to codex exec, claude -p, or opencode run."""
from __future__ import annotations

import argparse
import datetime
import fcntl
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

from _common import (
    fetch_gateway_models,
    find_cli,
    format_cli_model,
    load_config,
    load_role_persona,
    resolve_model,
)

PROVIDERS = ("codex", "claude", "opencode")
PROFILES = ("review", "research", "build")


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


def build_prompt(
    task: str,
    *,
    role: str | None,
    persona: str | None,
    profile: str,
    project: Path,
    cache_dir: Path | None,
) -> str:
    lines: list[str] = []
    if persona:
        header = f"# Role Persona ({role})" if role else "# Role Persona"
        lines.extend([header, persona, ""])
    lines.extend(["# Assigned Task", task, "", "# Execution Contract"])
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
    env = os.environ.copy()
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
                f"Role '{role}' defaults to native Antigravity subagent (execution='{exec_target}'). "
                "Invoke it directly via Antigravity subagent, or pass --provider codex|claude|opencode explicitly."
            )
    if not provider:
        raise ValueError("Specify --provider (codex|claude|opencode) or an external --role.")

    profile = args.profile or (role_cfg.get("default_profile") if role_cfg else None) or "review"
    if profile not in PROFILES:
        raise ValueError(f"Invalid profile '{profile}'")

    cli_bin = find_cli(config, provider)
    if not cli_bin:
        raise RuntimeError(
            f"CLI for provider '{provider}' was not found. Run doctor.py or set DISPATCH_{provider.upper()}_BIN."
        )

    gateway_models: list[str] | None = None
    if not args.skip_gateway_check and (config.get("gateway") or {}).get("enabled", True):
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
    )
    cli_model = format_cli_model(config, provider, resolution["resolved"])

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

    cli_cfg = (config.get("cli") or {}).get(provider) or {}
    effort = args.effort or cli_cfg.get("default_effort")
    max_turns = args.max_turns or int(cli_cfg.get("max_turns", 16))

    run_id = uuid.uuid4().hex[:12]
    folder = state_root / f"{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}-{run_id}"
    result_file = folder / "result.md"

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
    )
    (folder / "prompt.md").write_text(prompt_text, encoding="utf-8")

    run_cmd = list(cmd)
    stdin_data: str | None = prompt_text
    if provider == "opencode":
        # opencode run takes the prompt as positional message argument
        run_cmd.append(prompt_text)
        stdin_data = None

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
        print(f"dispatch: {record['error']} (record: {folder / 'run.json'})", file=sys.stderr)
        return 124
    except KeyboardInterrupt:
        proc.terminate()
        proc.wait(timeout=5)
        record["status"] = "cancelled"
        record["finished_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        save_json(folder / "run.json", record)
        return 130

    (folder / "stdout.log").write_text(stdout or "", encoding="utf-8")
    (folder / "stderr.log").write_text(stderr or "", encoding="utf-8")

    answer, new_sid, parsed_err = parse_output(provider, stdout or "", result_file)
    if new_sid:
        record["backend_session_id"] = new_sid

    record["exit_code"] = proc.returncode
    record["finished_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()

    if proc.returncode != 0 or parsed_err or not answer:
        record["status"] = "failed"
        record["error"] = parsed_err or (stderr.strip().splitlines()[-1] if stderr.strip() else f"exit code {proc.returncode}")
        save_json(folder / "run.json", record)
        print(f"dispatch: failed ({record['error']})", file=sys.stderr)
        print(json.dumps({"record": str(folder / "run.json"), "stderr_log": str(folder / "stderr.log")}, ensure_ascii=False), file=sys.stderr)
        return 1

    result_file.write_text(answer + "\n", encoding="utf-8")
    result_file.chmod(0o600)
    if args.output_file:
        out_p = args.output_file.expanduser().resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(answer + "\n", encoding="utf-8")

    record["status"] = "completed"
    record["result_file"] = str(result_file)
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
        print(json.dumps(meta, ensure_ascii=False), file=sys.stderr)
        print(answer)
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
    parser.add_argument("--effort", help="Reasoning effort level for codex/claude")
    parser.add_argument("--max-turns", type=int, help="Turn/step cap")
    parser.add_argument("--timeout-seconds", type=int, default=600)
    parser.add_argument("--prompt-file", type=Path)
    parser.add_argument("--output-file", type=Path)
    parser.add_argument("--no-role-persona", action="store_true", help="Do not inject agents/<role>.md persona into prompt")
    parser.add_argument("--skip-gateway-check", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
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
