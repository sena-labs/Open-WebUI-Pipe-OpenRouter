# Pre-Release Testing Guide

Manual checklist to verify every Pipe feature before release. Run the automated suite first,
then work through each section in order against a live Open WebUI instance.

## Prerequisites

- **Open WebUI** ≥ **0.11.4** running locally or in Docker.
- A valid **OpenRouter API key** (starts with `sk-or-`).

Current automated OWUI compatibility targets: `v0.11.4-slim` and stable `main-slim`.
The save/schema smoke below needs no OpenRouter key; manual generation and
`integration_test.py` use the live API and can spend credits.

---

## 0. Automated tests

```bash
python test_pipe.py
python -m unittest -v test_maintenance test_alignment test_regressions
ruff check .
mypy
```

Must exit with `All tests passed! ✓` and `✗ Failed: 0`. If any test fails, **do not release**.

Install the same hashed dependencies as CI when checking a release:

```bash
python -m pip install --require-hashes -r requirements-ci.txt
```

### Real OWUI save/update smoke

Run on a disposable empty container, not an existing user deployment:

```bash
docker run -d --name openrouter-smoke -p 127.0.0.1:3001:8080 \
  -e WEBUI_SECRET_KEY=isolated-smoke-secret \
  -e ENABLE_SIGNUP=true -e DO_NOT_TRACK=true \
  ghcr.io/open-webui/open-webui:v0.11.4-slim
python smoke_owui.py --base-url http://127.0.0.1:3001
docker logs openrouter-smoke
docker rm -f openrouter-smoke
```

The script creates the first admin account, saves/updates the actual Python source,
checks schemas/valves, exercises full workspace metadata/state/grant preservation,
runs OWUI's real sync-tool wrapper with a heartbeat/context probe, persists a WAV
through `upload_image` and reads its bytes through the file endpoint. A disposable
runtime shim blocks inference HTTP. It removes its model/chat/file/function.
On failure, acquire backend logs before classifying an OWUI incompatibility.
The script deliberately refuses a deployment where its signup is not admin.

### Paid end-to-end checks (explicit opt-in, usage monitored)

`e2e_live.py --live` bills real credits: streaming/non-streaming chat and tools
on three explicitly selected models, plus optional TTS/video transport. All IDs,
output modalities and video duration/resolution are checked against live discovery
before inference. `/key` usage/limit counters are read before/after each scenario.
`--budget` is a tripwire; accounting can lag and a single request can exceed it.
Use a disposable inference key with a small upstream spending limit. Unlimited
keys are rejected by this paid runner. `/credits` is management-only and unused.

```bash
python -B e2e_live.py --preflight-only \
  --model-claude anthropic/claude-haiku-4.5 \
  --model-openai openai/gpt-4o-mini \
  --model-gemini google/gemini-2.5-flash \
  --model-tts elevenlabs/eleven-flash-v2.5 \
  --model-video google/veo-3.1-lite \
  --video-duration 4 --video-resolution 720p
```

Export `OPENROUTER_API_KEY` securely before this command. These examples were
present in discovery on 2026-10-11; Gemini 2.5 Flash advertises expiration on
2026-10-20, so choose a current replacement explicitly after that date. There
are no frozen model defaults. To authorize spending, replace `--preflight-only`
with `--live --budget 0.50`. Optional `--skip-tts`, `--skip-video`, `--skip-tools`
and `--skip-reasoning` flags are available. `integration_test.py` is a
side-effect-free compatibility alias accepting the same arguments.

Run it only with a disposable key with a small spending limit. Media checks drive
the same transport helpers the OWUI flows use (`_tts_fetch_chunk`,
`_video_submit_job`/`_video_poll_job`/`_video_download`); the OWUI re-host
step is checked with synthetic WAV bytes by the smoke above. Paid generation and
visual playback remain separate manual checks; no test silently spends at import.

---

## 1. Installation and loading

| # | Action | Expected result |
|---|--------|-----------------|
| 1.1 | Paste the contents of `openrouter_pipe.py` into **Functions > Pipe** in Open WebUI | No errors, the pipe is saved |
| 1.2 | Open **Admin > Settings > Connections** and verify the pipe appears | Type **manifold**, purple SVG icon visible |
| 1.3 | Select the pipe and open **Valves** | All configurable fields are visible with correct defaults |

