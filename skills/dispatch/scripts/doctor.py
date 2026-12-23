#!/usr/bin/env python3
"""Diagnose CLI binaries, Magpie gateway wiring, role routing, and Antigravity plugin."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from _common import (
    AGENTS_DIR,
    fetch_agy_models,
    fetch_gateway_models,
    find_cli,
    format_cli_model,
    load_config,
    load_role_persona,
    resolve_model,
)
from sync_roles import ROLE_TOOLS, parse_agent_md

PERSONA_OPTIONAL_ROLES = {"coordinator", "cn-toolbox"}
EXTERNAL_PROVIDERS = ("codex", "claude", "opencode", "agy")


def cli_version(binary: str) -> str:
    try:
        proc = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            stdin=subprocess.DEVNULL,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        return out.splitlines()[0] if out else f"exit {proc.returncode}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"error: {exc}"


def inspect_harness_wiring(gateway_base: str) -> dict[str, Any]:
    result: dict[str, Any] = {}

    claude_settings = Path.home() / ".claude/settings.json"
    if claude_settings.exists():
        try:
            d = json.loads(claude_settings.read_text(encoding="utf-8"))
            base = ((d.get("env") or {}).get("ANTHROPIC_BASE_URL")) or ""
            wired = gateway_base.rstrip("/") in base
            result["claude"] = {
                "wired_to_magpie": wired,
                "base_url": base or "(default Anthropic)",
                "hint": None if wired else "Open Magpie -> Agents -> Claude Code and Apply to route through local gateway.",
            }
        except (OSError, ValueError) as exc:
            result["claude"] = {"wired_to_magpie": False, "error": str(exc)}
    else:
        result["claude"] = {"wired_to_magpie": False, "base_url": "(no settings.json)"}

    codex_cfg = Path.home() / ".codex/config.toml"
    if codex_cfg.exists():
        text = codex_cfg.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r'^\s*(?:openai_)?base_url\s*=\s*"([^"]+)"', text, re.M)
        base = m.group(1) if m else ""
        wired = gateway_base.rstrip("/") in base
        result["codex"] = {"wired_to_magpie": wired, "base_url": base or "(default OpenAI)"}
    else:
        result["codex"] = {"wired_to_magpie": False, "base_url": "(no config.toml)"}

    agy_cfg = Path.home() / ".antigravity/settings.json"
    if agy_cfg.exists():
        try:
            d = json.loads(agy_cfg.read_text(encoding="utf-8"))
            gw = d.get("gateway") or {}
            base = str(gw.get("url") or "")
            wired = bool(gw.get("enabled")) and gateway_base.rstrip("/") in base
            result["antigravity"] = {
                "wired_to_magpie": wired,
                "base_url": base,
                "default_model": (d.get("models") or {}).get("defaultModelId"),
            }
        except (OSError, ValueError) as exc:
            result["antigravity"] = {"wired_to_magpie": False, "error": str(exc)}
    else:
        result["antigravity"] = {"wired_to_magpie": False, "base_url": "(no settings.json)"}

    return result


def inspect_plugin() -> dict[str, Any]:
    plugins_dir = Path.home() / ".gemini/config/plugins"
    found = []
    if plugins_dir.exists():
        for entry in sorted(plugins_dir.iterdir()):
            manifest = entry / "plugin.json"
            if manifest.exists():
                try:
                    meta = json.loads(manifest.read_text(encoding="utf-8"))
                    agents = sorted(p.stem for p in (entry / "agents").glob("*.md")) if (entry / "agents").is_dir() else []
                    found.append({"dir": entry.name, "name": meta.get("name"), "agents": agents})
                except (OSError, ValueError):
                    continue
    return {"plugins_dir": str(plugins_dir), "installed": found}


def inspect_consistency(config: dict[str, Any]) -> dict[str, Any]:
    warnings: list[str] = []
    repo_agents = sorted(p.stem for p in AGENTS_DIR.glob("*.md")) if AGENTS_DIR.is_dir() else []
    repo_set = set(repo_agents)
    config_roles = set((config.get("roles") or {}).keys())
    sync_tools_roles = set(ROLE_TOOLS.keys())

    for name in sorted(repo_set - config_roles):
        warnings.append(f"agents/{name}.md exists in repo but is missing from config roles")
    for name in sorted(config_roles - repo_set - PERSONA_OPTIONAL_ROLES):
        warnings.append(f"config role '{name}' has no agents/{name}.md persona file")
    for name in sorted(repo_set - sync_tools_roles):
        warnings.append(f"agents/{name}.md is missing from sync_roles.py ROLE_TOOLS (will fall back to read-only tools)")
    for name in sorted(sync_tools_roles - repo_set):
        warnings.append(f"sync_roles.py ROLE_TOOLS has stale entry '{name}' with no agents/{name}.md")

    magpie_lib = Path.home() / ".config/magpie/library.json"
    magpie_names: list[str] = []
    if magpie_lib.exists():
        try:
            d = json.loads(magpie_lib.read_text(encoding="utf-8"))
            subs = {
                str(item["name"]): item
                for item in (d.get("subagents") or [])
                if isinstance(item, dict) and item.get("name")
            }
            magpie_names = sorted(subs.keys())
            magpie_set = set(magpie_names)
            for name in sorted(repo_set - magpie_set):
                warnings.append(f"repo agent '{name}' is missing from Magpie library.json (run sync_roles.py --to-magpie)")
            for name in sorted(magpie_set - repo_set):
                warnings.append(f"Magpie subagent '{name}' is not in repo agents/ (run sync_roles.py --prune or --to-magpie --prune)")
            for name in sorted(repo_set & magpie_set):
                _, r_desc, r_body = parse_agent_md(AGENTS_DIR / f"{name}.md")
                m_desc = (subs[name].get("description") or "").strip()
                m_body = (subs[name].get("prompt") or "").strip()
                if r_desc != m_desc or r_body != m_body:
                    warnings.append(f"agent '{name}' prompt/description differs between repo and Magpie library.json")
        except (OSError, ValueError) as exc:
            warnings.append(f"failed to inspect Magpie library.json: {exc}")

    return {
        "ok": len(warnings) == 0,
        "repo_agents": repo_agents,
        "magpie_subagents": magpie_names,
        "warnings": warnings,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    config, cfg_path = load_config(args.config)
    gw_base = str((config.get("gateway") or {}).get("base_url", "http://127.0.0.1:3425"))

    clis = {}
    for name in EXTERNAL_PROVIDERS:
        path = find_cli(config, name)
        clis[name] = {
            "found": path is not None,
            "path": path,
            "version": cli_version(path) if path else None,
        }

    gw_ok, gw_models, gw_err = fetch_gateway_models(config)
    agy_ok, agy_models, agy_err = (False, [], "agy not found")
    if clis["agy"]["found"]:
        agy_ok, agy_models, agy_err = fetch_agy_models(config)
    roles_report: dict[str, Any] = {}
    for role_name, rcfg in (config.get("roles") or {}).items():
        exec_target = rcfg.get("execution", "host")
        provider_hint = exec_target if exec_target in EXTERNAL_PROVIDERS else "opencode"
        _, persona_path = load_role_persona(role_name)
        try:
            use_agy = exec_target == "agy"
            res = resolve_model(
                config,
                role=role_name,
                provider=provider_hint,
                explicit_model=None,
                gateway_models=gw_models if gw_ok else None,
                skip_gateway_check=not (agy_ok if use_agy else gw_ok),
                agy_models=agy_models if use_agy and agy_ok else None,
            )
            res["execution"] = exec_target
            res["persona_file"] = str(persona_path) if persona_path else None
            if exec_target in EXTERNAL_PROVIDERS:
                res["cli_model"] = format_cli_model(config, exec_target, res["resolved"])
            roles_report[role_name] = res
        except ValueError as exc:
            roles_report[role_name] = {
                "execution": exec_target,
                "persona_file": str(persona_path) if persona_path else None,
                "error": str(exc),
            }

    report = {
        "config_file": str(cfg_path),
        "research_cache_dir": str(Path(config.get("research_cache_dir", "~/.cache/dispatch/research")).expanduser()),
        "gateway": {
            "base_url": gw_base,
            "ok": gw_ok,
            "model_count": len(gw_models),
            "error": gw_err,
        },
        "agy_models": {
            "ok": agy_ok,
            "model_count": len(agy_models),
            "error": agy_err if not agy_ok else None,
        },
        "clis": clis,
        "wiring": inspect_harness_wiring(gw_base),
        "roles": roles_report,
        "antigravity_plugins": inspect_plugin(),
        "consistency": inspect_consistency(config),
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print(f"Config   : {report['config_file']}")
    print(f"CacheDir : {report['research_cache_dir']}")
    gw_status = f"OK ({len(gw_models)} models)" if gw_ok else f"UNAVAILABLE ({gw_err})"
    print(f"Magpie   : {gw_base} -> {gw_status}")
    if clis["agy"]["found"]:
        agy_status = f"OK ({len(agy_models)} models)" if agy_ok else f"UNAVAILABLE ({agy_err})"
        print(f"agy list : {agy_status}")
    print("\nCLIs:")
    for name, info in clis.items():
        if info["found"]:
            print(f"  [OK]   {name:<9} {info['version']}  ({info['path']})")
        else:
            print(f"  [MISS] {name:<9} not found")

    print("\nGateway wiring:")
    for harness, info in report["wiring"].items():
        tag = "OK" if info.get("wired_to_magpie") else "WARN"
        print(f"  [{tag:<4}] {harness:<12} {info.get('base_url')}")
        if info.get("hint"):
            print(f"         -> {info['hint']}")

    print("\nRoles:")
    for rname, info in roles_report.items():
        persona_tag = "persona" if info.get("persona_file") else "no-persona"
        if "error" in info:
            print(f"  [ERR]  {rname:<20} ({info['execution']}, {persona_tag}) -> {info['error']}")
        else:
            tag = "FALLBACK" if info.get("fallback_used") else "OK"
            extra = f" (cli: {info['cli_model']})" if info.get("cli_model") and info["cli_model"] != info["resolved"] else ""
            print(f"  [{tag:<8}] {rname:<18} ({info['execution']:<8}, {persona_tag:<10}) -> {info['resolved']}{extra}")

    print("\nAntigravity plugins:")
    installed = report["antigravity_plugins"]["installed"]
    if not installed:
        print("  (none installed)")
    for item in installed:
        print(f"  - {item['dir']} (name={item['name']}, agents={item['agents']})")

    cons = report["consistency"]
    print("\nConsistency:")
    if cons["ok"]:
        print("  [OK]   repo agents, config roles, sync_roles.py, and Magpie library are aligned")
    else:
        for w in cons["warnings"]:
            print(f"  [WARN] {w}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
