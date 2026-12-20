#!/usr/bin/env python3
"""Smoke-test a running AI Gateway (liveliness, auth, model list, optional chat)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - dotenv ships with litellm
    load_dotenv = None


def http_request(opener, method, url, *, api_key=None, payload=None, timeout=30.0):
    headers = {"Accept": "application/json"}
    data = None

    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        return exc.code, body


def extract_error(raw):
    try:
        data = json.loads(raw)
    except Exception:
        return raw.strip()[:500]

    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err)
        if isinstance(err, str):
            return err
        if data.get("detail"):
            return str(data["detail"])
    return raw.strip()[:500]


def main() -> int:
    if load_dotenv is not None:
        load_dotenv(str(ROOT / ".env"), override=False)

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url",
        default=os.environ.get("GATEWAY_BASE_URL", "http://127.0.0.1:4000"),
        help="Gateway base URL (default: %(default)s)",
    )
    parser.add_argument(
        "--api-key",
        default=None,
        help="Client key (default: LITELLM_MASTER_KEY from environment or .env)",
    )
    parser.add_argument("--model", default="free-chat", help="Model alias (default: %(default)s)")
    parser.add_argument("--timeout", type=float, default=120.0, help="Chat request timeout in seconds")
    parser.add_argument(
        "--skip-chat",
        action="store_true",
        help="Skip the live chat completion check (tests gateway/auth/models only)",
    )
    args = parser.parse_args()

    base = args.base_url.rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]

    api_key = args.api_key or os.environ.get("LITELLM_MASTER_KEY", "")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    failures = 0
    skipped = 0

    def passed(message):
        print(f"[PASS] {message}")

    def failed(message, detail=None):
        nonlocal failures
        failures += 1
        print(f"[FAIL] {message}")
        if detail:
            for line in str(detail).strip().splitlines():
                print(f"       {line}")

    def skip(message):
        nonlocal skipped
        skipped += 1
        print(f"[SKIP] {message}")

    print(f"Gateway smoke test: {base} (model: {args.model})")
    print("-" * 60)

    # 1. Liveliness (unauthenticated by design)
    try:
        status, raw = http_request(
            opener, "GET", f"{base}/health/liveliness", timeout=min(args.timeout, 15.0)
        )
        if status == 200:
            passed(f"liveliness endpoint responded: {raw.strip()}")
        else:
            failed(f"liveliness endpoint returned HTTP {status}", extract_error(raw))
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        failed(
            f"could not reach {base}",
            f"{reason}\nIs the gateway running? Start it with: .\\start.ps1",
        )
        print("-" * 60)
        print(f"Smoke test ABORTED: {failures} failure(s).")
        return 1

    # 2. Authentication must be enforced
    try:
        status, raw = http_request(
            opener, "GET", f"{base}/v1/models", timeout=min(args.timeout, 15.0)
        )
        if status in (401, 403):
            passed(f"unauthenticated /v1/models rejected with HTTP {status}")
        elif status == 200:
            failed("unauthenticated /v1/models succeeded; LITELLM_MASTER_KEY is not enforced")
        else:
            failed(f"unauthenticated /v1/models returned unexpected HTTP {status}", extract_error(raw))
    except (urllib.error.URLError, OSError) as exc:
        failed("unauthenticated /v1/models request failed", getattr(exc, "reason", exc))

    # 3. Authenticated model list
    if not api_key:
        failed("LITELLM_MASTER_KEY is not set; cannot test authenticated endpoints")
        print("-" * 60)
        print(f"Smoke test FAILED: {failures} failure(s), {skipped} skipped.")
        return 1

    try:
        status, raw = http_request(
            opener,
            "GET",
            f"{base}/v1/models",
            api_key=api_key,
            timeout=min(args.timeout, 15.0),
        )
        if status != 200:
            failed(f"GET /v1/models returned HTTP {status}", extract_error(raw))
        else:
            data = json.loads(raw)
            ids = [
                str(item.get("id"))
                for item in (data.get("data") or [])
                if isinstance(item, dict)
            ]
            if args.model in ids:
                passed(f"model '{args.model}' is available (models: {', '.join(ids)})")
            else:
                failed(
                    f"model '{args.model}' is not listed by /v1/models",
                    f"available: {', '.join(ids) or '(none)'}",
                )
    except (ValueError, TypeError) as exc:
        failed("GET /v1/models returned invalid JSON", exc)
    except (urllib.error.URLError, OSError) as exc:
        failed("GET /v1/models request failed", getattr(exc, "reason", exc))

    # 4. Live chat completion through the upstream provider
    if args.skip_chat:
        skip("chat completion check (--skip-chat)")
    else:
        payload = {
            "model": args.model,
            "messages": [{"role": "user", "content": "Reply with exactly: GATEWAY WORKS"}],
            "max_tokens": 512,
            "temperature": 0,
        }
        try:
            status, raw = http_request(
                opener,
                "POST",
                f"{base}/v1/chat/completions",
                api_key=api_key,
                payload=payload,
                timeout=args.timeout,
            )
            if status != 200:
                detail = extract_error(raw)
                lowered = raw.lower()
                if any(
                    token in lowered
                    for token in (
                        "api_key_invalid",
                        "api key not valid",
                        "invalid api key",
                        "unauthenticated",
                        "permission_denied",
                        "unauthorized",
                    )
                ):
                    detail += (
                        "\nCheck GEMINI_API_KEY in .env, that the key can access "
                        "gemini-3.5-flash-lite, and that the local Ollama fallback "
                        "(free-chat-local) is running if no Gemini key is configured."
                    )
                failed(f"POST /v1/chat/completions returned HTTP {status}", detail)
            else:
                data = json.loads(raw)
                choices = data.get("choices") or []
                content = ""
                if choices and isinstance(choices[0], dict):
                    message = choices[0].get("message") or {}
                    content = str(message.get("content") or "").strip()
                if content:
                    passed(f"chat completion via '{args.model}': {content!r}")
                else:
                    failed("chat completion returned no message content", raw[:500])
        except (ValueError, TypeError) as exc:
            failed("POST /v1/chat/completions returned invalid JSON", exc)
        except (urllib.error.URLError, OSError) as exc:
            failed("POST /v1/chat/completions request failed", getattr(exc, "reason", exc))

    print("-" * 60)
    if failures:
        print(f"Smoke test FAILED: {failures} failure(s), {skipped} skipped.")
        return 1
    print(f"Smoke test PASSED ({skipped} skipped).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