---

## 2. API Key and model list

| # | Action | Expected result |
|---|--------|-----------------|
| 2.1 | Leave admin `OPENROUTER_API_KEY` empty > open the model selector | Public catalog remains available; generation needs a personal/admin key |
| 2.2 | Enter a valid key in Valves > reopen the selector | Current OpenRouter catalog and provider icons appear; counts vary |
| 2.3 | Enter an **invalid** key (e.g. `sk-fake`) > reopen the selector | An "error" model appears with message `Invalid API key (HTTP ...)` |

---

## 3. Non-streaming chat

| # | Action | Expected result |
|---|--------|-----------------|
| 3.1 | Select a model (e.g. `openai/gpt-4o`), type "Hello" with `stream: false` | The response appears all at once, correct text |
| 3.2 | Select a reasoning model (e.g. `deepseek/deepseek-r1`) | The response contains `<think>...</think>` blocks followed by content |

---

## 4. Streaming chat (SSE)

| # | Action | Expected result |
|---|--------|-----------------|
| 4.1 | Select a model, type "Tell me a story" with stream enabled | Text appears token by token in real time |
| 4.2 | Use a reasoning model in streaming | `<think>` tag opens, progressive reasoning, `</think>` closes, then content |
| 4.3 | During streaming, verify in the Network tab that each SSE chunk starts with `data: ` | Correct SSE format |

---

## 5. Reasoning tokens

| # | Action | Expected result |
|---|--------|-----------------|
| 5.1 | Set `INCLUDE_REASONING = true` (default) | Payload contains `"include_reasoning": true` |
| 5.2 | Set `INCLUDE_REASONING = false` | The `include_reasoning` field does **not** appear in payload |
| 5.3 | Set `REASONING_EFFORT = high` | Payload contains `"reasoning": {"effort": "high"}` |
| 5.4 | Set `REASONING_EFFORT = ""` (empty) | No `reasoning` field in payload |
| 5.5 | Try model-supported effort levels, including `max` / `none` | Supported values accepted; mandatory reasoning cannot be disabled |
| 5.6 | Set effort and token-budget defaults together | Budget takes precedence; explicit request-level reasoning fields remain intact |

---

## 6. Provider routing

| # | Action | Expected result |
|---|--------|-----------------|
| 6.1 | Set `PROVIDER_SORT = throughput` | payload > `provider.sort = "throughput"` |
| 6.2 | Set `PROVIDER_ORDER = anthropic, openai` | payload > `provider.order = ["anthropic", "openai"]` |
| 6.3 | Set `PROVIDER_IGNORE = google` | payload > `provider.ignore = ["google"]` |
| 6.4 | Set `REQUIRE_PARAMETERS = true` | payload > `provider.require_parameters = true` |
| 6.5 | Set `DATA_COLLECTION = deny` | payload > `provider.data_collection = "deny"` |
| 6.6 | Leave all empty/default | No `provider` field in payload |

---

## 7. Model filter

| # | Action | Expected result |
|---|--------|-----------------|
| 7.1 | Set `MODEL_PROVIDERS = openai` | Only OpenAI models visible in selector |
| 7.2 | Set `MODEL_PROVIDERS = openai` + `INVERT_PROVIDER_LIST = true` | All models **except** OpenAI visible |
| 7.3 | Set `MODEL_PROVIDERS = ALL` or clear the field | **All** models visible again. Default `ALL` means no filter |
| 7.4 | Set `FREE_MODEL_FILTER = only` | Only free models (including those with pricing 0/0 without `:free` suffix) |
| 7.5 | `FREE_MODEL_FILTER = only` > verify that free `google/gemma-*` or `qwen/qwen3-*` appear | Models without `:free` but with pricing 0/0 are included |
| 7.6 | Set `FREE_MODEL_FILTER = exclude` | Free models hidden; only paid models remain |
| 7.7 | Set env `OPENROUTER_FREE_ONLY=true` (legacy), leave `FREE_MODEL_FILTER` unset | Back-compat: behaves like `only` |

---

## 8. Model prefix

