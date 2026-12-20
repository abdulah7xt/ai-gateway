#!/usr/bin/env python3
"""Integration check: LiteLLM falls back to the backup model on upstream failure.

Uses a local mock OpenAI-compatible upstream and a temporary LiteLLM config, so
it requires no API key and spends no quota. It verifies that the installed
LiteLLM version honors `router_settings.fallbacks` in a config like this project's.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LITELLM = ROOT / ".venv" / "Scripts" / "litellm.exe"
if not LITELLM.is_file():
    LITELLM = ROOT / ".venv" / "bin" / "litellm"
MASTER_KEY = "sk-fb-test-key"


class UpstreamHandler(BaseHTTPRequestHandler):
    calls: list[tuple[str, str]] = []

    def log_message(self, format, *args):  # noqa: A002 - silence test server logs
        return

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler API
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw or b"{}")
        except Exception:
            data = {}
        UpstreamHandler.calls.append((self.path, str(data.get("model"))))

        if self.path.startswith("/primary/"):
            self._json(
                500,
                {
                    "error": {
                        "message": "simulated primary failure",
                        "type": "server_error",
                    }
                },
            )
            return

        if self.path.startswith("/backup/"):
            self._json(
                200,
                {
                    "id": "chatcmpl-fallback-test",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": "test-backup",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "fallback works",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 1,
                        "completion_tokens": 2,
                        "total_tokens": 3,
                    },
                },
            )
            return

        self._json(404, {"error": {"message": f"unexpected path {self.path}"}})


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def http_request(method: str, url: str, *, payload=None, api_key=None, timeout=15.0):
    headers = {"Accept": "application/json"}
    data = None
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                check=False,
            )
        else:
            proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


def main() -> int:
    if not LITELLM.is_file():
        print(f"[FAIL] LiteLLM executable not found: {LITELLM}", file=sys.stderr)
        return 1

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    upstream_url = f"http://127.0.0.1:{upstream.server_address[1]}"

    proxy_port = free_port()
    config_path = Path(tempfile.gettempdir()) / f"ai-gateway-fallback-{os.getpid()}.yaml"
    log_path = Path(tempfile.gettempdir()) / f"ai-gateway-fallback-{os.getpid()}.log"
    config_text = f"""model_list:
  - model_name: test-primary
    litellm_params:
      model: openai/test-primary
      api_base: {upstream_url}/primary/v1
      api_key: dummy-key
  - model_name: test-backup
    litellm_params:
      model: openai/test-backup
      api_base: {upstream_url}/backup/v1
      api_key: dummy-key

litellm_settings:
  drop_params: true

router_settings:
  num_retries: 0
  fallbacks:
    - test-primary:
        - test-backup

general_settings:
  master_key: {MASTER_KEY}
"""
    # UTF-8 without BOM (LiteLLM on Windows breaks on BOM-prefixed YAML).
    config_path.write_text(config_text, encoding="utf-8", newline="\n")
    UpstreamHandler.calls.clear()
    proc: subprocess.Popen | None = None
    log_file = None
    try:
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        log_file = open(log_path, "wb")
        proc = subprocess.Popen(
            [
                str(LITELLM),
                "--config",
                str(config_path),
                "--host",
                "127.0.0.1",
                "--port",
                str(proxy_port),
            ],
            cwd=str(ROOT),
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )

        ready = False
        for _ in range(80):
            time.sleep(0.5)
            if proc.poll() is not None:
                break
            try:
                status, body = http_request(
                    "GET",
                    f"http://127.0.0.1:{proxy_port}/health/liveliness",
                    timeout=2.0,
                )
                if status == 200 and "alive" in body.lower():
                    ready = True
                    break
            except (urllib.error.URLError, OSError):
                continue

        if not ready:
            print("[FAIL] LiteLLM proxy did not become healthy for fallback test.", file=sys.stderr)
            tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]
            for line in tail:
                print(f"       {line}", file=sys.stderr)
            return 1

        payload = {
            "model": "test-primary",
            "messages": [{"role": "user", "content": "hello"}],
            "max_tokens": 32,
        }
        status, raw = http_request(
            "POST",
            f"http://127.0.0.1:{proxy_port}/v1/chat/completions",
            payload=payload,
            api_key=MASTER_KEY,
            timeout=30.0,
        )
        if status != 200:
            print(
                f"[FAIL] Fallback request returned HTTP {status}: {raw[:1000]}",
                file=sys.stderr,
            )
            tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]
            for line in tail:
                print(f"       {line}", file=sys.stderr)
            return 1

        try:
            data = json.loads(raw)
            content = data["choices"][0]["message"]["content"]
        except Exception as exc:
            print(f"[FAIL] Unexpected fallback response: {exc}: {raw[:1000]}", file=sys.stderr)
            return 1
        if content.strip() != "fallback works":
            print(f"[FAIL] Unexpected fallback content: {content!r}", file=sys.stderr)
            return 1

        paths = [path for path, _model in UpstreamHandler.calls]
        primary_hit = any(path.startswith("/primary/") for path in paths)
        backup_hit = any(path.startswith("/backup/") for path in paths)
        if not (primary_hit and backup_hit):
            print(
                f"[FAIL] Expected both primary and backup calls, got: {paths}",
                file=sys.stderr,
            )
            return 1

        print(
            "[OK] Fallback works: primary returned 500, LiteLLM served "
            f"{content.strip()!r} from backup. Upstream calls: {paths}"
        )
        return 0
    finally:
        if proc is not None:
            kill_tree(proc)
        if log_file is not None:
            log_file.close()
        upstream.shutdown()
        upstream.server_close()
        for path in (config_path, log_path):
            try:
                path.unlink()
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main())
