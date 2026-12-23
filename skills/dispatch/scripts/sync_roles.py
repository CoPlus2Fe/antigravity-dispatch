#!/usr/bin/env python3
"""Sync role definitions between Magpie library.json and Antigravity agents/*.md."""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

from _common import AGENTS_DIR, load_config

# Tool grants for each role in Antigravity (model & color intentionally omitted per AGY spec)
ROLE_TOOLS: dict[str, list[str]] = {
    "writer": ["read_file", "search_web"],
    "design-architect": ["read_file", "search_web"],
    "visual-creator": ["read_file", "edit_file", "write_file", "run_command", "manage_task", "search_web"],
    "slide-creator": ["read_file", "edit_file", "write_file", "run_command", "manage_task", "search_web"],
    "quick-researcher": ["read_file", "search_web"],
    "engineer": ["read_file", "edit_file", "write_file", "run_command"],
}

# Recommended Magpie skill bindings per role (used when pushing to Magpie)
ROLE_SKILLS: dict[str, list[str]] = {
    "writer": ["human-writing", "tech-doc-style-chinese", "nature-writing", "nature-polishing", "researchwrite"],
    "design-architect": ["brainstorming", "codebase-design", "code-review", "grilling"],
    "visual-creator": ["impeccable"],
    "slide-creator": ["ppt-master", "nature-paper2ppt"],
    "quick-researcher": ["research", "nature-academic-search"],
    "engineer": ["diagnosing-bugs"],
}

DEFAULT_TOOLS = ["read_file", "search_web"]
DEFAULT_MAGPIE_AGENTS = ["claude", "codex", "opencode"]

_FM_BLOCK_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|\Z)", re.DOTALL)