| # | Action | Expected result |
|---|--------|-----------------|
| 8.1 | Set `MODEL_PREFIX = "🔥 "` | All model names start with `🔥 ` in the selector |
| 8.2 | Clear `MODEL_PREFIX` | Model names without prefix (the UI allows clearing the field) |

---

## 9. Fallback models

| # | Action | Expected result |
|---|--------|-----------------|
| 9.1 | Set `FALLBACK_MODELS` to a currently listed model | `models` contains primary first, then unique fallbacks |
| 9.2 | Leave `FALLBACK_MODELS` empty | No `models` field in payload |

---

## 10. Middle-out compression

| # | Action | Expected result |
|---|--------|-----------------|
| 10.1 | Set `ENABLE_MIDDLE_OUT = true` | payload > `"transforms": ["middle-out"]` |
| 10.2 | `ENABLE_MIDDLE_OUT = false` | No `transforms` field in payload |

---

## 11. Cache control (Anthropic)

| # | Action | Expected result |
|---|--------|-----------------|
| 11.1 | Set `ENABLE_CACHE_CONTROL = true`, send a long prompt with list-type content | The longest text chunk receives `"cache_control": {"type": "ephemeral"}` |
| 11.2 | `ENABLE_CACHE_CONTROL = false` | No modification to messages |
| 11.3 | Send a message with plain string content + cache enabled | Claude models: the system prompt (or first user message) becomes one text chunk with `cache_control`. Other models: message unchanged |

---

## 12. Retry logic

| # | Action | Expected result |
|---|--------|-----------------|
| 12.1 | Set `MAX_RETRIES = 2`, simulate a temporary server timeout | The pipe retries up to 3 total attempts (1 + 2 retries), then shows error |
| 12.2 | Check logs for `[OpenRouter Pipe] Attempt X failed:` | Logs show each failed attempt |
| 12.3 | A non-transient 4xx error (e.g. 401/403/404) is **not** retried | Error returned immediately without retry |
| 12.4 | HTTP 429 or transient 5xx (502/503/504) with `MAX_RETRIES ≥ 1` | Retried within the budget; succeeds, or surfaces the error after exhaustion |
| 12.5 | A 429/503 response carrying `Retry-After` | The pipe waits the indicated delay (capped at 60s) before retrying |

---

## 13. Timeout

| # | Action | Expected result |
|---|--------|-----------------|
| 13.1 | Set `REQUEST_TIMEOUT = 5` (seconds), send a prompt to a slow model | After 5s `timeout` appears in the error message |
| 13.2 | Set `REQUEST_TIMEOUT = -1` | Pydantic validation error: value not saved in valves |
| 13.3 | Default `REQUEST_TIMEOUT = 90` | Works normally without premature timeouts |

---

## 14. Error handling

| # | Action | Expected result |
|---|--------|-----------------|
| 14.1 | Send a prompt that triggers an API error (e.g. non-existent model) | Message `OpenRouter Error: HTTP 4xx — ...` |
| 14.2 | Stream with mid-stream error (e.g. context_length_exceeded) | Partial content is preserved, then error message appears |
| 14.3 | Stream with open `<think>` + error | `</think>` is automatically closed before the error message |

---

## 15. Citations

| # | Action | Expected result |
|---|--------|-----------------|
| 15.1 | Use a model that returns citations (e.g. with web search plugin) | References `[1]`, `[2]` in text are converted to markdown links `[[1]](url)` |
| 15.2 | The `Citations:` section appears at the end of the response | Numbered list of URLs |
| 15.3 | Stream with citations in a separate chunk | Citations are correctly applied to subsequent portions |

---

## 16. Headers and security

| # | Action | Expected result |
|---|--------|-----------------|
| 16.1 | In the Network tab, verify the request headers | `Authorization: Bearer sk-or-...`, `HTTP-Referer`, `X-Title`, `Content-Type` |
| 16.2 | Verify the API key **never** appears in logs or error messages | Only generic errors, never the key value |
| 16.3 | Verify no Open WebUI internal fields (`chat_id`, `title`, `task`, `features`) are in the payload | All removed before sending |

---

## 17. Provider icons

