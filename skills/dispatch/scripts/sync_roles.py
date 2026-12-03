#!/usr/bin/env python3
"""Sync role definitions from Magpie library.json into Antigravity plugin agents/*.md."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from _common import REPO_ROOT

# Tool grants for each role in Antigravity (model & color intentionally omitted per AGY spec)
ROLE_TOOLS: dict[str, list[str]] = {
    "design-architect": ["read_file", "edit_file", "write_file", "run_command", "manage_task", "search_web"],
    "quick-researcher": ["read_file", "search_web"],
    "visual-creator": ["read_file", "edit_file", "write_file", "run_command", "manage_task", "search_web"],
    "writing-specialist": ["read_file", "edit_file", "write_file", "search_web"],
}

DEFAULT_TOOLS = ["read_file", "search_web"]


def yaml_escape(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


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
        default=REPO_ROOT / "agents",
        help="Target directory for Antigravity agent markdown files",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--check", action="store_true", help="Exit non-zero if target files differ")
    args = parser.parse_args()

    source = args.source.expanduser().resolve()
    if not source.exists():
        print(f"sync_roles: source not found: {source}", file=sys.stderr)
        return 1

    data = json.loads(source.read_text(encoding="utf-8"))
    subagents = data.get("subagents") or []
    if not subagents:
        print("sync_roles: no subagents found in source", file=sys.stderr)
        return 1

    target_dir = args.target_dir.expanduser().resolve()
    if not args.dry_run and not args.check:
        target_dir.mkdir(parents=True, exist_ok=True)

    changed = 0
    for item in subagents:
        name = item.get("name")
        description = (item.get("description") or "").strip()
        prompt = (item.get("prompt") or "").strip()
        if not name or not prompt:
            continue
        content = render_agent_md(name, description, prompt)
        dest = target_dir / f"{name}.md"
        existing = dest.read_text(encoding="utf-8") if dest.exists() else None
        if existing == content:
            print(f"[SAME] {dest}")
            continue
        changed += 1
        if args.dry_run or args.check:
            print(f"[DIFF] {dest}")
        else:
            dest.write_text(content, encoding="utf-8")
            print(f"[SYNC] {dest}")

    if args.check and changed > 0:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
