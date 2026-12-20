# AI Gateway (LiteLLM + Gemini)

A local, OpenAI-compatible AI gateway built on [LiteLLM](https://docs.litellm.ai/),
plus an optional local web chat UI.

- **Gateway:** exposes the OpenAI-compatible API at `http://127.0.0.1:4000/v1`
  and protects it with a local master key.
- **Primary model:** `free-chat` -> `gemini/gemini-3.5-flash-lite`.
- **Free fallbacks:** `free-chat-backup` -> `gemini/gemini-3.1-flash-lite`, then
  `free-chat-local` -> `ollama_chat/qwen2.5:0.5b` (local Ollama, no API key or
  quota). If a Gemini model fails or `GEMINI_API_KEY` is not set, free-chat
  requests fall back to the local model.
- **Free-tier only by design:** every configured model must be on the
  free-tier allowlist checked by `scripts/validate_config.py`. The gateway never
  silently routes to a paid model, and this project does not enable billing.
- **Web UI:** a local FastAPI chat page with streaming replies, model picker,
  and health indicator. The gateway master key stays on the server. Without a
  real `GEMINI_API_KEY`, the UI defaults to the local Ollama model.

> Free-tier eligibility, quotas, and availability are controlled by Google and
> can change. The allowlist was checked against
> <https://ai.google.dev/gemini-api/docs/pricing> on 2026-12-19. Re-verify the
> pricing page before adding a model, and read Google's free-tier terms for your
> account/region before relying on it. Both aliases above are listed there as
> **Free of charge** for the Free Tier; you still need your own Gemini API key.
> If every free attempt fails (for example a `429` quota error), the gateway
> returns an error. It will not fall back to a paid model.

## Project layout

| Path | Purpose |
| --- | --- |
| `config.yaml` | LiteLLM proxy config: free-tier models, fallback, auth |
| `.env.example` | Template for the required secrets; copy to `.env` |
| `setup.ps1` | Creates `.venv` if needed, installs dependencies, creates `.env` template |
| `start.ps1` | Validates env/config/port, then runs the gateway in the foreground |
| `start-webui.ps1` | Runs the local web chat UI (loopback-only by default) |
| `stop.ps1` | Stops gateway and web UI processes started from this project's `.venv` (`-DryRun` lists them) |
| `test.ps1` | Unit tests, secret scan, fallback self-test, optional live integration test |
| `webui/` | FastAPI web UI (`app.py`) and static HTML/CSS/JS |
| `scripts/validate_config.py` | Config check: free-tier allowlist, fallback wiring, env vars, master key, BOM |
| `scripts/smoke_test.py` | Checks a running gateway: liveliness, auth, `/v1/models`, optional chat |
| `scripts/test_fallback.py` | Offline LiteLLM fallback check using a local mock upstream |
| `scripts/check_secrets.py` | Scans project files for accidental secrets and verifies `.env` is ignored |
| `scripts/common.ps1` | Shared PowerShell helpers (`.env` loading, UTF-8 stdio env vars) |
| `tests/` | Standard-library `unittest` suite (config, web UI, secret scan) |
| `requirements.txt` | Pinned Python dependencies |
| `LICENSE` | MIT license |
| `.venv/` | Local Python 3.12 virtual environment (git-ignored) |
| `config.yaml.bak`, `config.yaml.model-backup` | Old local backups pointing at `gemini-2.5-flash` (not loaded; git-ignored) |
| `backups/` | Local pre-change backups (git-ignored) |

## Prerequisites

- Windows with PowerShell 5.1+ (CurrentUser execution policy `RemoteSigned` is
  already set in this workspace)
- Python 3.12 with `venv` (the project `.venv` is already provisioned)
- A Google Gemini API key from <https://aistudio.google.com/apikey> that can
  use the Gemini API Free Tier. This is optional if you use the local Ollama
  fallback.
- Optional: [Ollama](https://ollama.com/download) for the local no-key fallback
  model. Install it and pull the model once:

  ```powershell
  ollama pull qwen2.5:0.5b
  ```

  The workspace already has Ollama running with `qwen2.5:0.5b` installed. If you
  skip this step and also do not set a Gemini key, chat requests will fail
  because there is no working free model.

## Setup

Run:

```powershell
.\setup.ps1
```

`setup.ps1` creates `.venv` if missing, verifies the Python imports and runs
`pip install -r requirements.txt` only if they are missing, and creates `.env`
from `.env.example` if `.env` does not exist (an existing `.env` is never
overwritten). It moves on to editing `.env`:

```powershell
notepad .env
```

Fill in:

- `LITELLM_MASTER_KEY` - any long random secret you invent; clients send it as
  `Authorization: Bearer <LITELLM_MASTER_KEY>`. For example:

  ```powershell
  .venv\Scripts\python.exe -c "import secrets; print('sk-' + secrets.token_urlsafe(24))"
  ```

- `GEMINI_API_KEY` - your Gemini API key (used upstream by LiteLLM). You can
  leave the template placeholder to run in local fallback mode: the gateway
  will still start, and `free-chat` requests fall back to `free-chat-local`
  (Ollama). Set a real key to actually call Gemini.

Do not reuse your Gemini key as the gateway master key. Never commit `.env`;
it is listed in `.gitignore`.

Manual equivalent (if you prefer not to use `setup.ps1`):

```powershell
Copy-Item .env.example .env
notepad .env
# Only if .venv is missing:
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Run

Start the gateway in one terminal:

```powershell
.\start.ps1
```

`start.ps1` loads `.env` (variables already set in your shell take precedence),
requires `LITELLM_MASTER_KEY`, refuses to start if the port is already in use,
validates `config.yaml`, and then runs the proxy in the foreground.

If `GEMINI_API_KEY` is missing or still the template placeholder, `start.ps1`
prints a warning and starts in local fallback mode: Gemini aliases fail over to
`free-chat-local` (Ollama). Config validation allows this only when every Gemini
alias has a direct fallback to a configured local model. Press `Ctrl+C` to stop.

Options: `.\start.ps1 -Port 4100 -BindHost 127.0.0.1 -SkipValidation`
(prefer keeping validation enabled; `-SkipValidation` exists only for
debugging).

In a second terminal, start the optional web UI:

```powershell
.\start-webui.ps1
```

Then open <http://127.0.0.1:8080>. The UI streams replies, lets you pick
`free-chat` (primary), `free-chat-backup` (Gemini free fallback), or
`free-chat-local` (local Ollama), shows gateway reachability, and never sends
`LITELLM_MASTER_KEY` to the browser. The key is read from `.env`/your
environment by the local UI server and attached to gateway requests
server-side. The default selection is `free-chat-local` when no real
`GEMINI_API_KEY` is configured, otherwise `free-chat`.

Web UI options: `.\start-webui.ps1 -Port 8090 -GatewayUrl http://127.0.0.1:4100`.
The UI has no login of its own, so `start-webui.ps1` refuses a non-loopback
`-BindHost` unless you pass `-AllowRemote`; only do that behind your own
authentication/reverse proxy.

## Test

Offline checks (no credentials, no API calls, no quota use):

```powershell
.\test.ps1
```

This runs:

1. `unittest` suite in `tests/` (43 tests) covering config validation and the
   free-tier allowlist, fallback validation, local-only mode, web UI
   proxying/streaming/errors against a fake upstream, and the secret scanner.
2. `scripts/check_secrets.py` over all project files git would see, plus a
   check that `.env` is ignored/untracked.
3. `scripts/test_fallback.py`, which starts LiteLLM against a local mock
   OpenAI-compatible upstream, makes the primary return HTTP 500, and verifies
   LiteLLM serves the response from the backup model.

Live gateway integration test (starts the real gateway on port 4100 with your
`.env`, then stops it):

```powershell
# Check health, auth enforcement, and /v1/models without calling Gemini:
.\test.ps1 -Integration -SkipChat

# Also make one chat completion through free-chat.
# Uses Gemini if GEMINI_API_KEY is real, otherwise falls back to local Ollama:
.\test.ps1 -Integration

# Different temporary port:
.\test.ps1 -Integration -SkipChat -Port 4105
```

You can also run the pieces directly against a gateway you started yourself:

```powershell
# Full smoke test, including a real Gemini chat completion
.venv\Scripts\python.exe .\scripts\smoke_test.py

# Connectivity/auth/models only (no upstream API call)
.venv\Scripts\python.exe .\scripts\smoke_test.py --skip-chat

# Config validation only
.venv\Scripts\python.exe .\scripts\validate_config.py
```

The real chat test uses `free-chat`: with a valid `GEMINI_API_KEY` it calls a
Gemini free-tier model (using free-tier quota); without one it exercises the
fallback to local Ollama `free-chat-local`. The gateway logs surface upstream
failures such as invalid keys or exhausted quota.

## Call the gateway

OpenAI-compatible clients use:

- **Base URL:** `http://127.0.0.1:4000/v1`
- **API key:** the value of `LITELLM_MASTER_KEY`
- **Model:** `free-chat` (automatic free fallback to `free-chat-backup`, then
  `free-chat-local`), `free-chat-backup`, or `free-chat-local` directly

PowerShell:

```powershell
$headers = @{
    Authorization = "Bearer $env:LITELLM_MASTER_KEY"   # or paste your master key
    "Content-Type" = "application/json"
}
$body = @{
    model = "free-chat"
    messages = @(@{ role = "user"; content = "Say hello." })
} | ConvertTo-Json -Depth 5

Invoke-RestMethod -Uri "http://127.0.0.1:4000/v1/chat/completions" `
    -Method Post -Headers $headers -Body $body
```

Python (OpenAI SDK):

```python
import os
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:4000/v1",
    api_key=os.environ["LITELLM_MASTER_KEY"],
)
response = client.chat.completions.create(
    model="free-chat",
    messages=[{"role": "user", "content": "Say hello."}],
)
print(response.choices[0].message.content)
```

Web UI server endpoints (useful for debugging):

| Endpoint | Purpose |
| --- | --- |
| `GET /` | Chat page |
| `GET /healthz` | UI + gateway reachability (`200` ok, `503` degraded/unreachable) |
| `GET /api/models` | Models from gateway `/v1/models` plus `default` |
| `POST /api/chat` | Streams SSE from gateway `/v1/chat/completions` using the server-side key |

## Configuration notes

- `free-chat` maps to `gemini/gemini-3.5-flash-lite`; `free-chat-backup` maps
  to `gemini/gemini-3.1-flash-lite`. Both read `GEMINI_API_KEY` from the
  environment via `os.environ/GEMINI_API_KEY`.
- `free-chat-local` maps to `ollama_chat/qwen2.5:0.5b` at
  `http://127.0.0.1:11434` and needs no API key or quota.
- Fallback is declared under `router_settings.fallbacks`:

  ```yaml
  router_settings:
    num_retries: 2
    timeout: 120
    fallbacks:
      - free-chat:
          - free-chat-backup
          - free-chat-local
      - free-chat-backup:
          - free-chat-local
  ```

  LiteLLM's proxy ignores `litellm_settings.fallbacks`/`model_fallbacks`, so the
  validator rejects those keys and requires fallback targets to be configured
  model aliases. Since every configured model must pass the free-tier allowlist,
  fallback targets are free-tier/local too. Each Gemini alias lists a local
  target directly because LiteLLM fallback lookup is not recursive.
- **Missing Gemini key:** `scripts/validate_config.py` normally rejects missing
  or placeholder environment values. It makes one exception for
  `GEMINI_API_KEY` when every configured Gemini alias has a direct fallback to a
  configured local Ollama model. Without that protection, local-only mode is
  rejected.
- **Free-tier allowlist:** `scripts/validate_config.py` only accepts Gemini
  models in `FREE_TIER_GEMINI_MODELS` (currently
  `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`, `gemini-2.5-flash-lite`,
  `gemini-3.8-flash`, `gemini-4-hydrogen`) and local `ollama`/`ollama_chat`
  models. Everything else fails validation. To add a model: verify on Google's
  pricing page that it has a free tier, add the alias to `config.yaml`, add the
  full `gemini/...` id to the allowlist, update any fallback, and run
  `.\test.ps1`.
- `litellm_settings.drop_params: true` lets clients send parameters Gemini does
  not support without causing a 400 error.
- `general_settings.master_key` is read from `os.environ/LITELLM_MASTER_KEY`.
  Never run the gateway without it; otherwise requests are unauthenticated.
- `general_settings.trusted_proxy_ranges: []` tells LiteLLM clients connect
  directly (no reverse proxy) and removes a startup warning.
- Keep `config.yaml` as **UTF-8 without BOM**. LiteLLM opens YAML using the
  Windows locale encoding, so a BOM hides `model_list` and it silently loads
  zero models. `scripts/validate_config.py` rejects BOM files.
- The PowerShell scripts set `PYTHONIOENCODING=utf-8` and `PYTHONUTF8=1` so
  LiteLLM's Unicode startup banner does not crash with `UnicodeEncodeError` on
  redirected/legacy code-page consoles.
- `.env` is git-ignored. Backups (`*.bak`, `*.model-backup`, `backups/`) are
  ignored too and are never loaded by the proxy.

## Stopping and troubleshooting

```powershell
.\stop.ps1           # stop gateway + web UI processes started from this project's .venv
.\stop.ps1 -DryRun   # list matching processes without stopping them
```

| Symptom | Cause / fix |
| --- | --- |
| `Port 4000 is already in use` or the gateway seems to run on a random port | LiteLLM's CLI silently falls back to a random port when `--port 4000` is busy, so repeated starts leave old instances behind. `start.ps1` blocks this. Run `.\stop.ps1` to clean up stale project instances, then `.\start.ps1`. |
| `Packaged UI ... is invalid or incomplete` at startup | Harmless warning: the optional LiteLLM Admin UI assets are not bundled; the API and this project's web UI work normally. |
| `401` from a client | Missing/wrong `Authorization: Bearer <LITELLM_MASTER_KEY>` header. |
| `/v1/chat/completions` fails with `API_KEY_INVALID`, `401`, or `403` | Check `GEMINI_API_KEY` in `.env` and that the key can access `gemini-3.5-flash-lite`. |
| `429` / quota errors on both Gemini aliases | Both free-tier models are rate-limited or out of quota. Requests fall back to local Ollama `free-chat-local` if available. By design the gateway will not fall back to a paid model; do not enable billing unless you intend to pay. |
| Web UI/chat works but answers slowly or logs Gemini auth errors | `GEMINI_API_KEY` is still a placeholder, so each `free-chat` request tries Gemini first and then falls back. Either set a real key in `.env`, restart, and reload, or choose `free-chat-local` in the model picker (it is the default without a real key). |
| `free-chat-local` fails / Ollama connection refused | Start Ollama and install the model: `ollama pull qwen2.5:0.5b`. Check `http://127.0.0.1:11434/api/tags`. |
| `[FAIL] ... not on the free-tier allowlist` | `config.yaml` uses a model not verified as free-tier. Restore a listed model or verify pricing and update `FREE_TIER_GEMINI_MODELS`. |
| `litellm_settings.fallbacks is ignored by the proxy` | Move fallback configuration to `router_settings.fallbacks`. |
| `model 'free-chat' is not listed` | Run `.venv\Scripts\python.exe .\scripts\validate_config.py`; make sure `config.yaml` has no BOM and you restarted the gateway after editing. |
| `Missing required environment variable(s): LITELLM_MASTER_KEY` | Copy `.env.example` to `.env` and fill in `LITELLM_MASTER_KEY` (or set it in your shell). `GEMINI_API_KEY` may stay as a placeholder if you use the local Ollama fallback. |
| Web UI says `Gateway unreachable` | Start the gateway with `.\start.ps1`; check <http://127.0.0.1:4000/health/liveliness>. Use `-GatewayUrl` if the gateway runs elsewhere. |
| Web UI reports `LITELLM_MASTER_KEY is not configured` | Fill `LITELLM_MASTER_KEY` in `.env` and restart `.\start-webui.ps1`. |
| `UnicodeEncodeError: 'charmap' codec ...` when launching LiteLLM manually | Set `$env:PYTHONUTF8 = "1"` and `$env:PYTHONIOENCODING = "utf-8"` first, or use `.\start.ps1`. |
| Secret scanner flags a key | Remove the value from the file, rotate the key, and keep real secrets only in `.env`. |

## Security notes

- Never commit `.env`, real API keys, or logs containing secrets.
  `scripts/check_secrets.py` scans tracked and untracked project files (the
  scanner output never echoes the matched secret).
- The web UI is a local convenience server: it has no user login and is bound
  to loopback by default. If you expose it, add authentication and HTTPS at a
  reverse proxy and use `-AllowRemote` deliberately.
- `config.yaml` references secrets only through `os.environ/...`; no keys are
  stored in the file.

## License

MIT - see [LICENSE](LICENSE).