| # | Action | Expected result |
|---|--------|-----------------|
| 17.1 | Open the model selector | Models from OpenAI, Anthropic, Google, Meta, etc. show their own icon |
| 17.2 | Check a community provider with no corporate site (e.g. `alfredpros`, `upstage`) | HuggingFace-avatar icon appears (resolved through the hardcoded `_PROVIDER_ICONS` map) |
| 17.3 | Leave `USE_GSTATIC_FAVICONS = false` (default) | Providers only resolvable via gstatic show OWUI's default icon (no `t0.gstatic.com` requests) |
| 17.4 | Set `USE_GSTATIC_FAVICONS = true` | Registry-discovered gstatic favicons appear for extra providers |
| 17.5 | Default `USE_PROVIDER_DOMAIN_FAVICON = true` for a provider with only a corporate domain (e.g. `cognitivecomputations`) | Provider-domain favicon used as fallback; HEAD-checked once, cached, real image MIME enforced (SPA `text/html` shells discarded) |
| 17.6 | Set `USE_PROVIDER_DOMAIN_FAVICON = false` for the same provider | Falls through to the deterministic letter-SVG (single-letter colored square) instead of the corporate favicon |
| 17.7 | Inspect OWUI DB rows for deprecated / withdrawn models after first `pipes()` call | Rows carry the resolved icon (patched by `_sync_orphan_db_icons` even though the model is no longer surfaced by `/models`) |

---

## 18. Output modalities & catalog filters (v1.4–v1.6)

| # | Action | Expected result |
|---|--------|-----------------|
| 18.1 | Default `OUTPUT_MODALITIES = all` | TTS / audio / image / embedding models appear alongside chat models |
| 18.2 | Set `OUTPUT_MODALITIES = text` | Only text-output models listed; `/models` request carries `output_modalities=text` |
| 18.3 | Set `MODEL_CATEGORY = programming` | `/models` request carries `category=programming`; catalog narrows |
| 18.4 | Set `HIDE_DEPRECATED_MODELS = false` | Deprecated models appear tagged `⚠ … (deprecated)` |
| 18.5 | Set `HIDE_DEPRECATED_MODELS = true` | Deprecated models removed from the selector |
| 18.6 | Set `TOOL_CALLING_FILTER = only` | Only tool-capable models listed |
| 18.7 | Set `ZDR_MODELS_ONLY = true` | Catalog narrows to ZDR-capable models (`/endpoints/zdr` consulted) |

---

## 19. Reasoning extensions (v1.5)

| # | Action | Expected result |
|---|--------|-----------------|
| 19.1 | `REASONING_EFFORT = minimal` / `xhigh` | Payload `reasoning.effort` carries the value |
| 19.2 | `REASONING_MAX_TOKENS = 2000` | Payload `reasoning.max_tokens = 2000` |
| 19.3 | `REASONING_SUMMARY_MODE = concise` | Payload `reasoning.summary = "concise"` |
| 19.4 | Anthropic model + `ENABLE_ANTHROPIC_INTERLEAVED_THINKING = true` | Request carries header `anthropic-beta: interleaved-thinking-2025-05-14` |
| 19.5 | `ANTHROPIC_PROMPT_CACHE_TTL = 1h` | Anthropic cache breakpoint uses the `1h` TTL |

---

## 20. Provider preferences, service tier, ZDR enforce (v1.5–v1.6)

| # | Action | Expected result |
|---|--------|-----------------|
| 20.1 | `PROVIDER_ONLY = openai` | Payload `provider.only = ["openai"]` |
| 20.2 | `PROVIDER_QUANTIZATIONS = bf16,fp8` | Payload `provider.quantizations = ["bf16","fp8"]` |
| 20.3 | `PROVIDER_MAX_PRICE_PROMPT = 5` | Payload `provider.max_price.prompt = 5` |
| 20.4 | `SERVICE_TIER = flex` | Payload top-level `service_tier = "flex"` |
| 20.5 | `ZDR_ENFORCE = true` | Payload `provider.zdr = true` |

---

## 21. Web search, generation ID, cost (v1.6)

