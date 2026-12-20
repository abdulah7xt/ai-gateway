#!/usr/bin/env python3
"""Validate the LiteLLM gateway config and enforce the free-tier model allowlist."""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config.yaml"
ENV_REF = re.compile(r"^os\.environ/([A-Za-z_][A-Za-z0-9_]*)$")
PLACEHOLDER_MARKERS = ("replace-with", "change-me", "your-gemini", "your-master")

# Gemini models with a documented Free Tier ("Free of charge") at
# https://ai.google.dev/gemini-api/docs/pricing (checked 2026-12-19).
# Keeping an explicit allowlist means the gateway cannot be configured with a
# paid-only model by accident. Only add a model here after verifying that
# Google lists a free tier for it.
FREE_TIER_GEMINI_MODELS = frozenset(
    {
        "gemini/gemini-3.5-flash-lite",
        "gemini/gemini-3.1-flash-lite",
        "gemini/gemini-2.5-flash-lite",
        "gemini/gemini-3.8-flash",
        "gemini/gemini-4-hydrogen",
    }
)

# Local inference has no API billing.
FREE_TIER_PROVIDERS = frozenset({"ollama", "ollama_chat"})


def is_free_model(model: str, provider: str) -> bool:
    if provider in FREE_TIER_PROVIDERS:
        return True
    return provider == "gemini" and model in FREE_TIER_GEMINI_MODELS


