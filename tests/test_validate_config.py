"""Unit tests for scripts/validate_config.py (offline; no API calls)."""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "validate_config.py"

spec = importlib.util.spec_from_file_location("validate_config", SCRIPT)
validate_config = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(validate_config)

VALID_ENV = {
    "GEMINI_API_KEY": "test-gemini-key",
    "LITELLM_MASTER_KEY": "test-master-key",
}


def base_config() -> dict:
    """A minimal config shaped like the real project config."""
    return {
        "model_list": [
            {
                "model_name": "free-chat",
                "litellm_params": {
                    "model": "gemini/gemini-3.5-flash-lite",
                    "api_key": "os.environ/GEMINI_API_KEY",
                },
                "model_info": {"mode": "chat"},
            },
            {
                "model_name": "free-chat-backup",
                "litellm_params": {
                    "model": "gemini/gemini-3.1-flash-lite",
                    "api_key": "os.environ/GEMINI_API_KEY",
                },
                "model_info": {"mode": "chat"},
            },
        ],
        "litellm_settings": {"drop_params": True},
        "router_settings": {
            "fallbacks": [{"free-chat": ["free-chat-backup"]}],
        },
        "general_settings": {
            "master_key": "os.environ/LITELLM_MASTER_KEY",
            "trusted_proxy_ranges": [],
        },
    }


def local_fallback_config() -> dict:
    """Base config plus local Ollama fallback for every Gemini alias."""
    config = base_config()
    config["model_list"].append(
        {
            "model_name": "free-chat-local",
            "litellm_params": {
                "model": "ollama_chat/qwen2.5:0.5b",
                "api_base": "http://127.0.0.1:11434",
            },
            "model_info": {"mode": "chat"},
        }
    )
    config["router_settings"]["fallbacks"] = [
        {"free-chat": ["free-chat-backup", "free-chat-local"]},
        {"free-chat-backup": ["free-chat-local"]},
    ]
    return config


class ConfigValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def write_config(
        self,
        config: dict,
        *,
        bom: bool = False,
        name: str = "config.yaml",
    ) -> Path:
        path = self.tmp / name
        text = yaml.safe_dump(config, sort_keys=False, allow_unicode=True)
        data = text.encode("utf-8")
        if bom:
            data = b"\xef\xbb\xbf" + data
        path.write_bytes(data)
        return path

    def test_project_config_is_valid_and_free_tier_only(self) -> None:
        path = ROOT / "config.yaml"
        self.assertFalse(path.read_bytes().startswith(b"\xef\xbb\xbf"), "config has BOM")

        errors, summaries, env_refs = validate_config.check_config(path, env=VALID_ENV)
        self.assertEqual(errors, [])
        self.assertEqual(env_refs, {"GEMINI_API_KEY", "LITELLM_MASTER_KEY"})
        joined = "\n".join(summaries)
        self.assertIn("free-chat -> gemini/gemini-3.5-flash-lite", joined)
        self.assertIn("free-tier: yes", joined)
        self.assertIn("free-chat-backup -> gemini/gemini-3.1-flash-lite", joined)
        self.assertIn("free-chat-local -> ollama_chat/qwen2.5:0.5b", joined)
        self.assertNotIn("free-tier: NO", joined)

        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        self.assertEqual(
            config["router_settings"]["fallbacks"],
            [
                {"free-chat": ["free-chat-backup", "free-chat-local"]},
                {"free-chat-backup": ["free-chat-local"]},
            ],
        )
        self.assertEqual(config["litellm_settings"]["drop_params"], True)
        self.assertNotIn("fallbacks", config["litellm_settings"])

    def test_project_config_allows_local_only_mode(self) -> None:
        path = ROOT / "config.yaml"
        errors, _, _ = validate_config.check_config(
            path,
            env={
                "GEMINI_API_KEY": "replace-with-your-gemini-api-key",
                "LITELLM_MASTER_KEY": "test-master-key",
            },
        )
        self.assertEqual(errors, [])
        errors, _, _ = validate_config.check_config(
            path, env={"LITELLM_MASTER_KEY": "test-master-key"}
        )
        self.assertEqual(errors, [])

    def test_valid_base_config_passes(self) -> None:
        errors, summaries, _ = validate_config.check_config(
            self.write_config(base_config()), env=VALID_ENV
        )
        self.assertEqual(errors, [])
        self.assertEqual(len(summaries), 2)

    def test_every_allowlisted_model_is_accepted(self) -> None:
        for model in sorted(validate_config.FREE_TIER_GEMINI_MODELS):
            with self.subTest(model=model):
                config = base_config()
                config["model_list"] = [
                    {
                        "model_name": "candidate",
                        "litellm_params": {
                            "model": model,
                            "api_key": "os.environ/GEMINI_API_KEY",
                        },
                    }
                ]
                config["router_settings"] = {}
                errors, _, _ = validate_config.check_config(
                    self.write_config(config, name="candidate.yaml"), env=VALID_ENV
                )
                self.assertEqual(errors, [])

    def test_local_ollama_model_is_accepted(self) -> None:
        config = base_config()
        config["model_list"] = [
            {
                "model_name": "local",
                "litellm_params": {
                    "model": "ollama/llama3.2",
                    "api_base": "http://127.0.0.1:11434",
                },
            }
        ]
        config["router_settings"] = {}
        errors, _, _ = validate_config.check_config(
            self.write_config(config), env=VALID_ENV
        )
        self.assertEqual(errors, [])

    def test_paid_or_unknown_models_are_rejected(self) -> None:
        for model in (
            "gemini/gemini-2.5-pro",
            "gemini/gemini-3.5-flash",
            "gemini/gemini-4-carbon",
            "openai/gpt-4o",
        ):
            with self.subTest(model=model):
                config = base_config()
                config["model_list"][1]["litellm_params"]["model"] = model
                errors, summaries, _ = validate_config.check_config(
                    self.write_config(config), env=VALID_ENV
                )
                self.assertTrue(
                    any("not on the free-tier allowlist" in err for err in errors),
                    errors,
                )
                self.assertTrue(any("free-tier: NO" in line for line in summaries))

    def test_bom_is_rejected(self) -> None:
        errors, _, _ = validate_config.check_config(
            self.write_config(base_config(), bom=True), env=VALID_ENV
        )
        self.assertEqual(len(errors), 1)
        self.assertIn("BOM", errors[0])

    def test_missing_env_vars_are_reported(self) -> None:
        errors, _, env_refs = validate_config.check_config(
            self.write_config(base_config()), env={}
        )
        self.assertEqual(env_refs, {"GEMINI_API_KEY", "LITELLM_MASTER_KEY"})
        text = "\n".join(errors)
        self.assertIn("GEMINI_API_KEY", text)
        self.assertIn("LITELLM_MASTER_KEY", text)
        self.assertEqual(len(errors), 2)

    def test_placeholder_env_values_are_rejected(self) -> None:
        errors, _, _ = validate_config.check_config(
            self.write_config(base_config()),
            env={
                "GEMINI_API_KEY": "replace-with-your-gemini-api-key",
                "LITELLM_MASTER_KEY": "sk-" + "replace-with-a-long-random-secret",
            },
        )
        self.assertEqual(len(errors), 2)
        for err in errors:
            self.assertIn("placeholder", err)

    def test_missing_gemini_key_allowed_with_local_fallback(self) -> None:
        errors, summaries, env_refs = validate_config.check_config(
            self.write_config(local_fallback_config()),
            env={"LITELLM_MASTER_KEY": "test-master-key"},
        )
        self.assertEqual(errors, [])
        self.assertIn("GEMINI_API_KEY", env_refs)
        self.assertTrue(
            any("free-chat-local -> ollama_chat/qwen2.5:0.5b" in line for line in summaries)
        )

    def test_placeholder_gemini_key_allowed_with_local_fallback(self) -> None:
        errors, _, _ = validate_config.check_config(
            self.write_config(local_fallback_config()),
            env={
                "GEMINI_API_KEY": "replace-with-your-gemini-api-key",
                "LITELLM_MASTER_KEY": "test-master-key",
            },
        )
        self.assertEqual(errors, [])

    def test_missing_gemini_key_rejected_without_local_fallback(self) -> None:
        config = base_config()
        errors, _, _ = validate_config.check_config(
            self.write_config(config), env={"LITELLM_MASTER_KEY": "test-master-key"}
        )
        self.assertTrue(
            any("GEMINI_API_KEY" in err and "not set" in err for err in errors), errors
        )

    def test_missing_gemini_key_rejected_when_alias_lacks_local_fallback(self) -> None:
        config = local_fallback_config()
        # free-chat-backup is a Gemini alias with no direct local fallback.
        config["router_settings"]["fallbacks"] = [
            {"free-chat": ["free-chat-backup", "free-chat-local"]}
        ]
        errors, _, _ = validate_config.check_config(
            self.write_config(config), env={"LITELLM_MASTER_KEY": "test-master-key"}
        )
        self.assertTrue(
            any("GEMINI_API_KEY" in err and "not set" in err for err in errors), errors
        )

    def test_fallbacks_in_litellm_settings_are_rejected(self) -> None:
        for key in ("fallbacks", "model_fallbacks"):
            with self.subTest(key=key):
                config = base_config()
                config["litellm_settings"][key] = [
                    {"free-chat": ["free-chat-backup"]}
                ]
                errors, _, _ = validate_config.check_config(
                    self.write_config(config), env=VALID_ENV
                )
                self.assertTrue(
                    any("ignored by the proxy" in err for err in errors), errors
                )

    def test_router_fallback_validation(self) -> None:
        cases = {
            "unknown target": ([{"free-chat": ["missing-alias"]}], "not a configured model_name"),
            "unknown source": ([{"missing-alias": ["free-chat-backup"]}], "source 'missing-alias'"),
            "self fallback": ([{"free-chat": ["free-chat"]}], "must differ"),
            "not a list": ("free-chat", "must be a list"),
            "empty target list": ([{"free-chat": []}], "non-empty list"),
            "empty entry": ([{}], "non-empty mapping"),
            "non-string target": ([{"free-chat": [123]}], "model_name string"),
        }
        for label, (fallbacks, expected) in cases.items():
            with self.subTest(case=label):
                config = base_config()
                config["router_settings"]["fallbacks"] = fallbacks
                errors, _, _ = validate_config.check_config(
                    self.write_config(config), env=VALID_ENV
                )
                self.assertTrue(any(expected in err for err in errors), errors)

    def test_master_key_is_required(self) -> None:
        config = base_config()
        del config["general_settings"]["master_key"]
        errors, _, _ = validate_config.check_config(
            self.write_config(config), env=VALID_ENV
        )
        self.assertTrue(any("master_key" in err for err in errors), errors)

    def test_model_list_entry_errors(self) -> None:
        config = base_config()
        config["model_list"].append(dict(config["model_list"][0]))
        config["model_list"].append("not-a-mapping")
        config["model_list"].append({"model_name": "no-params"})
        errors, _, _ = validate_config.check_config(
            self.write_config(config), env=VALID_ENV
        )
        text = "\n".join(errors)
        self.assertIn("Duplicate model_name: free-chat", text)
        self.assertIn("must be a mapping", text)
        self.assertIn("is missing litellm_params.model", text)

    def test_empty_or_malformed_configs(self) -> None:
        empty = self.tmp / "empty.yaml"
        empty.write_text("model_list: []\n", encoding="utf-8")
        errors, _, _ = validate_config.check_config(empty, env=VALID_ENV)
        self.assertTrue(any("missing or empty" in err for err in errors), errors)

        malformed = self.tmp / "malformed.yaml"
        malformed.write_text("model_list: [\n", encoding="utf-8")
        errors, _, _ = validate_config.check_config(malformed, env=VALID_ENV)
        self.assertTrue(any("Could not parse" in err for err in errors), errors)

        list_root = self.tmp / "list.yaml"
        list_root.write_text("- one\n- two\n", encoding="utf-8")
        errors, _, _ = validate_config.check_config(list_root, env=VALID_ENV)
        self.assertTrue(any("mapping" in err for err in errors), errors)

        missing = self.tmp / "does-not-exist.yaml"
        errors, _, _ = validate_config.check_config(missing, env=VALID_ENV)
        self.assertTrue(any("not found" in err for err in errors), errors)


if __name__ == "__main__":
    unittest.main()