| # | Action | Expected result |
|---|--------|-----------------|
| 21.1 | `ENABLE_WEB_SEARCH = true` | Payload `plugins` contains a `web` entry with `max_results` / domain filters |
| 21.2 | `WEB_SEARCH_INCLUDE_DOMAINS = example.com` | Web plugin carries the allowlist |
| 21.3 | `SHOW_GENERATION_ID = true`, non-stream | Response ends with `*Generation ID: gen-…*` |
| 21.4 | `SHOW_GENERATION_ID = true`, streaming | Footer still appears at end of the stream |
| 21.5 | `SHOW_COST_INFO = true`, streaming | Cost line appears (payload sends `usage.include=true`); cached-token split shown when reported |

---

## 22. Variant routing (v1.5)

| # | Action | Expected result |
|---|--------|-----------------|
| 22.1 | `MODEL_VARIANTS = openai/gpt-4o:nitro` | A virtual `GPT-4o Nitro` row appears in the selector with the OpenAI icon |
| 22.2 | `MODEL_VARIANTS = unknown/model:nitro` | Silently skipped (base not in catalog), no error |
| 22.3 | `MODEL_VARIANTS = openai/gpt-4o:bogus` | Unknown tag dropped |

---

## 23. Referer override (v1.5)

| # | Action | Expected result |
|---|--------|-----------------|
| 23.1 | `HTTP_REFERER_OVERRIDE = https://my.app` | `HTTP-Referer` header = `https://my.app` |
| 23.2 | `HTTP_REFERER_OVERRIDE` with CR/LF or non-http value | Ignored; falls back to `WEBUI_URL`/default (no header injection) |

---

## 24. Per-user valves & key encryption (v1.7)

| # | Action | Expected result |
|---|--------|-----------------|
| 24.1 | With `WEBUI_SECRET_KEY` set, save an API key in admin Valves, then inspect the stored function valves in OWUI's DB | Stored `OPENROUTER_API_KEY` is ciphertext prefixed `encrypted:` (not the raw `sk-or-...` key) |
| 24.2 | Chat with the encrypted key | Request succeeds — the key is decrypted only for the `Authorization` header |
| 24.3 | As a non-admin user, set a personal key under Valves → User Valves, then chat | Request uses the user's own key (verify via that key's OpenRouter usage/credits) |
| 24.4 | As a user, leave the User Valves key blank but set `REASONING_EFFORT = high` | Request inherits the admin key but uses the user's reasoning effort |
| 24.5 | Two users with different User Valves chat concurrently | Each request uses that user's own settings; neither leaks into the other (admin valves unchanged) |
| 24.6 | Unset `WEBUI_SECRET_KEY` (or remove `cryptography`) and load the pipe | Key stored/used as plaintext; one-time `[OpenRouter Pipe] API key stored in plaintext (...)` warning; pipe still works |

---

## 25. Native tool calling & remaining credit (v1.8)

| # | Action | Expected result |
|---|--------|-----------------|
| 25.1 | Enable Function Calling: Native, give the model a tool, ask something that needs it (non-streaming) | Tool runs; model's final answer uses the tool result |
| 25.2 | Same as 25.1 but streaming | Answer streams after the tool executes; tool-call internals not shown as content |
| 25.3 | A prompt that triggers multiple tools in one round | Tools execute in parallel; all results fed back |
| 25.4 | A tool that raises / bad args | Error returned to the model as the tool result; turn does not crash |
| 25.5 | Force a tool loop beyond `MAX_TOOL_ITERATIONS` | Loop stops at the cap with a `Tool calling stopped: reached MAX_TOOL_ITERATIONS.` note |
| 25.6 | Set `SHOW_REMAINING_CREDIT = true`, chat with a limited key | Response shows `OpenRouter API-key limit remaining: $…`; repeat within ~60s makes no extra `/key` call; unlimited keys omit it |

---

## 26. Dedicated speech/TTS

| # | Action | Expected result |
|---|--------|-----------------|
| 26.1 | Select a speech model; send markdown, emoji and a code block | Voice reads cleaned prose, not markup or code |
| 26.2 | Set `TTS_SOURCE` to `auto`, `user`, then `assistant` | Correct source is spoken; prior media embeds skipped |
| 26.3 | Use a valid `[voice=NAME]` directive and set `AUDIO_OUTPUT_SPEED` | Provider receives voice/speed; directive is not spoken |
| 26.4 | Send more than 3900 characters with `AUDIO_TTS_SPLIT=paragraphs` | Bounded chunks synthesized and concatenated into one playable clip |
| 26.5 | Regenerate identical speech in same user/chat within five minutes | Existing file reused without another synthesis job |
| 26.6 | Repeat as another user, in another chat, or after API-key rotation | Separate authorized file generated; no cross-user cached URL |
| 26.7 | Delete cached OWUI file or wait more than five minutes; regenerate | File regenerated instead of returning a stale URL |
| 26.8 | Run a slow TTS request while another user opens a chat | Event loop remains responsive |

