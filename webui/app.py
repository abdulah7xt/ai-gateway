#!/usr/bin/env python3
"""Local web chat UI that proxies to the LiteLLM gateway.

The gateway master key stays on the server; the browser only talks to this
local app. Bind to loopback (the default) unless you add your own auth/proxy.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Literal

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

WEBUI_DIR = Path(__file__).resolve().parent
STATIC_DIR = WEBUI_DIR / "static"
DEFAULT_GATEWAY = "http://127.0.0.1:4000"

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'self'; connect-src 'self'; img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self'; "
        "base-uri 'none'; form-action 'none'"
    ),
}


def normalize_gateway_url(url: str) -> str:
    normalized = (url or "").strip().rstrip("/")
    if normalized.endswith("/v1"):
        normalized = normalized[:-3]
    return normalized


PLACEHOLDER_MARKERS = ("replace-with", "change-me", "your-gemini")


def gemini_key_configured() -> bool:
    value = os.environ.get("GEMINI_API_KEY", "").strip()
    if not value:
        return False
    lowered = value.lower()
    return not any(marker in lowered for marker in PLACEHOLDER_MARKERS)


def pick_default_model(models: list[str]) -> str | None:
    # Without a real Gemini key, prefer the local Ollama model so the first
    # prompt answers immediately instead of waiting for a failed Gemini call.
    if not gemini_key_configured() and "free-chat-local" in models:
        return "free-chat-local"
    if "free-chat" in models:
        return "free-chat"
    return models[0] if models else None


def extract_error(raw: bytes | bytearray | str) -> str:
    text = (
        raw.decode("utf-8", errors="replace")
        if isinstance(raw, (bytes, bytearray))
        else str(raw)
    ).strip()
    try:
        data = json.loads(text)
    except Exception:
        return text[:1500] or "Unknown upstream error"

    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            message = err.get("message")
            if message:
                return str(message)
            return json.dumps(err)[:1500]
        if isinstance(err, str) and err:
            return err
        if data.get("detail"):
            return str(data["detail"])
    return text[:1500] or "Unknown upstream error"


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=100_000)


class ChatRequest(BaseModel):
    model: str = Field(default="free-chat", min_length=1, max_length=200)
    messages: list[ChatMessage] = Field(min_length=1, max_length=200)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1, le=8192)


def create_app(
    gateway_url: str | None = None,
    master_key: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    gateway = normalize_gateway_url(
        gateway_url or os.environ.get("GATEWAY_BASE_URL") or DEFAULT_GATEWAY
    )
    key = (
        master_key
        if master_key is not None
        else os.environ.get("LITELLM_MASTER_KEY", "")
    ).strip()

    app = FastAPI(title="AI Gateway Web UI", docs_url="/docs", redoc_url=None)
    app.state.gateway_url = gateway
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.middleware("http")
    async def add_security_headers(request, call_next):
        response = await call_next(request)
        for header, value in SECURITY_HEADERS.items():
            response.headers.setdefault(header, value)
        return response

    def make_client(timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=10.0),
            transport=transport,
        )

    def missing_key_response() -> JSONResponse:
        return JSONResponse(
            {
                "error": {
                    "message": (
                        "LITELLM_MASTER_KEY is not configured for the web UI server. "
                        "Set it in .env and restart start-webui.ps1."
                    )
                }
            },
            status_code=500,
        )

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"}
        )

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        try:
            async with make_client(5.0) as client:
                upstream = await client.get(f"{gateway}/health/liveliness")
        except httpx.HTTPError as exc:
            return JSONResponse(
                {"status": "unreachable", "gateway": gateway, "detail": str(exc)},
                status_code=503,
            )
        ok = upstream.status_code == 200
        return JSONResponse(
            {
                "status": "ok" if ok else "degraded",
                "gateway": gateway,
                "gateway_status": upstream.status_code,
            },
            status_code=200 if ok else 503,
        )

    @app.get("/api/models")
    async def models() -> JSONResponse:
        if not key:
            return missing_key_response()
        try:
            async with make_client(15.0) as client:
                upstream = await client.get(
                    f"{gateway}/v1/models",
                    headers={"Authorization": f"Bearer {key}"},
                )
        except httpx.HTTPError as exc:
            return JSONResponse(
                {
                    "error": {
                        "message": f"Could not reach the gateway at {gateway}: {exc}"
                    }
                },
                status_code=502,
            )
        if upstream.status_code != 200:
            return JSONResponse(
                {"error": {"message": extract_error(upstream.content)}},
                status_code=upstream.status_code,
            )
        try:
            data = upstream.json()
        except ValueError:
            return JSONResponse(
                {"error": {"message": "Gateway /v1/models returned invalid JSON."}},
                status_code=502,
            )

        items = data.get("data") if isinstance(data, dict) else None
        ids = [
            item["id"]
            for item in (items or [])
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        ]
        default = pick_default_model(ids)
        return JSONResponse({"models": ids, "default": default})

    @app.post("/api/chat")
    async def chat(payload: ChatRequest):
        if not key:
            return missing_key_response()

        body: dict[str, Any] = {
            "model": payload.model,
            "messages": [m.model_dump() for m in payload.messages],
            "stream": True,
        }
        if payload.temperature is not None:
            body["temperature"] = payload.temperature
        if payload.max_tokens is not None:
            body["max_tokens"] = payload.max_tokens

        client = make_client(120.0)
        try:
            request = client.build_request(
                "POST",
                f"{gateway}/v1/chat/completions",
                json=body,
                headers={
                    "Authorization": f"Bearer {key}",
                    "Accept": "text/event-stream",
                },
            )
            upstream = await client.send(request, stream=True)
        except httpx.HTTPError as exc:
            await client.aclose()
            return JSONResponse(
                {
                    "error": {
                        "message": f"Could not reach the gateway at {gateway}: {exc}"
                    }
                },
                status_code=502,
            )

        if upstream.status_code != 200:
            raw = await upstream.aread()
            await upstream.aclose()
            await client.aclose()
            status = upstream.status_code
            if status < 400 or status > 599:
                status = 502
            return JSONResponse(
                {
                    "error": {"message": extract_error(raw)},
                    "upstream_status": upstream.status_code,
                },
                status_code=status,
            )

        async def relay():
            try:
                async for chunk in upstream.aiter_raw():
                    yield chunk
            except httpx.HTTPError as exc:
                event = json.dumps(
                    {"error": {"message": f"Upstream stream interrupted: {exc}"}}
                )
                yield f"data: {event}\n\n".encode("utf-8")
                yield b"data: [DONE]\n\n"
            finally:
                await upstream.aclose()
                await client.aclose()

        return StreamingResponse(
            relay(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    return app


app = create_app()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: %(default)s)")
    parser.add_argument("--port", type=int, default=8080, help="Port (default: %(default)s)")
    parser.add_argument(
        "--gateway",
        default=os.environ.get("GATEWAY_BASE_URL", DEFAULT_GATEWAY),
        help="Gateway base URL (default: %(default)s)",
    )
    args = parser.parse_args()

    if not os.environ.get("LITELLM_MASTER_KEY", "").strip():
        print(
            "ERROR: LITELLM_MASTER_KEY is not set. Add it to .env or your shell environment.",
            file=sys.stderr,
        )
        return 1

    gateway = normalize_gateway_url(args.gateway)
    app_instance = create_app(gateway_url=gateway)
    print(f"AI Gateway Web UI: http://{args.host}:{args.port}  ->  gateway {gateway}")
    uvicorn.run(app_instance, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
