"""Unit tests for the local FastAPI web UI (fake upstream, no network/API key)."""

from __future__ import annotations

import json
import os
import unittest
from typing import Any, Callable
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from webui.app import create_app, extract_error, normalize_gateway_url

TEST_KEY = "test-master-key"
GATEWAY = "http://gateway.test"
CHAT_PAYLOAD = {
    "model": "free-chat",
    "messages": [{"role": "user", "content": "Hello"}],
}


class ChunkStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk

    async def aclose(self) -> None:
        return None


class FakeUpstream(httpx.AsyncBaseTransport):
    """Records requests and delegates responses to a test-provided handler."""

    def __init__(
        self, handler: Callable[[httpx.Request, bytes], httpx.Response]
    ) -> None:
        self.handler = handler
        self.requests: list[dict[str, Any]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        self.requests.append(
            {
                "method": request.method,
                "url": str(request.url),
                "headers": request.headers,
                "body": body,
            }
        )
        return self.handler(request, body)


def make_client(
    handler: Callable[[httpx.Request, bytes], httpx.Response],
    *,
    key: str = TEST_KEY,
    gateway_url: str = GATEWAY,
) -> tuple[TestClient, FakeUpstream]:
    upstream = FakeUpstream(handler)
    app = create_app(gateway_url=gateway_url, master_key=key, transport=upstream)
    return TestClient(app), upstream


class HelperTests(unittest.TestCase):
    def test_normalize_gateway_url(self) -> None:
        self.assertEqual(normalize_gateway_url("http://127.0.0.1:4000/"), "http://127.0.0.1:4000")
        self.assertEqual(normalize_gateway_url("http://127.0.0.1:4000/v1"), "http://127.0.0.1:4000")
        self.assertEqual(normalize_gateway_url("http://127.0.0.1:4000/v1/"), "http://127.0.0.1:4000")
        self.assertEqual(normalize_gateway_url("  http://host:4100  "), "http://host:4100")

    def test_extract_error_variants(self) -> None:
        self.assertEqual(
            extract_error(b'{"error": {"message": "bad key"}}'), "bad key"
        )
        self.assertEqual(extract_error(b'{"error": "plain"}'), "plain")
        self.assertEqual(extract_error(b'{"detail": "not found"}'), "not found")
        self.assertEqual(extract_error(b"upstream exploded"), "upstream exploded")
        self.assertEqual(extract_error(b""), "Unknown upstream error")
        # Non-JSON bodies are passed through, truncated.
        self.assertEqual(len(extract_error(b"x" * 5000)), 1500)


class WebUiTests(unittest.TestCase):
    def test_index_is_served_with_security_headers(self) -> None:
        client, _ = make_client(
            lambda request, body: httpx.Response(200, json={"data": []})
        )
        response = client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.headers["content-type"])
        self.assertIn("AI Gateway", response.text)
        self.assertNotIn(TEST_KEY, response.text)
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertIn("default-src 'self'", response.headers["content-security-policy"])
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")

        static = client.get("/static/app.js")
        self.assertEqual(static.status_code, 200)
        self.assertIn("javascript", static.headers["content-type"])
        self.assertEqual(static.headers["x-content-type-options"], "nosniff")

    def test_healthz_ok(self) -> None:
        client, upstream = make_client(
            lambda request, body: httpx.Response(
                200, json={"status": "alive", "litellm_version": "test"}
            )
        )
        response = client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"status": "ok", "gateway": GATEWAY, "gateway_status": 200},
        )
        self.assertEqual(len(upstream.requests), 1)
        self.assertEqual(
            upstream.requests[0]["url"], f"{GATEWAY}/health/liveliness"
        )
        self.assertNotIn("authorization", upstream.requests[0]["headers"])

    def test_healthz_degraded_and_unreachable(self) -> None:
        client, _ = make_client(
            lambda request, body: httpx.Response(503, json={"detail": "starting"})
        )
        response = client.get("/healthz")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["status"], "degraded")

        def boom(request: httpx.Request, body: bytes) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        client, _ = make_client(boom)
        response = client.get("/healthz")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["status"], "unreachable")

    def test_missing_master_key_is_reported_and_never_called(self) -> None:
        client, upstream = make_client(
            lambda request, body: httpx.Response(200, json={"data": []}),
            key="   ",
        )
        for method, path, payload in (
            ("GET", "/api/models", None),
            ("POST", "/api/chat", CHAT_PAYLOAD),
        ):
            with self.subTest(path=path):
                response = client.request(method, path, json=payload)
                self.assertEqual(response.status_code, 500)
                self.assertIn("LITELLM_MASTER_KEY", response.json()["error"]["message"])
        self.assertEqual(upstream.requests, [])

    def test_models_proxied_with_server_side_key(self) -> None:
        def handler(request: httpx.Request, body: bytes) -> httpx.Response:
            if request.url.path != "/v1/models":
                return httpx.Response(404, json={"error": {"message": "wrong path"}})
            if request.headers.get("authorization") != f"Bearer {TEST_KEY}":
                return httpx.Response(401, json={"error": {"message": "unauthorized"}})
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "free-chat"},
                        {"id": "free-chat-backup"},
                    ]
                },
            )

        client, upstream = make_client(handler)
        response = client.get("/api/models")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"models": ["free-chat", "free-chat-backup"], "default": "free-chat"},
        )
        self.assertEqual(len(upstream.requests), 1)
        self.assertEqual(upstream.requests[0]["method"], "GET")

    def test_models_defaults_to_local_without_gemini_key(self) -> None:
        def handler(request: httpx.Request, body: bytes) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "free-chat"},
                        {"id": "free-chat-backup"},
                        {"id": "free-chat-local"},
                    ]
                },
            )

        with patch.dict(
            os.environ, {"GEMINI_API_KEY": "replace-with-your-gemini-api-key"}
        ):
            client, _ = make_client(handler)
            self.assertEqual(
                client.get("/api/models").json(),
                {
                    "models": ["free-chat", "free-chat-backup", "free-chat-local"],
                    "default": "free-chat-local",
                },
            )

    def test_models_defaults_to_primary_with_gemini_key(self) -> None:
        def handler(request: httpx.Request, body: bytes) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "free-chat"},
                        {"id": "free-chat-backup"},
                        {"id": "free-chat-local"},
                    ]
                },
            )

        with patch.dict(os.environ, {"GEMINI_API_KEY": "real-test-key"}):
            client, _ = make_client(handler)
            self.assertEqual(
                client.get("/api/models").json()["default"], "free-chat"
            )

    def test_models_default_without_primary(self) -> None:
        client, _ = make_client(
            lambda request, body: httpx.Response(
                200, json={"data": [{"id": "other-one"}]}
            )
        )
        self.assertEqual(
            client.get("/api/models").json(),
            {"models": ["other-one"], "default": "other-one"},
        )

    def test_models_upstream_error_and_unreachable(self) -> None:
        client, _ = make_client(
            lambda request, body: httpx.Response(
                401, json={"error": {"message": "Authentication Error"}}
            )
        )
        response = client.get("/api/models")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"]["message"], "Authentication Error")

        def boom(request: httpx.Request, body: bytes) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        client, _ = make_client(boom)
        response = client.get("/api/models")
        self.assertEqual(response.status_code, 502)
        self.assertIn("Could not reach the gateway", response.json()["error"]["message"])

    def test_models_invalid_json(self) -> None:
        client, _ = make_client(lambda request, body: httpx.Response(200, content=b"not-json"))
        response = client.get("/api/models")
        self.assertEqual(response.status_code, 502)
        self.assertIn("invalid JSON", response.json()["error"]["message"])

    def test_chat_streams_sse_and_forwards_fields(self) -> None:
        chunks = [
            b'data: {"id":"1","model":"free-chat","choices":[{"delta":{"content":"Hel"}}]}\n\n',
            b'data: {"id":"1","model":"free-chat-backup","choices":[{"delta":{"content":"lo"}}]}\n\n',
            b"data: [DONE]\n\n",
        ]

        def handler(request: httpx.Request, body: bytes) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=ChunkStream(chunks),
            )

        client, upstream = make_client(handler)
        response = client.post(
            "/api/chat",
            json={
                "model": "free-chat",
                "messages": [
                    {"role": "system", "content": "Be brief."},
                    {"role": "user", "content": "Hello"},
                ],
                "temperature": 0.2,
                "max_tokens": 128,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
        self.assertEqual(response.headers["cache-control"], "no-cache")
        self.assertEqual(response.content, b"".join(chunks))

        self.assertEqual(len(upstream.requests), 1)
        sent = upstream.requests[0]
        self.assertEqual(sent["method"], "POST")
        self.assertEqual(sent["url"], f"{GATEWAY}/v1/chat/completions")
        self.assertEqual(sent["headers"].get("authorization"), f"Bearer {TEST_KEY}")
        body = json.loads(sent["body"].decode("utf-8"))
        self.assertEqual(body["model"], "free-chat")
        self.assertEqual(body["stream"], True)
        self.assertEqual(body["temperature"], 0.2)
        self.assertEqual(body["max_tokens"], 128)
        self.assertEqual(
            body["messages"],
            [
                {"role": "system", "content": "Be brief."},
                {"role": "user", "content": "Hello"},
            ],
        )

    def test_chat_defaults_and_omits_unset_options(self) -> None:
        client, upstream = make_client(
            lambda request, body: httpx.Response(
                200,
                stream=ChunkStream([b"data: [DONE]\n\n"]),
            )
        )
        response = client.post(
            "/api/chat", json={"messages": [{"role": "user", "content": "Hi"}]}
        )
        self.assertEqual(response.status_code, 200)
        body = json.loads(upstream.requests[0]["body"].decode("utf-8"))
        self.assertEqual(body["model"], "free-chat")
        self.assertNotIn("temperature", body)
        self.assertNotIn("max_tokens", body)

    def test_chat_upstream_error_is_passed_through(self) -> None:
        client, _ = make_client(
            lambda request, body: httpx.Response(
                429,
                json={
                    "error": {
                        "message": "Rate limit exceeded",
                        "type": "rate_limit_error",
                    }
                },
            )
        )
        response = client.post("/api/chat", json=CHAT_PAYLOAD)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["error"]["message"], "Rate limit exceeded")
        self.assertEqual(response.json()["upstream_status"], 429)

    def test_chat_upstream_nonstandard_status_is_mapped_to_502(self) -> None:
        client, _ = make_client(
            lambda request, body: httpx.Response(302, content=b"redirect")
        )
        response = client.post("/api/chat", json=CHAT_PAYLOAD)
        self.assertEqual(response.status_code, 502)

    def test_chat_unreachable(self) -> None:
        def boom(request: httpx.Request, body: bytes) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        client, _ = make_client(boom)
        response = client.post("/api/chat", json=CHAT_PAYLOAD)
        self.assertEqual(response.status_code, 502)
        self.assertIn("Could not reach the gateway", response.json()["error"]["message"])

    def test_chat_input_validation(self) -> None:
        client, upstream = make_client(
            lambda request, body: httpx.Response(200, content=b"")
        )
        invalid_payloads = [
            {"model": "free-chat", "messages": []},
            {"model": "free-chat", "messages": [{"role": "tool", "content": "x"}]},
            {"model": "free-chat", "messages": [{"role": "user", "content": ""}]},
            {"model": "free-chat", "messages": [{"role": "user"}]},
            {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 9000},
            {"messages": [{"role": "user", "content": "hi"}], "temperature": 3},
            {"messages": [{"role": "user", "content": "hi"}], "model": ""},
        ]
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                response = client.post("/api/chat", json=payload)
                self.assertEqual(response.status_code, 422)
        self.assertEqual(upstream.requests, [])

    def test_gateway_url_v1_suffix_is_normalized(self) -> None:
        client, upstream = make_client(
            lambda request, body: httpx.Response(200, json={"data": []}),
            gateway_url=f"{GATEWAY}/v1/",
        )
        response = client.get("/api/models")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(upstream.requests[0]["url"], f"{GATEWAY}/v1/models")


if __name__ == "__main__":
    unittest.main()