## 27. Video and media lifecycle

| # | Action | Expected result |
|---|--------|-----------------|
| 27.1 | Generate video with background title/follow-up tasks enabled | One real video job; task calls do not submit extra paid jobs |
| 27.2 | Generate video while another request runs | Submit, poll and download do not block the event loop |
| 27.3 | Exercise HTTP errors, timeout and over-size downloads with mocks | Friendly errors, byte caps enforced and responses closed |
| 27.4 | Exercise media redirects with mocks | Redirect rejected; no redirected media request |
| 27.5 | Attach an image to a video model | The image is the first frame, or a reference when frames are unsupported |
| 27.6 | Write a public `https://….mp4` link to a video-editing model | The link is sent as `input_references` and removed from the prompt |
| 27.7 | Attach a video to a model that accepts only links | Clear message asking for a public `https://` link |
| 27.8 | Select a model that lists only `/images`; also attach an image to edit | Inline image, one `/images` request, no request for background tasks |
| 27.9 | Attach audio to a transcription model, then send text only | Transcript; then a message asking for an audio file |

## Quick pre-release checklist

- [ ] `python test_pipe.py` → 0 failed
- [ ] `python -m unittest -v test_maintenance test_alignment test_regressions` → OK
- [ ] `ruff check .` and `mypy` → PASS
- [ ] `python smoke_owui.py --base-url http://127.0.0.1:3001` → all real OWUI endpoint checks pass
- [ ] (optional, paid) explicit-model `e2e_live.py --live --budget …` → exit 0, every enabled check PASS
- [ ] CI Python matrix, both OWUI images and CodeQL pass
- [ ] `python integration_test.py --help` documents the opt-in runner; imports perform no HTTP
- [ ] Empty API key → clear error message in model selector
- [ ] Valid API key → current catalog with provider icons, without a fixed model-count assertion
- [ ] Non-streaming chat works
- [ ] Streaming chat works (token by token)
- [ ] Reasoning tokens shown with `<think>`
- [ ] `FREE_MODEL_FILTER` filters correctly (`only`/`exclude`/`all`; `:free` suffix + 0/0 pricing)
- [ ] Provider filter + inversion works
- [ ] Model prefix applied and removable
- [ ] Fallback models present in payload
- [ ] Middle-out present in payload
- [ ] Cache control applied on list-type content, and on plain-text messages for Claude models
- [ ] Provider/reasoning merge preserves privacy, options and explicit controls
- [ ] Speech carries supported privacy policy; incompatible video sends no submit
- [ ] Signed reasoning survives streamed/non-streamed native-tool rounds
- [ ] Cost footer includes all tool rounds/TTS chunks in USD
- [ ] Paid media with zero text-token prices is excluded from free-only selection
- [ ] Personal-key-only discovery and combined catalog/routing variants work
- [ ] Concurrent/disconnected TTS consumers do not duplicate synthesis
- [ ] Background media tasks and cancelled/expired video jobs terminate correctly
- [ ] Retry on timeout, no retry on 4xx errors
- [ ] Errors formatted correctly (no raw tracebacks)
- [ ] No secrets in logs or error messages
- [ ] Open WebUI internal fields removed from payload
- [ ] API key stored encrypted at rest (`encrypted:` prefix) when `WEBUI_SECRET_KEY` is set
- [ ] Per-user UserValves override admin defaults; admin key inherited when the user key is blank
- [ ] Dedicated TTS source/voice/speed/cleaning and multi-chunk synthesis work
- [ ] Cached speech never reuses another user/chat/key's file; deleted/expired files regenerate
- [ ] Speech and video leave concurrent requests responsive
- [ ] Media background tasks do not submit duplicate paid jobs
