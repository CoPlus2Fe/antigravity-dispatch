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
    fetch_gateway_models,
    find_cli,
    format_cli_model,
    load_config,
    resolve_model,
)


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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    config, cfg_path = load_config(args.config)
    gw_base = str((config.get("gateway") or {}).get("base_url", "http://127.0.0.1:3425"))

    clis = {}
    for name in ("codex", "claude", "opencode"):
        path = find_cli(config, name)
        clis[name] = {
            "found": path is not None,
            "path": path,
            "version": cli_version(path) if path else None,
        }

    gw_ok, gw_models, gw_err = fetch_gateway_models(config)
    roles_report: dict[str, Any] = {}
    for role_name, rcfg in (config.get("roles") or {}).items():
        exec_target = rcfg.get("execution", "native")
        provider_hint = exec_target if exec_target in ("codex", "claude", "opencode") else "opencode"
        try:
            res = resolve_model(
                config,
                role=role_name,
                provider=provider_hint,
                explicit_model=None,
                gateway_models=gw_models if gw_ok else None,
                skip_gateway_check=not gw_ok,
            )
            res["execution"] = exec_target
            if exec_target in ("codex", "claude", "opencode"):
                res["cli_model"] = format_cli_model(config, exec_target, res["resolved"])
            roles_report[role_name] = res
        except ValueError as exc:
            roles_report[role_name] = {"execution": exec_target, "error": str(exc)}

    report = {
        "config_file": str(cfg_path),
        "research_cache_dir": str(Path(config.get("research_cache_dir", "~/.cache/dispatch/research")).expanduser()),
        "gateway": {
            "base_url": gw_base,
            "ok": gw_ok,
            "model_count": len(gw_models),
            "error": gw_err,
        },
        "clis": clis,
        "wiring": inspect_harness_wiring(gw_base),
        "roles": roles_report,
        "antigravity_plugins": inspect_plugin(),
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print(f"Config   : {report['config_file']}")
    print(f"CacheDir : {report['research_cache_dir']}")
    gw_status = f"OK ({len(gw_models)} models)" if gw_ok else f"UNAVAILABLE ({gw_err})"
    print(f"Magpie   : {gw_base} -> {gw_status}")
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
        if "error" in info:
            print(f"  [ERR]  {rname:<20} ({info['execution']}) -> {info['error']}")
        else:
            tag = "FALLBACK" if info.get("fallback_used") else "OK"
            extra = f" (cli: {info['cli_model']})" if info.get("cli_model") and info["cli_model"] != info["resolved"] else ""
            print(f"  [{tag:<8}] {rname:<18} ({info['execution']:<8}) -> {info['resolved']}{extra}")

    print("\nAntigravity plugins:")
    installed = report["antigravity_plugins"]["installed"]
    if not installed:
        print("  (none installed)")
    for item in installed:
        print(f"  - {item['dir']} (name={item['name']}, agents={item['agents']})")

    return 0


if __name__ == "__main__":
    sys.exit(main())
