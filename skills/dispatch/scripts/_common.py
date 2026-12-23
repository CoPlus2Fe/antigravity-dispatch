#!/usr/bin/env python3
"""Shared config, CLI discovery, and Magpie gateway helpers for dispatch."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SKILL_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]
AGENTS_DIR = REPO_ROOT / "agents"
_FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n.*?\r?\n---\s*(?:\r?\n|\Z)", re.DOTALL)


def load_role_persona(role: str | None) -> tuple[str | None, Path | None]:
    """Load markdown body (without YAML frontmatter) from agents/<role>.md if present."""
    if not role or not re.fullmatch(r"[A-Za-z0-9_.-]+", role):
        return None, None
    path = AGENTS_DIR / f"{role}.md"
    if not path.is_file():
        return None, None
    raw = path.read_text(encoding="utf-8")
    body = _FRONTMATTER_RE.sub("", raw, count=1).strip()
    return (body or None), path


def load_config(explicit_path: Path | None = None) -> tuple[dict[str, Any], Path]:
    if explicit_path is not None:
        cfg_path = explicit_path.expanduser().resolve()
        return json.loads(cfg_path.read_text(encoding="utf-8")), cfg_path

    env_path = os.environ.get("DISPATCH_CONFIG")
    if env_path:
        cfg_path = Path(env_path).expanduser().resolve()
        return json.loads(cfg_path.read_text(encoding="utf-8")), cfg_path

    local_cfg = SKILL_ROOT / "config.local.json"
    if local_cfg.exists():
        return json.loads(local_cfg.read_text(encoding="utf-8")), local_cfg

    example_cfg = SKILL_ROOT / "config.example.json"
    return json.loads(example_cfg.read_text(encoding="utf-8")), example_cfg


def find_cli(config: dict[str, Any], provider: str) -> str | None:
    env_override = os.environ.get(f"DISPATCH_{provider.upper()}_BIN")
    if env_override:
        p = Path(env_override).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)

    cli_cfg = (config.get("cli") or {}).get(provider) or {}
    configured = cli_cfg.get("bin", "auto")
    if configured and configured != "auto":
        p = Path(configured).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)

    found = shutil.which(provider)
    if found:
        return found

    for candidate in cli_cfg.get("search_paths") or []:
        p = Path(candidate).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def fetch_gateway_models(config: dict[str, Any]) -> tuple[bool, list[str], str | None]:
    gw = config.get("gateway") or {}
    if not gw.get("enabled", True):
        return False, [], "gateway disabled in config"

    base_url = str(gw.get("base_url", "http://127.0.0.1:3425")).rstrip("/")
    models_path = str(gw.get("models_path", "/v1/models"))
    timeout = float(gw.get("timeout_seconds", 3))
    url = f"{base_url}{models_path}"

    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False, [], f"HTTP {resp.status} from {url}"
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return False, [], f"gateway unreachable ({url}): {exc}"

    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return False, [], f"unexpected models response shape from {url}"

    ids = [item["id"] for item in data if isinstance(item, dict) and isinstance(item.get("id"), str)]
    return True, ids, None


def _match_in_gateway(candidate: str, available: set[str]) -> str | None:
    if candidate in available:
        return candidate
    if candidate.startswith("magpie/"):
        stripped = candidate[len("magpie/"):]
        if stripped in available:
            return stripped
    return None


def fetch_agy_models(config: dict[str, Any]) -> tuple[bool, list[str], str | None]:
    """Query `agy models` so agy model IDs (including :effort suffixes) are validated accurately."""
    agy_bin = find_cli(config, "agy")
    if not agy_bin:
        return False, [], "agy CLI not found"
    try:
        proc = subprocess.run(
            [agy_bin, "models"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, [], f"agy models failed: {exc}"
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "").strip().splitlines()
        return False, [], msg[-1] if msg else f"agy models exited {proc.returncode}"
    ids: list[str] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line or line.startswith("Fetching "):
            continue
        model_id = line.split("\t", 1)[0].split()[0].strip()
        if "/" in model_id or ":" in model_id:
            ids.append(model_id)
    return True, ids, None


def _match_agy_model(candidate: str, available: set[str], effort: str | None = None) -> str | None:
    if candidate in available:
        return candidate
    if effort and f"{candidate}:{effort}" in available:
        return f"{candidate}:{effort}"
    for suffix in ("high", "medium", "low", "xhigh", "max"):
        if f"{candidate}:{suffix}" in available:
            return f"{candidate}:{suffix}"
    return None


def resolve_model(
    config: dict[str, Any],
    *,
    role: str | None,
    provider: str,
    explicit_model: str | None,
    gateway_models: list[str] | None,
    skip_gateway_check: bool = False,
    agy_models: list[str] | None = None,
    effort: str | None = None,
) -> dict[str, Any]:
    if explicit_model:
        candidates = [explicit_model]
        source = "explicit"
    elif role and role in (config.get("roles") or {}):
        rcfg = config["roles"][role]
        candidates = [rcfg["preferred"], *(rcfg.get("fallbacks") or [])]
        source = f"role:{role}"
    else:
        pcfg = (config.get("provider_defaults") or {}).get(provider) or {}
        pref = pcfg.get("preferred")
        candidates = ([pref] if pref else []) + list(pcfg.get("fallbacks") or [])
        source = f"provider:{provider}"

    candidates = [c for c in candidates if c]
    if not candidates:
        raise ValueError(f"No model configured for source={source}")

    preferred = candidates[0]
    if provider == "agy" and agy_models:
        avail_set = set(agy_models)
        for idx, cand in enumerate(candidates):
            matched = _match_agy_model(cand, avail_set, effort=effort)
            if matched is not None:
                return {
                    "source": source,
                    "requested": preferred,
                    "resolved": matched,
                    "fallback_used": idx > 0,
                    "gateway_checked": True,
                    "reason": "matched preferred (agy)" if idx == 0 else f"preferred '{preferred}' unavailable in agy; fell back to '{matched}'",
                }
        if explicit_model:
            tail = explicit_model.split("/")[-1].split(":")[0].lower()
            near = [m for m in agy_models if tail in m.lower()][:6]
            hint = f" Similar available: {', '.join(near)}" if near else ""
            raise ValueError(f"Requested agy model '{explicit_model}' not found.{hint}")
        raise ValueError(f"None of the configured agy models for {source} are available: {candidates}")

    if skip_gateway_check or gateway_models is None:
        return {
            "source": source,
            "requested": preferred,
            "resolved": preferred,
            "fallback_used": False,
            "gateway_checked": False,
            "reason": "gateway check skipped",
        }

    avail_set = set(gateway_models)
    for idx, cand in enumerate(candidates):
        matched = _match_in_gateway(cand, avail_set)
        if matched is not None:
            return {
                "source": source,
                "requested": preferred,
                "resolved": matched,
                "fallback_used": idx > 0,
                "gateway_checked": True,
                "reason": "matched preferred" if idx == 0 else f"preferred '{preferred}' unavailable; fell back to '{matched}'",
            }

    if explicit_model:
        tail = explicit_model.split("/")[-1].lower()
        near = [m for m in gateway_models if tail in m.lower()][:6]
        hint = f" Similar available: {', '.join(near)}" if near else ""
        raise ValueError(f"Requested model '{explicit_model}' not found in Magpie gateway.{hint}")

    raise ValueError(
        f"None of the configured models for {source} are available in Magpie gateway: {candidates}"
    )


def format_cli_model(config: dict[str, Any], provider: str, model_id: str) -> str:
    if provider == "opencode":
        gw_enabled = (config.get("gateway") or {}).get("enabled", True)
        prefix = ((config.get("cli") or {}).get("opencode") or {}).get("model_prefix", "")
        if gw_enabled and prefix and not model_id.startswith(prefix):
            return f"{prefix}{model_id}"
    return model_id