def check_config(
    path: Path, env: Mapping[str, str] | None = None
) -> tuple[list[str], list[str], set[str]]:
    """Return (errors, model_summaries, env_references)."""
    errors: list[str] = []
    models_summary: list[str] = []
    env_refs: set[str] = set()

    path = path.resolve()
    if not path.is_file():
        return [f"Config file not found: {path}"], models_summary, env_refs

    raw = path.read_bytes()

    # LiteLLM opens YAML with the locale encoding on Windows. A UTF-8 BOM makes
    # the top-level "model_list" key unreadable, so LiteLLM silently loads 0
    # models. Reject BOM-prefixed files explicitly.
    if raw.startswith(b"\xef\xbb\xbf"):
        return [
            f"{path} starts with a UTF-8 BOM. LiteLLM cannot read BOM-prefixed "
            "config files on Windows and silently loads 0 models. Re-save it as "
            "UTF-8 without BOM."
        ], models_summary, env_refs

    try:
        config = yaml.safe_load(raw.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        return [f"Could not parse {path}: {exc}"], models_summary, env_refs

    if not isinstance(config, dict):
        return ["Config root must be a YAML mapping."], models_summary, env_refs

    model_list = config.get("model_list")
    if not isinstance(model_list, list) or not model_list:
        return ["model_list is missing or empty."], models_summary, env_refs

    try:
        from litellm import get_llm_provider
    except Exception as exc:  # pragma: no cover - depends on broken venv
        return [
            f"Could not import litellm; is .venv installed? ({exc})"
        ], models_summary, env_refs

    seen_names: set[str] = set()
    model_providers: dict[str, str] = {}

    for index, entry in enumerate(model_list):
        if not isinstance(entry, dict):
            errors.append(f"model_list[{index}] must be a mapping.")
            continue

        name = entry.get("model_name")
        if not isinstance(name, str) or not name.strip():
            errors.append(f"model_list[{index}] is missing model_name.")
            continue
        if name in seen_names:
            errors.append(f"Duplicate model_name: {name}")
            continue
        seen_names.add(name)

        params = entry.get("litellm_params")
        model = params.get("model") if isinstance(params, dict) else None
        if not isinstance(model, str) or not model.strip():
            errors.append(f"Model '{name}' is missing litellm_params.model.")
            continue
        model = model.strip()

        try:
            _, provider, _, _ = get_llm_provider(model)
        except Exception as exc:
            errors.append(
                f"Model '{name}' has invalid litellm_params.model '{model}': {exc}"
            )
            continue

        model_providers[name] = provider
        free_ok = is_free_model(model, provider)
        if not free_ok:
            errors.append(
                f"Model '{name}' uses '{model}', which is not on the free-tier "
                "allowlist. Refusing to configure a potentially paid model; only "
                "add model ids verified as free-tier in FREE_TIER_GEMINI_MODELS."
            )

        models_summary.append(
            f"{name} -> {model} (provider: {provider}, free-tier: {'yes' if free_ok else 'NO'})"
        )

    # Fallbacks must be declared in router_settings (the proxy ignores
    # litellm_settings.fallbacks/model_fallbacks) and must reference configured
    # aliases. Since every configured model passed the free-tier allowlist,
    # fallback targets are free-tier too.
    litellm_settings = config.get("litellm_settings")
    if isinstance(litellm_settings, dict):
        for ignored_key in ("fallbacks", "model_fallbacks"):
            if ignored_key in litellm_settings:
                errors.append(
                    f"litellm_settings.{ignored_key} is ignored by the proxy; "
                    "configure fallbacks under router_settings.fallbacks."
                )

    router_settings = config.get("router_settings")
    fallbacks = (
        router_settings.get("fallbacks")
        if isinstance(router_settings, dict)
        else None
    )
    fallback_map: dict[str, list[str]] = {}
    if fallbacks is not None:
        if not isinstance(fallbacks, list):
            errors.append(
                "router_settings.fallbacks must be a list of {source: [targets]} mappings."
            )
        else:
            for index, entry in enumerate(fallbacks):
                if not isinstance(entry, dict) or not entry:
                    errors.append(
                        f"router_settings.fallbacks[{index}] must be a non-empty mapping."
                    )
                    continue
                for source, targets in entry.items():
                    valid_source = isinstance(source, str) and source in seen_names
                    if not valid_source:
                        errors.append(
                            f"router_settings.fallbacks[{index}] source '{source}' "
                            "is not a configured model_name."
                        )
                    if not isinstance(targets, list) or not targets:
                        errors.append(
                            f"router_settings.fallbacks[{index}] for '{source}' must "
                            "be a non-empty list of model_name targets."
                        )
                        continue
                    for target in targets:
                        if not isinstance(target, str):
                            errors.append(
                                f"router_settings.fallbacks[{index}] target for "
                                f"'{source}' must be a model_name string."
                            )
                        elif target not in seen_names:
                            errors.append(
                                f"router_settings.fallbacks[{index}] target '{target}' "
                                "is not a configured model_name."
                            )
                        elif target == source:
                            errors.append(
                                f"router_settings.fallbacks[{index}] target '{target}' "
                                "must differ from its source."
                            )
                        elif valid_source:
                            fallback_map.setdefault(source, []).append(target)

    general = config.get("general_settings")
    if not isinstance(general, dict) or not general.get("master_key"):
        errors.append(
            "general_settings.master_key is not configured; clients could call "
            "the gateway without authentication."
        )

    # Collect every "os.environ/VAR_NAME" reference in the config and verify
    # that the variable is present and not still the .env.example placeholder.
    def walk(node: object) -> None:
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        elif isinstance(node, str):
            match = ENV_REF.match(node.strip())
            if match:
                env_refs.add(match.group(1))

    walk(config)

    # The local Ollama fallback needs no API key or quota. When GEMINI_API_KEY
    # is missing or still the template placeholder, allow startup only if
    # every Gemini alias has a direct fallback to a configured local model, so
    # requests cannot fail into an unconfigured/paid route.
    local_aliases = {
        name
        for name, provider in model_providers.items()
        if provider in FREE_TIER_PROVIDERS
    }
    gemini_aliases = {
        name for name, provider in model_providers.items() if provider == "gemini"
    }

    def gemini_has_local_fallback() -> bool:
        if not local_aliases or not gemini_aliases:
            return False
        return all(
            any(target in local_aliases for target in fallback_map.get(alias, []))
            for alias in gemini_aliases
        )

    env_source: Mapping[str, str] = os.environ if env is None else env
    for var in sorted(env_refs):
        value = env_source.get(var, "")
        missing = not isinstance(value, str) or not value.strip()
        placeholder = isinstance(value, str) and any(
            marker in value.lower() for marker in PLACEHOLDER_MARKERS
        )
        if (
            var == "GEMINI_API_KEY"
            and (missing or placeholder)
            and gemini_has_local_fallback()
        ):
            continue
        if missing:
            errors.append(
                f"Environment variable {var} is referenced by the config but is not set."
            )
        elif placeholder:
            errors.append(
                f"Environment variable {var} still contains a placeholder value from "
                ".env.example; set a real value."
            )

    return errors, models_summary, env_refs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="Path to config.yaml")
    args = parser.parse_args()

    errors, models_summary, env_refs = check_config(args.config)
    if errors:
        for err in errors:
            print(f"[FAIL] {err}", file=sys.stderr)
        print(f"Config check failed with {len(errors)} error(s).", file=sys.stderr)
        return 1

    print(f"[OK] Config file: {args.config.resolve()}")
    for line in models_summary:
        print(f"  model: {line}")
    print(f"  env references checked: {', '.join(sorted(env_refs)) or 'none'}")
    gemini_value = os.environ.get("GEMINI_API_KEY", "").strip()
    if "GEMINI_API_KEY" in env_refs and (
        not gemini_value
        or any(marker in gemini_value.lower() for marker in PLACEHOLDER_MARKERS)
    ):
        print(
            "  note: GEMINI_API_KEY is not configured; Gemini aliases can only be "
            "used through their local Ollama fallback."
        )
    print(f"Config OK ({len(models_summary)} model(s)).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
