# OpenRouter Pipe

[![Build](https://github.com/sena-labs/Open-WebUI-Pipe-OpenRouter/actions/workflows/tests.yml/badge.svg)](https://github.com/sena-labs/Open-WebUI-Pipe-OpenRouter/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/sena-labs/Open-WebUI-Pipe-OpenRouter?label=release)](https://github.com/sena-labs/Open-WebUI-Pipe-OpenRouter/releases/latest)
[![Python](https://img.shields.io/badge/Python-%E2%89%A53.10-blue)](https://www.python.org/)
[![CodeQL](https://github.com/sena-labs/Open-WebUI-Pipe-OpenRouter/actions/workflows/codeql.yml/badge.svg)](https://github.com/sena-labs/Open-WebUI-Pipe-OpenRouter/actions/workflows/codeql.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Browse the **full OpenRouter catalog** directly inside Open WebUI. Compatible chat, TTS,
audio, image, video and transcription models support provider routing, reasoning tokens,
streaming, fallbacks and native media rendering. Embedding, reranking and decision models
are listed for discovery but cannot be invoked as chat models. Batch-priced catalog
entries are also discovery-only in this chat integration.

## Table of Contents

- [Showcase](#showcase)
- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
  - [From Open WebUI Community](#from-open-webui-community)
  - [Manual install](#manual-install)
  - [From source](#from-source)
- [Usage](#usage)
  - [Common valve combinations](#common-valve-combinations)
  - [Reasoning tokens](#reasoning-tokens)
  - [Citations](#citations)
- [Configuration](#configuration)
  - [Core](#core)
  - [Reasoning](#reasoning)
  - [Display & Filtering](#display--filtering)
  - [Provider Routing](#provider-routing)
  - [Media Generation](#media-generation)
  - [Advanced](#advanced)
  - [Network](#network)
  - [Cost Display](#cost-display)
  - [Per-user settings (UserValves)](#per-user-settings-uservalves)
  - [API key encryption at rest](#api-key-encryption-at-rest)
  - [Tool calling (native function calling)](#tool-calling-native-function-calling)
- [Architecture](#architecture)
- [Development](#development)
- [Contributing](#contributing)
- [Troubleshooting](#troubleshooting)
- [FAQ](#faq)
- [License](#license)

---

## Showcase

Supported image, speech, audio and video outputs render **natively inside the Open WebUI chat**.

### 🖼️ Image generation

Image-output models (`gemini-image`, `flux`, …) return images that are uploaded to Open WebUI storage and embedded inline. Models served only by `/images` (Recraft, FLUX, …) work too, including SVG output and editing of attached images.

![Image generation rendered inline in Open WebUI](docs/img/feature-image-generation.png)

### 🔊 Text-to-speech

TTS / speech models (for example `hexgrad/kokoro-82m` and `deepgram/aura-2`) route through `/audio/speech`. Text is cleaned and returned as a native `<audio>` player. Availability is checked against the current catalog.

![Text-to-speech rendered as a native audio player in Open WebUI](docs/img/feature-tts-audio.png)

### 🎬 Video generation

Catalog models advertising video output route through `/videos` with polling, then re-host the result and embed it as a native `<video>` player. Attach images to animate them; see [media inputs](#video-inputs) for audio and video.

![Video generation rendered as a native video player in Open WebUI](docs/img/feature-video-generation.png)

## Features

- **Manifold pipe** — exposes the full OpenRouter catalog (chat, TTS, audio, image, video, embeddings) as native Open WebUI models in the model selector. Configurable via `OUTPUT_MODALITIES` and `MODEL_CATEGORY`.
- **Image generation** — chat-capable image-output models return `data:` URLs that are uploaded to OWUI storage and embedded inline as `![Generated image](/api/v1/files/.../content)`. Models that list only `/images` use that endpoint, with the images attached to the latest message as references.
- **Transcription** — speech-to-text models transcribe the audio attached to the message through `/audio/transcriptions` (up to 25 MB; only files owned by the requesting user are read).
- **Video generation** — available video-output models route to asynchronous `/videos`, with configurable polling and timeout. Same-request retries briefly recover a known job rather than resubmit it. Attached images become first/last frames or references; audio and video are sent as references.
- **Audio generation** — `google/lyria-3-*-preview` (music) and `openai/gpt-audio*` (speech, auto pcm16 → WAV wrap for streaming) inject the required `modalities=["text","audio"]` + `audio={format,voice}` payload automatically, capture the base64 chunks, decode, upload, and embed as inline `<audio controls>`.
- **SSRF-guarded media downloads** — polling URLs and signed download URLs are restricted to `openrouter.ai`; downloads are byte-capped (100 MiB video / 50 MiB audio) and MIME-whitelisted post-fetch.
- **Web search plugin** — attach OpenRouter's `web` plugin to any model with domain allow/deny lists, custom search prompt, and result-count limits.
- **Variant routing** — surface chat routing variants `:nitro`/`:floor`/`:exacto` (and deprecated `:online`), including combinations. Catalog variants such as `:free` use their own existing catalog entry and metadata; unavailable variants are never fabricated.
- **Service tier hint** — forward `flex` (cheaper/slower) or `priority` (faster) tiers to compatible providers.
- **Generation auditability** — optional generation ID footer maps each response to OpenRouter's `/generation?id=` activity API.
- **Cached-input savings** — surface cached vs. non-cached prompt tokens in the cost footer (Anthropic prompt caching, OpenAI implicit caching, Gemini context caching).
- **Deprecation visibility** — models with an `expiration_date` are tagged with ⚠ in the selector (or hidden via `HIDE_DEPRECATED_MODELS`).
- **Provider routing** — sort by `price`, `throughput`, or `latency`; prefer or exclude specific providers; enforce `require_parameters`.
- **Reasoning tokens** — `<think>` blocks streamed in real time with configurable effort (`low`, `medium`, `high`).
- **Streaming** — full SSE streaming with mid-stream error handling and automatic `<think>` closure on error.
- **Model fallbacks** — automatic failover to one or more backup models via `FALLBACK_MODELS`.
- **Middle-out compression** — fits long prompts within context windows (`transforms: ["middle-out"]`).
- **Cache control** — Anthropic-style `cache_control` injection on the longest message chunk.
- **Citations** — `[n]` references from web-search-enabled models are converted to markdown links.
- **Provider icons** — registry, hardcoded brand icons, aliases, optional domain favicons and deterministic letter-tile (PNG) fallback. Sync preserves workspace metadata, model state, routing and access grants; CDN icons require exact provenance before being replaced.
- **ZDR (Zero Data Retention)** — filter the catalog to ZDR-capable models (`ZDR_MODELS_ONLY`) and/or enforce ZDR per request (`ZDR_ENFORCE`).
- **Tool-calling filter** — show all / only / exclude tool-capable models (`TOOL_CALLING_FILTER`).
- **Provider preferences** — `PROVIDER_ONLY` allowlist, `PROVIDER_QUANTIZATIONS`, `PROVIDER_ALLOW_FALLBACKS`, and `PROVIDER_MAX_PRICE_PROMPT/COMPLETION` price caps.
- **Free-tier filter** — `FREE_MODEL_FILTER` shows all / only / excludes free-tier models (`:free` suffix or `0/0` pricing).
- **Retry logic** — bounded backoff on connect timeouts and HTTP 429/5xx, honouring `Retry-After`. Ambiguous read timeouts/connection loss and permanent preparation errors are never automatically resubmitted.
- **Cost transparency** — `SHOW_COST_INFO` appends token usage + cost in USD, including every native-tool round. TTS chunks use actual generation billing when available; incomplete accounting is identified explicitly.
- **Pre-flight validation** — admin keys are checked on authenticated `/key`, separately from public model discovery. Catalog access also works for installations using only personal keys.
- **Scoped TTS cache** — identical speech requests reuse a file only within the same user, chat, endpoint and API-key context. Entries expire after five minutes; deleted files are regenerated.
- **Non-blocking media transport** — speech synthesis and video submit, polling and download run in worker threads rather than blocking Open WebUI's event loop.
- **Protocol-safe native tools** — signed/encrypted reasoning and assistant content survive tool rounds; server tools coexist with OWUI client functions. Synchronous functions execute off the event loop.
- **Media privacy enforcement** — speech forwards supported data policy/options; video is rejected before submission when strict ZDR or deny-data policy cannot be satisfied.
- **Concurrent TTS deduplication** — identical owner/chat/credential requests share one synthesis, including when a consumer disconnects. Changing policy invalidates cached results.

## Requirements

- **[Open WebUI](https://docs.openwebui.com/)** ≥ **0.11.4** running locally or in Docker.
- **[OpenRouter API key](https://openrouter.ai/keys)** — free account, key starts with `sk-or-`.
- **Python** ≥ 3.10 (managed by Open WebUI; no separate install needed for the pipe).

CI tests Python 3.10–3.14, plus real function creation/update, valve schemas,
DB metadata preservation, the actual tool wrapper and media file persistence on
Open WebUI `v0.11.4-slim` and `main-slim`. Releases below 0.11.4 are unsupported.
Image models use `/chat/completions` when they list it, otherwise `/images`.

## Installation

### From Open WebUI Community

Search for **"OpenRouter Pipe"** on [openwebui.com](https://openwebui.com) and install it directly
from the community hub — no copy-paste required.

### Manual install

1. Copy the full content of [`openrouter_pipe.py`](openrouter_pipe.py).
2. In Open WebUI, navigate to **Admin Panel → Functions**.
3. Click **+ Add Function** (or **Import**).
4. Paste the code and save.
5. **Enable** the function using the toggle.
6. Click the **⚙️ Valves** icon and enter your `OPENROUTER_API_KEY`.

All OpenRouter models will appear in the model selector immediately.

> **Note:** You can also set `OPENROUTER_API_KEY` as a server environment variable instead of
> entering it in Valves.

### From source

```bash
git clone https://github.com/sena-labs/Open-WebUI-Pipe-OpenRouter.git
cd Open-WebUI-Pipe-OpenRouter
pip install -r requirements.txt
python test_pipe.py
python -m unittest -v test_maintenance test_alignment test_regressions
```

## Usage

Behavior is controlled through **Valves**. Most admin valves have environment
fallbacks; the configuration table marks exceptions with `—`.

### Common valve combinations

| Goal | Valves to set |
| --- | --- |
| Show only OpenAI and Anthropic models | `MODEL_PROVIDERS = openai,anthropic` |
| Show only free models | `FREE_MODEL_FILTER = only` |
| Use DeepSeek for reasoning | select `deepseek/deepseek-r1`, `INCLUDE_REASONING = true` |
| Route cheapest provider first | `PROVIDER_SORT = price` |
| Add a fallback model | `FALLBACK_MODELS = anthropic/claude-haiku-4.5` (verify catalog availability) |
| Generate an image (flux) | select `black-forest-labs/flux.2-klein-4b`, send any prompt — output renders inline |
| Generate a video (cheap) | select `x-ai/grok-imagine-video` (~$0.05 / second, 480p) — output renders inline after polling |
| Animate a picture | select `x-ai/grok-imagine-video`, attach an image and describe the motion |
| Transcribe audio | select `openai/whisper-large-v3-turbo` and attach an audio file |
| Generate music (Lyria) | select `google/lyria-3-clip-preview` (~$0.04 / 30 s clip) — output renders inline as `<audio>` |
| Generate speech (gpt-audio) | select `openai/gpt-audio-mini`, optionally set `AUDIO_OUTPUT_VOICE = nova` |
| Surface remaining API-key spending limit | `SHOW_REMAINING_CREDIT = true`; unlimited keys omit this footer |
| Show actual USD cost + cached-token savings | `SHOW_COST_INFO = true` |
| Enforce Zero Data Retention routing | `ZDR_ENFORCE = true`, optional `ZDR_MODELS_ONLY = true` to hide non-ZDR models |

### Reasoning tokens

When `INCLUDE_REASONING` is enabled (default), the pipe requests reasoning tokens from models that
support them. The internal reasoning appears inside `<think>…</think>` blocks before the main
response.

Set `REASONING_EFFORT` to a supported effort (`minimal`, `low`, `medium`, `high`,
`xhigh`, `max`, or `none`). Mandatory-reasoning models reject disable controls;
advertised model effort options are validated. Empty means model default.
An explicit request-level reasoning configuration wins over defaults. A token
budget default takes precedence over an effort default instead of sending both.

### Citations

Models with web-search capabilities return citation annotations. The pipe automatically converts
`[1]`, `[2]` references to `[[1]](url)` markdown links and appends a numbered **Citations:**
section at the end of the response.

## Configuration

The table lists each valve and its environment fallback, where one exists.

### Core

| Valve | Env Var | Default | Description |
| --- | --- | --- | --- |
| `OPENROUTER_API_KEY` | `OPENROUTER_API_KEY` | `""` | Your OpenRouter API key |
| `OPENROUTER_BASE_URL` | `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | API endpoint |

### Reasoning

| Valve | Env Var | Default | Description |
| --- | --- | --- | --- |
| `INCLUDE_REASONING` | `OPENROUTER_INCLUDE_REASONING` | `true` | Request reasoning tokens (`<think>` blocks) |
| `REASONING_EFFORT` | `OPENROUTER_REASONING_EFFORT` | `""` | Model-supported `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, or empty |
| `REASONING_SUMMARY_MODE` | `OPENROUTER_REASONING_SUMMARY_MODE` | `disabled` | Reasoning-summary verbosity: `auto`, `concise`, `detailed`, `disabled` |
| `REASONING_MAX_TOKENS` | `OPENROUTER_REASONING_MAX_TOKENS` | `0` | Hard cap on reasoning tokens per response (0 disables the cap) |
| `ENABLE_ANTHROPIC_INTERLEAVED_THINKING` | `OPENROUTER_ANTHROPIC_INTERLEAVED_THINKING` | `true` | Auto-inject `anthropic-beta: interleaved-thinking-2025-05-14` for `anthropic/*` models |

### Display & Filtering

| Valve | Env Var | Default | Description |
| --- | --- | --- | --- |
| `MODEL_PREFIX` | — | `None` | Custom prefix for model names (e.g. `🔥 `) |
| `MODEL_PROVIDERS` | `OPENROUTER_MODEL_PROVIDERS` | `ALL` | Provider filter (e.g. `openai,anthropic`). `ALL` means no filter |
| `INVERT_PROVIDER_LIST` | `OPENROUTER_INVERT_PROVIDER_LIST` | `false` | Treat `MODEL_PROVIDERS` as an exclusion list |
| `FREE_MODEL_FILTER` | `OPENROUTER_FREE_MODEL_FILTER` | `all` | Free-tier filter: `all` / `only` / `exclude` |
| `TOOL_CALLING_FILTER` | `OPENROUTER_TOOL_CALLING_FILTER` | `all` | Tool-capable filter (reads `supported_parameters`): `all` / `only` / `exclude` |
| `OUTPUT_MODALITIES` | `OPENROUTER_OUTPUT_MODALITIES` | `all` | Output modalities to fetch from `/models`. `all` (default) lists every model. Restrict with `text`, `image`, `audio`, `video`, `embeddings`, or a comma list (e.g. `text,image,video`) |
| `MODEL_VARIANTS` | `OPENROUTER_MODEL_VARIANTS` | `""` | Comma-separated routing variants, e.g. `openai/gpt-4o:floor`. Supports `nitro`, `floor`, `exacto`, deprecated `online` and combinations. Catalog suffixes require a real entry; dedicated media variants are not synthesized |
| `MODEL_CATEGORY` | `OPENROUTER_MODEL_CATEGORY` | `""` | Server-side category filter (`?category=`). Common values: `programming`, `roleplay`, `marketing`, `science`, `legal`, `finance`, `health`, `academia` |
| `HIDE_DEPRECATED_MODELS` | `OPENROUTER_HIDE_DEPRECATED_MODELS` | `false` | Hide models with a non-null `expiration_date`. When False, deprecated models are tagged `⚠ {name} (deprecated)` |
| `ZDR_MODELS_ONLY` | `OPENROUTER_ZDR_MODELS_ONLY` | `false` | Catalog-side: hide models without a ZDR endpoint (reads `/endpoints/zdr`) |

### Provider Routing

| Valve | Env Var | Default | Description |
| --- | --- | --- | --- |
| `PROVIDER_SORT` | `OPENROUTER_PROVIDER_SORT` | `""` | Sort: `price`, `throughput`, `latency` |
| `PROVIDER_ORDER` | `OPENROUTER_PROVIDER_ORDER` | `""` | Preferred providers (comma-separated) |
| `PROVIDER_IGNORE` | `OPENROUTER_PROVIDER_IGNORE` | `""` | Excluded providers (comma-separated) |
| `PROVIDER_ONLY` | `OPENROUTER_PROVIDER_ONLY` | `""` | Provider allowlist (comma-separated). Merged with account-wide settings |
| `PROVIDER_QUANTIZATIONS` | `OPENROUTER_PROVIDER_QUANTIZATIONS` | `""` | Allowed quantizations (comma-separated, e.g. `bf16,fp8`) |
| `PROVIDER_ALLOW_FALLBACKS` | `OPENROUTER_PROVIDER_ALLOW_FALLBACKS` | `true` | When False, OpenRouter fails fast on the primary/ordered provider instead of falling back |
| `PROVIDER_MAX_PRICE_PROMPT` | `OPENROUTER_PROVIDER_MAX_PRICE_PROMPT` | `""` | Maximum prompt price (USD per 1M tokens) |
| `PROVIDER_MAX_PRICE_COMPLETION` | `OPENROUTER_PROVIDER_MAX_PRICE_COMPLETION` | `""` | Maximum completion price (USD per 1M tokens) |
| `SERVICE_TIER` | `OPENROUTER_SERVICE_TIER` | `""` | Service tier hint: `flex` (cheaper/slower) or `priority` (faster). Empty leaves it to the provider |
| `REQUIRE_PARAMETERS` | `OPENROUTER_REQUIRE_PARAMETERS` | `false` | Only use providers that support all request parameters |
| `DATA_COLLECTION` | `OPENROUTER_DATA_COLLECTION` | `allow` | Data policy: `allow` or `deny` |
| `ZDR_ENFORCE` | `OPENROUTER_ZDR_ENFORCE` | `false` | Send `provider.zdr=true` so OpenRouter routes only to ZDR endpoints (request fails if none available) |

### Media Generation

Tunes the new image / video / audio output flows. Defaults are tuned for OpenRouter's
documented behaviour — most installs never need to change them.

| Valve | Env Var | Default | Description |
| --- | --- | --- | --- |
| `VIDEO_GENERATION_TIMEOUT` | `OPENROUTER_VIDEO_GENERATION_TIMEOUT` | `600` | Hard timeout for a video job (seconds). Veo/Kling clips typically finish in 30 s – 5 min; raise for longer or higher-resolution outputs |
| `VIDEO_POLL_INTERVAL` | `OPENROUTER_VIDEO_POLL_INTERVAL` | `5` | Seconds between `GET /videos/<id>` poll requests. 5 – 10 s is a good range |
| `AUDIO_OUTPUT_FORMAT` | `OPENROUTER_AUDIO_OUTPUT_FORMAT` | `mp3` | Audio container the pipe requests from audio-output models. Common: `mp3`, `wav`, `flac`, `opus`, `pcm16`. Ignored for OpenAI `gpt-audio*` (forced to `pcm16` because that's the only format the upstream accepts with `stream=true`, then auto-wrapped in a WAV container) |
| `AUDIO_OUTPUT_VOICE` | `OPENROUTER_AUDIO_OUTPUT_VOICE` | `alloy` | Voice for chat-audio and dedicated TTS models. TTS validates against the model's advertised voices and falls back to its first supported voice. Music models ignore this field |
| `AUDIO_OUTPUT_SPEED` | `OPENROUTER_AUDIO_OUTPUT_SPEED` | unset | TTS speed multiplier; a request-body `speed` wins. Supported range depends on provider |
| `TTS_SOURCE` | `OPENROUTER_TTS_SOURCE` | `auto` | Speak the last assistant reply, otherwise latest user message. `user` and `assistant` force either source |
| `AUDIO_TTS_SPLIT` | `OPENROUTER_AUDIO_TTS_SPLIT` | `punctuation` | Where TTS text above ~1500 characters is split: between sentences, `paragraphs`, or `none` (hard-wrap at the ~3900-character provider cap only) |

Use `[voice=NAME]` in a message to override the voice for that turn. TTS strips
markdown, emoji, code, LaTeX and reasoning panels before synthesis. Dedicated
`/audio/speech` requests use mp3. If a provider rejects mp3 (Gemini TTS), the pipe retries with PCM.
Raw PCM responses are wrapped in WAV.

Seed Audio 1.0 is prompt-driven: it preserves the latest user prompt, omits the
OpenAI `alloy` default, validates speed 0.5–2.0, and rejects prompts over 3000
characters before synthesis rather than splitting a scene into multiple jobs.

### Advanced

| Valve | Env Var | Default | Description |
| --- | --- | --- | --- |
| `FALLBACK_MODELS` | `OPENROUTER_FALLBACK_MODELS` | `""` | Fallback model IDs (comma-separated) |
| `RESPONSE_FORMAT` | `OPENROUTER_RESPONSE_FORMAT` | `""` | Default structured output: `json_object` or `json_schema`. A request-body format wins; unsupported models omit this routing constraint |
| `RESPONSE_SCHEMA` | `OPENROUTER_RESPONSE_SCHEMA` | `""` | JSON Schema string used with `RESPONSE_FORMAT=json_schema`; invalid JSON is skipped |
| `TOOL_CHOICE` | `OPENROUTER_TOOL_CHOICE` | `""` | Default tool choice: `none`, `auto`, `required`. Removed when no tools are present |
| `ENABLE_MIDDLE_OUT` | `OPENROUTER_ENABLE_MIDDLE_OUT` | `false` | Middle-out compression for long prompts |
| `ENABLE_WEB_SEARCH` | `OPENROUTER_ENABLE_WEB_SEARCH` | `false` | Attach OpenRouter's `web` plugin so any model can ground answers in fresh web results |
| `WEB_SEARCH_MAX_RESULTS` | `OPENROUTER_WEB_SEARCH_MAX_RESULTS` | `5` | Max search results passed to the model (1-20) |
| `WEB_SEARCH_PROMPT` | `OPENROUTER_WEB_SEARCH_PROMPT` | `""` | Optional custom search prompt forwarded to the search engine |
| `WEB_SEARCH_INCLUDE_DOMAINS` | `OPENROUTER_WEB_SEARCH_INCLUDE_DOMAINS` | `""` | Domain allowlist (supports wildcards & paths) |
| `WEB_SEARCH_EXCLUDE_DOMAINS` | `OPENROUTER_WEB_SEARCH_EXCLUDE_DOMAINS` | `""` | Domain denylist |
| `ENABLE_CACHE_CONTROL` | `OPENROUTER_ENABLE_CACHE_CONTROL` | `false` | Inject Anthropic `cache_control` on the longest message |
| `ANTHROPIC_PROMPT_CACHE_TTL` | `OPENROUTER_ANTHROPIC_PROMPT_CACHE_TTL` | `5m` | TTL for the Anthropic ephemeral cache breakpoint: `5m` or `1h` |
| `SHOW_GENERATION_ID` | `OPENROUTER_SHOW_GENERATION_ID` | `false` | Append the OpenRouter generation ID to each response (for `GET /generation?id=` lookups) |
| `SYNC_PROVIDER_ICONS` | `OPENROUTER_SYNC_ICONS` | `true` | Sync provider icons into Open WebUI's model database (also runs `_sync_orphan_db_icons` to patch rows for deprecated/withdrawn models the regular sync skips) |
| `USE_GSTATIC_FAVICONS` | `OPENROUTER_USE_GSTATIC_FAVICONS` | `false` | Allow registry-discovered Google gstatic favicons for providers without an OpenRouter-hosted icon. Off by default (avoids per-render requests to `t0.gstatic.com`) |
| `USE_PROVIDER_DOMAIN_FAVICON` | `OPENROUTER_USE_PROVIDER_DOMAIN_FAVICON` | `true` | Derive provider-domain favicon from registry metadata when other icons are unavailable. This is a browser URL, not a runtime HEAD/MIME check; disable to avoid cross-origin requests |

### Network

| Valve | Env Var | Default | Description |
| --- | --- | --- | --- |
| `REQUEST_TIMEOUT` | `OPENROUTER_REQUEST_TIMEOUT` | `90` | HTTP timeout in seconds |
| `MAX_RETRIES` | — | `2` | Retries connect timeouts and HTTP 429/5xx; read timeouts/connection loss are ambiguous and never resubmitted |
| `MAX_TOOL_ITERATIONS` | `OPENROUTER_MAX_TOOL_ITERATIONS` | `5` | Max native tool-call rounds per request before stopping (caps runaway tool loops) |
| `HTTP_REFERER_OVERRIDE` | `OPENROUTER_HTTP_REFERER` | `""` | Override the `HTTP-Referer` header sent to OpenRouter (must include scheme). Empty falls back to `WEBUI_URL` |

### Cost Display

| Valve | Env Var | Default | Description |
| --- | --- | --- | --- |
| `SHOW_COST_INFO` | — | `false` | Append token usage and cost to each response (also requests `usage` so streaming responses include cost) |
| `COST_CURRENCY` | `OPENROUTER_COST_CURRENCY` | `USD` | Legacy preference retained for stored configurations; actual cost and credit amounts are always USD, with no FX conversion |
| `SHOW_REMAINING_CREDIT` | `OPENROUTER_SHOW_REMAINING_CREDIT` | `false` | Legacy valve name: show API-key `limit_remaining` from cached `GET /key`, not account balance; unlimited/unavailable values omitted |

> **Migration (v1.5.0):** the old boolean `FREE_ONLY` valve was replaced by `FREE_MODEL_FILTER` (`all` / `only` / `exclude`). Set `FREE_MODEL_FILTER = only` to preserve the old `FREE_ONLY = true` behaviour. For backward compatibility, the legacy `OPENROUTER_FREE_ONLY=true` environment variable is still honoured when `FREE_MODEL_FILTER` is unset.

### Per-user settings (UserValves)

On a shared Open WebUI instance, each user can override the admin defaults with their own values under **Valves → User Valves**:

- **`OPENROUTER_API_KEY`** — use a personal OpenRouter key instead of the admin key (leave blank to inherit the admin key).
- **Chat-path preferences** — reasoning, provider routing, web search, fallbacks, service tier, cache control, referer, timeout, retries, and cost display. Any field left unset inherits the admin default.

Catalog and display settings (model filters, `MODEL_PREFIX`, provider-icon sync, `OPENROUTER_BASE_URL`) are **admin-global** — the model list is built once without a user context, so per-user overrides of those would have no effect and are intentionally not exposed.

The merge is concurrency-safe: each request works on a copy of the admin valves, so users never affect each other's settings or keys.

Request-level `reasoning` fields override defaults; provider options are merged
instead of replaced wholesale. Configured routing fields override their matching
request fields, except a stricter explicit price cap is retained. Admin
`ZDR_ENFORCE` and `DATA_COLLECTION=deny` cannot be weakened by user preferences.
Speech forwards only the privacy/options contract supported by its endpoint.
Video rejects those strict policies before submit instead of silently ignoring them.

OWUI-internal `session_id` remains stripped. Authenticated chat context maps to
a stable pseudonymous OpenRouter session scoped by user/chat/endpoint. Direct
callers can provide an explicit `openrouter_session_id`, which becomes the
upstream `session_id`; the internal OWUI identifier is never passed through.

### API key encryption at rest

The `OPENROUTER_API_KEY` (admin and per-user) is stored **encrypted** in Open WebUI's database when `WEBUI_SECRET_KEY` is set (Fernet, derived from that secret) and decrypted only at the moment a request is sent. If `WEBUI_SECRET_KEY` or the `cryptography` package is unavailable, the key falls back to plaintext storage with a one-time warning. Existing plaintext keys keep working and are re-encrypted on the next save.

> **Key rotation:** after changing/removing `WEBUI_SECRET_KEY`, re-enter API keys. Undecipherable or malformed credentials are rejected locally before transport. Environment defaults are also encrypted when serialized with encryption available.

### Tool calling (native function calling)

Enable **Function Calling: Native** for the model in Open WebUI. The pipe then receives the selected tools, forwards them to OpenRouter, and runs the full tool loop itself: it executes the model's `tool_calls`, feeds the results back, and repeats until the model produces a final answer — in both streaming and non-streaming chats.

- **Parallel execution** — multiple tool calls in one round run concurrently.
- **Sync and async tools** are both supported; a failing tool returns its error to the model (the turn never crashes).
- **`MAX_TOOL_ITERATIONS`** (default 5) caps the number of tool rounds per request.

Open WebUI's default (prompt-based) tool mode is unaffected — it is handled by OWUI middleware and needs no pipe support.

## Architecture

The pipe implements the **Manifold** pattern: one pipe entry point that surfaces multiple models.

| Layer | Files | Responsibility |
| --- | --- | --- |
| Entry points | `Pipe.pipes()`, `Pipe.pipe()` | Both `async def`, as Open WebUI 0.14 requires. Model listing (blocking work in `_list_models()`, off the event loop, with atomic frozenset swap for the audio / video routing sets) and per-request routing |
| Payload | `_prepare_payload()` | Sanitize OWUI internals, inject provider routing, reasoning, response format, fallbacks, web search, cache control |
| Transport | `_retryable_request()` + `requests.Session` w/ `HTTPAdapter(pool_maxsize=64)` | Retry wrapper with exponential backoff + Retry-After awareness; one shared connection pool sized for concurrent users |
| Streaming chat | `_stream_response()` + async `_wrap_stream` | SSE parser, `<think>` management, image/audio capture, final media materialization, mid-stream error sanitisation |
| Non-streaming chat | `_non_stream_fetch()` + `_non_stream_with_events()` | Off-loop JSON request, image materialization, citation + credit events |
| Tool loop | `_run_tools_stream()` / `_run_tools_nonstream()` + `_stream_one_round()` | Execute tools, feed results back, cap iterations; both paths now also capture image/audio output via `_stream_media_embeds` |
| Video generation | `_run_video_generation()` | Submit to `/api/v1/videos`, poll, download with byte cap, embed via block-HTML `<video>` |
| Image endpoint | `_run_image_generation()` | Single `/api/v1/images` request for models without a chat endpoint, with reference images and provider privacy rules |
| Transcription | `_run_transcription()` | Send the attached audio to `/api/v1/audio/transcriptions` and return the text |
| Speech generation | `_run_speech_generation()` | Scoped file cache, cleaning/splitting and off-loop `/audio/speech` synthesis |
| Audio generation | `_materialize_audio_output()` + `_wrap_pcm16_as_wav()` | Decode base64 audio chunks, wrap PCM in RIFF/WAVE for OpenAI, embed via block-HTML `<audio>` |
| OWUI file upload | `_owui_upload_bytes()` | Single shared helper backing every image / video / audio re-host through OWUI |
| Security guards | `_is_openrouter_url()`, MIME / size / scheme whitelists | SSRF + auth-leak protection on media downloads, citation URL filter |
| Enrichment | `_inject_cache_control()`, `_insert_citations()`, `_format_credit_info()` | Anthropic prompt-cache breakpoints, `[n]` → markdown links, opt-in credit footer (pre-warmed off the event loop) |
| Provider icons | `_get_provider_icon()`, `_generate_letter_icon()`, `_sync_orphan_db_icons()`, `_resolve_maybe_awaitable()` | Five-layer fallback chain (registry → hyphen-strip → `_PROVIDER_ICONS` → `_PROVIDER_SLUG_ALIASES` → provider-domain favicon → deterministic letter-tile (PNG)), OWUI-managed-icon recognition, OWUI ≥ 0.4 async `Models.{get,update,insert}_model_by_id` resolver |

```text
Open-WebUI-Pipe-OpenRouter/
├── openrouter_pipe.py      # Main pipe source — install this in Open WebUI
├── function.json           # Open WebUI community manifest
├── test_pipe.py            # Procedural assertion suite
├── test_maintenance.py     # Ownership, invalidation and concurrency regressions
├── test_alignment.py       # API contracts, policy, replay, variants and accounting
├── smoke_owui.py           # Real OWUI save/update/schema/valve checks
├── integration_test.py     # Side-effect-free alias of the opt-in live runner
├── e2e_live.py             # Explicit models, read-only preflight, paid transport checks
├── test_regressions.py     # Audit/security/contract regressions
├── test_support.py         # Hermetic test environment
├── pyproject.toml          # Ruff and mypy configuration
├── docs/                   # Audit, roadmap, evidence and showcase images
├── TESTING.md              # Manual pre-release checklist
├── SECURITY.md             # Security policy
├── CONTRIBUTING.md         # Contribution guidelines
├── CHANGELOG.md            # Version history
├── LICENSE                 # MIT License
├── requirements.txt        # Python dependencies
├── requirements-ci.in      # Pinned CI dependency inputs
├── requirements-ci.txt     # Hashed CI dependency snapshot
└── .github/
    ├── workflows/
    │   ├── tests.yml       # Python 3.10–3.14 + real OWUI compatibility
    │   └── codeql.yml      # Scheduled Python security analysis
    ├── dependabot.yml      # Weekly dependency/action updates
    └── ISSUE_TEMPLATE/
        ├── bug_report.yml
        └── feature_request.yml
```

The pipe strips these Open WebUI-internal keys before forwarding to OpenRouter:

```python
_OWUI_INTERNAL_KEYS = {
    "chat_id", "title", "task", "task_id", "features", "citations",
    "metadata", "files", "tool_ids", "session_id", "message_id"
}
```

When `user` is a dict, its `id` is forwarded as a string; a dict without an ID
is removed. OWUI's internal session identifier is handled separately as above.

## Development

```bash
python test_pipe.py                       # Procedural assertion suite
python -m unittest -v test_maintenance test_alignment test_regressions
ruff check .
mypy
python integration_test.py --help         # Paid runner requires --live and explicit models
```

The unit test suite covers: valve defaults, payload preparation, streaming and non-streaming
responses, retry logic, citation injection, model listing, and `pipe()` routing.

CI uses hashed dependencies. The OWUI smoke uses a disposable account and tests
save/update, real DB preservation, tool wrappers and WAV persistence. It blocks
inference transport. See [TESTING.md](TESTING.md) and [remediation evidence](docs/FINDINGS-REMEDIATION.md).

## Contributing

Contributions are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for the full playbook.

## Troubleshooting

### "Something went wrong" while saving the function

The toast does not identify the cause. Capture the Open WebUI backend log
immediately after saving, and include the pipe version, deployment/image tag,
install method and whether a minimal Pipe saves on that instance:

```bash
docker logs --since 5m <your-open-webui-container>
```

Look for `Failed to create a new function`, `Error loading module`, dependency
installation or formatter errors. Redact secrets before sharing logs. A successful
standalone Python import does not verify the real OWUI loader and database path.

### "OpenRouter API key not configured"

#### Solution

Set your API key in **Admin Panel → Functions → OpenRouter Pipe → Valves** (⚙️), or set the
`OPENROUTER_API_KEY` environment variable on the server and restart Open WebUI.

### "Invalid API key (HTTP 401 / 403)"

#### Solution

Your key is incorrect or malformed. Retrieve a valid key from
[openrouter.ai/keys](https://openrouter.ai/keys) — it should start with `sk-or-`.

### "Rate limit exceeded (HTTP 429)"

#### Solution

`MAX_RETRIES` now retries HTTP 429 (and transient 5xx), honoring the server's `Retry-After` header
(capped at 60s) when present, else exponential backoff. If retries are exhausted the rate-limit error is
returned — wait a moment, lower your request rate, or upgrade your OpenRouter plan for higher limits.

### "Insufficient credits (HTTP 402)"

#### Solution

Add credits at [openrouter.ai/credits](https://openrouter.ai/credits).

### Video/TTS generation bills multiple jobs but shows one result

#### Solution

Open WebUI runs its background tasks (chat-title and follow-up generation) against the chat's own
model unless a dedicated **Task Model** is configured — so a single video prompt used to submit 3
paid `/videos` jobs (chat + title + follow-up) with only one result shown. Since v1.12.1 the pipe
detects these background-task calls and answers them with a cheap placeholder, so only the real
request is billed. For extra safety you can still pin a cheap Task Model under
**Admin Panel → Settings → Interface → Tasks** (or disable title/follow-up generation there).

### "Request timed out"

#### Solution

Increase `REQUEST_TIMEOUT` in Valves (default: 90 seconds), or try a faster model. Some large
reasoning models can take over a minute for complex prompts.

### No models appear in the selector

#### Solution

1. Verify your API key is valid (a single "error" model appears if it is not).
2. If `MODEL_PROVIDERS` is set, confirm the provider names are lowercase: `openai`, `anthropic`, `google`.
3. If `FREE_MODEL_FILTER = only` is set, some providers may have no free models — set it back to `all`.
4. Set `MODEL_PROVIDERS = ALL` to show the full catalog.

### Models load but chat returns errors

#### Solution

Some models may be temporarily unavailable. Try a different model or check
[status.openrouter.ai](https://status.openrouter.ai).

## FAQ

**Q: Does this work with Open WebUI's native tool calling?**

A: Yes — in Open WebUI's **native** (Function Calling) mode the pipe receives the selected
tools, forwards them to OpenRouter, and runs the execute→re-request loop itself. Tool calls
in each round execute in parallel (sync and async callables both supported); errors are fed
back to the model rather than crashing the turn. The number of tool rounds per request is
capped by `MAX_TOOL_ITERATIONS` (default 5). Both streaming and non-streaming chats are
supported.

Open WebUI's **default (prompt-based)** tool mode is handled entirely by OWUI middleware and
needs no pipe support — it works the same as before.

**Q: Why does `FREE_MODEL_FILTER = only` include models without a `:free` suffix?**

A: Some models are listed as free on OpenRouter without carrying a `:free` suffix in their
ID. The pipe checks the real `:free` catalog suffix, then zero prompt/completion
pricing. Dedicated video entries without an explicit free catalog variant are
excluded because their per-second SKUs are not represented by text-token rates.
Positive image, audio, request or reasoning charges prevent a model
being labelled free even when its text-token rates are zero. Optional tools and
web search can still add charges to an otherwise free inference model.

**Q: Can I use multiple provider filters at once?**

A: `MODEL_PROVIDERS` accepts a comma-separated list (e.g. `openai,anthropic`). Enable
`INVERT_PROVIDER_LIST` to turn it into an exclusion list instead.

**Q: How do fallback models work?**

A: `FALLBACK_MODELS` adds extra model IDs to the `models` array in the OpenRouter request. If the
primary model fails, OpenRouter automatically tries the next one. Non-streaming responses include
a "Responded by: model-id" attribution when a fallback handled the request.

**Q: How do image / video / audio generation models work in the pipe?**

A: The pipe inspects each model's `architecture.output_modalities` (from OpenRouter's `/models`
catalog) and routes accordingly:

- **Image-output models** (`flux`, `gemini-image-preview`, ...) — served via `/chat/completions`,
  or via `/images` when the catalog lists no chat endpoint for the model. The returned base64 `data:` URLs in `choices[0].message.images`
  are uploaded through Open WebUI's file-upload helper and the message content is rewritten to
  `![Generated image](/api/v1/files/<id>/content)` so the OWUI chat renders them inline.
- **Video-output models** (only currently advertised entries)
  — NOT served by `/chat/completions` (that endpoint 500s for them). The pipe submits to
  `POST /api/v1/videos`, polls the returned `polling_url` every `VIDEO_POLL_INTERVAL`
  (default 5 s) up to `VIDEO_GENERATION_TIMEOUT` (default 600 s), downloads the MP4 once the
  job is `completed`, re-hosts it through OWUI, and embeds as a native `<video controls>`
  element. Status updates appear in the OWUI status shimmer during polling.
- **Audio-output models** (`google/lyria-3-clip-preview`, `google/lyria-3-pro-preview`,
  `openai/gpt-audio`, `openai/gpt-audio-mini`) — served by `/chat/completions` but only
  emit audio when the request includes `modalities=["text","audio"]` + an `audio={format,voice}`
  object + `stream=true`. The pipe injects all three automatically. For OpenAI's `gpt-audio*`
  the format is forced to `pcm16` (the upstream's only supported format with `stream=true`)
  and the raw PCM is wrapped in a WAV container before upload so the browser can play it.
  For Lyria the default is mp3.

Bytes are downloaded with hard caps (100 MiB video / 50 MiB audio), the post-fetch MIME is
checked against a per-modality whitelist, and the `polling_url` + `unsigned_urls[0]` are
restricted to HTTPS `openrouter.ai` (or `*.openrouter.ai`) on port 443, with no
userinfo, backslashes or control characters. Validation agrees with the HTTP transport parser.

TTS input is capped at 100,000 characters before cleaning; image materialization
has encoded/decoded byte and count limits. Storage context is checked before TTS/video
submission. Recovery buffers are ownership-scoped, bounded and in-memory for at most
five minutes; a restart loses them. Unknown submission outcomes require checking
OpenRouter history rather than another automatic submit.

To hide non-chat models from the selector entirely, set `OUTPUT_MODALITIES = text`.

<a id="video-inputs"></a>

**Q: How do I give images, audio or video to a video model?**

A: Attach images to the message. One image becomes the first frame and two become the
first and last frame when the model supports it; otherwise they are references.

Most models accept audio and video only as public links, so write an `https://` link to
the file (`.mp4`, `.mov`, `.webm`, `.mp3`, `.wav`, ...) in the message. The provider
downloads it, so a file stored in a private Open WebUI cannot be linked. OpenRouter
accepts attached files directly only for video on Gemini Omni and for audio on HeyGen
Video 1 and Avatar 6. To attach them, enable the model's **Video Input** or
**Audio Input** capability in Open WebUI 0.14 or later.

OpenRouter reserves an estimated cost before a video job starts. A job can therefore be
refused with HTTP 402 even when the balance covers the final price.

**Q: Can I use pure TTS, embedding, reranking or transcription models in chat?**

A: Dedicated TTS models route through `/audio/speech` and return a native audio
player. Transcription models return the text of the audio attached to the message;
some accept only certain formats, such as WAV. Embedding, reranking and decision
models are discovery-only entries: the pipe returns an actionable message naming their dedicated endpoint instead
of sending them to `/chat/completions`. Use `OUTPUT_MODALITIES` to filter the picker.

## License

This project is licensed under the **MIT License** — see the [LICENSE](LICENSE) file for details.