def yaml_escape(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def parse_agent_md(path: Path) -> tuple[str, str, str]:
    """Parse (name, description, prompt_body) from an Antigravity agents/<role>.md file."""
    raw = path.read_text(encoding="utf-8")
    m = _FM_BLOCK_RE.match(raw)
    name = path.stem
    description = ""
    body = raw.strip()
    if m:
        fm = m.group(1)
        body = raw[m.end() :].strip()
        for line in fm.splitlines():
            stripped = line.strip()
            if stripped.startswith("name:"):
                val = stripped[len("name:") :].strip()
                name = _unquote_yaml(val) or name
            elif stripped.startswith("description:"):
                val = stripped[len("description:") :].strip()
                description = _unquote_yaml(val)
    return name, description, body


def _unquote_yaml(val: str) -> str:
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        try:
            return str(json.loads(val))
        except ValueError:
            return val[1:-1]
    if len(val) >= 2 and val[0] == "'" and val[-1] == "'":
        return val[1:-1]
    return val


def render_agent_md(name: str, description: str, prompt: str) -> str:
    tools = ROLE_TOOLS.get(name, DEFAULT_TOOLS)
    tools_str = ", ".join(tools)
    frontmatter = "\n".join(
        [
            "---",
            f"name: {name}",
            f"description: {yaml_escape(description)}",
            "subagent: true",
            "mainAgent: false",
            f"tools: [{tools_str}]",
            "---",
            "",
        ]
    )
    return frontmatter + prompt.strip() + "\n"


def render_magpie_md(
    name: str,
    description: str,
    prompt: str,
    model: str | None,
    skills: list[str] | None,
) -> str:
    lines = [
        "---",
        f"name: {yaml_escape(name)}",
        f"description: {yaml_escape(description)}",
    ]
    if model:
        lines.append(f"model: {yaml_escape(model)}")
    if skills:
        skills_str = ", ".join(yaml_escape(s) for s in skills)
        lines.append(f"skills: [{skills_str}]")
    lines.extend(["---", "", prompt.strip(), ""])
    return "\n".join(lines)


def sync_from_magpie(
    source: Path,
    target_dir: Path,
    *,
    dry_run: bool,
    check: bool,
    prune: bool,
) -> int:
    if not source.exists():
        print(f"sync_roles: source not found: {source}", file=sys.stderr)
        return 1

    data = json.loads(source.read_text(encoding="utf-8"))
    subagents = data.get("subagents") or []
    if not subagents:
        print("sync_roles: no subagents found in source", file=sys.stderr)
        return 1

    if not dry_run and not check:
        target_dir.mkdir(parents=True, exist_ok=True)

    seen_names: set[str] = set()
    changed = 0
    for item in subagents:
        name = item.get("name")
        description = (item.get("description") or "").strip()
        prompt = (item.get("prompt") or "").strip()
        if not name or not prompt:
            continue
        seen_names.add(name)
        content = render_agent_md(name, description, prompt)
        dest = target_dir / f"{name}.md"
        existing = dest.read_text(encoding="utf-8") if dest.exists() else None
        if existing == content:
            print(f"[SAME]  {dest}")
            continue
        changed += 1
        if dry_run or check:
            print(f"[DIFF]  {dest}")
        else:
            dest.write_text(content, encoding="utf-8")
            print(f"[SYNC]  {dest}")

    if target_dir.is_dir():
        for existing_file in sorted(target_dir.glob("*.md")):
            if existing_file.stem not in seen_names:
                if prune:
                    changed += 1
                    if dry_run or check:
                        print(f"[PRUNE] {existing_file}")
                    else:
                        existing_file.unlink()
                        print(f"[PRUNE] {existing_file} (deleted)")
                else:
                    print(f"[ORPHAN] {existing_file} (not in Magpie; pass --prune to delete)")

    if check and changed > 0:
        return 1
    return 0


def sync_to_magpie(
    target_library: Path,
    source_dir: Path,
    *,
    config_path: Path | None,
    dry_run: bool,
    check: bool,
    prune: bool,
) -> int:
    if not target_library.exists():
        print(f"sync_roles: Magpie library not found: {target_library}", file=sys.stderr)
        return 1
    if not source_dir.is_dir():
        print(f"sync_roles: agents directory not found: {source_dir}", file=sys.stderr)
        return 1

    config, _ = load_config(config_path)
    roles_cfg: dict[str, Any] = config.get("roles") or {}

    data = json.loads(target_library.read_text(encoding="utf-8"))
    existing_list: list[dict[str, Any]] = data.get("subagents") or []
    existing_by_name: dict[str, dict[str, Any]] = {
        str(item["name"]): item for item in existing_list if isinstance(item, dict) and item.get("name")
    }

    magpie_subagents_dir = target_library.parent / "library" / "subagents"
    repo_files = sorted(source_dir.glob("*.md"))
    if not repo_files:
        print(f"sync_roles: no agent markdown files in {source_dir}", file=sys.stderr)
        return 1

    new_subagents: list[dict[str, Any]] = []
    repo_names: set[str] = set()
    changed = 0

    for md_path in repo_files:
        name, description, prompt = parse_agent_md(md_path)
        if not name or not prompt:
            continue
        repo_names.add(name)
        prev = existing_by_name.get(name) or {}

        rcfg = roles_cfg.get(name) or {}
        model = rcfg.get("preferred") or prev.get("model")
        skills = ROLE_SKILLS.get(name)
        if skills is None:
            skills = prev.get("skills")
        agents = prev.get("agents") or list(DEFAULT_MAGPIE_AGENTS)

        md_content = render_magpie_md(name, description, prompt, model, skills)
        file_hash = hashlib.sha256(md_content.encode("utf-8")).hexdigest()

        entry: dict[str, Any] = {
            "name": name,
            "description": description,
            "prompt": prompt,
        }
        if model:
            entry["model"] = model
        if skills:
            entry["skills"] = list(skills)
        entry["agents"] = list(agents)
        entry["fileHash"] = file_hash
        new_subagents.append(entry)

        sub_file = magpie_subagents_dir / f"{name}.md"
        existing_md = sub_file.read_text(encoding="utf-8") if sub_file.exists() else None
        if prev == entry and existing_md == md_content:
            print(f"[SAME]  magpie:{name}")
            continue
        changed += 1
        action_tag = "DIFF" if (dry_run or check) else "PUSH"
        print(f"[{action_tag}]  magpie:{name} (model={model})")
        if not dry_run and not check:
            magpie_subagents_dir.mkdir(parents=True, exist_ok=True)
            sub_file.write_text(md_content, encoding="utf-8")

    # Handle entries present in Magpie but removed from repo
    for old_item in existing_list:
        old_name = str(old_item.get("name") or "")
        if not old_name or old_name in repo_names:
            continue
        if prune:
            changed += 1
            old_md = magpie_subagents_dir / f"{old_name}.md"
            if dry_run or check:
                print(f"[PRUNE] magpie:{old_name}")
            else:
                if old_md.exists():
                    old_md.unlink()
                print(f"[PRUNE] magpie:{old_name} (removed from library.json)")
        else:
            new_subagents.append(old_item)
            print(f"[KEEP]  magpie:{old_name} (not in repo; pass --prune to remove)")

    if changed > 0 and not dry_run and not check:
        backup_dir = target_library.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_path = backup_dir / f"library.json.{stamp}.dispatch.bak"
        backup_path.write_text(target_library.read_text(encoding="utf-8"), encoding="utf-8")

        data["subagents"] = new_subagents
        tmp = target_library.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(target_library)
        print(f"[WRITE] {target_library} (backup: {backup_path})")

    if check and changed > 0:
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        type=Path,
        default=Path.home() / ".config/magpie/library.json",
        help="Path to Magpie library.json containing subagents",
    )
    parser.add_argument(
        "--target-dir",
        type=Path,
        default=AGENTS_DIR,
        help="Directory for Antigravity agent markdown files",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="Optional dispatch config path for model lookup when using --to-magpie",
    )
    parser.add_argument(
        "--to-magpie",
        action="store_true",
        help="Push repo agents/*.md and config models into Magpie library.json",
    )
    parser.add_argument(
        "--prune",
        action="store_true",
        help="Remove target roles that no longer exist in the sync source",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--check", action="store_true", help="Exit non-zero if target files differ")
    args = parser.parse_args()

    library_path = args.source.expanduser().resolve()
    agents_dir = args.target_dir.expanduser().resolve()

    if args.to_magpie:
        return sync_to_magpie(
            library_path,
            agents_dir,
            config_path=args.config,
            dry_run=args.dry_run,
            check=args.check,
            prune=args.prune,
        )
    return sync_from_magpie(
        library_path,
        agents_dir,
        dry_run=args.dry_run,
        check=args.check,
        prune=args.prune,
    )


if __name__ == "__main__":
    sys.exit(main())
