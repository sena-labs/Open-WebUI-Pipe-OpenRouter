"""
title: OpenRouter Pipe — Full Catalog (Chat · TTS · Image · Video)
author: Sena Labs
author_url: https://github.com/sena-labs
funding_url: https://ko-fi.com/senalabs
version: 1.14.0
license: MIT
icon_url: data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAxMDAgMTAwIj48ZGVmcz48bGluZWFyR3JhZGllbnQgaWQ9ImJnIiB4MT0iMCUiIHkxPSIwJSIgeDI9IjEwMCUiIHkyPSIxMDAlIj48c3RvcCBvZmZzZXQ9IjAlIiBzdG9wLWNvbG9yPSIjNmQyOGQ5Ii8+PHN0b3Agb2Zmc2V0PSIxMDAlIiBzdG9wLWNvbG9yPSIjYTc4YmZhIi8+PC9saW5lYXJHcmFkaWVudD48L2RlZnM+PHJlY3Qgd2lkdGg9IjEwMCIgaGVpZ2h0PSIxMDAiIHJ4PSIyMCIgZmlsbD0idXJsKCNiZykiLz48cGF0aCBkPSJNMjAgNTAgQzIwIDMwLCA0MCAzMCwgNTAgMzAgTDUwIDIyIEw2OCA0MCBMNTAgNTggTDUwIDUwIEM0MCA1MCwgMzUgNDUsIDMwIDUwIEMyNSA1NSwgMjAgNzAsIDIwIDUwIFoiIGZpbGw9IndoaXRlIiBvcGFjaXR5PSIwLjk1Ii8+PGNpcmNsZSBjeD0iNzgiIGN5PSIzMCIgcj0iNyIgZmlsbD0id2hpdGUiIG9wYWNpdHk9IjAuOCIvPjxjaXJjbGUgY3g9IjgyIiBjeT0iNTAiIHI9IjciIGZpbGw9IndoaXRlIiBvcGFjaXR5PSIwLjk1Ii8+PGNpcmNsZSBjeD0iNzgiIGN5PSI3MCIgcj0iNyIgZmlsbD0id2hpdGUiIG9wYWNpdHk9IjAuOCIvPjxsaW5lIHgxPSI2OCIgeTE9IjQwIiB4Mj0iNzYiIHkyPSIzMiIgc3Ryb2tlPSJ3aGl0ZSIgc3Ryb2tlLXdpZHRoPSIyIiBvcGFjaXR5PSIwLjUiLz48bGluZSB4MT0iNjgiIHkxPSI0MCIgeDI9Ijc2IiB5Mj0iNTAiIHN0cm9rZT0id2hpdGUiIHN0cm9rZS13aWR0aD0iMiIgb3BhY2l0eT0iMC41Ii8+PGxpbmUgeDE9IjY4IiB5MT0iNDAiIHgyPSI3NiIgeTI9IjY4IiBzdHJva2U9IndoaXRlIiBzdHJva2Utd2lkdGg9IjIiIG9wYWNpdHk9IjAuNSIvPjwvc3ZnPg==
required_open_webui_version: 0.11.4
requirements: requests>=2.32.4, pydantic>=2.0
description: Full OpenRouter catalog in Open WebUI with streaming chat, reasoning, provider routing, fallbacks, citations, ZDR, prompt caching, cost/credit footers and native tool calling. Compatible image, audio and video outputs are re-hosted as OWUI files and rendered inline. Dedicated TTS uses /audio/speech with text cleaning, splitting, provider-aware voices, speed and source selection. TTS cache is isolated by user, chat, endpoint and API key, expires after five minutes and regenerates deleted files. Speech and video HTTP transport runs off the event loop; media redirects are rejected and downloads are byte-capped. Per-user Valves support personal API keys with optional Fernet encryption at rest. Image-only models use /images, video models accept image, audio and video inputs, and transcription models read the attached audio. Embedding, reranking and decision models are discovery-only catalog entries, not chat endpoints.
"""

import asyncio
import base64
import colorsys
import copy
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import email.utils
import hashlib
import inspect
import json
import math
import os
import random
import re
import secrets
import struct
import threading
import time
import zlib
from typing import Any, AsyncGenerator, Callable, Generator, List, Optional, Union
from urllib import parse as urlparse
from urllib.parse import urlsplit

import requests
from pydantic import BaseModel, ConfigDict, Field, field_validator

# Keys injected by Open WebUI internals — must not be forwarded to OpenRouter
_OWUI_INTERNAL_KEYS = frozenset(
    {
        "chat_id",
        "title",
        "task",
        "task_id",
        "features",
        "citations",
        "metadata",
        "files",
        "tool_ids",
        "session_id",
        "message_id",
    }
)

_CITATION_RE = re.compile(r"\[(\d+)\]")

# API path constants
_API_PATH_MODELS = "/models"
_API_PATH_CHAT = "/chat/completions"
_API_PATH_VIDEOS = "/videos"
_API_PATH_AUDIO_SPEECH = "/audio/speech"
_API_PATH_TRANSCRIPTIONS = "/audio/transcriptions"
_API_PATH_IMAGES = "/images"
_API_PATH_ZDR_ENDPOINTS = "/endpoints/zdr"
_API_PATH_CREDITS = "/credits"
_API_PATH_KEY = "/key"
_DEFAULT_BASE = "https://openrouter.ai/api/v1"

_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})

# Pre-compiled at module load time so the image-materialize hot path
# doesn't pay re.compile() cost on every stream finalize.
_DATA_IMAGE_RE = re.compile(r"data:(image/[A-Za-z0-9.+-]+);base64,(.+)", re.DOTALL)

# Hard caps on the bytes we accept from upstream media downloads. OpenRouter
# CDN-served video/audio is bounded in practice (Veo 4K ~50 MB, Lyria full
# song ~5 MB), so 100 MB / 50 MB give us comfortable headroom while still
# preventing a malicious upstream from exhausting OWUI worker memory by
# streaming an oversize blob.
_VIDEO_MAX_BYTES = 100 * 1024 * 1024
_AUDIO_MAX_BYTES = 50 * 1024 * 1024
_IMAGE_MAX_BYTES = 20 * 1024 * 1024
_IMAGE_MAX_COUNT = 16
_TTS_INPUT_MAX_CHARS = 100_000
# OpenRouter rejects larger inline uploads on /audio/transcriptions.
_TRANSCRIPTION_MAX_BYTES = 25 * 1024 * 1024
# One image or transcript can take minutes in a single response, and a request
# abandoned early is still billed.
_MEDIA_MIN_TIMEOUT = 300
_VIDEO_META_TTL = 3600
# Keep long network reads out of OWUI's shared worker pool. Submission is gated
# asynchronously, so the executor's work queue cannot grow without a bound.
# A chat stream holds a worker while it waits for the next token, so this is also
# the number of chats that can wait on slow models at once.
_IO_WORKERS = 64
_IO_EXECUTOR = ThreadPoolExecutor(max_workers=_IO_WORKERS, thread_name_prefix="openrouter-io")
# Model discovery has its own workers: slow chat streams can hold every
# _IO_EXECUTOR slot, and OWUI's model list must not wait for them.
_CATALOG_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="openrouter-catalog")

# MIME whitelists used post-download. The pipe always knows what modality
# it just generated, so it doesn't need to trust the upstream Content-Type
# header (a compromised relay could spoof it to coerce OWUI to render the
# bytes as a different type).
_VIDEO_MIME_WHITELIST = frozenset(
    {
        "video/mp4",
        "video/webm",
        "video/quicktime",
        "video/x-matroska",
    }
)
_AUDIO_MIME_WHITELIST = frozenset(
    {
        "audio/mpeg",
        "audio/mp3",
        "audio/wav",
        "audio/x-wav",
        "audio/flac",
        "audio/ogg",
        "audio/opus",
        "audio/aac",
        "audio/mp4",
    }
)

# Audio format → MIME content-type map. Centralised so the format table
# stays in one place and the upload helpers can't drift apart.
_AUDIO_FORMAT_TO_MIME = {
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "flac": "audio/flac",
    "opus": "audio/ogg",
    "ogg": "audio/ogg",
    "pcm16": "audio/wav",  # PCM gets wrapped in a WAV container before upload
    "aac": "audio/aac",
    "m4a": "audio/mp4",
}

# Attached media MIME type → /audio/transcriptions `format`.
_TRANSCRIPTION_FORMATS = {
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/wav": "wav",
    "audio/wave": "wav",
    "audio/x-wav": "wav",
    "audio/vnd.wave": "wav",
    "audio/flac": "flac",
    "audio/x-flac": "flac",
    "audio/ogg": "ogg",
    "audio/opus": "ogg",
    "audio/webm": "webm",
    "video/webm": "webm",
    "audio/aac": "aac",
    "audio/mp4": "m4a",
    "audio/m4a": "m4a",
    "audio/x-m4a": "m4a",
    "video/mp4": "mp4",
}

# Links to audio/video files that a video prompt may carry as references.
_VIDEO_LINK_EXTENSIONS = ("mp4", "mov", "webm")
_MEDIA_LINK_RE = re.compile(
    r"https://[^\s<>\"'()\[\]]{1,2000}?\.(mp4|mov|webm|mp3|wav|m4a|aac|flac|ogg)"
    r"(?![\w/-]|\.\w)(?:\?[^\s<>\"'()\[\]]{0,2000}[^\s<>\"'()\[\].,;!?])?",
    re.IGNORECASE,
)

# Request fields of /images that a caller may set through the chat body.
_IMAGE_BODY_KEYS = (
    "aspect_ratio",
    "background",
    "frame_count",
    "frame_duration_ms",
    "n",
    "output_compression",
    "output_format",
    "quality",
    "resolution",
    "seed",
    "size",
)
_IMAGE_PROVIDER_KEYS = frozenset(
    {
        "allow_fallbacks",
        "data_collection",
        "ignore",
        "only",
        "options",
        "order",
        "sort",
        "zdr",
    }
)

# ── TTS text cleaning + splitting ─────────────────────────────────────────────
# A TTS/speech model reads its `input` verbatim, so raw markdown/emoji/code is
# spoken aloud ("**bold**" → "asterisk asterisk bold ..."). This mirrors Open
# WebUI's native TTS pipeline (removeEmojis + removeFormattings + <details>
# stripping in src/lib/utils/index.ts) so we speak clean prose, and adds LaTeX
# stripping (a documented gap in OWUI's own path). All patterns are compiled
# once at import time — cleaning runs on every TTS request.
_TTS_MAX_CHARS = 3900  # OpenAI-style /audio/speech input cap (~4096) with margin
# Sentences/paragraphs are grouped up to this size: fewer paid requests than one
# per sentence, with less timeout risk than requests at the full input cap.
_TTS_GROUP_CHARS = 1500
_SPEECH_CACHE_TTL = 300.0

# Strip <details>…</details> first (reasoning / tool_call / code_interpreter
# panels) so internal chain-of-thought is never spoken.
_TTS_DETAILS_RE = re.compile(r"<details[^>]*>.*?</details>", re.DOTALL | re.IGNORECASE)
# Dependency-free stand-in for JS \p{RGI_Emoji}/gv (Python's re has no RGI
# property). Broad pictograph / symbol / flag / keycap / ZWJ / VS ranges.
_TTS_EMOJI_RE = re.compile(
    "["
    "\U0001f000-\U0001faff"  # CJK symbols, emoji, pictographs, supplemental
    "\U00002600-\U000027bf"  # misc symbols + dingbats
    "\U0001f1e6-\U0001f1ff"  # regional indicators (flags)
    "\U00002190-\U000021ff"  # arrows
    "\U00002b00-\U00002bff"  # misc symbols and arrows
    "\U00002300-\U000023ff"  # misc technical (⌚, ⏰, ▶️ base)
    "\U0000fe00-\U0000fe0f"  # variation selectors
    "\U0000200d"  # zero-width joiner
    "\U000020e3"  # combining enclosing keycap
    "]+",
    flags=re.UNICODE,
)
_TTS_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")  # drop fenced code blocks
_TTS_TABLE_ROW_RE = re.compile(r"^\|.*\|$", re.MULTILINE)  # drop markdown table rows
_TTS_BOLD_RE = re.compile(r"(?:\*\*|__)(.*?)(?:\*\*|__)")  # **b** / __b__ → b
_TTS_STRIKE_RE = re.compile(r"~~(.*?)~~")  # ~~s~~ → s
_TTS_ITALIC_RE = re.compile(r"(?:[*_])(.*?)(?:[*_])")  # *i* / _i_ → i
_TTS_INLINE_CODE_RE = re.compile(r"`([^`]+)`")  # `code` → code (keep text)
_TTS_LINK_RE = re.compile(r"!?\[([^\[\]]*)\](?:\([^()]+\)|\[[^\[\]]*\])")
_TTS_REF_DEF_RE = re.compile(r"^\[[^\[\]\n]+\]:[ \t]*.*$", re.MULTILINE)
_TTS_HEADER_RE = re.compile(r"^#{1,6}\s+", re.MULTILINE)  # ATX header markers
# Line markers use [ \t]*, not \s*: \s* also spans newlines, so a long run of
# blank lines would be rescanned from every line (quadratic, on the event loop).
_TTS_BULLET_RE = re.compile(r"^[ \t]*[-*+]\s+", re.MULTILINE)  # bullet markers
_TTS_NUMLIST_RE = re.compile(r"^[ \t]*\d+\.\s+", re.MULTILINE)  # numbered-list markers
_TTS_QUOTE_RE = re.compile(r"^[ \t]*>[> ]*", re.MULTILINE)  # blockquote markers
_TTS_FOOTNOTE_RE = re.compile(r"\[\^[^\]]*\]")  # footnote refs
# LaTeX / math — read character-by-character by TTS otherwise. OWUI does NOT
# strip these; we do. Block forms first so the inline pass can't nibble them.
_TTS_LATEX_BLOCK_RE = re.compile(r"\$\$[\s\S]*?\$\$")
_TTS_LATEX_BRACK_RE = re.compile(r"\\\[[\s\S]*?\\\]")
_TTS_LATEX_PAREN_RE = re.compile(r"\\\((.*?)\\\)", re.DOTALL)
_TTS_LATEX_INLINE_RE = re.compile(r"(?<!\\)\$(?![\d\s$])[^$\n]*[^\s$]\$(?!\d)")
# Our own media embeds (and their <div> wrapper) — so a TTS reply is never
# fed back as text to be "spoken" on the next turn (TTS_SOURCE=auto).
_TTS_MEDIA_EMBED_RE = re.compile(r"<(audio|video)[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
_TTS_DIV_TAG_RE = re.compile(r"</?div[^>]*>", re.IGNORECASE)
_TTS_MULTINEWLINE_RE = re.compile(r"\n{2,}")
_TTS_MULTISPACE_RE = re.compile(r"[ \t]{2,}")
# Splitting: sentence-ish (after . ! ? or on newlines) vs paragraph (newlines).
_TTS_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_TTS_PARAGRAPH_SPLIT_RE = re.compile(r"\n+")
# Optional per-message voice directive, e.g. "[voice=nova] read this".
_TTS_VOICE_DIRECTIVE_RE = re.compile(r"\[voice\s*=\s*([^\]]+)\]", re.IGNORECASE)
# Content-Type tokens that mean the provider returned raw PCM despite our mp3
# request (e.g. Gemini-TTS via OpenRouter). We wrap those in a WAV container.
_TTS_PCM_CT_TOKENS = ("pcm", "l16", "raw", "x-raw")


def _env_float(name: str) -> Optional[float]:
    """Parse an optional float env var; blank/invalid → None."""
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
        return value if math.isfinite(value) else None
    except ValueError:
        return None


def _env_number(name: str, default, minimum=0, maximum=None):
    """Parse bounded numeric defaults without logging an environment value."""
    try:
        value = type(default)(os.getenv(name, str(default)))
        if not math.isfinite(value) or value < minimum:
            raise ValueError
        if maximum is not None and value > maximum:
            raise ValueError
        return value
    except (ValueError, TypeError, OverflowError):
        print(f"[OpenRouter Pipe] Invalid {name}; using its documented default")
        return default


def _resolved_api_key(value: str) -> str:
    """Normalize credentials and reject control characters before transport."""
    key = EncryptedStr.decrypt(value or "").strip()
    if key.startswith(_ENC_PREFIX) or any(ord(c) < 33 or ord(c) == 127 for c in key):
        raise ValueError("API key could not be decoded or contains invalid characters")
    return key


def _log_error(label: str, exc: BaseException) -> None:
    """Exception messages may contain bearer headers, URLs or user content."""
    print(f"[OpenRouter Pipe] {label}: {type(exc).__name__}")


def _safe_detail(value) -> str:
    """Bound upstream diagnostics and redact common credential representations."""
    text = str(value)[:500]
    return re.sub(r"(?i)bearer\s+[^\s'\"<>]+|sk-or-[^\s'\"<>]+", "[redacted]", text)


def _media_credit_error(data) -> str:
    """Explain a 402 on a media request, which can happen with a positive balance."""
    err = data.get("error") if isinstance(data, dict) else None
    details = err.get("metadata") if isinstance(err, dict) else None
    reason = details.get("reason") if isinstance(details, dict) else None
    if reason == "in_flight_budget_exhausted":
        return (
            "OpenRouter Error: Other running requests are using your OpenRouter budget (HTTP 402)."
            " Wait for them to finish and try again."
        )
    if reason == "weight_exceeds_budget":
        return (
            "OpenRouter Error: OpenRouter reserves more than your balance allows for this request"
            " (HTTP 402). Top up your account, or ask for a shorter or lower-resolution result."
        )
    return (
        "OpenRouter Error: Insufficient credits (HTTP 402). "
        "Top up your OpenRouter account or pick a cheaper model."
    )


def _strip_delimited(text: str, opening: str, closing: str, keep_inner: bool = False) -> str:
    """Linear scan: unclosed blocks are removed, not retried at every opener."""
    pieces = []
    cursor = 0
    while True:
        start = text.find(opening, cursor)
        if start < 0:
            pieces.append(text[cursor:])
            break
        pieces.append(text[cursor:start])
        end = text.find(closing, start + len(opening))
        if end < 0:
            break
        if keep_inner:
            pieces.append(text[start + len(opening) : end])
        cursor = end + len(closing)
    return "".join(pieces)


# Allowed citation URL schemes. OWUI emits citation events to the frontend
# verbatim; ``javascript:``, ``data:``, ``vbscript:`` URLs would let an
# attacker-controlled upstream citation execute script in the chat UI.
_CITATION_ALLOWED_SCHEMES = frozenset({"http", "https"})
_MAX_RETRY_AFTER = 60.0  # cap (seconds) — a huge Retry-After must not hang the request

# Sentinel used with asyncio.to_thread(next, it, _STREAM_DONE) to detect
# exhausted sync generators without raising StopIteration across thread boundaries.
_STREAM_DONE = object()

# Beta header for Claude's interleaved-thinking + tool-use mode.
# https://docs.anthropic.com/en/docs/build-with-claude/extended-thinking
_ANTHROPIC_INTERLEAVED_THINKING_BETA = "interleaved-thinking-2025-05-14"

# OpenRouter variant suffixes that route to specialized providers/profiles.
# https://openrouter.ai/docs/features/preset-routing
_RECOGNISED_VARIANT_TAGS = frozenset(
    {"free", "thinking", "online", "nitro", "floor", "exacto", "extended"}
)
_ROUTING_VARIANT_TAGS = frozenset({"online", "nitro", "floor", "exacto"})
_CATALOG_VARIANT_TAGS = frozenset({"free", "batch", "thinking", "extended"})
_REASONING_EFFORTS = frozenset({"max", "xhigh", "high", "medium", "low", "minimal", "none"})

# Cache TTL for model list (seconds)
_MODELS_CACHE_TTL = 300.0  # 5 minutes

# Cache TTL for the OpenRouter provider registry (seconds).
# Refreshed periodically so transient fetch failures and CDN path changes
# are recovered automatically without restarting the pipe.
_PROVIDER_REGISTRY_TTL = 3600.0  # 1 hour

# Back-off TTL used when the registry fetch fails or returns non-200.
# Shorter than the success TTL so transient failures are retried sooner
# without hammering the OpenRouter API.
_PROVIDER_REGISTRY_FAIL_TTL = 300.0  # 5 minutes

# OpenRouter's frontend provider registry — gives us icon URLs for ~70 providers
# (hosted SVG/PNG when available, gstatic favicons otherwise). Used as a
# dynamic fallback when a model's author isn't in _PROVIDER_ICONS.
_PROVIDER_REGISTRY_URL = "https://openrouter.ai/api/frontend/v1/all-providers"

# Provider icons — synced into the Open WebUI Models database by
# _sync_model_icons() so the frontend can serve them via
# /models/model/profile/image.  Disable with SYNC_PROVIDER_ICONS = False.
# Hardcoded fast path for top model authors; everything else is auto-discovered
# via _load_provider_registry().
# URLs verified against https://openrouter.ai/images/icons/ (May 2025).
_PROVIDER_ICONS = {
    "openai": "https://openrouter.ai/images/icons/OpenAI.svg",
    "anthropic": "https://openrouter.ai/images/icons/Anthropic.svg",
    "google": "https://openrouter.ai/images/icons/GoogleGemini.svg",
    "meta-llama": "https://openrouter.ai/images/icons/Meta.png",
    "mistralai": "https://openrouter.ai/images/icons/Mistral.png",
    "amazon": "https://openrouter.ai/images/icons/Bedrock.svg",
    "deepseek": "https://openrouter.ai/images/icons/DeepSeek.png",
    "cohere": "https://openrouter.ai/images/icons/Cohere.png",
    "perplexity": "https://openrouter.ai/images/icons/Perplexity.svg",
    "qwen": "https://openrouter.ai/images/icons/Qwen.png",
    "microsoft": "https://openrouter.ai/images/icons/Microsoft.svg",
    "fireworks": "https://openrouter.ai/images/icons/Fireworks.png",
    "moonshotai": "https://openrouter.ai/images/icons/MoonshotAI.png",
    # Verified May 2026 — additional OpenRouter-hosted provider icons.
    "thedrummer": "https://openrouter.ai/images/icons/TheDrummer.png",
    "ibm-granite": "https://openrouter.ai/images/icons/IBMGranite.svg",
    "nex-agi": "https://openrouter.ai/images/icons/NexAGI.svg",
    # Verified May 2026 — providers absent from the OpenRouter icon CDN,
    # mapped to their official brand favicon or HuggingFace org avatar
    # (probed via the HF `/api/{users|organizations}/<slug>/overview`
    # endpoint's ``avatarUrl`` field). For community model authors with no
    # corporate site, the HF avatar is the most authoritative public icon.
    "nousresearch": "https://cdn-avatars.huggingface.co/v1/production/uploads/6317aade83d8d2fd903192d9/tPLjYEeP6q1w0j_G2TJG_.png",
    "bytedance-seed": "https://cdn-avatars.huggingface.co/v1/production/uploads/6535c9e88bde2fae19b6fb25/flkDUqd_YEuFsjeNET3r-.png",
    "bytedance": "https://cdn-avatars.huggingface.co/v1/production/uploads/6535c9e88bde2fae19b6fb25/0clr54wj5Ly-RkYU9OXPp.png",
    "sao10k": "https://cdn-avatars.huggingface.co/v1/production/uploads/64be6a5376a6e2efccc638c1/gvRRLHsicTCxpURJeQDv3.jpeg",
    "sentence-transformers": "https://www.sbert.net/_static/logo.png",
    "openrouter": "https://openrouter.ai/apple-touch-icon.png",
    "inclusionai": "https://cdn-avatars.huggingface.co/v1/production/uploads/662e1f9da266499277937d33/fyKuazRifqiaIO34xrhhm.jpeg",
    "baai": "https://cdn-avatars.huggingface.co/v1/production/uploads/1664511063789-632c234f42c386ebd2710434.png",
    "intfloat": "https://huggingface.co/avatars/5a1ee74c2dbe349a6ec9843a1599d281.svg",
    "tencent": "https://cdn-avatars.huggingface.co/v1/production/uploads/5dd96eb166059660ed1ee413/Lp3m-XLpjQGwBItlvn69q.png",
    "zyphra": "https://cdn-avatars.huggingface.co/v1/production/uploads/noauth/jxR_DdbmmulkyLubYqfMv.png",
    "thenlper": "https://cdn-avatars.huggingface.co/v1/production/uploads/616adb8578833ce5997e441a/Oy5YkTaCMq-FEc0k3FTMd.jpeg",
    "allenai": "https://allenai.org/favicon.ico",
    "kwaipilot": "https://cdn-avatars.huggingface.co/v1/production/uploads/6438cc09c04b3b996ea73196/izeqDmgIB27KPxPkisPSF.png",
    "deepcogito": "https://cdn-avatars.huggingface.co/v1/production/uploads/5fe16a29e69f7b521398f73b/qKx7SKgZrs0y5YbbQZcdQ.png",
    "gryphe": "https://cdn-avatars.huggingface.co/v1/production/uploads/64ae4107ad6218d51a2a7d0c/3dcor68aYBKEcTlOUHJpK.png",
    "essentialai": "https://cdn-avatars.huggingface.co/v1/production/uploads/66f59888850df13c40e41e03/16cvhTq9ynO67ItUU-75e.png",
    "undi95": "https://cdn-avatars.huggingface.co/v1/production/uploads/63ab1241ad514ca8d1430003/d-43TcOxG-zqAbzrH2m7H.png",
    "cognitivecomputations": "https://www.gravatar.com/avatar/506bfc052d479937a4f87a78e227de47?d=retro&size=128",
    "writer": "https://cdn-avatars.huggingface.co/v1/production/uploads/1625001569797-60db8b5ad8b4797b129145d5.png",
    "anthracite-org": "https://cdn-avatars.huggingface.co/v1/production/uploads/658a46cbfb9c2bdfae75b3a6/HDYkduzAwQRNHuRl5eYdP.png",
    "prime-intellect": "https://cdn-avatars.huggingface.co/v1/production/uploads/61e020e4a343274bb132e138/H2mcdPRWtl4iKLd-OYYBc.jpeg",
    "canopylabs": "https://cdn-avatars.huggingface.co/v1/production/uploads/61840329647c869d57b0c5b3/OAOpnZvDFkcaAmc2P2EkZ.png",
    "hexgrad": "https://cdn-avatars.huggingface.co/v1/production/uploads/6629552c96f529a39bac7c89/EaoEz4WH2VoE5twl2oJie.png",
    "sesame": "https://cdn-avatars.huggingface.co/v1/production/uploads/63170e08c92fd6fee316ee60/ytNeAB_Zte8zbkPoGSFQ3.jpeg",
    # Providers that DO appear in OpenRouter's registry as gstatic favicons
    # but whose extracted website URL returns a 404 on /favicon.ico (so
    # USE_PROVIDER_DOMAIN_FAVICON can't help). HEAD-checked May 2026.
    # Resolved via the same HuggingFace API lookup as the entries above.
    "inflection": "https://cdn-avatars.huggingface.co/v1/production/uploads/noauth/MHmBn86vnJsYkW56rXoIK.png",
    "baidu": "https://cdn-avatars.huggingface.co/v1/production/uploads/64f187a2cc1c03340ac30498/TYYUxK8xD1AxExFMWqbZD.png",
    "stepfun": "https://cdn-avatars.huggingface.co/v1/production/uploads/644f7e6233ac8f46fa0b9e26/CmF2ocXhkr2UtHXgmwq7-.png",
    "rekaai": "https://cdn-avatars.huggingface.co/v1/production/uploads/67cfd5c7a9e354203d6904ec/ArJ3mrKcYxCEV23zbk7E8.jpeg",
    "relace": "https://cdn-avatars.huggingface.co/v1/production/uploads/665fa199c42cab782fad690f/F0ZGiyMFntzLaj27v_Rxx.png",
    "aion-labs": "https://cdn-avatars.huggingface.co/v1/production/uploads/6162fe6070554df7422ef77a/Kg29B09itIWEN8o6YfvW4.png",
    "arcee-ai": "https://cdn-avatars.huggingface.co/v1/production/uploads/6435718aaaef013d1aec3b8b/GZPnGkfMn8Ino6JbkL4fJ.png",
    "inception": "https://cdn-avatars.huggingface.co/v1/production/uploads/6429100588215cee63b9334e/YzcaVzr2ZWhmc5e2dgkgC.png",
    "liquid": "https://cdn-avatars.huggingface.co/v1/production/uploads/61b8e2ba285851687028d395/EsTgVtnM2IqVRKgPdfqcB.png",
    "z-ai": "https://cdn-avatars.huggingface.co/v1/production/uploads/62dc173789b4cf157d36ebee/i_pxzM2ZDo3Ub-BEgIkE9.png",
    "alfredpros": "https://cdn-avatars.huggingface.co/v1/production/uploads/1664992250278-noauth.jpeg",
    "upstage": "https://cdn-avatars.huggingface.co/v1/production/uploads/649144feeb13c70f7671c603/bUxWC5jKltd-MyrrCNCv5.png",
    # Providers whose website /favicon.ico returns text/html (SPA index) or
    # empty bytes — provider-domain favicon fallback is useless for them
    # because OWUI's frontend would render a broken image. HEAD-checked
    # May 2026 against the HuggingFace avatar URL instead.
    "ai21": "https://cdn-avatars.huggingface.co/v1/production/uploads/67baf6e5489cb4dc98a4bff4/9Rkvk1VGhK1woxWvhqDyb.png",
    "mancer": "https://huggingface.co/avatars/6ac61107e7607ba38d7a51dffb0b4702.svg",
    # Verified October 2026 — author favicons that 404 or do not exist, so the
    # provider-domain fallback would render a broken image. HF org avatars.
    "runway": "https://cdn-avatars.huggingface.co/v1/production/uploads/1665970599545-634cb15a4abe8405758d2e7e.jpeg",
    "thinkingmachines": "https://cdn-avatars.huggingface.co/v1/production/uploads/680a76de1b8d08640089fab0/r60-JyW_pv4llgjEyDYj9.png",
    "typesafe": "https://cdn-avatars.huggingface.co/v1/production/uploads/6ad3bdca028a3063d86159f3/LLK964sqhRoRBTEyrNJtS.webp",
    "meituan": "https://cdn-avatars.huggingface.co/v1/production/uploads/68a2a29ab9d4c5698e02c747/CDCAx7X7rXDt7xjI-DoxG.png",
    "dots-studio": "https://cdn-avatars.huggingface.co/v1/production/uploads/683f0a13218449ec8f707047/K8V6vNs42cvpaTq_s6snK.png",
    "kwaivgi": "https://cdn-avatars.huggingface.co/v1/production/uploads/62f0babaef9cc6810cec02ff/sVnELkcfVo5kxg5308rkr.png",
    "prism-ml": "https://cdn-avatars.huggingface.co/v1/production/uploads/6920b71747acb07530915d41/mEaEo0tgAYZn-NB6S-nuP.png",
}

# Alias map: maps a model-author slug to a registry / hardcoded slug when
# OpenRouter splits the author into ``<base>-<suffix>`` namespaces but only
# the base appears in the icon registry. Looked up after the exact-match and
# hyphen-stripped attempts in _get_provider_icon.
_PROVIDER_SLUG_ALIASES = {
    "bytedance-seed": "bytedance",
    "rekaai": "reka",
    "google-vertex": "google",
    "gemini": "google",
    "claude": "anthropic",
    "grok": "x-ai",
    "meta": "meta-llama",
}


# 5x7 glyphs for the generated letter tile (Open WebUI rejects SVG data URIs).
_LETTER_GLYPHS = {
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01110", "10001", "10000", "10000", "10000", "10001", "01110"),
    "D": ("11110", "10001", "10001", "10001", "10001", "10001", "11110"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01110", "10001", "10000", "10111", "10001", "10001", "01111"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "I": ("01110", "00100", "00100", "00100", "00100", "00100", "01110"),
    "J": ("00111", "00010", "00010", "00010", "00010", "10010", "01100"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "Q": ("01110", "10001", "10001", "10001", "10101", "10010", "01101"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
    "W": ("10001", "10001", "10001", "10101", "10101", "11011", "10001"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "Z": ("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("00110", "01000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00010", "01100"),
    "?": ("01110", "10001", "00001", "00010", "00100", "00000", "00100"),
}


def _is_safe_url(url: object) -> bool:
    """Return True only for http:// and https:// URLs."""
    return isinstance(url, str) and url.lower().startswith(("http://", "https://"))


def _is_owui_managed_icon(url: str) -> bool:
    """Return True if the icon URL was set by OWUI or our sync logic.

    data: URLs are the pipe's own SVG icon that OWUI assigns as default to all
    manifold child models. ``/static/favicon.png`` and any ``/static/``
    asset path are the OWUI server-default placeholders served from the
    backend (more recent OWUI versions). ``openrouter.ai/images/models/``
    and ``openrouter.ai/images/icons/`` are the OpenRouter-hosted provider
    icons we write (the former was the old path, superseded by the latter).
    ``t0.gstatic.com/faviconV2`` URLs are the gstatic favicons returned by
    OpenRouter's provider registry for providers without a hosted icon —
    we write those too as part of icon auto-discovery, so they must remain
    overwriteable when OpenRouter updates its mapping. Any other URL is
    assumed to be a user-set custom icon and must not be overwritten.
    """
    if (
        not url
        or url.startswith("data:")
        or url.startswith("/static/")
        or url.startswith("https://openrouter.ai/images/models/")
        or url.startswith("https://openrouter.ai/images/icons/")
        # Require the query string ("?") so a user-set bare gstatic URL isn't
        # misclassified — real faviconV2 icons always carry query params.
        or url.startswith("https://t0.gstatic.com/faviconV2?")
    ):
        return True
    # CDN hosts and /favicon.ico alone do not establish ownership. New writes
    # carry an exact provenance marker in ModelMeta, checked by the sync path.
    return False


def _insert_citations(text: str, citations: Optional[List[str]]) -> str:
    """Replace [n] references with markdown links (only safe HTTP URLs)."""
    if not citations or not text:
        return text

    def _replace(match_obj):
        try:
            idx = int(match_obj.group(1)) - 1
            if 0 <= idx < len(citations) and _is_safe_url(citations[idx]):
                safe_url = citations[idx].replace(")", "%29")
                return f"[[{idx + 1}]]({safe_url})"
        except (ValueError, IndexError):
            pass
        return match_obj.group(0)

    try:
        return _CITATION_RE.sub(_replace, text)
    except Exception as exc:  # pragma: no cover
        _log_error("Citation injection error", exc)
        return text


_CITATION_SANITIZE_RE = re.compile(r"[`\r\n]")


def _format_citation_list(citations: Optional[List[str]]) -> str:
    if not citations:
        return ""
    rendered = "\n".join(
        f"{idx + 1}. {_CITATION_SANITIZE_RE.sub('', str(url))}" for idx, url in enumerate(citations)
    )
    return f"\n\n---\nCitations:\n{rendered}"


def _collect_citations(*objects) -> list:
    """Normalize legacy URL lists and standard url_citation annotations."""
    citations = []
    for obj in objects:
        if not isinstance(obj, dict):
            continue
        for url in obj.get("citations") or []:
            if _is_safe_url(url) and url not in citations:
                citations.append(url)
        for item in obj.get("annotations") or []:
            if not isinstance(item, dict):
                continue
            block = item.get("url_citation")
            url = block.get("url") if isinstance(block, dict) else None
            if _is_safe_url(url) and url not in citations:
                citations.append(url)
    return citations


def _iter_sse(response):
    """Read SSE data fields with optional space and bounded multiline events."""
    fields: list[str] = []
    size = 0
    for raw in response.iter_lines(chunk_size=512):
        line = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        if not line:
            fields.clear()
            size = 0
            continue
        if line.startswith(":") or not line.startswith("data:"):
            continue
        value = line[5:]
        if value.startswith(" "):
            value = value[1:]
        if value.strip() == "[DONE]":
            return
        if fields:
            try:
                standalone = json.loads(value)
            except json.JSONDecodeError:
                standalone = None
            if isinstance(standalone, dict):
                fields.clear()
                size = 0
        fields.append(value)
        size += len(value)
        if size > 32 * 1024 * 1024:
            raise ValueError("SSE event exceeded its size limit")
        try:
            event = json.loads("\n".join(fields))
        except json.JSONDecodeError:
            continue
        fields.clear()
        size = 0
        if not isinstance(event, dict):
            raise ValueError("SSE event must be an object")
        yield event


_CURRENCY_SYMBOLS = {
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "JPY": "¥",
    "CAD": "CA$",
    "AUD": "A$",
}


def _format_cost_info(usage: dict, currency: str = "USD") -> str:
    """Format token usage and cost from an OpenRouter usage dict.

    When the provider reports cached prompt tokens (90%+ cheaper on most
    providers), the breakdown is shown so users see the savings.
    """
    if not isinstance(usage, dict) or not usage:
        return ""

    def counter(key):
        value = usage.get(key)
        return value if isinstance(value, (int, float)) and math.isfinite(value) else None

    prompt = counter("prompt_tokens")
    completion = counter("completion_tokens")
    have_tokens = prompt is not None and completion is not None
    prompt = prompt or 0
    completion = completion or 0
    total = counter("total_tokens") or (prompt + completion)
    cost = usage.get("cost")

    # Cached prompt tokens — emitted by Anthropic prompt caching, OpenAI
    # implicit caching, and Gemini context caching. Shape varies per provider.
    cached_tokens = 0
    details = usage.get("prompt_tokens_details") or {}
    if isinstance(details, dict):
        cached_tokens = details.get("cached_tokens") or 0
    if not cached_tokens:
        cached_tokens = usage.get("cache_read_input_tokens") or 0

    if not isinstance(cached_tokens, (int, float)) or not math.isfinite(cached_tokens):
        cached_tokens = 0
    if cached_tokens:
        non_cached = max(prompt - int(cached_tokens), 0)
        token_str = (
            f"{non_cached:,} prompt + {int(cached_tokens):,} cached + "
            f"{completion:,} completion = {total:,} total"
        )
    else:
        token_str = f"{prompt:,} prompt + {completion:,} completion = {total:,} total"
    parts = [f"**Tokens:** {token_str}"] if have_tokens else []
    if not have_tokens and counter("prompt_tokens") is not None:
        parts.append(f"**Tokens:** {prompt:,} prompt · completion unavailable")
    elif not have_tokens and counter("completion_tokens") is not None:
        parts.append(f"**Tokens:** prompt unavailable · {completion:,} completion")

    if cost is not None:
        try:
            cost_f = float(cost)
            if not math.isfinite(cost_f) or cost_f < 0:
                raise ValueError
            # OpenRouter reports USD. A display preference is not an FX rate.
            symbol = "$"
            if cost_f == 0:
                cost_str = f"{symbol}0.00"
            elif cost_f < 0.0001:
                cost_str = f"{symbol}{cost_f:.6f}"
            elif cost_f < 0.01:
                cost_str = f"{symbol}{cost_f:.5f}"
            else:
                cost_str = f"{symbol}{cost_f:.4f}"
            parts.append(f"**Cost:** {cost_str}")
        except (ValueError, TypeError):
            pass
    if usage.get("cost_incomplete"):
        parts.append("cost unavailable for some rounds")

    return f"\n\n---\n*{' · '.join(parts)}*" if parts else ""


def _reported_cost(usage: object) -> bool:
    if not isinstance(usage, dict) or isinstance(usage.get("cost"), bool):
        return False
    cost = usage.get("cost")
    if cost is None:
        return False
    try:
        value = float(cost)
        return math.isfinite(value) and value >= 0
    except (TypeError, ValueError):
        return False


def _add_usage(total: dict, usage: dict) -> None:
    """Accumulate billable counters, including nested cache/reasoning details."""
    if not isinstance(usage, dict):
        return
    for key, value in usage.items():
        if isinstance(value, dict):
            target = total.setdefault(key, {})
            if isinstance(target, dict):
                _add_usage(target, value)
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            if math.isfinite(value):
                total[key] = total.get(key, 0) + value
        elif key == "cost" and isinstance(value, str):
            try:
                number = float(value)
                if math.isfinite(number):
                    total[key] = total.get(key, 0) + number
            except ValueError:
                pass


def _assistant_tool_message(message: dict, tool_calls: list) -> dict:
    """Replay protocol data, not refusal/legacy/provider response decoration."""
    result = {
        "role": "assistant",
        "content": message.get("content"),
        "tool_calls": copy.deepcopy(tool_calls),
    }
    for key in ("reasoning", "reasoning_details", "reasoning_content"):
        if message.get(key) is not None:
            result[key] = copy.deepcopy(message[key])
    return result


def _accumulate_reasoning(state: dict, details: object) -> None:
    """Assemble streaming reasoning blocks by index without changing signatures."""
    if not isinstance(details, list):
        return
    acc = state.setdefault("_reasoning_acc", {})
    for detail in details:
        if not isinstance(detail, dict):
            continue
        index = detail.get("index")
        if index is not None:
            # Indexed blocks are stream fragments: merge into one slot.
            slot = acc.setdefault(("idx", index), {})
            for key, value in detail.items():
                if key in ("text", "summary", "data") and isinstance(value, str):
                    slot[key] = slot.get(key, "") + value
                elif key not in slot or value is not None:
                    slot[key] = copy.deepcopy(value)
        else:
            # Unindexed: fragments of the same record merge into the previous
            # unindexed slot. A new id, a different type, or a previous slot
            # already sealed by its signature starts a new record. The seal is
            # read off the accumulated slot, not off the incoming fragment: a
            # trailing signature-only delta completes the block it signs, so
            # splitting it out would strand the signature away from the text
            # and providers that verify signed reasoning reject the replay.
            last = state.get("_reasoning_last")
            slot = acc.get(last) if last is not None else None
            if (
                slot is None
                or slot.get("type") != detail.get("type")
                or (detail.get("id") is not None and detail.get("id") != slot.get("id"))
                or slot.get("signature") is not None
            ):
                last = ("record", len(acc))
                slot = acc.setdefault(last, {})
                state["_reasoning_last"] = last
            for key, value in detail.items():
                if key in ("text", "summary", "data") and isinstance(value, str):
                    slot[key] = slot.get(key, "") + value
                else:
                    slot[key] = copy.deepcopy(value)
    state["reasoning_details"] = list(acc.values())


def _format_generation_id(generation_id: Optional[str]) -> str:
    """Format the OpenRouter generation ID footer.

    Users can pass the ID to ``GET /api/v1/generation?id={id}`` to retrieve
    detailed usage and routing info for any past request.
    """
    if not generation_id:
        return ""
    # Strip backticks/newlines so a malicious upstream ID can't break out of
    # the code span and inject markdown into the rendered response.
    safe = re.sub(r"[`\r\n]", "", str(generation_id))
    if not safe:
        return ""
    return f"\n\n---\n*Generation ID: `{safe}`*"


def _format_image_output(images: list) -> str:
    """Format OpenRouter image output objects as markdown image tags.

    Accepts http(s) URLs, data:image/* raster URLs, and Open WebUI internal file
    paths (``/api/v1/files/{id}/content`` — written by `_emit_image_files` after a
    successful upload). Other schemes are dropped. Closing parentheses are
    percent-encoded so they don't break the markdown image syntax.
    """
    parts = []
    for img in images or []:
        if not isinstance(img, dict):
            continue
        block = img.get("image_url")
        url = block.get("url", "") if isinstance(block, dict) else ""
        if not isinstance(url, str) or not url or len(url) > 2_000_000:
            continue
        lower = url.lower()
        allowed_data = lower.startswith(
            (
                "data:image/png",
                "data:image/jpeg",
                "data:image/jpg",
                "data:image/gif",
                "data:image/webp",
            )
        )
        allowed_relative = url.startswith("/api/v1/files/")
        if not (lower.startswith(("http://", "https://")) or allowed_data or allowed_relative):
            continue
        if any(c in url for c in "\r\n<>"):
            continue
        parts.append(f"![Generated image]({url.replace(')', '%29')})")
    return "\n\n".join(parts)


# Optional dependency: Open WebUI bundles `cryptography`. When absent (e.g. the
# pipe is imported in a bare environment) the key degrades to plaintext storage
# rather than failing — see EncryptedStr.
_Fernet: Any
try:
    from cryptography.fernet import Fernet as _FernetType

    _Fernet = _FernetType
except Exception:  # pragma: no cover - exercised only without cryptography
    _Fernet = None

_ENC_PREFIX = "encrypted:"
_ENC_WARNED = False


class EncryptedStr(str):
    """A valve value encrypted at rest in Open WebUI's database.

    Ciphertext is tagged with the ``encrypted:`` prefix. Real OpenRouter keys
    begin ``sk-or-`` so plaintext never collides with the marker. The Fernet key
    is derived from ``WEBUI_SECRET_KEY``. When that env var is missing, or the
    ``cryptography`` package is unavailable, values are stored and returned as
    plaintext (with a one-time warning) so the pipe keeps working.
    """

    @staticmethod
    def _fernet():
        global _ENC_WARNED
        secret = os.getenv("WEBUI_SECRET_KEY")
        if not secret or _Fernet is None:
            if not _ENC_WARNED:
                _ENC_WARNED = True
                reason = "WEBUI_SECRET_KEY not set" if not secret else "cryptography not installed"
                print(f"[OpenRouter Pipe] API key stored in plaintext ({reason})")
            return None
        key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())
        return _Fernet(key)

    @classmethod
    def encrypt(cls, value: str) -> str:
        if not value or value.startswith(_ENC_PREFIX):
            return value
        fernet = cls._fernet()
        if fernet is None:
            return value
        return _ENC_PREFIX + fernet.encrypt(value.encode("utf-8")).decode("utf-8")

    @classmethod
    def decrypt(cls, value: str) -> str:
        if not value or not value.startswith(_ENC_PREFIX):
            return value
        fernet = cls._fernet()
        if fernet is None:
            return value
        try:
            token = value[len(_ENC_PREFIX) :].encode("utf-8")
            return fernet.decrypt(token).decode("utf-8")
        except Exception:
            return ""


class Pipe:
    class Valves(BaseModel):
        model_config = ConfigDict(validate_default=True)
        OPENROUTER_API_KEY: str = Field(
            default=os.getenv("OPENROUTER_API_KEY", ""),
            description="OpenRouter API key",
            json_schema_extra={"input": {"type": "password"}},
        )
        OPENROUTER_BASE_URL: str = Field(
            default=os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
            description="OpenRouter base endpoint (must start with https://)",
        )
        REASONING_EFFORT: str = Field(
            default=os.getenv("OPENROUTER_REASONING_EFFORT", ""),
            description=(
                "Controls reasoning depth. Works independently of Include Reasoning. "
                "'minimal' favors fastest output, 'xhigh' requests maximum depth on "
                "supporting models."
            ),
            json_schema_extra={
                "input": {
                    "type": "select",
                    "options": [
                        {"value": "", "label": "Model default"},
                        {"value": "none", "label": "Off (when supported)"},
                        {"value": "minimal", "label": "Minimal"},
                        {"value": "low", "label": "Low"},
                        {"value": "medium", "label": "Medium"},
                        {"value": "high", "label": "High"},
                        {"value": "xhigh", "label": "Extra High"},
                        {"value": "max", "label": "Maximum"},
                    ],
                }
            },
        )
        REASONING_SUMMARY_MODE: str = Field(
            default=os.getenv("OPENROUTER_REASONING_SUMMARY_MODE", "disabled"),
            description=(
                "Reasoning summary verbosity sent as `reasoning.summary` in the "
                "request payload. 'disabled' (default) skips the field entirely; "
                "supporting models emit a concise/detailed summary block alongside "
                "their reasoning trace."
            ),
            json_schema_extra={
                "input": {
                    "type": "select",
                    "options": [
                        {"value": "disabled", "label": "Disabled"},
                        {"value": "auto", "label": "Auto"},
                        {"value": "concise", "label": "Concise"},
                        {"value": "detailed", "label": "Detailed"},
                    ],
                }
            },
        )
        REASONING_MAX_TOKENS: int = Field(
            default=_env_number("OPENROUTER_REASONING_MAX_TOKENS", 0),
            ge=0,
            description=(
                "Hard cap on reasoning tokens per response (sent as "
                "`reasoning.max_tokens`). 0 (default) leaves the cap to the "
                "provider. Useful for budget control on deep-thinking models."
            ),
        )
        INCLUDE_REASONING: bool = Field(
            default=os.getenv("OPENROUTER_INCLUDE_REASONING", "true").lower() == "true",
            description="Show model reasoning in <think> blocks. Can be used with or without Reasoning Effort",
        )
        ENABLE_ANTHROPIC_INTERLEAVED_THINKING: bool = Field(
            default=os.getenv("OPENROUTER_ANTHROPIC_INTERLEAVED_THINKING", "true").lower()
            == "true",
            description=(
                "When True and the selected model is `anthropic/...`, send the "
                "`anthropic-beta: interleaved-thinking-2025-05-14` header so Claude "
                "interleaves reasoning with tool use. No effect on other providers."
            ),
        )
        MODEL_PREFIX: Optional[str] = Field(
            default=None,
            description="Prefix shown before model names (include trailing space if needed, e.g. 'OR: ')",
        )
        MODEL_PROVIDERS: str = Field(
            default=os.getenv("OPENROUTER_MODEL_PROVIDERS", "ALL"),
            description="Provider filter (e.g. openai,google). Use ALL for all models",
        )
        INVERT_PROVIDER_LIST: bool = Field(
            default=os.getenv("OPENROUTER_INVERT_PROVIDER_LIST", "false").lower() == "true",
            description="When true the provider list becomes an exclusion list",
        )
        FREE_MODEL_FILTER: str = Field(
            # Back-compat: honour the legacy OPENROUTER_FREE_ONLY env var
            # (boolean) when the new var is unset, so installs upgrading from
            # the FREE_ONLY era don't silently start returning paid models.
            default=os.getenv(
                "OPENROUTER_FREE_MODEL_FILTER",
                "only" if os.getenv("OPENROUTER_FREE_ONLY", "").lower() == "true" else "all",
            ),
            description=(
                "Filter the catalog by free-tier status (':free' suffix or zero "
                "prompt+completion pricing). 'all' = no filter (default), "
                "'only' = keep just free models, 'exclude' = hide free models. "
                "Replaces the legacy FREE_ONLY valve (FREE_ONLY=true → 'only')."
            ),
            json_schema_extra={
                "input": {
                    "type": "select",
                    "options": [
                        {"value": "all", "label": "All"},
                        {"value": "only", "label": "Only free"},
                        {"value": "exclude", "label": "Exclude free"},
                    ],
                }
            },
        )
        TOOL_CALLING_FILTER: str = Field(
            default=os.getenv("OPENROUTER_TOOL_CALLING_FILTER", "all"),
            description=(
                "Filter the catalog by tool-calling capability "
                "(`supported_parameters` containing `tools` or `tool_choice`). "
                "'all' (default) keeps everything, 'only' restricts to tool-capable "
                "models, 'exclude' hides them."
            ),
            json_schema_extra={
                "input": {
                    "type": "select",
                    "options": [
                        {"value": "all", "label": "All"},
                        {"value": "only", "label": "Only tool-capable"},
                        {"value": "exclude", "label": "Exclude tool-capable"},
                    ],
                }
            },
        )
        MODEL_VARIANTS: str = Field(
            default=os.getenv("OPENROUTER_MODEL_VARIANTS", ""),
            description=(
                "Comma-separated `base_id:variant` entries to expose as virtual "
                "models that inherit the base model's metadata (name, icon). "
                "Routing tags: nitro, floor, exacto, online (deprecated). "
                "Catalog tags free/thinking/extended must already exist. "
                "Combined routing tags keep the catalog variant's metadata. "
                "No virtual variants are created for dedicated media models."
            ),
        )
        MODEL_CATEGORY: str = Field(
            default=os.getenv("OPENROUTER_MODEL_CATEGORY", ""),
            description=(
                "Server-side category filter for `/models` (passed as "
                "`?category=...`). Empty disables. Common values: "
                "programming, roleplay, marketing, marketing/seo, technology, "
                "science, translation, legal, finance, health, trivia, academia."
            ),
        )
        HIDE_DEPRECATED_MODELS: bool = Field(
            default=os.getenv("OPENROUTER_HIDE_DEPRECATED_MODELS", "false").lower() == "true",
            description=(
                "Hide models with a non-null `expiration_date`. When False "
                "(default), deprecated models stay visible but are tagged with "
                "a ⚠ prefix in the display name."
            ),
        )
        OUTPUT_MODALITIES: str = Field(
            default=os.getenv("OPENROUTER_OUTPUT_MODALITIES", "all"),
            description=(
                "Output modalities to fetch from OpenRouter's /models endpoint. "
                "'all' (default) lists every model — chat, TTS, audio, image, and embeddings. "
                "Use 'text' for chat-only, or a comma list e.g. 'text,audio'. "
                "Valid tokens: text, image, audio, embeddings, all."
            ),
        )
        PROVIDER_SORT: str = Field(
            default=os.getenv("OPENROUTER_PROVIDER_SORT", ""),
            description="Provider sort order: empty=default, price, throughput, latency",
            json_schema_extra={
                "input": {
                    "type": "select",
                    "options": [
                        {"value": "", "label": "Default"},
                        {"value": "price", "label": "Price"},
                        {"value": "throughput", "label": "Throughput"},
                        {"value": "latency", "label": "Latency"},
                    ],
                }
            },
        )
        PROVIDER_ORDER: str = Field(
            default=os.getenv("OPENROUTER_PROVIDER_ORDER", ""),
            description="Preferred providers, comma-separated (e.g. anthropic,openai)",
        )
        PROVIDER_IGNORE: str = Field(
            default=os.getenv("OPENROUTER_PROVIDER_IGNORE", ""),
            description="Excluded providers, comma-separated",
        )
        PROVIDER_ONLY: str = Field(
            default=os.getenv("OPENROUTER_PROVIDER_ONLY", ""),
            description=(
                "Allowlist of provider slugs to use (comma-separated). When "
                "set, OpenRouter routes only to these providers. Merged with "
                "your account-wide allowlist."
            ),
        )
        PROVIDER_QUANTIZATIONS: str = Field(
            default=os.getenv("OPENROUTER_PROVIDER_QUANTIZATIONS", ""),
            description=(
                "Comma-separated quantization filters (e.g. 'bf16,fp8'). Only "
                "endpoints serving the model at one of these precisions will "
                "be used. Common values: bf16, fp16, fp8, int8, int4."
            ),
        )
        PROVIDER_ALLOW_FALLBACKS: bool = Field(
            default=os.getenv("OPENROUTER_PROVIDER_ALLOW_FALLBACKS", "true").lower() == "true",
            description=(
                "When True (default), OpenRouter falls back to alternate "
                "providers if the primary one (or those in PROVIDER_ORDER) is "
                "unavailable. Set False to fail fast on the primary provider."
            ),
        )
        PROVIDER_MAX_PRICE_PROMPT: str = Field(
            default=os.getenv("OPENROUTER_PROVIDER_MAX_PRICE_PROMPT", ""),
            description=(
                "Maximum prompt price (USD per 1M tokens) you accept for this "
                "request, e.g. '3.0'. Empty disables. Sent as "
                "`provider.max_price.prompt`."
            ),
        )
        PROVIDER_MAX_PRICE_COMPLETION: str = Field(
            default=os.getenv("OPENROUTER_PROVIDER_MAX_PRICE_COMPLETION", ""),
            description=(
                "Maximum completion price (USD per 1M tokens) you accept for "
                "this request, e.g. '15.0'. Empty disables. Sent as "
                "`provider.max_price.completion`."
            ),
        )
        SERVICE_TIER: str = Field(
            default=os.getenv("OPENROUTER_SERVICE_TIER", ""),
            description=(
                "Service tier hint forwarded to compatible providers. "
                "OpenRouter supports 'flex' (cheaper, slower) and 'priority' "
                "(faster, costlier); empty leaves the choice to the provider."
            ),
            json_schema_extra={
                "input": {
                    "type": "select",
                    "options": [
                        {"value": "", "label": "Default"},
                        {"value": "flex", "label": "Flex (cheaper, slower)"},
                        {"value": "priority", "label": "Priority (faster)"},
                    ],
                }
            },
        )
        REQUIRE_PARAMETERS: bool = Field(
            default=os.getenv("OPENROUTER_REQUIRE_PARAMETERS", "false").lower() == "true",
            description="Restrict to providers supporting all parameters in the request (e.g., temperature, top_p). May reduce available providers",
        )
        DATA_COLLECTION: str = Field(
            default=os.getenv("OPENROUTER_DATA_COLLECTION", "allow"),
            description="Whether AI providers can use your prompts for training. 'deny' opts out of data collection",
            json_schema_extra={
                "input": {
                    "type": "select",
                    "options": [
                        {"value": "allow", "label": "Allow"},
                        {"value": "deny", "label": "Deny"},
                    ],
                }
            },
        )
        FALLBACK_MODELS: str = Field(
            default=os.getenv("OPENROUTER_FALLBACK_MODELS", ""),
            description="Fallback model IDs, comma-separated (e.g. openai/gpt-4o,anthropic/claude-3.5-sonnet)",
        )
        ENABLE_MIDDLE_OUT: bool = Field(
            default=os.getenv("OPENROUTER_ENABLE_MIDDLE_OUT", "false").lower() == "true",
            description="Automatically compress long conversations that exceed the model's context window by summarizing middle messages",
        )
        ENABLE_WEB_SEARCH: bool = Field(
            default=os.getenv("OPENROUTER_ENABLE_WEB_SEARCH", "false").lower() == "true",
            description=(
                "Attach OpenRouter's `web` plugin to every request so the "
                "model can ground answers in fresh web results. Stacks with "
                "the `:online` variant tag (provider-side) — pick one. "
                "OpenRouter charges per search call separately from tokens."
            ),
        )
        WEB_SEARCH_MAX_RESULTS: int = Field(
            default=_env_number("OPENROUTER_WEB_SEARCH_MAX_RESULTS", 5, 1, 20),
            ge=1,
            le=20,
            description="Maximum number of search results returned to the model when ENABLE_WEB_SEARCH is on.",
        )
        WEB_SEARCH_PROMPT: str = Field(
            default=os.getenv("OPENROUTER_WEB_SEARCH_PROMPT", ""),
            description=(
                "Optional custom search prompt forwarded to the search engine "
                "(`plugins[].search_prompt`). Empty uses OpenRouter's default."
            ),
        )
        WEB_SEARCH_INCLUDE_DOMAINS: str = Field(
            default=os.getenv("OPENROUTER_WEB_SEARCH_INCLUDE_DOMAINS", ""),
            description=(
                "Comma-separated domain allowlist for web search. Wildcards "
                "and path filters supported (e.g. '*.substack.com, "
                "openai.com/blog')."
            ),
        )
        WEB_SEARCH_EXCLUDE_DOMAINS: str = Field(
            default=os.getenv("OPENROUTER_WEB_SEARCH_EXCLUDE_DOMAINS", ""),
            description="Comma-separated domain denylist for web search (same format as include list).",
        )
        ENABLE_CACHE_CONTROL: bool = Field(
            default=os.getenv("OPENROUTER_ENABLE_CACHE_CONTROL", "false").lower() == "true",
            description="Enable prompt caching for Anthropic models (reduces cost on repeated long prompts). No effect on other providers",
        )
        ANTHROPIC_PROMPT_CACHE_TTL: str = Field(
            default=os.getenv("OPENROUTER_ANTHROPIC_PROMPT_CACHE_TTL", "5m"),
            description=(
                "TTL for the Anthropic ephemeral cache breakpoint when "
                "ENABLE_CACHE_CONTROL is on. '5m' (default) keeps the standard "
                "short-lived cache; '1h' costs more on cache writes but persists "
                "longer between turns."
            ),
            json_schema_extra={
                "input": {
                    "type": "select",
                    "options": [
                        {"value": "5m", "label": "5 minutes"},
                        {"value": "1h", "label": "1 hour"},
                    ],
                }
            },
        )
        ZDR_ENFORCE: bool = Field(
            default=os.getenv("OPENROUTER_ZDR_ENFORCE", "false").lower() == "true",
            description=(
                "When True, every chat request includes `provider.zdr=true` so "
                "OpenRouter rejects the call unless a Zero Data Retention "
                "endpoint is available for the chosen model."
            ),
        )
        ZDR_MODELS_ONLY: bool = Field(
            default=os.getenv("OPENROUTER_ZDR_MODELS_ONLY", "false").lower() == "true",
            description=(
                "Catalog-side filter: when True, fetch OpenRouter's "
                "`/endpoints/zdr` list and hide models without any ZDR-capable "
                "endpoint. Pairs well with ZDR_ENFORCE for end-to-end privacy "
                "guarantees."
            ),
        )
        HTTP_REFERER_OVERRIDE: str = Field(
            default=os.getenv("OPENROUTER_HTTP_REFERER", ""),
            description=(
                "Override the `HTTP-Referer` header sent to OpenRouter for app "
                "attribution (must be a full URL with scheme). Empty falls back "
                "to WEBUI_URL or http://localhost:3000."
            ),
        )
        SYNC_PROVIDER_ICONS: bool = Field(
            default=os.getenv("OPENROUTER_SYNC_ICONS", "true").lower() == "true",
            description="Automatically sync provider icons into Open WebUI's model database so they appear in the UI",
        )
        USE_GSTATIC_FAVICONS: bool = Field(
            default=os.getenv("OPENROUTER_USE_GSTATIC_FAVICONS", "false").lower() == "true",
            description="Allow registry-discovered Google gstatic favicons for providers without an OpenRouter-hosted icon. Off by default: when enabled, the browser fetches these from t0.gstatic.com on every model render, leaking the provider domain to Google",
        )
        USE_PROVIDER_DOMAIN_FAVICON: bool = Field(
            default=os.getenv("OPENROUTER_USE_PROVIDER_DOMAIN_FAVICON", "true").lower() == "true",
            description=(
                "When the OpenRouter registry only offers a gstatic favicon "
                "(blocked by USE_GSTATIC_FAVICONS=False) and no hardcoded "
                "OpenRouter-hosted icon exists, fall back to "
                "https://<provider-domain>/favicon.ico (extracted from the "
                "gstatic URL's `url=` query parameter). Privacy-preferable to "
                "gstatic — the favicon request still hits the provider's CDN "
                "but never traverses Google. The deterministic letter tile (PNG) is "
                "used only if this is also disabled or no domain is known."
            ),
        )
        REQUEST_TIMEOUT: int = Field(
            default=_env_number("OPENROUTER_REQUEST_TIMEOUT", 90, 1),
            gt=0,
            description="API request timeout in seconds",
        )
        MAX_RETRIES: int = Field(
            default=2,
            ge=0,
            description="Auto-retries on transient errors (with exponential backoff)",
        )
        VIDEO_GENERATION_TIMEOUT: int = Field(
            default=_env_number("OPENROUTER_VIDEO_GENERATION_TIMEOUT", 600, 1),
            gt=0,
            description="Max seconds to wait for an async video generation job to complete before giving up. Typical video models take 30s–5min; raise for longer clips.",
        )
        VIDEO_POLL_INTERVAL: float = Field(
            default=_env_number("OPENROUTER_VIDEO_POLL_INTERVAL", 5.0, 0.001),
            gt=0,
            description="Seconds between status polls while a video generation job is in flight (5–10s recommended).",
        )
        AUDIO_OUTPUT_FORMAT: str = Field(
            default=os.getenv("OPENROUTER_AUDIO_OUTPUT_FORMAT", "mp3"),
            description="Audio container requested from audio-output models (lyria, gpt-audio). Common: mp3, wav, flac, opus, pcm16.",
        )
        AUDIO_OUTPUT_VOICE: str = Field(
            default=os.getenv("OPENROUTER_AUDIO_OUTPUT_VOICE", "alloy"),
            description="Voice for speech synthesis. Used for gpt-audio (chat-audio) and TTS models (/audio/speech). Voice names are provider-specific, so for a dedicated TTS model the pipe auto-falls back to that model's first advertised voice when this value isn't one it accepts (dynamically read from the model's supported_voices). Set a valid per-model voice to override, or use a per-message '[voice=NAME]' directive. Ignored by music models like Lyria. OpenAI voices: alloy, echo, fable, onyx, nova, shimmer.",
        )
        AUDIO_OUTPUT_SPEED: Optional[float] = Field(
            default=_env_float("OPENROUTER_AUDIO_OUTPUT_SPEED"),
            description="Playback speed for TTS/speech models (/audio/speech), typically 0.25–4.0. Empty = provider default (1.0). A per-request 'speed' in the body overrides this.",
        )
        TTS_SOURCE: str = Field(
            default=os.getenv("OPENROUTER_TTS_SOURCE", "auto"),
            description=(
                "Which text a TTS/speech model reads aloud: 'auto' (the last "
                "assistant reply if the chat has one, else your latest message), "
                "'user' (always your latest message), or 'assistant' (always the "
                "last assistant reply)."
            ),
            json_schema_extra={
                "input": {
                    "type": "select",
                    "options": [
                        {"value": "auto", "label": "Auto (assistant reply, else user)"},
                        {"value": "user", "label": "User message"},
                        {"value": "assistant", "label": "Assistant reply"},
                    ],
                }
            },
        )
        AUDIO_TTS_SPLIT: str = Field(
            default=os.getenv("OPENROUTER_AUDIO_TTS_SPLIT", "punctuation"),
            description=(
                "Where TTS text longer than ~1500 characters is split before "
                "synthesis (chunks are concatenated back into one audio clip): "
                "'punctuation' (between sentences, default), 'paragraphs', or "
                "'none' (whitespace hard-wrap at the ~3900-char provider cap only)."
            ),
            json_schema_extra={
                "input": {
                    "type": "select",
                    "options": [
                        {"value": "punctuation", "label": "Punctuation (sentences)"},
                        {"value": "paragraphs", "label": "Paragraphs"},
                        {"value": "none", "label": "None"},
                    ],
                }
            },
        )
        SHOW_COST_INFO: bool = Field(
            default=False,
            description="Append token usage and cost to each response",
        )
        SHOW_GENERATION_ID: bool = Field(
            default=os.getenv("OPENROUTER_SHOW_GENERATION_ID", "false").lower() == "true",
            description=(
                "Append the OpenRouter generation ID to each response so it "
                "can be looked up later via `GET /generation?id=...` for "
                "audit trails and per-request usage details."
            ),
        )
        COST_CURRENCY: str = Field(
            default=os.getenv("OPENROUTER_COST_CURRENCY", "USD"),
            description="Legacy preference; actual cost and credit amounts are always shown in USD (no FX conversion)",
            json_schema_extra={
                "input": {
                    "type": "select",
                    "options": [
                        {"value": "USD", "label": "USD ($)"},
                        {"value": "EUR", "label": "EUR (€)"},
                        {"value": "GBP", "label": "GBP (£)"},
                        {"value": "JPY", "label": "JPY (¥)"},
                        {"value": "CAD", "label": "CAD (CA$)"},
                        {"value": "AUD", "label": "AUD (A$)"},
                    ],
                }
            },
        )

        RESPONSE_FORMAT: str = Field(
            default=os.getenv("OPENROUTER_RESPONSE_FORMAT", ""),
            description="Force output format when the request doesn't set one: '' (off), 'json_object' (any valid JSON), or 'json_schema' (uses RESPONSE_SCHEMA). The body's own response_format always wins.",
            json_schema_extra={
                "input": {
                    "type": "select",
                    "options": [
                        {"value": "", "label": "Off"},
                        {"value": "json_object", "label": "JSON object"},
                        {"value": "json_schema", "label": "JSON schema (use RESPONSE_SCHEMA)"},
                    ],
                }
            },
        )
        RESPONSE_SCHEMA: str = Field(
            default=os.getenv("OPENROUTER_RESPONSE_SCHEMA", ""),
            description="JSON Schema (as a JSON string) used when RESPONSE_FORMAT='json_schema'. Invalid JSON is logged and skipped. The body's own response_format always wins.",
        )
        TOOL_CHOICE: str = Field(
            default=os.getenv("OPENROUTER_TOOL_CHOICE", ""),
            description="Default tool_choice when the request doesn't set one: '' (auto/model decides), 'none', 'auto', or 'required'. The request body's own tool_choice always wins.",
            json_schema_extra={
                "input": {
                    "type": "select",
                    "options": [
                        {"value": "", "label": "Default (auto)"},
                        {"value": "none", "label": "None"},
                        {"value": "auto", "label": "Auto"},
                        {"value": "required", "label": "Required"},
                    ],
                }
            },
        )

        MAX_TOOL_ITERATIONS: int = Field(
            default=_env_number("OPENROUTER_MAX_TOOL_ITERATIONS", 5, 1),
            ge=1,
            description=(
                "Max native tool-call rounds per request before stopping. Each "
                "round = one model response containing tool_calls that the pipe "
                "executes and feeds back. Caps runaway tool loops."
            ),
        )
        SHOW_REMAINING_CREDIT: bool = Field(
            default=os.getenv("OPENROUTER_SHOW_REMAINING_CREDIT", "false").lower() == "true",
            description=(
                "Append the remaining limit of your OpenRouter API key "
                "(after the cost line). Makes one extra cached GET /key call "
                "per ~60s. Independent of Show Cost Info."
            ),
        )

        @field_validator("OPENROUTER_BASE_URL")
        @classmethod
        def _validate_base_url(cls, v: str) -> str:
            v = v.strip()
            if not v.startswith(("https://", "http://")):
                raise ValueError("Base URL must start with https:// or http://")
            return v

        @field_validator("OPENROUTER_API_KEY")
        @classmethod
        def _encrypt_api_key(cls, v: str) -> str:
            return EncryptedStr.encrypt((v or "").strip())

    class UserValves(BaseModel):
        """Per-user overrides. Each field defaults to None = inherit the admin
        Valves value. Only chat-path settings are exposed; catalog/display
        settings are admin-global because the model list has no user context.
        """

        OPENROUTER_API_KEY: Optional[str] = Field(
            default=None,
            description="Your personal OpenRouter API key. Leave blank to use the admin key.",
            json_schema_extra={"input": {"type": "password"}},
        )
        INCLUDE_REASONING: Optional[bool] = None
        REASONING_EFFORT: Optional[str] = None
        REASONING_SUMMARY_MODE: Optional[str] = None
        REASONING_MAX_TOKENS: Optional[int] = Field(default=None, ge=0)
        ENABLE_ANTHROPIC_INTERLEAVED_THINKING: Optional[bool] = None
        SERVICE_TIER: Optional[str] = None
        PROVIDER_SORT: Optional[str] = None
        PROVIDER_ORDER: Optional[str] = None
        PROVIDER_IGNORE: Optional[str] = None
        PROVIDER_ONLY: Optional[str] = None
        PROVIDER_QUANTIZATIONS: Optional[str] = None
        PROVIDER_ALLOW_FALLBACKS: Optional[bool] = None
        PROVIDER_MAX_PRICE_PROMPT: Optional[str] = None
        PROVIDER_MAX_PRICE_COMPLETION: Optional[str] = None
        REQUIRE_PARAMETERS: Optional[bool] = None
        DATA_COLLECTION: Optional[str] = None
        # ZDR_ENFORCE is intentionally admin-only: privacy policy is set
        # by the operator, not the end user. Letting a regular user flip
        # it off through UserValves would silently disable Zero Data
        # Retention routing.
        FALLBACK_MODELS: Optional[str] = None
        ENABLE_MIDDLE_OUT: Optional[bool] = None
        ENABLE_WEB_SEARCH: Optional[bool] = None
        WEB_SEARCH_MAX_RESULTS: Optional[int] = Field(default=None, ge=1, le=20)
        WEB_SEARCH_PROMPT: Optional[str] = None
        WEB_SEARCH_INCLUDE_DOMAINS: Optional[str] = None
        WEB_SEARCH_EXCLUDE_DOMAINS: Optional[str] = None
        ENABLE_CACHE_CONTROL: Optional[bool] = None
        ANTHROPIC_PROMPT_CACHE_TTL: Optional[str] = None
        HTTP_REFERER_OVERRIDE: Optional[str] = None
        REQUEST_TIMEOUT: Optional[int] = Field(default=None, gt=0)
        MAX_RETRIES: Optional[int] = Field(default=None, ge=0)
        VIDEO_GENERATION_TIMEOUT: Optional[int] = Field(default=None, gt=0)
        VIDEO_POLL_INTERVAL: Optional[float] = Field(default=None, gt=0)
        AUDIO_OUTPUT_FORMAT: Optional[str] = None
        AUDIO_OUTPUT_VOICE: Optional[str] = None
        AUDIO_OUTPUT_SPEED: Optional[float] = None
        TTS_SOURCE: Optional[str] = None
        AUDIO_TTS_SPLIT: Optional[str] = None
        SHOW_COST_INFO: Optional[bool] = None
        SHOW_GENERATION_ID: Optional[bool] = None
        COST_CURRENCY: Optional[str] = None
        RESPONSE_FORMAT: Optional[str] = None
        RESPONSE_SCHEMA: Optional[str] = None
        TOOL_CHOICE: Optional[str] = None
        MAX_TOOL_ITERATIONS: Optional[int] = Field(default=None, ge=1)
        SHOW_REMAINING_CREDIT: Optional[bool] = None

        @field_validator("OPENROUTER_API_KEY")
        @classmethod
        def _encrypt_user_api_key(cls, v):
            return EncryptedStr.encrypt(v.strip()) if v and v.strip() else None

    def __init__(self) -> None:
        self.type = "manifold"
        self.valves = self.Valves()
        self._session = requests.Session()
        # Bump connection-pool sizing — default urllib3 pool of 10 is a
        # bottleneck when many users hit the pipe at once (each stream
        # ties up a connection for the duration of the OpenRouter call).
        # max_retries=0 because _retryable_request already drives our
        # own backoff logic with Retry-After awareness.
        _pool = requests.adapters.HTTPAdapter(pool_connections=64, pool_maxsize=64, max_retries=0)
        self._session.mount("https://", _pool)
        self._session.mount("http://", _pool)
        # Cache env vars that don't change at runtime
        _raw_referer = os.getenv("WEBUI_URL", "http://localhost:3000")
        self._referer = re.sub(r"[\r\n\x00]", "", _raw_referer) or "http://localhost:3000"
        _raw_title = os.getenv("WEBUI_NAME", "OpenWebUI")
        self._title = re.sub(r"[\r\n\x00]", "", _raw_title) or "OpenWebUI"
        # Model list cache
        self._models_cache: Optional[List[dict]] = None
        self._models_cache_ts: float = 0.0
        self._models_cache_key: str = ""
        self._catalog: dict = {}
        self._model_lookup_failures: dict = {}
        self._key_validation_cache: dict = {}
        self._speech_inflight: dict = {}
        self._speech_pending: dict = {}
        self._speech_queues: dict = {}
        self._video_pending: dict = {}
        self._bootstrap_task: Optional[asyncio.Task] = None
        self._bootstrap_retry_at = 0.0
        self._catalog_refresh: Optional[asyncio.Future] = None
        self._catalog_refresh_key: str = ""
        self._io_slots = asyncio.Semaphore(_IO_WORKERS)
        # Cleaned model IDs whose architecture.output_modalities includes
        # "video". Populated during pipes(). These attribute names hold
        # frozenset instances that are SWAPPED atomically (a fresh
        # frozenset is built locally during pipes() and assigned in one
        # statement); concurrent pipe() readers see either the old set or
        # the new set, never a half-rebuilt mid-clear state.
        self._video_model_ids: frozenset = frozenset()
        # Same for audio-output models (lyria, gpt-audio, ...) served via
        # /chat/completions with modalities=["text","audio"].
        self._audio_model_ids: frozenset = frozenset()
        # Speech-output (TTS) models (kokoro, deepgram/aura, gemini-tts, ...).
        # These are NOT chat models — they ride the dedicated /audio/speech
        # endpoint (text in → raw audio bytes out), so they route separately
        # from _audio_model_ids.
        self._speech_model_ids: frozenset = frozenset()
        # {speech_model_id: [supported voice names]} harvested from each
        # model's `supported_voices` field. Voice names are provider-specific
        # (kokoro uses af_bella/am_adam, deepgram uses aura-2-thalia-en, ...),
        # so the single AUDIO_OUTPUT_VOICE valve can't be right for every
        # provider. This map lets _run_speech_generation pick a valid default
        # per model instead of blindly sending an OpenAI voice everywhere.
        # Reassigned wholesale (atomic under the GIL) on each pipes() refresh.
        self._speech_voices: dict = {}
        # Models whose provider answered 400 to response_format="mp3".
        self._tts_pcm_models: set = set()
        # Models whose provider answered 400 to any `voice` value.
        self._tts_voiceless_models: set = set()
        # {model_id: /videos/models entry}: declares accepted frame images and
        # required inputs, which the main catalog does not carry.
        self._video_meta: dict = {}
        self._video_meta_ts = 0.0
        # TTS cache is scoped to user, chat, endpoint and resolved API key.
        # Values hold (file_id, URL, monotonic timestamp); deleted files and
        # entries older than five minutes are regenerated instead of reused.
        self._speech_cache: dict = {}
        # Model IDs whose catalog `supported_parameters` include tools/tool_choice.
        # pipe() consults this before forwarding `tools`: a non-tool model 404s
        # the whole request if tools are attached. Empty = unknown (pre-fetch);
        # in that case tools are forwarded as before (don't break tool use when
        # we lack capability data). Swapped atomically on each pipes() refresh.
        self._tool_capable_ids: frozenset = frozenset()
        # Same gating for other params OpenRouter treats as HARD routing
        # constraints (404 'No endpoints found that support X' when unsupported):
        # structured outputs (response_format json_object/json_schema) and, under
        # REQUIRE_PARAMETERS, reasoning. Empty set = unknown → don't strip.
        self._structured_output_ids: frozenset = frozenset()
        self._reasoning_ids: frozenset = frozenset()
        # Models that have NO chat-capable endpoint (embeddings / rerank /
        # transcription): selecting them in the chat picker 404/400s. Maps
        # id → kind so pipe() can return a clear message instead of the raw
        # upstream error. (speech/video/audio route via their own flows.)
        self._nonchat_kind: dict = {}
        # Flip on after pipes() has run at least once for this Pipe
        # instance so pipe() doesn't keep lazy-triggering it on every
        # request when the user happens to have zero audio/video models.
        self._lazy_populated: bool = False
        # Track which model IDs already have icons synced (avoids repeated DB writes)
        self._icons_synced: set = set()
        # Lazy-loaded mirror of OpenRouter's provider registry (slug → icon URL).
        # Refreshed every _PROVIDER_REGISTRY_TTL seconds; None = not yet fetched.
        self._provider_registry: Optional[dict] = None
        self._provider_registry_ts: float = 0.0
        # Lazy-loaded set of model IDs that have at least one ZDR endpoint.
        # None = not attempted; frozenset() = attempted but failed/empty.
        self._zdr_model_ids: Optional[frozenset] = None
        self._zdr_model_ids_ts: float = 0.0
        self._zdr_cache_scope: Optional[tuple] = None
        self._zdr_cache_ttl = _PROVIDER_REGISTRY_TTL
        # Per-base/key quota cache, including negative results.
        self._credit_cache: dict = {}
        # Cache the decrypted API key + the pre-built Authorization header
        # keyed by the encrypted ciphertext, so the EncryptedStr.decrypt()
        # call (~100us Fernet) doesn't run on every chunk / poll / footer
        # request. The cache invalidates automatically when the admin
        # rotates the key (different ciphertext → cache miss → re-decrypt).
        self._auth_header_cache: dict = {}
        # Provider slug → website domain extracted from OpenRouter's
        # gstatic favicon URLs. Populated alongside ``_provider_registry``
        # during _load_provider_registry. Used by _get_provider_icon to
        # serve a privacy-friendlier favicon from the provider's own
        # domain when the gstatic-Google leak is disabled but we still
        # want a real brand mark.
        self._provider_domain_cache: dict = {}
        # Recent OWUI loaders append a per-load UUID to "function_{id}".
        # That suffix identifies the module instance, not the model DB namespace.
        _fm = type(self).__module__ or ""
        self._function_id: Optional[str] = (
            re.sub(r"_[0-9a-f]{32}$", "", _fm[len("function_") :])
            if _fm.startswith("function_")
            else None
        )
        if not self.valves.OPENROUTER_API_KEY:
            print("[OpenRouter Pipe] Warning: OPENROUTER_API_KEY not set")

    @property
    def _base(self) -> str:
        """Return the sanitized base URL (no trailing slash)."""
        return self.valves.OPENROUTER_BASE_URL.rstrip("/")

    @property
    def models_url(self) -> str:
        """Return the full URL for the models endpoint."""
        return f"{self._base}{_API_PATH_MODELS}"

    @property
    def chat_url(self) -> str:
        """Return the full URL for the chat completions endpoint."""
        return f"{self._base}{_API_PATH_CHAT}"

    @property
    def videos_url(self) -> str:
        """Return the full URL for the video generation endpoint."""
        return f"{self._base}{_API_PATH_VIDEOS}"

    @property
    def speech_url(self) -> str:
        """Return the full URL for the text-to-speech (TTS) endpoint."""
        return f"{self._base}{_API_PATH_AUDIO_SPEECH}"

    @property
    def images_url(self) -> str:
        """Return the full URL for the image generation endpoint."""
        return f"{self._base}{_API_PATH_IMAGES}"

    @property
    def transcriptions_url(self) -> str:
        """Return the full URL for the speech-to-text endpoint."""
        return f"{self._base}{_API_PATH_TRANSCRIPTIONS}"

    # Opaque random identities; LRU eviction never flushes unrelated entries.
    _fp_tokens: dict = OrderedDict()
    _fp_lock = threading.Lock()

    @classmethod
    def _credential_fingerprint(cls, credential: str) -> str:
        """Opaque per-process cache identity for a credential (no hashing)."""
        with cls._fp_lock:
            tokens = cls._fp_tokens
            token = tokens.pop(credential, None) or secrets.token_hex(16)
            tokens[credential] = token
            if len(tokens) > 4096:
                tokens.pop(next(iter(tokens)))
            return token

    def _build_cache_key(self) -> str:
        """Build a fingerprint of the valves that affect the model list.

        Cache keys contain an opaque identity, never the bearer credential.
        """
        _resolved_key = EncryptedStr.decrypt(self.valves.OPENROUTER_API_KEY or "")
        api_key_hash = self._credential_fingerprint(_resolved_key) if _resolved_key else ""
        return (
            f"{api_key_hash}|{self.valves.FREE_MODEL_FILTER}|"
            f"{self.valves.MODEL_PROVIDERS}|{self.valves.INVERT_PROVIDER_LIST}|"
            f"{self.valves.MODEL_PREFIX}|{self.valves.OUTPUT_MODALITIES}|"
            f"{self.valves.TOOL_CALLING_FILTER}|{self.valves.ZDR_MODELS_ONLY}|"
            f"{self.valves.MODEL_VARIANTS}|{self.valves.MODEL_CATEGORY}|"
            f"{self.valves.HIDE_DEPRECATED_MODELS}|{self._base}"
        )

    def _models_cache_valid(self) -> bool:
        """Check if the cached model list is still valid.

        Compare cheap state first (presence + TTL) before paying the
        credential-resolution cost of ``_build_cache_key`` — that
        builder runs on every OWUI poll otherwise.
        """
        if not self._models_cache:
            return False
        if (time.monotonic() - self._models_cache_ts) >= _MODELS_CACHE_TTL:
            return False
        if self._build_cache_key() != self._models_cache_key:
            return False
        return True

    async def pipes(self) -> List[dict]:
        """Return the available OpenRouter models without blocking the event loop.

        Open WebUI 0.14 rejects entry points that are not ``async def``. It
        converts plain ones itself, except those the plugin calls through
        ``self``. The HTTP and DB work therefore stays in ``_list_models``.
        Concurrent callers with the same valves share one refresh.
        """
        key = self._build_cache_key()
        refresh = self._catalog_refresh
        if refresh is None or refresh.done() or self._catalog_refresh_key != key:
            refresh = asyncio.get_running_loop().run_in_executor(
                _CATALOG_EXECUTOR, self._list_models
            )
            self._catalog_refresh = refresh
            self._catalog_refresh_key = key
        return await asyncio.shield(refresh)

    def _list_models(self) -> List[dict]:
        """Fetch, filter and cache the model list. Blocking: run off the event loop."""
        auth_error = self._validate_api_key(self.valves)
        if auth_error:
            return [{"id": "error", "name": auth_error}]
        # Taken before the fetch: if an admin saves new valves meanwhile, the
        # result must not be cached as if it had been built with them.
        cache_key = self._build_cache_key()

        # Return cached models if still valid
        if self._models_cache_valid() and self._models_cache is not None:
            # Continue syncing icons on cache hits until all models are confirmed.
            # This resolves the race condition where OWUI registers models (and may
            # overwrite icons) only after the first pipes() call returns.
            # Check whether any CATALOG model is still unsynced rather than
            # comparing set sizes — _icons_synced can also hold orphan IDs
            # (from _sync_orphan_db_icons), so a raw length comparison can
            # exceed the catalog count and stop re-syncing prematurely.
            if self.valves.SYNC_PROVIDER_ICONS and any(
                m.get("id") not in self._icons_synced
                for m in self._models_cache
                if m.get("id") and m.get("id") != "error"
            ):
                self._sync_model_icons(self._models_cache)
            return self._models_cache

        headers = self._build_headers(include_content_type=False, valves=self.valves)
        if not self.valves.OPENROUTER_API_KEY:
            headers.pop("Authorization", None)
        modalities = (self.valves.OUTPUT_MODALITIES or "all").strip() or "all"
        params: dict = {"output_modalities": modalities}
        category = (self.valves.MODEL_CATEGORY or "").strip()
        if category:
            params["category"] = category
        response = None
        try:
            response = self._session.get(
                self.models_url,
                headers=headers,
                params=params,
                timeout=self.valves.REQUEST_TIMEOUT,
                allow_redirects=False,
            )
            # Detect auth errors from the models endpoint itself
            # 502 from Clerk usually means the key format is invalid
            if response.status_code in (401, 403):
                detail = ""
                try:
                    detail = response.json().get("error", {}).get("message", "")
                except Exception:
                    pass
                msg = f"Invalid API key (HTTP {response.status_code})"
                if detail:
                    msg += f": {detail}"
                msg += ". Check your OPENROUTER_API_KEY in valve settings."
                return [{"id": "error", "name": msg}]
            response.raise_for_status()
            data = response.json().get("data", [])
            if not isinstance(data, list):
                raise ValueError("Invalid model catalog response")
        except requests.exceptions.Timeout:
            return [
                {
                    "id": "error",
                    "name": "Timeout fetching models. Try again or increase REQUEST_TIMEOUT.",
                }
            ]
        except requests.exceptions.HTTPError as exc:
            if exc.response is not None:
                msg = f"HTTP {exc.response.status_code} fetching models"
                try:
                    err = exc.response.json().get("error", {})
                    detail = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                    if detail:
                        msg += f": {detail}"
                except Exception:
                    pass
            else:
                msg = "HTTP error fetching models (no response)"
            print(f"[OpenRouter Pipe] {msg}")
            return [{"id": "error", "name": msg}]
        except Exception as exc:
            _log_error("Model fetch error", exc)
            return [{"id": "error", "name": "Unable to fetch model catalog (see server logs)"}]
        finally:
            if response is not None:
                response.close()

        provider_filter = self._parse_provider_filter()
        prefix = self.valves.MODEL_PREFIX or ""
        free_filter = (self.valves.FREE_MODEL_FILTER or "all").strip().lower()
        tool_filter = (self.valves.TOOL_CALLING_FILTER or "all").strip().lower()
        zdr_only = self.valves.ZDR_MODELS_ONLY
        zdr_capable_ids: Optional[frozenset] = self._load_zdr_model_ids() if zdr_only else None
        models: List[dict] = []
        # Build the routing sets locally during this pass and swap them in
        # atomically at the end — never `clear()` the live attributes, or
        # a concurrent pipe() call between clear and re-population would
        # see an empty set and skip audio/video routing silently.
        video_ids: set = set()
        audio_ids: set = set()
        speech_ids: set = set()
        speech_voices: dict = {}
        tool_ids: set = set()
        struct_ids: set = set()
        reason_ids: set = set()
        nonchat_kind: dict = {}

        # Index before display filters. A hidden model remains routable in an
        # existing chat, and absence from a filtered picker is not incapability.
        catalog = {}
        for entry in data:
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            mid = entry["id"]
            catalog[mid] = entry
            output = (entry.get("architecture") or {}).get("output_modalities") or []
            params_supported = entry.get("supported_parameters") or []
            if "video" in output:
                video_ids.add(mid)
            if "audio" in output:
                audio_ids.add(mid)
            if "speech" in output:
                speech_ids.add(mid)
                voices = entry.get("supported_voices")
                if isinstance(voices, list):
                    speech_voices[mid] = [v for v in voices if isinstance(v, str) and v]
            if any(p in params_supported for p in ("tools", "tool_choice")):
                tool_ids.add(mid)
            if any(p in params_supported for p in ("structured_outputs", "response_format")):
                struct_ids.add(mid)
            if any(
                p in params_supported
                for p in ("reasoning", "include_reasoning", "reasoning_effort")
            ) or isinstance(entry.get("reasoning"), dict):
                reason_ids.add(mid)
            kinds = [
                x
                for x in output
                if x in {"embeddings", "rerank", "transcription", "moderation", "decisions"}
            ]
            if kinds and not any(
                x in output for x in {"text", "image", "audio", "speech", "video"}
            ):
                nonchat_kind[mid] = kinds[0]
            if "batch" in mid.split(":")[1:]:
                nonchat_kind[mid] = "batch"
        self._catalog = catalog
        # Publish even when the display filters yield no selectable entries.
        self._video_model_ids = frozenset(video_ids)
        self._audio_model_ids = frozenset(audio_ids)
        self._speech_model_ids = frozenset(speech_ids)
        self._speech_voices = speech_voices
        self._tool_capable_ids = frozenset(tool_ids)
        self._structured_output_ids = frozenset(struct_ids)
        self._reasoning_ids = frozenset(reason_ids)
        self._nonchat_kind = nonchat_kind
        self._lazy_populated = True

        for model in data:
            if not isinstance(model, dict):
                continue
            model_id = model.get("id")
            if not model_id:
                continue

            if free_filter in ("only", "exclude"):
                is_free = "free" in model_id.lower().split(":")[1:]
                if not is_free:
                    pricing = model.get("pricing") or {}
                    try:
                        is_free = (
                            float(pricing.get("prompt", 1)) == 0
                            and float(pricing.get("completion", 1)) == 0
                            # Video per-second SKUs live on /videos/models;
                            # zero text-token rates do not establish free video.
                            and "video"
                            not in (model.get("architecture") or {}).get("output_modalities", [])
                            and all(
                                float(pricing.get(key, 0)) == 0
                                for key in (
                                    "image",
                                    "image_token",
                                    "image_output",
                                    "request",
                                    "audio",
                                    "audio_input",
                                    "audio_output",
                                    "internal_reasoning",
                                )
                            )
                        )
                    except (ValueError, TypeError):
                        is_free = False
                if free_filter == "only" and not is_free:
                    continue
                if free_filter == "exclude" and is_free:
                    continue

            if tool_filter in ("only", "exclude"):
                supported = model.get("supported_parameters") or []
                tool_capable = any(p in supported for p in ("tools", "tool_choice"))
                if tool_filter == "only" and not tool_capable:
                    continue
                if tool_filter == "exclude" and tool_capable:
                    continue

            if zdr_only and zdr_capable_ids is not None:
                # OpenRouter's /endpoints/zdr returns base IDs (no '~' alias prefix
                # and no ':variant' suffix). Strip both before comparing. The ZDR
                # list keys on the canonical slug, which can differ from the short
                # /models id, so check `canonical_slug` too before excluding.
                base_id = model_id.lstrip("~").split(":", 1)[0]
                canonical = str(model.get("canonical_slug") or "").lstrip("~").split(":", 1)[0]
                if base_id not in zdr_capable_ids and canonical not in zdr_capable_ids:
                    continue

            # Deprecation handling: a non-null `expiration_date` means
            # OpenRouter has scheduled the model for removal. Hide the entry
            # entirely when the operator opts in; otherwise keep it but tag
            # the display name so users notice before relying on it.
            expiration = model.get("expiration_date")
            is_deprecated = expiration is not None and str(expiration).strip() != ""
            if is_deprecated and self.valves.HIDE_DEPRECATED_MODELS:
                continue

            # Split model_id once for provider extraction.
            # Strip leading '~' (OpenRouter "latest" aliases like ~anthropic/claude-haiku-latest)
            # so they match the same provider filter as their base provider.
            parts = model_id.split("/", 1)
            provider_key = parts[0].lstrip("~").lower() if len(parts) > 1 else "openrouter"

            if provider_filter:
                keep = (provider_key in provider_filter) ^ self.valves.INVERT_PROVIDER_LIST
                if not keep:
                    continue

            model_name = model.get("name", model_id)
            if is_deprecated:
                model_name = f"⚠ {model_name} (deprecated)"

            model_dict = {
                "id": model_id,
                "name": f"{prefix}{model_name}",
            }

            # Track video- and audio-output models so pipe() can route /
            # configure them correctly (video → async /videos endpoint;
            # audio → /chat/completions with modalities=["text","audio"]).
            arch = model.get("architecture") or {}
            out_modalities = arch.get("output_modalities") or []
            if isinstance(out_modalities, list):
                if "video" in out_modalities:
                    video_ids.add(model_id)
                if "audio" in out_modalities:
                    audio_ids.add(model_id)
                # TTS models expose "speech" (not "audio") and are served by
                # the dedicated /audio/speech endpoint, not /chat/completions.
                if "speech" in out_modalities:
                    speech_ids.add(model_id)
                    # Capture provider-specific voice names so the TTS flow can
                    # default to a valid voice per model instead of forcing the
                    # OpenAI-flavoured valve default everywhere.
                    sv = model.get("supported_voices")
                    if isinstance(sv, list):
                        voices = [v for v in sv if isinstance(v, str) and v]
                        if voices:
                            speech_voices[model_id] = voices

            # Track model-gated capabilities so pipe() never forwards a HARD
            # routing-constraint param to a model whose endpoints lack it —
            # OpenRouter 404s the whole request otherwise ("No endpoints found
            # that support X"), which reads as a broken model.
            supported_params = model.get("supported_parameters") or []
            if isinstance(supported_params, list):
                if any(p in supported_params for p in ("tools", "tool_choice")):
                    tool_ids.add(model_id)
                if any(p in supported_params for p in ("structured_outputs", "response_format")):
                    struct_ids.add(model_id)
                if any(
                    p in supported_params
                    for p in ("reasoning", "include_reasoning", "reasoning_effort")
                ):
                    reason_ids.add(model_id)

            # Flag models with NO chat-capable output modality (embeddings /
            # rerank / transcription): they 404/400 at /chat/completions. speech,
            # video, audio and image DO have handling, so they're not flagged.
            if isinstance(out_modalities, list) and out_modalities:
                nonchat = {"embeddings", "rerank", "transcription", "moderation", "decisions"}
                chatty = {"text", "image", "audio", "speech", "video"}
                kinds = [x for x in out_modalities if x in nonchat]
                if kinds and not any(x in chatty for x in out_modalities):
                    nonchat_kind[model_id] = kinds[0]

            models.append(model_dict)

        # Append virtual variant entries (e.g. openai/gpt-4o:nitro). Variants
        # inherit the base model's display name; only the suffix and a tag
        # label change — the icon-sync step writes the same provider icon.
        models = self._expand_variant_models(models, prefix)

        if not models:
            if free_filter == "only":
                error_text = (
                    "No free models available. Set FREE_MODEL_FILTER to 'all' to see paid models."
                )
            elif tool_filter == "only":
                error_text = "No tool-capable models available. Set TOOL_CALLING_FILTER to 'all' to broaden the catalog."
            elif zdr_only:
                error_text = "No ZDR-capable models available. Disable ZDR_MODELS_ONLY or check your OpenRouter privacy settings."
            elif provider_filter:
                providers_str = ", ".join(sorted(provider_filter))
                error_text = (
                    f"No models match providers: {providers_str}. Check MODEL_PROVIDERS setting."
                )
            else:
                error_text = "No models found. Check your OpenRouter account and API key."
            return [{"id": "error", "name": error_text}]

        # Atomically swap the routing sets so concurrent readers either
        # see the previous frozenset or the new one — never a half-built
        # transient state.
        self._video_model_ids = frozenset(video_ids)
        self._audio_model_ids = frozenset(audio_ids)
        self._speech_model_ids = frozenset(speech_ids)
        self._speech_voices = speech_voices
        self._tool_capable_ids = frozenset(tool_ids)
        self._structured_output_ids = frozenset(struct_ids)
        self._reasoning_ids = frozenset(reason_ids)
        self._nonchat_kind = nonchat_kind
        self._lazy_populated = True

        # Store in cache
        self._models_cache = models
        self._models_cache_ts = time.monotonic()
        self._models_cache_key = cache_key
        # Reset synced-set on every model cache refresh so _sync_model_icons
        # re-checks all models. OWUI upserts models with the default data: icon
        # after every pipes() call; clearing here ensures any overwritten icon
        # is restored on the next sync pass.
        self._icons_synced.clear()

        # Sync provider icons into Open WebUI's Models database
        if self.valves.SYNC_PROVIDER_ICONS:
            self._sync_model_icons(models)
            # ALSO patch icons for active OWUI model rows whose ID has our
            # manifold prefix but no longer appears in the current catalog
            # (deprecated / withdrawn models OWUI didn't auto-clean). They
            # otherwise stay on the OWUI default placeholder forever.
            self._sync_orphan_db_icons()

        return models

    def _validate_api_key(self, valves: "Pipe.Valves") -> Optional[str]:
        """Validate an admin credential on /key, independently of public discovery.

        Only meaningful against the canonical OpenRouter API: custom bases
        (OPENROUTER_BASE_URL → compatible proxies) may not implement /key,
        and a failure there must not block the model list.
        """
        key = EncryptedStr.decrypt(valves.OPENROUTER_API_KEY or "")
        if not key:
            if valves.OPENROUTER_API_KEY:
                return "API key could not be decrypted. Re-enter it in Valves."
            return None  # Public catalog supports installations with personal keys.
        if self._base.rstrip("/") != _DEFAULT_BASE.rstrip("/"):
            return None  # Custom base: assume valid; /key may not exist there.
        fingerprint = (self._base, self._credential_fingerprint(key))
        cached = self._key_validation_cache.get(fingerprint)
        if cached and time.monotonic() - cached[0] < 60:
            return cached[1]
        response = None
        error = None
        try:
            response = self._session.get(
                f"{self._base}{_API_PATH_KEY}",
                headers=self._build_headers(include_content_type=False, valves=valves),
                timeout=min(valves.REQUEST_TIMEOUT, 15),
                allow_redirects=False,
            )
            if response.status_code in (401, 403):
                envelope = response.json()
                err = envelope.get("error") if isinstance(envelope, dict) else None
                detail = err.get("message") if isinstance(err, dict) else err
                error = (
                    f"Invalid API key (HTTP {response.status_code}). {_safe_detail(detail or '')}"
                )
            elif response.status_code != 200:
                return f"HTTP {response.status_code} validating API key. Try again."
        except requests.exceptions.Timeout:
            return "Timeout validating API key. Try again."
        except (requests.exceptions.RequestException, ValueError):
            return "Unable to validate API key. Try again."
        finally:
            if response is not None:
                response.close()
        if len(self._key_validation_cache) >= 32:
            self._key_validation_cache.clear()
        self._key_validation_cache[fingerprint] = (time.monotonic(), error)
        return error

    def _lookup_model(self, requested_id: str) -> None:
        """Resolve metadata missing from a server-filtered catalog, without auth."""
        mid = self._catalog_id(requested_id)
        if not re.fullmatch(r"~?[A-Za-z0-9_.-]+/[A-Za-z0-9_.:+-]+", mid) or any(
            p in (".", "..") for p in mid.split("/")
        ):
            return  # Presets/private naming may have no public catalog entry.
        failed = self._model_lookup_failures.get((self._base, mid), 0)
        if failed and time.monotonic() - failed < _MODELS_CACHE_TTL:
            return
        response = None
        try:
            response = self._session.get(
                f"{self._base}/model/{urlparse.quote(requested_id, safe='/~:')}",
                timeout=min(self.valves.REQUEST_TIMEOUT, 15),
                allow_redirects=False,
            )
            if response.status_code != 200:
                raise ValueError("Metadata unavailable")
            envelope = response.json()
            entry = envelope.get("data") if isinstance(envelope, dict) else None
            if not isinstance(entry, dict) or not entry.get("id"):
                raise ValueError("Invalid model metadata")
            self._catalog = {**self._catalog, mid: entry}
            output = (entry.get("architecture") or {}).get("output_modalities") or []
            supported = entry.get("supported_parameters") or []
            capabilities = (
                ("_audio_model_ids", "audio" in output),
                ("_video_model_ids", "video" in output),
                ("_speech_model_ids", "speech" in output),
                ("_tool_capable_ids", any(p in supported for p in ("tools", "tool_choice"))),
                (
                    "_structured_output_ids",
                    any(p in supported for p in ("response_format", "structured_outputs")),
                ),
                (
                    "_reasoning_ids",
                    "reasoning" in supported
                    or "include_reasoning" in supported
                    or isinstance(entry.get("reasoning"), dict),
                ),
            )
            for attribute, enabled in capabilities:
                if enabled:
                    setattr(self, attribute, getattr(self, attribute) | {mid})
            voices = entry.get("supported_voices")
            if isinstance(voices, list):
                self._speech_voices = {
                    **self._speech_voices,
                    mid: [v for v in voices if isinstance(v, str) and v],
                }
            kind = (
                "batch"
                if "batch" in mid.split(":")[1:]
                else next(
                    (
                        x
                        for x in output
                        if x in {"decisions", "embeddings", "rerank", "transcription", "moderation"}
                    ),
                    None,
                )
            )
            if kind and (
                kind == "batch"
                or not any(x in output for x in {"text", "image", "audio", "speech", "video"})
            ):
                self._nonchat_kind = {**self._nonchat_kind, mid: kind}
        except (requests.exceptions.RequestException, ValueError, TypeError):
            if len(self._model_lookup_failures) >= 256:
                self._model_lookup_failures.clear()
            self._model_lookup_failures[(self._base, mid)] = time.monotonic()
        finally:
            if response is not None:
                response.close()

    @staticmethod
    def _clean_model_id(model_id: str) -> str:
        """Strip the manifold prefix from a model ID.

        OpenRouter model IDs use the format ``provider/model`` (e.g.
        ``anthropic/claude-3.5-sonnet``). The manifold prefix added by Open
        WebUI is a function id without ``/`` (e.g. ``openrouter_pipe``). We
        only strip when the text before the first ``.`` contains no ``/`` —
        otherwise the dot is part of the model version (e.g.
        ``claude-3.5-sonnet``) and must be preserved.
        """
        if "." not in model_id:
            return model_id
        prefix, rest = model_id.split(".", 1)
        if "/" in prefix:
            return model_id
        return rest

    def _effective_valves(self, __user__):
        """Return a per-request copy of admin valves with user overrides applied.

        Never mutates self.valves (shared across users/requests). A user field
        of None means "inherit the admin value".

        Fast path: when the user has no UserValves attached, skip the
        pydantic ``model_copy`` + per-key validation entirely and hand
        back ``self.valves`` directly. The caller treats this as
        read-only; any in-place mutation through the returned object
        would already have been a bug because admin valves are shared
        across users and requests.
        """
        user = __user__ or {}
        uv = user.get("valves") if isinstance(user, dict) else None
        if uv is None:
            return self.valves
        eff = self.valves.model_copy()
        data = uv.model_dump() if hasattr(uv, "model_dump") else dict(uv)
        for key, val in data.items():
            if key == "OPENROUTER_API_KEY" and isinstance(val, str) and not val.strip():
                continue
            if val is not None and hasattr(eff, key):
                setattr(eff, key, val)
        # Request/user preferences cannot weaken the admin's privacy policy.
        if self.valves.ZDR_ENFORCE:
            eff.ZDR_ENFORCE = True
        if self.valves.DATA_COLLECTION.strip().lower() == "deny":
            eff.DATA_COLLECTION = "deny"
        return eff

    async def _io(self, fn, *args):
        """Bound network work on a dedicated executor, including cancelled reads."""
        await self._io_slots.acquire()
        future = asyncio.get_running_loop().run_in_executor(_IO_EXECUTOR, fn, *args)
        future.add_done_callback(lambda _: self._io_slots.release())
        return await asyncio.shield(future)

    async def _ensure_catalog(self) -> None:
        """All cold-start requests await the same discovery attempt."""
        if self._lazy_populated or time.monotonic() < self._bootstrap_retry_at:
            return
        if self._bootstrap_task is None or self._bootstrap_task.done():

            async def populate():
                try:
                    models = await self.pipes()
                    self._lazy_populated = bool(
                        self._catalog or (models and models[0].get("id") != "error")
                    )
                except Exception as exc:
                    _log_error("Lazy model-list fetch failed", exc)
                if not self._lazy_populated:
                    self._bootstrap_retry_at = time.monotonic() + 5

            self._bootstrap_task = asyncio.create_task(populate())
        await asyncio.shield(self._bootstrap_task)

    async def _iterate_stream(self, iterator):
        """Close streams without racing a pending blocking read."""
        stopped = threading.Event()

        def step():
            value = next(iterator, _STREAM_DONE)
            if stopped.is_set() and hasattr(iterator, "close"):
                iterator.close()
            return value

        try:
            while True:
                value = await self._io(step)
                if value is _STREAM_DONE:
                    break
                yield value
        finally:
            stopped.set()
            try:
                if hasattr(iterator, "close"):
                    iterator.close()
            except ValueError:
                pass  # step closes an outstanding read when it returns

    async def pipe(
        self,
        body: dict,
        __user__: Optional[dict] = None,
        __event_emitter__: Optional[Callable] = None,
        __tools__: Optional[dict] = None,
        __request__=None,
        __metadata__: Optional[dict] = None,
        __files__: Optional[list] = None,
    ) -> Union[str, Generator[str, None, None], AsyncGenerator[str, None]]:
        """Route a chat completion request to OpenRouter (stream or non-stream).

        Returns an async generator for streaming (allows proper status cleanup),
        or a plain string for non-streaming responses.
        """
        eff = self._effective_valves(__user__)
        if not eff.OPENROUTER_API_KEY:
            return "OpenRouter Error: OPENROUTER_API_KEY not configured. Set it in Settings → Connections."
        try:
            _resolved_api_key(eff.OPENROUTER_API_KEY)
        except ValueError:
            return "OpenRouter Error: API key is invalid or could not be decrypted. Re-enter it in Valves."

        model_id = self._clean_model_id(body.get("model", ""))

        # Guard against selecting the error pseudo-model
        if model_id == "error":
            return "OpenRouter Error: No valid model selected. Check the model list for configuration issues."

        # Validate messages exist
        if not body.get("messages"):
            return "OpenRouter Error: No messages provided."

        if __event_emitter__:
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {
                        "description": f"Querying {model_id or 'OpenRouter'}...",
                        "done": False,
                    },
                }
            )

        # Lazy populate the audio/video model-id sets if pipes() never
        # ran for this Pipe instance (happens on direct API calls and the
        # first request after a container restart). Skip when there's no
        # API key — pipes() would just return the error pseudo-model.
        # pipes() runs its sync HTTP + DB work off-loop, so the very first
        # chat request after a restart doesn't block the event loop.
        await self._ensure_catalog()
        if self._catalog_id(model_id) not in self._catalog:
            await self._io(self._lookup_model, model_id)

        # Snapshot the routing sets atomically so a concurrent pipes()
        # refresh (which clears and rebuilds them) can't make us miss the
        # audio-modality injection mid-rebuild.
        audio_models = self._audio_model_ids
        video_models = self._video_model_ids
        speech_models = self._speech_model_ids

        # All downstream mutations target a per-request copy; never mutate
        # the OWUI-owned body — that dict is reused by OWUI for history,
        # title generation, etc., and stale injected keys would re-leak
        # on a subsequent non-audio request through the same chat.
        body = copy.deepcopy(body)
        user_id = (__user__ or {}).get("id") if isinstance(__user__, dict) else None
        chat_id = (__metadata__ or {}).get("chat_id") if isinstance(__metadata__, dict) else None
        if user_id and chat_id:
            # Never forward OWUI's session identifier or raw user/chat IDs.
            scope = json.dumps([self._base, str(user_id), str(chat_id)])
            body["openrouter_session_id"] = "owui-" + hashlib.sha256(scope.encode()).hexdigest()

        # OWUI background tasks (chat-title, follow-up, tags, query, ...
        # generation) reuse the chat's model unless the admin pins a
        # dedicated Task Model, and mark the call via metadata["task"].
        # The speech/video flows below bill real credits per invocation
        # and their media output is discarded by the task runner, so a
        # single "generate a video" message otherwise fires 3 paid jobs
        # (chat + title + follow-up) while the user sees only one result.
        # Answer task calls with a cheap placeholder instead.
        is_task_call = bool((__metadata__ or {}).get("task"))
        catalog_id = self._catalog_id(model_id)
        model_meta = self._catalog.get(catalog_id, {})
        output_modalities = (model_meta.get("architecture") or {}).get("output_modalities") or []
        if is_task_call and (catalog_id in audio_models or "image" in output_modalities):
            if __event_emitter__:
                await __event_emitter__(
                    {"type": "status", "data": {"description": "", "done": True}}
                )
            return "Media Generation"
        if "batch" in catalog_id.split(":")[1:]:
            if __event_emitter__:
                await __event_emitter__(
                    {"type": "status", "data": {"description": "", "done": True}}
                )
            return f"OpenRouter Error: '{model_id}' is a batch model; use OpenRouter's /api/v1/batches dedicated endpoint."

        # Audio-output models (lyria, gpt-audio, ...) are served by
        # /chat/completions BUT need explicit modalities=["text","audio"]
        # plus an audio config object plus stream=true; otherwise the
        # provider returns placeholder text ("<instrumental>") with no
        # audio bytes.
        #
        # Per-provider quirk: OpenAI's gpt-audio* family ONLY accepts
        # ``format="pcm16"`` when stream=true and 400s on mp3/wav/flac/etc.
        # ("Unsupported value: 'audio.format' does not support 'mp3' when
        # stream=true. Supported values are: 'pcm16'."). Music models like
        # Lyria accept mp3 fine. Pick the format based on the model owner;
        # PCM bytes are wrapped in a WAV container after the stream
        # finishes so the browser can play them.
        if catalog_id in audio_models:
            if not body.get("modalities"):
                body["modalities"] = ["text", "audio"]
            if not isinstance(body.get("audio"), dict):
                is_openai_audio = model_id.startswith("openai/")
                fmt = "pcm16" if is_openai_audio else (eff.AUDIO_OUTPUT_FORMAT or "mp3")
                cfg: dict = {"format": fmt}
                if is_openai_audio and eff.AUDIO_OUTPUT_VOICE:
                    cfg["voice"] = eff.AUDIO_OUTPUT_VOICE
                body["audio"] = cfg
            body["stream"] = True

        # Speech-output (TTS) models (kokoro, deepgram/aura, gemini-tts, ...)
        # are served by the dedicated /audio/speech endpoint (text in → raw
        # audio bytes out), NOT /chat/completions. Route there and re-host the
        # returned audio as an OWUI file embedded via block-HTML <audio>.
        if catalog_id in speech_models:
            if is_task_call:
                if __event_emitter__:
                    await __event_emitter__(
                        {"type": "status", "data": {"description": "", "done": True}}
                    )
                return "Speech Generation"
            try:
                result = await self._run_speech_generation(
                    body,
                    model_id,
                    eff,
                    __event_emitter__,
                    __request__,
                    __user__,
                    __metadata__,
                )
            finally:
                if __event_emitter__:
                    await __event_emitter__(
                        {"type": "status", "data": {"description": "", "done": True}}
                    )
            return result

        # Video-output models (veo, kling, sora, seedance, ...) are NOT
        # served by /chat/completions — that endpoint 500s for them.
        # Route to the async /videos flow instead.
        if catalog_id in video_models:
            if is_task_call:
                if __event_emitter__:
                    await __event_emitter__(
                        {"type": "status", "data": {"description": "", "done": True}}
                    )
                return "Video Generation"
            try:
                result = await self._run_video_generation(
                    body,
                    model_id,
                    eff,
                    __event_emitter__,
                    __request__,
                    __user__,
                    __metadata__,
                )
            finally:
                if __event_emitter__:
                    await __event_emitter__(
                        {"type": "status", "data": {"description": "", "done": True}}
                    )
            return result

        # Image models that advertise only /images 404 or lose their reference
        # images at /chat/completions. Models listing both keep the chat flow.
        if self._uses_images_endpoint(model_meta):
            try:
                return await self._run_image_generation(
                    body,
                    model_id,
                    eff,
                    __event_emitter__,
                    __request__,
                    __user__,
                    __metadata__,
                )
            finally:
                if __event_emitter__:
                    await __event_emitter__(
                        {"type": "status", "data": {"description": "", "done": True}}
                    )

        # Speech-to-text models transcribe the audio attached to the message.
        if self._nonchat_kind.get(catalog_id) == "transcription":
            if is_task_call:
                if __event_emitter__:
                    await __event_emitter__(
                        {"type": "status", "data": {"description": "", "done": True}}
                    )
                return "Transcription"
            try:
                return await self._run_transcription(
                    body, model_id, eff, __event_emitter__, __user__, __files__
                )
            finally:
                if __event_emitter__:
                    await __event_emitter__(
                        {"type": "status", "data": {"description": "", "done": True}}
                    )

        # Non-chat models (embeddings / rerank / decisions) have no
        # /chat/completions endpoint — OpenRouter 400/404s them. Return a clear,
        # actionable message instead of the raw upstream error. (speech/video/
        # audio/image are handled by their own flows above.)
        _nonchat = self._nonchat_kind.get(catalog_id)
        if _nonchat:
            _endpoint = {
                "embeddings": "/api/v1/embeddings",
                "rerank": "/api/v1/rerank",
                "moderation": "/api/v1/chat/completions moderation flow",
                "decisions": "/api/v1/decisions",
                "batch": "/api/v1/batches",
            }.get(_nonchat, "a dedicated endpoint")
            if __event_emitter__:
                await __event_emitter__(
                    {"type": "status", "data": {"description": "", "done": True}}
                )
            return (
                f"OpenRouter Error: '{model_id}' is a {_nonchat}-type model with no "
                f"/chat/completions endpoint, so it can't be used in a chat. Call "
                f"OpenRouter's {_endpoint} endpoint directly instead."
            )

        try:
            payload = self._prepare_payload(body, eff)
        except ValueError as exc:
            if __event_emitter__:
                await __event_emitter__(
                    {"type": "status", "data": {"description": "", "done": True}}
                )
            return f"OpenRouter Error: {exc}"
        headers = self._build_headers(model_id=payload.get("model"), valves=eff)
        stream = body.get("stream", False)

        # A model with no tool-calling endpoint 404s the ENTIRE request if ANY
        # tool signal reaches it ("No endpoints found that support tool use") —
        # it appears broken even though it just can't do tools. Strip every
        # source of that signal for such models: (1) tools/tool_choice that Open
        # WebUI's native function-calling injected straight into the body (and
        # that _prepare_payload passes through), and (2) the __tools__-derived
        # tools array built below. Then the model answers normally.
        supports_tools = self._model_supports_tools(model_id)
        tools_payload = self._build_tools_payload(__tools__)
        if not supports_tools:
            dropped = payload.pop("tools", None)
            dropped_tc = payload.pop("tool_choice", None)
            server_tools = [
                t for t in dropped or [] if isinstance(t, dict) and t.get("type") != "function"
            ]
            if server_tools:
                payload["tools"] = server_tools
                if dropped_tc in ("auto", "required", "none"):
                    payload["tool_choice"] = dropped_tc
            if tools_payload or dropped is not None or dropped_tc is not None:
                if __event_emitter__:
                    try:
                        await __event_emitter__(
                            {
                                "type": "status",
                                "data": {
                                    "description": f"{model_id} has no tool-calling endpoint — answering without the enabled tool(s).",
                                    "done": False,
                                },
                            }
                        )
                    except Exception:
                        pass
                print(
                    f"[OpenRouter Pipe] {model_id} is not tool-capable; stripped "
                    "tools/tool_choice to avoid a 404."
                )
            tools_payload = None
        if tools_payload:
            payload["tools"] = self._merge_tools(payload.get("tools"), tools_payload)

        # response_format (json_object/json_schema) is another HARD routing
        # constraint: a model whose endpoints lack structured-output support
        # 404/400s the whole request. Drop it when the model can't do it.
        if payload.get("response_format") and not self._model_has_cap(
            model_id, self._structured_output_ids
        ):
            payload.pop("response_format", None)
            print(
                f"[OpenRouter Pipe] {model_id} has no structured-output endpoint; "
                "dropped response_format to avoid a 404."
            )

        # reasoning becomes a hard constraint under provider require_parameters,
        # and is silently ignored otherwise — drop it for non-reasoning models so
        # REQUIRE_PARAMETERS=true doesn't 404 (and we don't send dead params).
        if not self._model_has_cap(model_id, self._reasoning_ids):
            payload.pop("reasoning", None)
            payload.pop("include_reasoning", None)

        # Never send a bare tool_choice with no tools present (e.g. TOOL_CHOICE
        # valve = 'required' on a plain chat) — providers 400 on the orphan
        # directive. Applies to every model, tool-capable or not.
        if not payload.get("tools"):
            payload.pop("tool_choice", None)

        if tools_payload and not stream:
            result = await self._run_tools_nonstream(
                headers,
                payload,
                eff,
                __tools__,
                __event_emitter__,
                __request__,
                __user__,
                __metadata__,
            )
            if __event_emitter__:
                await __event_emitter__(
                    {"type": "status", "data": {"description": "", "done": True}}
                )
            return result

        if stream and tools_payload:
            agen = self._run_tools_stream(
                headers,
                payload,
                eff,
                __tools__,
                __event_emitter__,
                __request__,
                __user__,
                __metadata__,
            )
            if __event_emitter__:

                async def _wrap_tool_stream():
                    try:
                        async for piece in agen:
                            yield piece
                    finally:
                        await __event_emitter__(
                            {"type": "status", "data": {"description": "", "done": True}}
                        )

                return _wrap_tool_stream()
            return agen

        if stream:
            stream_state: dict = {"defer_footer": True}
            gen = self._stream_response(headers, payload, eff, state=stream_state)
            it = iter(gen)

            async def _wrap_stream():
                try:
                    async for chunk in self._iterate_stream(it):
                        yield chunk
                    # After the SSE loop finishes, materialize any image /
                    # audio media collected from the stream into OWUI file
                    # URLs and yield the embeds so flux/gemini-image and
                    # lyria/gpt-audio responses render inline.
                    media_md = await self._stream_media_embeds(
                        stream_state, eff, __request__, __user__, __metadata__
                    )
                    if media_md:
                        yield media_md
                    if not stream_state.get("error"):
                        await self._emit_citation_events(
                            __event_emitter__, stream_state.get("citations")
                        )
                        await self._prefetch_credit_if_enabled(eff)
                        yield self._stream_footer(stream_state, eff)
                finally:
                    if __event_emitter__:
                        await __event_emitter__(
                            {"type": "status", "data": {"description": "", "done": True}}
                        )

            return _wrap_stream()

        try:
            result = await self._non_stream_with_events(
                headers, payload, eff, __event_emitter__, __request__, __user__, __metadata__
            )
        finally:
            if __event_emitter__:
                await __event_emitter__(
                    {"type": "status", "data": {"description": "", "done": True}}
                )

        return result

    def _sync_orphan_db_icons(self) -> None:
        """Patch icons for active OWUI model rows whose ID has our manifold
        prefix but no longer appears in the current pipes() catalog.

        These are typically deprecated / withdrawn models that OpenRouter
        removed from /models but OWUI never cleaned up — they still appear
        in the user's model selector and otherwise stick to OWUI's default
        placeholder icon forever because the regular per-catalog sync only
        iterates the current pipes() output.

        Reuses ``_get_provider_icon`` so the same fallback chain (registry
        → hardcoded → alias → domain favicon → letter tile) applies, and
        ``_is_owui_managed_icon`` so user-set custom icons are preserved.
        """
        try:
            from open_webui.models.models import (
                ModelForm,
                ModelMeta,
                ModelParams,
                Models,
            )
        except ImportError:
            return
        if not self._function_id:
            return
        function_id = self._function_id
        # Iterate all active models in OWUI's DB that carry our manifold
        # prefix. ``list_models`` returns ``ModelModel`` objects with
        # ``id``, ``name``, ``meta``, ``params``, ``is_active`` attributes.
        try:
            all_rows = self._resolve_maybe_awaitable(Models.get_all_models())
        except Exception as exc:
            _log_error("Orphan-icon sweep failed", exc)
            return
        prefix = f"{function_id}."
        for row in all_rows or []:
            db_model_id = getattr(row, "id", "") or ""
            if not db_model_id.startswith(prefix):
                continue
            # Active filter when present; default True for older OWUI.
            if hasattr(row, "is_active") and row.is_active is False:
                continue
            # Skip rows that the regular sync already handled this pass.
            clean_id = db_model_id[len(prefix) :]
            if clean_id in self._icons_synced:
                continue
            existing_icon = ""
            if hasattr(row, "meta") and row.meta:
                existing_icon = getattr(row.meta, "profile_image_url", "") or ""
            marker = getattr(row.meta, "openrouter_pipe_icon", None) if row.meta else None
            if (
                existing_icon
                and marker != existing_icon
                and not _is_owui_managed_icon(existing_icon)
            ):
                continue
            # Provider key derivation mirrors the regular sync path.
            parts = clean_id.split("/", 1)
            provider_key = parts[0].lstrip("~").lower() if len(parts) > 1 else ""
            icon_url = self._get_provider_icon(provider_key)
            if not icon_url or icon_url == existing_icon:
                continue
            try:
                result = self._resolve_maybe_awaitable(
                    Models.update_model_by_id(
                        db_model_id,
                        self._icon_update_form(row, icon_url, ModelForm, ModelMeta, ModelParams),
                    )
                )
                if self._icon_persisted(result, icon_url):
                    self._icons_synced.add(clean_id)
                elif result is not None:
                    _log_error("Orphan-icon not persisted", ValueError(clean_id))
            except Exception as exc:
                _log_error("Orphan-icon update failed", exc)

    @staticmethod
    def _icon_update_form(existing, icon_url, ModelForm, ModelMeta, ModelParams):
        """OWUI updates the whole form: preserve every existing field."""
        data = existing.model_dump() if callable(getattr(existing, "model_dump", None)) else {}
        if not isinstance(data, dict):
            data = {}
        for key in ("id", "name", "base_model_id", "is_active", "access_control"):
            if key not in data and hasattr(existing, key):
                data[key] = getattr(existing, key)
        # None means leave modern grants untouched; do not replay stale grants.
        data.pop("access_grants", None)
        meta = getattr(existing, "meta", None)
        old_meta = (
            meta.model_dump()
            if meta is not None and callable(getattr(meta, "model_dump", None))
            else {}
        )
        if not isinstance(old_meta, dict):
            old_meta = dict(meta) if isinstance(meta, dict) else {}
        old_meta.update(profile_image_url=icon_url, openrouter_pipe_icon=icon_url)
        data["meta"] = ModelMeta(**old_meta)
        data["params"] = getattr(existing, "params", None) or ModelParams()
        return ModelForm(**data)

    @staticmethod
    def _icon_persisted(result, icon_url: str) -> bool:
        """True only if the DB write returned a row that actually kept the icon.

        OWUI validates profile images on write and silently drops URLs it does
        not accept, so a non-None result alone does not prove persistence.
        """
        if result is None:
            return False
        meta = getattr(result, "meta", None)
        saved = (
            meta.get("profile_image_url")
            if isinstance(meta, dict)
            else getattr(meta, "profile_image_url", None)
        )
        return saved == icon_url

    @staticmethod
    def _resolve_maybe_awaitable(value):
        """Resolve a value that may be an awaitable from OWUI's DB layer.

        Open WebUI ≥ 0.4 made ``Models.{get,update,insert}_model_by_id``
        and ``Users.get_user_by_id`` async. ``_sync_model_icons`` runs
        synchronously (called from the equally-sync ``_list_models()``),
        which ``pipes()`` runs in a worker thread, so
        there's no running event loop in this call site — we can safely
        drain the coroutine with ``asyncio.run``. Older OWUI versions
        return plain values; pass them through unchanged.
        """
        if inspect.iscoroutine(value):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                # No running loop — safe to drive a fresh one.
                return asyncio.run(value)
            # Inside a running loop (unexpected for _list_models()). Off-load
            # to a worker thread that owns its own loop to avoid the
            # "asyncio.run() cannot be called from a running event loop"
            # error.
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                return ex.submit(asyncio.run, value).result()
        return value

    def _sync_model_icons(self, models: List[dict]) -> None:
        """Write provider icons into Open WebUI's Models DB.

        Open WebUI serves model icons from its database, not from the dicts
        returned by ``pipes()``.  OWUI prefixes every pipe model ID with
        ``{function_id}.`` (e.g. ``openrouter_pipe.openai/gpt-4o``) and the
        frontend requests icons using that prefixed ID.

        Called both on cache miss and on subsequent cache hits (until all
        models are confirmed synced).  The cache-hit path is needed because
        OWUI registers models *after* ``pipes()`` returns, potentially
        overwriting any early insert with its own default icon; the second
        call finds the models already in DB and updates them correctly.

        User-set custom icons (any URL that is not a ``data:`` URL and does not
        start with ``https://openrouter.ai/images/models/``) are preserved.
        This is a best-effort operation — failures are silently logged.
        """
        try:
            from open_webui.models.models import (
                ModelForm,
                ModelMeta,
                ModelParams,
                Models,
            )
        except ImportError:
            # Running outside Open WebUI (e.g. standalone tests) — skip silently
            return

        # function_id was resolved once in __init__ from type(self).__module__
        if not self._function_id:
            return
        function_id = self._function_id

        for model in models:
            model_id = model.get("id", "")
            if not model_id or model_id == "error":
                continue

            # Skip if already synced this session
            if model_id in self._icons_synced:
                continue

            # Determine provider icon. Strip '~' so latest aliases (e.g.
            # ~anthropic/claude-haiku-latest) resolve to the correct icon.
            parts = model_id.split("/", 1)
            provider_key = parts[0].lstrip("~").lower() if len(parts) > 1 else ""
            icon_url = self._get_provider_icon(provider_key)
            # Build the prefixed ID that Open WebUI uses in the frontend
            db_model_id = f"{function_id}.{model_id}"

            if not icon_url:
                # No icon for this provider. If the DB holds one of our old
                # broken /images/models/ URLs, clear it so OWUI shows its
                # default icon rather than a broken image.
                try:
                    existing = self._resolve_maybe_awaitable(Models.get_model_by_id(db_model_id))
                    if existing and hasattr(existing, "meta") and existing.meta:
                        stale = getattr(existing.meta, "profile_image_url", "") or ""
                        if stale.startswith("https://openrouter.ai/images/models/"):
                            result = self._resolve_maybe_awaitable(
                                Models.update_model_by_id(
                                    db_model_id,
                                    self._icon_update_form(
                                        existing, "", ModelForm, ModelMeta, ModelParams
                                    ),
                                )
                            )
                            if result is None:
                                continue
                except Exception:
                    pass
                self._icons_synced.add(model_id)
                continue

            try:
                existing = self._resolve_maybe_awaitable(Models.get_model_by_id(db_model_id))
                if existing:
                    existing_icon = ""
                    if hasattr(existing, "meta") and existing.meta:
                        existing_icon = getattr(existing.meta, "profile_image_url", "") or ""

                    # Skip if icon is already the correct provider URL
                    if existing_icon == icon_url:
                        self._icons_synced.add(model_id)
                        continue

                    # Skip if icon was set by the user (not by OWUI or our sync).
                    # data: URLs are OWUI defaults; openrouter.ai URLs are ours.
                    marker = (
                        getattr(existing.meta, "openrouter_pipe_icon", None)
                        if existing.meta
                        else None
                    )
                    if (
                        existing_icon
                        and marker != existing_icon
                        and not _is_owui_managed_icon(existing_icon)
                    ):
                        self._icons_synced.add(model_id)
                        continue

                    # Proceed: icon is empty, an OWUI default, or one of our URLs
                    # Update existing model with icon, preserving user-set params
                    result = self._resolve_maybe_awaitable(
                        Models.update_model_by_id(
                            db_model_id,
                            self._icon_update_form(
                                existing, icon_url, ModelForm, ModelMeta, ModelParams
                            ),
                        )
                    )
                    if not self._icon_persisted(result, icon_url):
                        if result is not None:
                            _log_error("Icon not persisted", ValueError(model_id))
                        continue
                else:
                    # Model not yet in DB — best-effort early insert.
                    # OWUI will register models after pipes() returns and may
                    # overwrite this record, so do NOT mark as synced here.
                    # The next cache-hit call to _sync_model_icons will find the
                    # model in DB and update it correctly.
                    try:
                        self._resolve_maybe_awaitable(
                            Models.insert_new_model(
                                ModelForm(
                                    id=db_model_id,
                                    name=model.get("name", model_id),
                                    meta=ModelMeta(
                                        profile_image_url=icon_url, openrouter_pipe_icon=icon_url
                                    ),
                                    params=ModelParams(),
                                ),
                                user_id="pipe:openrouter",
                            )
                        )
                    except Exception:
                        pass
                    continue  # do not add to _icons_synced yet

                self._icons_synced.add(model_id)
            except Exception as exc:
                # Best-effort — don't let icon sync break model listing
                # Do NOT add to _icons_synced: allow retry on next call
                _log_error("Icon sync failed", exc)

    @staticmethod
    def get_provider_icon(provider: str) -> Optional[str]:
        """Return hardcoded icon URL for the given provider (fast path only).

        Does not consult the dynamic OpenRouter provider registry — for that,
        use ``_get_provider_icon`` on a Pipe instance.
        """
        return _PROVIDER_ICONS.get(provider.lower())

    def _load_provider_registry(self) -> dict:
        """Load OpenRouter's provider registry, refreshing every hour.

        Returns ``{slug: icon_url}`` (with each slug also indexed under its
        hyphen-stripped variant so e.g. ``x-ai`` resolves to the registry's
        ``xai`` entry).

        On a successful 200 response the full ``_PROVIDER_REGISTRY_TTL``
        applies.  On failure (non-200 or network error) the *existing* cached
        registry is preserved so previously-known icons are not lost; a
        shorter ``_PROVIDER_REGISTRY_FAIL_TTL`` back-off is applied so we
        retry sooner without hammering the API.  If no registry has ever been
        fetched successfully an empty dict is returned and the caller falls
        back to ``_PROVIDER_ICONS``.
        """
        now = time.monotonic()
        if (
            self._provider_registry is not None
            and (now - self._provider_registry_ts) < _PROVIDER_REGISTRY_TTL
        ):
            return self._provider_registry

        registry: dict = {}
        domains: dict = {}
        success = False
        try:
            resp = self._session.get(
                _PROVIDER_REGISTRY_URL,
                timeout=min(self.valves.REQUEST_TIMEOUT, 15),
                allow_redirects=False,
            )
            try:
                if resp.status_code == 200:
                    data = resp.json().get("data") or []
                    for entry in data:
                        slug = (entry or {}).get("slug") or ""
                        icon = ((entry or {}).get("icon") or {}).get("url") or ""
                        if not slug or not icon:
                            continue
                        if icon.startswith("/"):
                            icon = f"https://openrouter.ai{icon}"
                        if not _is_safe_url(icon):
                            continue
                        registry[slug] = icon
                        # When the registry serves a gstatic favicon, the
                        # original site URL is embedded in the ``url=``
                        # query param. Extract it so we can serve a
                        # privacy-friendlier favicon from the provider's
                        # own domain (USE_PROVIDER_DOMAIN_FAVICON valve).
                        if "gstatic.com/faviconV2" in icon:
                            try:
                                qs = urlparse.parse_qs(urlsplit(icon).query)
                                site = (qs.get("url") or [""])[0]
                                if site and _is_safe_url(site):
                                    host = (urlsplit(site).hostname or "").lower()
                                    if host:
                                        domains[slug] = host
                                        compact_d = slug.replace("-", "")
                                        if compact_d and compact_d != slug:
                                            domains.setdefault(compact_d, host)
                            except Exception:
                                pass
                        # Also index by hyphen-stripped slug — model-author IDs
                        # like ``x-ai`` map to provider slug ``xai``.
                        compact = slug.replace("-", "")
                        if compact and compact != slug:
                            registry.setdefault(compact, icon)
                    success = True
                else:
                    print(
                        f"[OpenRouter Pipe] Provider registry returned HTTP "
                        f"{resp.status_code} — provider icons may be incomplete"
                    )
            finally:
                resp.close()
        except Exception as exc:  # pragma: no cover
            _log_error("Provider registry fetch failed", exc)

        if success:
            # Successful fetch — update the cached registry and start the full TTL.
            self._provider_registry = registry
            self._provider_domain_cache = domains
            self._provider_registry_ts = now
        else:
            # Failed fetch (non-200 or network error): preserve any previously-good
            # registry so icons that were already known are not lost.  Apply a short
            # back-off so we retry in _PROVIDER_REGISTRY_FAIL_TTL seconds instead of
            # waiting the full hour.
            if self._provider_registry is None:
                self._provider_registry = {}
            self._provider_registry_ts = now - _PROVIDER_REGISTRY_TTL + _PROVIDER_REGISTRY_FAIL_TTL
        return self._provider_registry

    @staticmethod
    def _generate_letter_icon(provider_key: str) -> str:
        """Build a deterministic letter tile as a ``data:image/png`` URL.

        Final fallback when no hosted icon exists. Open WebUI rejects SVG data
        URIs for profile images, so the tile is a tiny raster PNG.

        - Privacy-safe: inline ``data:`` URL, no external request.
        - Stable colour from SHA256 of the provider key.
        - First letter of the key in white on the coloured rounded tile.

        Returns ``""`` only if the key is empty.
        """
        if not provider_key:
            return ""
        letter = provider_key[0].upper()
        glyph = _LETTER_GLYPHS.get(letter) or _LETTER_GLYPHS["?"]
        hue = hashlib.sha256(provider_key.encode("utf-8")).digest()[0] / 256.0
        red, green, blue = (round(c * 255) for c in colorsys.hls_to_rgb(hue, 0.45, 0.65))
        size, scale, radius = 64, 6, 12
        left = (size - 5 * scale) // 2
        top = (size - 7 * scale) // 2
        rows = bytearray()
        for y in range(size):
            rows.append(0)
            for x in range(size):
                # Round the four corners.
                dx = max(radius - x, x - (size - 1 - radius), 0)
                dy = max(radius - y, y - (size - 1 - radius), 0)
                if dx * dx + dy * dy > radius * radius:
                    rows += b"\x00\x00\x00\x00"
                    continue
                gx, gy = (x - left) // scale, (y - top) // scale
                lit = (
                    0 <= gx < 5 and 0 <= gy < 7 and x >= left and y >= top and glyph[gy][gx] == "1"
                )
                rows += b"\xff\xff\xff\xff" if lit else bytes((red, green, blue, 255))

        def chunk(kind: bytes, data: bytes) -> bytes:
            body = kind + data
            return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

        png = (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
            + chunk(b"IEND", b"")
        )
        return "data:image/png;base64," + base64.b64encode(png).decode("ascii")

    def _get_provider_icon(self, provider_key: str) -> Optional[str]:
        """Resolve a provider icon URL using the layered fallback chain.

        Order: registry exact match → registry hyphen-stripped → alias
        rewrite → hardcoded ``_PROVIDER_ICONS`` → generated letter SVG.
        The registry is authoritative because it always reflects
        OpenRouter's current CDN paths; the hardcoded dict and the alias
        map cover providers OpenRouter only exposes as gstatic favicons
        (which we refuse to embed in privacy mode); the letter tile ensures
        every model surfaces SOME icon instead of OWUI's default tile.
        """
        if not provider_key:
            return None
        key = provider_key.lower()
        registry = self._load_provider_registry()
        icon = registry.get(key) or registry.get(key.replace("-", ""))
        if icon:
            # gstatic favicons are fetched by the browser on every model render,
            # leaking the provider's domain to Google. Privacy-conscious
            # deployments can disable them (default off) — try the layered
            # fallback below instead.
            if icon.startswith("https://t0.gstatic.com/") and not self.valves.USE_GSTATIC_FAVICONS:
                icon = None
            else:
                return icon
        # Hardcoded list (always wins after registry skip).
        hard = _PROVIDER_ICONS.get(key)
        if hard:
            return hard
        # Alias rewrite (e.g. bytedance-seed → bytedance).
        alias = _PROVIDER_SLUG_ALIASES.get(key)
        if alias:
            aliased = (
                _PROVIDER_ICONS.get(alias)
                or registry.get(alias)
                or registry.get(alias.replace("-", ""))
            )
            if aliased and not (
                aliased.startswith("https://t0.gstatic.com/")
                and not self.valves.USE_GSTATIC_FAVICONS
            ):
                return aliased
        # Provider-domain favicon: when gstatic is blocked but the registry
        # entry includes the original provider URL, fetch that domain's
        # favicon instead. The request still leaks the provider's domain to
        # itself (already implied by the model selection), but no Google
        # middleman is involved.
        if self.valves.USE_PROVIDER_DOMAIN_FAVICON:
            domain = (
                self._provider_domain_cache.get(key)
                or self._provider_domain_cache.get(key.replace("-", ""))
                or (self._provider_domain_cache.get(alias) if alias else None)
            )
            if domain:
                return f"https://{domain}/favicon.ico"
        # Final fallback: deterministic letter tile so every model gets an icon.
        return self._generate_letter_icon(key)

    def _parse_provider_filter(self) -> Optional[set]:
        """Parse MODEL_PROVIDERS valve into a set of lowercase provider names."""
        val = (self.valves.MODEL_PROVIDERS or "").strip()
        if not val or val.upper() == "ALL":
            return None
        return {p.lower() for p in self._parse_csv(val)}

    @staticmethod
    def _parse_csv(value: str) -> List[str]:
        """Parse a comma-separated string into a list, skipping empty items."""
        if not value:
            return []
        return [item.strip() for item in value.split(",") if item.strip()]

    def _load_zdr_model_ids(self) -> frozenset:
        """Lazy-load OpenRouter's ZDR-capable model IDs and cache for the pipe lifetime.

        Returns the cached set on subsequent calls (including the empty-set
        sentinel returned on network failure, so we don't retry on every
        ``pipes()`` call). The endpoint returns a list of model IDs that have
        at least one Zero Data Retention provider endpoint.
        """
        # Ciphertext changes at every encryption; identify the key itself.
        key = EncryptedStr.decrypt(self.valves.OPENROUTER_API_KEY or "")
        scope = (self._base, self._credential_fingerprint(key))
        if (
            self._zdr_model_ids is not None
            and self._zdr_cache_scope == scope
            and (time.monotonic() - self._zdr_model_ids_ts) < self._zdr_cache_ttl
        ):
            return self._zdr_model_ids

        ids: set = set()
        success = False
        try:
            resp = self._session.get(
                f"{self._base}{_API_PATH_ZDR_ENDPOINTS}",
                headers=self._build_headers(include_content_type=False, valves=self.valves),
                timeout=min(self.valves.REQUEST_TIMEOUT, 30),
                allow_redirects=False,
            )
            try:
                if resp.status_code == 200:
                    payload = resp.json() or {}
                    success = isinstance(payload, dict)
                    if not success:
                        payload = {}
                    raw = payload.get("data") or payload.get("models") or []
                    for entry in raw:
                        if isinstance(entry, str):
                            ids.add(entry)
                        elif isinstance(entry, dict):
                            # OpenRouter's /endpoints/zdr returns the model
                            # slug under `model_id` (e.g. "anthropic/claude-..");
                            # fall back to id/model for forward-compat.
                            mid = entry.get("model_id") or entry.get("id") or entry.get("model")
                            if isinstance(mid, str) and mid:
                                ids.add(mid)
            finally:
                resp.close()
        except Exception as exc:  # pragma: no cover
            _log_error("ZDR endpoint fetch failed", exc)

        self._zdr_model_ids = frozenset(ids)
        self._zdr_cache_scope = scope
        self._zdr_cache_ttl = _PROVIDER_REGISTRY_TTL if success else _PROVIDER_REGISTRY_FAIL_TTL
        self._zdr_model_ids_ts = time.monotonic()
        return self._zdr_model_ids

    def _parse_variant_specs(self) -> List[tuple]:
        """Parse MODEL_VARIANTS into ``(base_id, variant_tag)`` pairs.

        Recognised tags are listed in ``_RECOGNISED_VARIANT_TAGS`` and ensure
        we don't accidentally fabricate IDs OpenRouter wouldn't honour.
        Unknown tags are skipped with a console note.
        """
        raw = self.valves.MODEL_VARIANTS or ""
        out: List[tuple] = []
        for spec in self._parse_csv(raw):
            if ":" not in spec:
                print(
                    f"[OpenRouter Pipe] Skipping malformed variant spec '{spec}' (expected base_id:variant_tag)"
                )
                continue
            base_id, _, tag = spec.rpartition(":")
            base_id = base_id.strip()
            tag = tag.strip().lower()
            if not base_id or not tag:
                continue
            if tag not in _RECOGNISED_VARIANT_TAGS:
                print(
                    f"[OpenRouter Pipe] Skipping unknown variant tag ':{tag}' "
                    f"(supported: {', '.join(sorted(_RECOGNISED_VARIANT_TAGS))})"
                )
                continue
            out.append((base_id, tag))
        return out

    def _build_web_search_plugin(self, valves) -> Optional[dict]:
        """Assemble the OpenRouter `web` plugin spec from valve settings.

        Returns ``None`` when the feature is disabled. Output mirrors the
        WebSearchPlugin schema from the official SDK
        (id/enabled/max_results/search_prompt/include_domains/exclude_domains).
        """
        if not valves.ENABLE_WEB_SEARCH:
            return None
        plugin: dict = {"id": "web"}
        max_results = valves.WEB_SEARCH_MAX_RESULTS
        if max_results:
            plugin["max_results"] = int(max_results)
        prompt = (valves.WEB_SEARCH_PROMPT or "").strip()
        if prompt:
            plugin["search_prompt"] = prompt
        include = self._parse_csv(valves.WEB_SEARCH_INCLUDE_DOMAINS)
        if include:
            plugin["include_domains"] = include
        exclude = self._parse_csv(valves.WEB_SEARCH_EXCLUDE_DOMAINS)
        if exclude:
            plugin["exclude_domains"] = exclude
        return plugin

    def _expand_variant_models(self, models: List[dict], prefix: str) -> List[dict]:
        """Append virtual variant entries to the catalog.

        Each ``base_id:variant`` entry inherits the base model's display name
        (with the tag appended) and reuses the same provider icon — only the
        ID changes so OpenRouter routes the request via the variant suffix.
        Variants whose base model isn't in the catalog (filtered out, or
        unknown to OpenRouter) are silently skipped.
        """
        specs = self._parse_variant_specs()
        if not specs:
            return models

        # Strip the user-set prefix so we can reuse base names verbatim.
        by_id: dict = {}
        for entry in models:
            mid = entry.get("id")
            if isinstance(mid, str):
                by_id[mid] = entry

        seen_variant_ids = {entry.get("id") for entry in models}
        appended: List[dict] = []
        for base_id, tag in specs:
            variant_id = f"{base_id}:{tag}"
            catalog_id = self._catalog_id(variant_id)
            routing_tags = [t for t in variant_id.split(":")[1:] if t in _ROUTING_VARIANT_TAGS]
            base_entry = by_id.get(catalog_id)
            if base_entry is None:
                print(f"[OpenRouter Pipe] Variant base not in catalog: {base_id} (skipping :{tag})")
                continue
            if not routing_tags:
                continue  # Catalog variants are real entries, never synthesized.
            entry_meta = self._catalog.get(catalog_id) or {}
            outputs = (entry_meta.get("architecture") or {}).get("output_modalities") or []
            if outputs and "text" not in outputs:
                continue  # Routing variants are chat features, not media options.
            if variant_id in seen_variant_ids:
                continue
            base_name = base_entry.get("name", base_id)
            # If the user set a prefix it's already in base_name; we only need
            # to suffix the tag label.
            tag_label = " + ".join(t.capitalize() for t in routing_tags)
            appended.append(
                {
                    "id": variant_id,
                    "name": f"{base_name} {tag_label}",
                }
            )
            seen_variant_ids.add(variant_id)

        return models + appended

    def _prepare_payload(self, body: dict, valves) -> dict:
        """Sanitize OWUI internals and inject provider routing, reasoning, and fallbacks."""
        payload = copy.deepcopy(body)

        # Strip Open WebUI internal keys
        for key in _OWUI_INTERNAL_KEYS:
            payload.pop(key, None)
        session_id = payload.pop("openrouter_session_id", None)
        if isinstance(session_id, str) and session_id.strip():
            payload["session_id"] = session_id

        # Open WebUI sends 'user' as a dict; OpenRouter expects a string id.
        user_val = payload.get("user")
        if isinstance(user_val, dict):
            uid = user_val.get("id") or ""
            if uid:
                payload["user"] = str(uid)
            else:
                payload.pop("user", None)

        # Fix model ID (strip manifold prefix)
        model = payload.get("model")
        if model:
            payload["model"] = self._clean_model_id(model)

        # --- Reasoning ---
        if valves.INCLUDE_REASONING:
            payload.setdefault("include_reasoning", True)

        effort = valves.REASONING_EFFORT.strip().lower()
        summary = valves.REASONING_SUMMARY_MODE.strip().lower()
        raw_reasoning = payload.get("reasoning")
        reasoning_cfg: dict = (
            copy.deepcopy(raw_reasoning) if isinstance(raw_reasoning, dict) else {}
        )
        explicit_reasoning = dict(reasoning_cfg)
        reasoning_on = (
            explicit_reasoning.get("enabled") is not False
            and explicit_reasoning.get("effort") != "none"
        )
        if (
            reasoning_on
            and effort in _REASONING_EFFORTS
            and "max_tokens" not in explicit_reasoning
            and not (effort == "none" and explicit_reasoning.get("enabled") is True)
        ):
            reasoning_cfg.setdefault("effort", effort)
        if summary in ("auto", "concise", "detailed"):
            reasoning_cfg.setdefault("summary", summary)
        if reasoning_on and valves.REASONING_MAX_TOKENS > 0 and "effort" not in explicit_reasoning:
            reasoning_cfg.setdefault("max_tokens", int(valves.REASONING_MAX_TOKENS))
            # Explicit token budget is preferred over an effort default.
            if "effort" not in explicit_reasoning:
                reasoning_cfg.pop("effort", None)
        reasoning_meta = (
            self._catalog.get(self._catalog_id(payload.get("model", "")), {}).get("reasoning") or {}
        )
        if reasoning_meta.get("mandatory") and (
            reasoning_cfg.get("effort") == "none" or reasoning_cfg.get("enabled") is False
        ):
            raise ValueError("Selected model requires reasoning and cannot disable it.")
        efforts = reasoning_meta.get("supported_efforts")
        if (
            isinstance(efforts, list)
            and reasoning_cfg.get("effort")
            and reasoning_cfg["effort"] not in efforts
        ):
            raise ValueError(
                "Unsupported reasoning effort for selected model; supported: " + ", ".join(efforts)
            )
        if reasoning_cfg:
            payload["reasoning"] = reasoning_cfg
            if (
                reasoning_cfg.get("exclude")
                or reasoning_cfg.get("effort") == "none"
                or reasoning_cfg.get("enabled") is False
            ):
                payload.pop("include_reasoning", None)

        # --- Service tier ---
        # OpenRouter documents only "flex" and "priority" as supported values.
        tier = (valves.SERVICE_TIER or "").strip().lower()
        if tier in ("flex", "priority"):
            payload["service_tier"] = tier

        # --- Provider routing ---
        raw_provider = payload.get("provider")
        provider: dict = copy.deepcopy(raw_provider) if isinstance(raw_provider, dict) else {}

        sort_val = valves.PROVIDER_SORT.strip().lower()
        if sort_val in ("price", "throughput", "latency"):
            provider["sort"] = sort_val

        order = self._parse_csv(valves.PROVIDER_ORDER)
        if order:
            provider["order"] = order

        ignore = self._parse_csv(valves.PROVIDER_IGNORE)
        if ignore:
            provider["ignore"] = ignore

        only = self._parse_csv(valves.PROVIDER_ONLY)
        if only:
            provider["only"] = only

        quantizations = self._parse_csv(valves.PROVIDER_QUANTIZATIONS)
        if quantizations:
            provider["quantizations"] = [q.lower() for q in quantizations]

        # `allow_fallbacks` defaults to true on OpenRouter, so only emit the
        # field when the operator opted out.
        if not valves.PROVIDER_ALLOW_FALLBACKS:
            provider["allow_fallbacks"] = False

        raw_price = provider.get("max_price")
        max_price: dict = copy.deepcopy(raw_price) if isinstance(raw_price, dict) else {}
        prompt_cap = (valves.PROVIDER_MAX_PRICE_PROMPT or "").strip()
        completion_cap = (valves.PROVIDER_MAX_PRICE_COMPLETION or "").strip()
        for name, cap in (("prompt", prompt_cap), ("completion", completion_cap)):
            if not cap:
                continue
            try:
                if name in max_price and float(max_price[name]) <= float(cap):
                    continue  # Keep the stricter request-level spending limit.
            except (ValueError, TypeError):
                pass
            max_price[name] = cap
        if max_price:
            provider["max_price"] = max_price

        if valves.REQUIRE_PARAMETERS:
            provider["require_parameters"] = True

        dc = valves.DATA_COLLECTION.strip().lower()
        if dc == "deny":
            provider["data_collection"] = "deny"

        # ZDR enforcement: forces OpenRouter to route only to Zero Data
        # Retention endpoints; the call fails fast if none exist for the
        # selected model.
        if valves.ZDR_ENFORCE:
            provider["zdr"] = True

        if provider:
            payload["provider"] = provider

        # --- Fallback models ---
        fallbacks = self._parse_csv(valves.FALLBACK_MODELS)
        if fallbacks:
            primary = payload.get("model", "")
            seen = {primary}
            unique_fallbacks = []
            for f in fallbacks:
                if f not in seen:
                    seen.add(f)
                    unique_fallbacks.append(f)
            payload["models"] = [primary] + unique_fallbacks

        # --- Transforms (middle-out) ---
        if valves.ENABLE_MIDDLE_OUT:
            payload["transforms"] = ["middle-out"]

        # --- Web search plugin ---
        # Append (don't overwrite) so the user can stack additional plugins
        # via the request body. Skip silently if a `web` plugin is already
        # present — first-match wins.
        web_plugin = self._build_web_search_plugin(valves)
        if web_plugin is not None:
            existing_plugins = payload.get("plugins")
            if not isinstance(existing_plugins, list):
                existing_plugins = []
            already_has_web = any(
                isinstance(p, dict) and p.get("id") == "web" for p in existing_plugins
            )
            if not already_has_web:
                existing_plugins.append(web_plugin)
                payload["plugins"] = existing_plugins

        # --- Cache control (Anthropic) ---
        if valves.ENABLE_CACHE_CONTROL:
            self._inject_cache_control(payload, valves)

        # Request usage accounting explicitly so cost/credit footers aren't blank.
        if valves.SHOW_COST_INFO:
            payload["usage"] = {"include": True}

        rf = (valves.RESPONSE_FORMAT or "").strip()
        if "response_format" not in payload:
            if rf == "json_object":
                payload["response_format"] = {"type": "json_object"}
            elif rf == "json_schema":
                _schema_str = (getattr(valves, "RESPONSE_SCHEMA", "") or "").strip()
                if _schema_str:
                    try:
                        _schema = json.loads(_schema_str)
                        payload["response_format"] = {
                            "type": "json_schema",
                            "json_schema": {
                                "name": "response",
                                "schema": _schema,
                                "strict": True,
                            },
                        }
                    except json.JSONDecodeError as exc:
                        print(
                            f"[OpenRouter Pipe] RESPONSE_SCHEMA not applied (invalid JSON): {exc}"
                        )

        tc = (valves.TOOL_CHOICE or "").strip().lower()
        if tc in ("none", "auto", "required") and "tool_choice" not in payload:
            payload["tool_choice"] = tc

        return payload

    def _media_preferences(self, body: dict, valves: "Pipe.Valves") -> dict:
        """Speech accepts privacy/options, not the chat routing preferences."""
        raw_provider = body.get("provider")
        original = raw_provider if isinstance(raw_provider, dict) else {}
        provider: dict = {}
        if valves.ZDR_ENFORCE or original.get("zdr") is True:
            provider["zdr"] = True
        if (
            valves.DATA_COLLECTION.strip().lower() == "deny"
            or original.get("data_collection") == "deny"
        ):
            provider["data_collection"] = "deny"
        if isinstance(original.get("options"), dict):
            provider["options"] = copy.deepcopy(original["options"])
        result = {"provider": provider} if provider else {}
        if body.get("openrouter_session_id"):
            result["session_id"] = body["openrouter_session_id"]
        return result

    @staticmethod
    def _catalog_id(model_id: str) -> str:
        """Keep catalog variants; strip all routing suffixes for metadata only."""
        parts = model_id.split(":")
        return ":".join([parts[0]] + [p for p in parts[1:] if p not in _ROUTING_VARIANT_TAGS])

    @staticmethod
    def _merge_tools(existing: Optional[list], client_tools: Optional[list]) -> list:
        """Union by function name/server type, including named server workers."""
        merged = {}
        for tool in list(existing or []) + list(client_tools or []):
            if not isinstance(tool, dict):
                continue
            kind = tool.get("type")
            if kind == "function":
                block = tool.get("function")
                identity = (kind, block.get("name") if isinstance(block, dict) else None)
            else:
                block = tool.get("parameters")
                identity = (kind, block.get("name") if isinstance(block, dict) else None)
            merged[identity] = copy.deepcopy(tool)
        return list(merged.values())

    def _inject_cache_control(self, payload: dict, valves) -> None:
        """Inject Anthropic cache_control on the longest text chunk.

        Applies to the first matching role (system, then user). Open WebUI sends
        plain-text messages as strings, which cannot carry a breakpoint: for
        Claude models they become a single text chunk. Only one chunk is
        tagged ('first match wins') to avoid excessive cache entries. The TTL
        valve (5m/1h) is propagated into the breakpoint so longer-lived caches
        are honoured by Anthropic.
        """
        ttl = (valves.ANTHROPIC_PROMPT_CACHE_TTL or "").strip().lower()
        cache_payload: dict = {"type": "ephemeral"}
        if ttl in ("5m", "1h"):
            cache_payload["ttl"] = ttl
        try:
            messages = payload.get("messages", [])
            wrap_text = self._is_anthropic_model(payload.get("model") or "")
            for role in ("system", "user"):
                for message in (msg for msg in messages if msg.get("role") == role):
                    content = message.get("content")
                    if wrap_text and isinstance(content, str) and content.strip():
                        content = message["content"] = [{"type": "text", "text": content}]
                    if not isinstance(content, list):
                        continue
                    longest_idx, longest_len = -1, -1
                    for idx, chunk in enumerate(content):
                        if chunk.get("type") != "text":
                            continue
                        length = len(chunk.get("text", ""))
                        if length > longest_len:
                            longest_idx, longest_len = idx, length
                    if longest_idx >= 0:
                        content[longest_idx]["cache_control"] = dict(cache_payload)
                        return
        except Exception as exc:  # pragma: no cover
            print(f"[OpenRouter Pipe] cache_control not applied: {exc}")

    @staticmethod
    def _is_anthropic_model(model_id: str) -> bool:
        """Return True if the (possibly variant-suffixed) model ID is Claude."""
        if not isinstance(model_id, str):
            return False
        # Strip leading '~' (latest aliases) before the prefix check.
        return model_id.lstrip("~").lower().startswith("anthropic/")

    def _resolve_referer(self, valves) -> str:
        """Pick the HTTP-Referer header sent to OpenRouter.

        Order: explicit valve override → cached WEBUI_URL env → default.
        Validates that an override is a full URL with scheme; falls back
        silently otherwise so a misconfigured valve never breaks requests.
        """
        override = (valves.HTTP_REFERER_OVERRIDE or "").strip()
        # Reject control characters (CR/LF/NUL) that could split the header,
        # then require a full http(s) URL.  Fall back silently otherwise.
        if override and not any(c in override for c in "\r\n\x00"):
            if override.startswith(("http://", "https://")):
                return override
        return self._referer

    def _build_headers(
        self,
        include_content_type: bool = True,
        *,
        model_id: Optional[str] = None,
        valves,
    ) -> dict:
        """Build HTTP headers for OpenRouter API requests.

        ``model_id`` is the (post-clean) ID about to be invoked; passing it
        lets us inject provider-specific beta headers (e.g. Anthropic's
        interleaved-thinking) only when relevant.
        """
        encrypted_key = valves.OPENROUTER_API_KEY or ""
        cached_auth = self._auth_header_cache.get(encrypted_key)
        if cached_auth is None:
            cached_auth = f"Bearer {_resolved_api_key(encrypted_key)}"
            # Bound the cache to a handful of entries so user-valve key
            # overrides (different ciphertext per user) don't grow it
            # unboundedly. 32 is well above any realistic per-pipe
            # workload — kick the cache out wholesale if we exceed it.
            if len(self._auth_header_cache) >= 32:
                self._auth_header_cache.clear()
            self._auth_header_cache[encrypted_key] = cached_auth
        headers = {
            "Authorization": cached_auth,
            "HTTP-Referer": self._resolve_referer(valves),
            "X-Title": self._title,
        }
        if include_content_type:
            headers["Content-Type"] = "application/json"

        if (
            model_id
            and valves.ENABLE_ANTHROPIC_INTERLEAVED_THINKING
            and self._is_anthropic_model(model_id)
        ):
            existing = headers.get("anthropic-beta", "")
            features = [p.strip() for p in existing.split(",") if p.strip()]
            if _ANTHROPIC_INTERLEAVED_THINKING_BETA not in features:
                features.append(_ANTHROPIC_INTERLEAVED_THINKING_BETA)
            headers["anthropic-beta"] = ",".join(features)

        return headers

    @staticmethod
    def _build_tools_payload(__tools__) -> Optional[list]:
        """Convert OWUI's __tools__ dict into an OpenAI `tools` array, or None.

        Entries without a usable `spec` are skipped. Returns None when there is
        nothing to send so callers can cleanly fall back to the non-tool path.
        """
        if not __tools__:
            return None
        out = []
        for entry in __tools__.values():
            spec = entry.get("spec") if isinstance(entry, dict) else None
            if spec:
                out.append({"type": "function", "function": spec})
        return out or None

    def _model_has_cap(self, model_id: str, cap_ids: frozenset) -> bool:
        """Whether ``model_id`` is in ``cap_ids`` (a per-capability model set).

        Returns True when ``cap_ids`` is empty (unknown — ``pipes()`` hasn't
        populated or the fetch failed) so we never strip a param blindly; only
        strip when we POSITIVELY know the model lacks the capability. Virtual
        variants (``base:nitro``) inherit the base model's capability.
        """
        catalog_id = self._catalog_id(model_id)
        if self._catalog and catalog_id not in self._catalog:
            return True  # Presets/custom/filtered-out metadata is unknown.
        if not cap_ids and not self._catalog:
            return True
        if model_id in cap_ids:
            return True
        return catalog_id in cap_ids

    def _model_supports_tools(self, model_id: str) -> bool:
        """Whether ``model_id`` has a tool-calling endpoint, per the catalog."""
        return self._model_has_cap(model_id, self._tool_capable_ids)

    @staticmethod
    def _tool_result_text(result, tool_type: Optional[str] = None) -> str:
        """Serialize a tool result for the model, following OWUI's conventions.

        External tool servers return ``(data, response_headers)``: the headers
        are transport metadata and may hold cookies, so they never reach the
        model. Embedded UI tools return ``(HTMLResponse, context)``.
        """
        if isinstance(result, tuple) and len(result) == 2:
            if hasattr(result[0], "body") and hasattr(result[0], "status_code"):
                result = result[1]
            elif tool_type in ("external", "action", "terminal"):
                result = result[0]
        if isinstance(result, (dict, list, tuple)):
            try:
                return json.dumps(result, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                pass  # Non-string keys or cycles: fall back to repr.
        return str(result)

    async def _execute_tool_calls(self, tool_calls, __tools__, __event_emitter__) -> list:
        """Execute model tool_calls in parallel; return one role:tool message each.

        Supports sync and async callables. Any failure (unknown tool, bad JSON
        args, callable raising) is returned as the tool message content so the
        model can recover — never raised.
        """

        async def _run_one(call):
            call = call if isinstance(call, dict) else {}
            fn_block = call.get("function") or {}
            fn_block = fn_block if isinstance(fn_block, dict) else {}
            name = fn_block.get("name", "")
            call_id = call.get("id", "")
            if __event_emitter__:
                try:
                    await __event_emitter__(
                        {
                            "type": "status",
                            "data": {"description": f"🔧 Calling {name}…", "done": False},
                        }
                    )
                except Exception:
                    pass
            entry = (__tools__ or {}).get(name)
            if not entry:
                return {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": f"Error: unknown tool '{name}'",
                }
            try:
                args = json.loads(fn_block.get("arguments") or "{}")
                if not isinstance(args, dict):
                    raise ValueError("arguments did not decode to an object")
                spec = entry.get("spec") or {}
                parameters = spec.get("parameters") or {}
                properties = parameters.get("properties") or {}
                allowed = set(properties) if isinstance(properties, dict) else set()
                args = {k: v for k, v in args.items() if k in allowed and not k.startswith("__")}
            except Exception as exc:
                return {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": f"Error: invalid tool arguments — {exc}",
                }
            try:
                callable_fn = entry.get("callable")
                original = getattr(callable_fn, "__function__", None)
                if callable(original) and not inspect.iscoroutinefunction(original):
                    # Keep OWUI's argument coercion and frozen context. Its async
                    # wrapper around a sync function must execute off the loop.
                    result = await asyncio.to_thread(lambda: asyncio.run(callable_fn(**args)))
                elif inspect.iscoroutinefunction(callable_fn):
                    result = callable_fn(**args)
                else:
                    result = await asyncio.to_thread(callable_fn, **args)
                if inspect.isawaitable(result):
                    result = await result
                content = self._tool_result_text(result, entry.get("type"))
            except Exception as exc:
                _log_error("Tool execution failed", exc)
                content = f"Error: tool '{name}' failed ({type(exc).__name__})"
            return {"role": "tool", "tool_call_id": call_id, "content": content}

        if not tool_calls:
            return []
        return list(await asyncio.gather(*(_run_one(c) for c in tool_calls)))

    _CREDIT_TTL = 60.0

    def _credit_cache_evict_if_needed(self) -> None:
        """Bound the per-key credit cache to avoid unbounded growth."""
        if len(self._credit_cache) > 1000:
            self._credit_cache.clear()

    def _fetch_credit_balance(self, valves) -> Optional[float]:
        """Return remaining key limit, not management-only account credits."""
        key = EncryptedStr.decrypt(valves.OPENROUTER_API_KEY or "")
        if not key:
            return None
        key_hash = (self._base, self._credential_fingerprint(key))
        cached = self._credit_cache.get(key_hash)
        if cached and (time.monotonic() - cached[1]) < self._CREDIT_TTL:
            return cached[0]
        resp = None
        remaining = None
        try:
            resp = self._session.get(
                f"{self._base}{_API_PATH_KEY}",
                headers=self._build_headers(include_content_type=False, valves=valves),
                timeout=min(valves.REQUEST_TIMEOUT, 15),
                allow_redirects=False,
            )
            if resp.status_code == 200:
                envelope = resp.json()
                data = envelope.get("data") if isinstance(envelope, dict) else None
                if isinstance(data, dict) and data.get("limit_remaining") is not None:
                    remaining = float(data["limit_remaining"])
                    if not math.isfinite(remaining):
                        remaining = None
        except Exception:
            remaining = None
        finally:
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass
        self._credit_cache_evict_if_needed()
        self._credit_cache[key_hash] = (remaining, time.monotonic())
        return remaining

    def _credit_balance_cached(self, valves) -> Optional[float]:
        """Read the credit balance from cache ONLY — never trigger an HTTP
        fetch. Used by stream/non-stream/tool footer builders that run in
        sync-generator paths or inside ``asyncio.to_thread`` workers,
        where doing a fresh blocking GET would either stall the SSE
        stream or block the event loop. Callers should pre-warm the
        cache via ``_prefetch_credit_if_enabled`` before yielding the
        footer.
        """
        key = EncryptedStr.decrypt(valves.OPENROUTER_API_KEY or "")
        if not key:
            return None
        key_hash = (self._base, self._credential_fingerprint(key))
        cached = self._credit_cache.get(key_hash)
        if cached and (time.monotonic() - cached[1]) < self._CREDIT_TTL:
            return cached[0]
        return None

    @staticmethod
    def _format_credit_info(remaining: Optional[float], currency: str = "USD") -> str:
        """Format the remaining-credit footer line."""
        if remaining is None:
            return ""
        symbol = "$"
        return f"\n\n---\n*OpenRouter API-key limit remaining: {symbol}{remaining:.2f}*"

    @staticmethod
    def _is_openrouter_url(url: str) -> bool:
        """Return True only if ``url`` is an HTTPS URL on the openrouter.ai
        domain. Used as the SSRF / auth-leak guard before we send the
        Authorization bearer to a URL the upstream JSON dictates (the
        polling_url returned by POST /videos and the unsigned_urls[] in
        the completed job body)."""
        if not isinstance(url, str) or "\\" in url or any(c.isspace() or ord(c) < 32 for c in url):
            return False
        try:
            parsed = urlsplit(url)
            prepared = requests.Request("GET", url).prepare()
            transport = urlsplit(prepared.url)
            if (
                parsed.username is not None
                or parsed.password is not None
                or parsed.port not in (None, 443)
            ):
                return False
        except Exception:
            return False
        if parsed.scheme != "https" or transport.scheme != "https":
            return False
        host = (parsed.hostname or "").lower()
        if not host:
            return False
        return host == transport.hostname and (
            host == "openrouter.ai" or host.endswith(".openrouter.ai")
        )

    @staticmethod
    def _extract_video_prompt(body: dict) -> str:
        """Pull the latest user-message text out of an OpenAI-style ``body``.

        Video generation models take a flat ``prompt`` string, not a chat
        history. We grab the most recent ``role=="user"`` message and flatten
        ``[{"type":"text","text":...}]`` parts to a single string.
        """
        msgs = body.get("messages") or []
        for m in reversed(msgs):
            if not isinstance(m, dict) or m.get("role") != "user":
                continue
            content = m.get("content")
            if isinstance(content, str):
                return content.strip()
            if isinstance(content, list):
                parts = []
                for p in content:
                    if isinstance(p, dict) and p.get("type") == "text":
                        t = p.get("text")
                        if isinstance(t, str):
                            parts.append(t)
                joined = " ".join(parts).strip()
                return joined
            return ""
        return ""

    @staticmethod
    def _extract_message_text(body: dict, role: str) -> str:
        """Return the latest message of ``role`` as flat text (str or text parts)."""
        msgs = body.get("messages") or []
        for m in reversed(msgs):
            if not isinstance(m, dict) or m.get("role") != role:
                continue
            content = m.get("content")
            if isinstance(content, str):
                return content.strip()
            if isinstance(content, list):
                parts = []
                for p in content:
                    if isinstance(p, dict) and p.get("type") == "text":
                        t = p.get("text")
                        if isinstance(t, str):
                            parts.append(t)
                joined = " ".join(parts).strip()
                return joined
            return ""
        return ""

    @staticmethod
    def _extract_tts_text(body: dict, source: str) -> str:
        """Pick the text a TTS model should speak, per the TTS_SOURCE valve.

        'user'      → latest user message (echo TTS).
        'assistant' → latest assistant reply ("read that answer aloud").
        'auto'      → assistant reply if the chat has one, else the user text.
        """
        source = (source or "auto").strip().lower()
        if source == "user":
            return Pipe._extract_message_text(body, "user")
        if source == "assistant":
            return Pipe._extract_message_text(body, "assistant")
        # auto: prefer the last assistant reply, BUT skip our own audio/video
        # embeds (a prior TTS turn) — those aren't text to speak. Fall back to
        # the user's message when the last assistant turn was such an embed.
        assistant = Pipe._extract_message_text(body, "assistant")
        if assistant and (
            assistant.startswith("OpenRouter Error:")
            or "<audio" in assistant.lower()
            or "<video" in assistant.lower()
        ):
            assistant = ""
        return (
            Pipe._strip_pipe_footers(assistant)
            if assistant
            else Pipe._extract_message_text(body, "user")
        )

    @staticmethod
    def _strip_pipe_footers(text: str) -> str:
        """Only strip our own separator-prefixed diagnostic blocks."""
        return re.split(
            r"\n\n---\n(?=\*+(?:\*?Tokens:|\*?Cost:|Generation ID|OpenRouter |Tool calling stopped|Responded by)|Citations:)",
            text,
            maxsplit=1,
        )[0].strip()

    @staticmethod
    def _parse_voice_directive(text: str) -> tuple:
        """Extract an optional ``[voice=NAME]`` directive; return (voice, cleaned).

        The directive is removed from the spoken text so it isn't read aloud.
        Returns (None, text) when absent.
        """
        if not text:
            return (None, text)
        m = _TTS_VOICE_DIRECTIVE_RE.search(text)
        if not m:
            return (None, text)
        voice = (m.group(1) or "").strip()
        cleaned = _TTS_VOICE_DIRECTIVE_RE.sub("", text, count=1)
        return (voice or None, cleaned)

    @staticmethod
    def _clean_tts_text(text: str) -> str:
        """Strip markup/emoji/code/LaTeX so a TTS model speaks clean prose.

        Mirrors Open WebUI's removeEmojis + removeFormattings chain (plus
        <details> stripping and LaTeX removal) so the voice doesn't read
        "asterisk asterisk", URLs, code, or reasoning panels aloud.
        """
        if not text:
            return ""
        if len(text) > _TTS_INPUT_MAX_CHARS:
            raise ValueError(f"Speech input exceeds {_TTS_INPUT_MAX_CHARS} characters; shorten it.")
        # Each tag is visited once; repeated unmatched openers never cause
        # repeated scans to the end of the input.
        pattern = re.compile(r"</?(?:details|think|audio|video)\b[^>]{0,256}>", re.IGNORECASE)
        pieces, cursor, depth = [], 0, 0
        for tag in pattern.finditer(text):
            closing = tag.group().startswith("</")
            if not closing and depth == 0:
                pieces.append(text[cursor : tag.start()])
            depth = max(0, depth - 1) if closing else depth + 1
            if depth == 0:
                cursor = tag.end()
        if depth == 0:
            pieces.append(text[cursor:])
        t = "".join(pieces)
        t = _TTS_DIV_TAG_RE.sub("", t)  # their <div> wrappers
        t = _TTS_EMOJI_RE.sub("", t)  # emoji/pictographs
        t = _TTS_CODE_FENCE_RE.sub("", t)  # fenced code blocks (dropped)
        t = _TTS_TABLE_ROW_RE.sub("", t)  # table rows
        t = _TTS_BOLD_RE.sub(r"\1", t)  # **bold** → bold
        t = _TTS_STRIKE_RE.sub(r"\1", t)  # ~~s~~ → s
        t = _TTS_ITALIC_RE.sub(r"\1", t)  # *italic* → italic
        t = _TTS_INLINE_CODE_RE.sub(r"\1", t)  # `code` → code (keep inner text)
        t = _TTS_LINK_RE.sub(r"\1", t)  # [label](url) → label
        t = _TTS_REF_DEF_RE.sub("", t)  # reference link defs
        t = _TTS_HEADER_RE.sub("", t)  # # headers
        t = _TTS_BULLET_RE.sub("", t)  # - bullets
        t = _TTS_NUMLIST_RE.sub("", t)  # 1. numbered lists
        t = _TTS_QUOTE_RE.sub("", t)  # > blockquotes
        t = _TTS_FOOTNOTE_RE.sub("", t)  # [^1] footnote refs
        t = _strip_delimited(t, "$$", "$$")
        t = _strip_delimited(t, "\\[", "\\]")
        t = _strip_delimited(t, "\\(", "\\)", keep_inner=True)
        t = _TTS_LATEX_INLINE_RE.sub("", t)  # $...$
        t = _TTS_MULTINEWLINE_RE.sub("\n", t)  # collapse blank lines
        t = _TTS_MULTISPACE_RE.sub(" ", t)  # collapse runs of spaces
        return t.strip()

    @staticmethod
    def _hardwrap_text(text: str, max_chars: int) -> List[str]:
        """Split an over-cap string on whitespace into <= max_chars pieces.

        A single token longer than the cap is hard-cut so no piece ever exceeds
        the provider limit.
        """
        out: List[str] = []
        cur = ""
        for word in text.split(" "):
            if not word:
                continue
            if not cur:
                cur = word
            elif len(cur) + 1 + len(word) <= max_chars:
                cur += " " + word
            else:
                out.append(cur)
                cur = word
            while len(cur) > max_chars:
                out.append(cur[:max_chars])
                cur = cur[max_chars:]
        if cur:
            out.append(cur)
        return out

    @staticmethod
    def _split_tts_text(
        text: str, max_chars: int = _TTS_MAX_CHARS, mode: str = "punctuation"
    ) -> List[str]:
        """Split cleaned text into provider-safe chunks (each <= max_chars).

        Every chunk is a separate paid request, so neighbouring sentences
        ('punctuation') or paragraphs share one until it reaches
        ``_TTS_GROUP_CHARS``; short texts stay whole. Chunks are slices of the
        original text, which keeps the line breaks (and pauses) inside them.
        'none' only hard-wraps at ``max_chars``.
        """
        if not text or not text.strip():
            return []
        mode = (mode or "punctuation").strip().lower()
        if mode == "none":
            pieces = [text]
        else:
            boundary = _TTS_PARAGRAPH_SPLIT_RE if mode == "paragraphs" else _TTS_SENTENCE_SPLIT_RE
            limit = min(_TTS_GROUP_CHARS, max_chars)
            pieces = []
            start = end = cursor = 0
            for stop, following in [m.span() for m in boundary.finditer(text)] + [
                (len(text), len(text))
            ]:
                if end > start and stop - start > limit:
                    pieces.append(text[start:end])
                    start = cursor
                end, cursor = stop, following
            pieces.append(text[start:end])
        out: List[str] = []
        for p in pieces:
            p = p.strip()
            if not p:
                continue
            if len(p) <= max_chars:
                out.append(p)
            else:
                out.extend(c for c in Pipe._hardwrap_text(p, max_chars) if c.strip())
        return out

    async def _owui_upload_bytes(
        self,
        request,
        user,
        metadata,
        raw_bytes: bytes,
        content_type: str,
        modality_label: str,
    ) -> Optional[tuple]:
        """Generic 'persist bytes through OWUI's file system' helper.

        All three media flows (image rewrite, video gen, audio gen) go
        through the same OWUI-side path: import ``upload_image`` from
        ``open_webui.routers.images`` (which despite the name accepts any
        MIME — it's a thin wrapper around the generic ``upload_file_handler``),
        resolve the user (sync on old OWUI, async on new), then upload.
        This helper centralises the boilerplate + error logging so the
        per-modality wrappers stay one-liners.

        Returns ``(file_id, url)`` on success and ``None`` when the OWUI
        runtime context is missing or the upload itself fails. The
        ``modality_label`` is used only in the error log so the operator
        can tell which path failed.
        """
        if (
            request is None
            or not isinstance(user, dict)
            or not user.get("id")
            or not isinstance(metadata, dict)
            or not metadata.get("chat_id")
        ):
            return None
        try:
            from open_webui.routers.images import upload_image as _upload_image
            from open_webui.models.users import Users as _Users
        except Exception as exc:
            _log_error("OWUI file-upload helpers unavailable", exc)
            return None
        try:
            _maybe_user = _Users.get_user_by_id(user["id"])
            if inspect.isawaitable(_maybe_user):
                _maybe_user = await _maybe_user
            owui_user = _maybe_user
        except Exception as exc:
            _log_error("OWUI user resolution failed", exc)
            return None
        if owui_user is None:
            return None
        try:
            file_item, new_url = await _upload_image(
                request, raw_bytes, content_type, metadata, owui_user
            )
        except Exception as exc:
            _log_error(f"{modality_label} upload to OWUI failed", exc)
            return None
        # Older OWUI returns the file URL as a string; 0.11.x returns a dict
        # {"id", "url", "name", "content_type"}.
        if isinstance(new_url, dict):
            new_url = new_url.get("url")
        file_id = getattr(file_item, "id", None) if file_item is not None else None
        if not file_id or not isinstance(new_url, str) or not new_url:
            return None
        return (str(file_id), new_url)

    async def _media_preflight(self, request, user, metadata) -> Optional[str]:
        """Check mandatory persistence context before starting billable media."""
        if (
            request is None
            or not isinstance(user, dict)
            or not user.get("id")
            or not isinstance(metadata, dict)
            or not metadata.get("chat_id")
        ):
            return "OpenRouter Error: Media requires an active OWUI chat and authenticated storage context."
        try:
            from open_webui.routers.images import upload_image
            from open_webui.models.users import Users

            if not inspect.iscoroutinefunction(upload_image):
                return "OpenRouter Error: Media upload requires Open WebUI 0.11.4 or newer."
            resolved = Users.get_user_by_id(user["id"])
            if inspect.isawaitable(resolved):
                resolved = await resolved
            if resolved is None:
                return "OpenRouter Error: Media storage user is unavailable."
        except Exception as exc:
            _log_error("Media persistence preflight failed", exc)
            return "OpenRouter Error: Open WebUI media storage is unavailable (see server logs)."
        return None

    def _trim_pending_media(self) -> None:
        """Bound ownership-scoped recovery buffers by age, count and bytes."""
        now = time.monotonic()
        for cache in (self._speech_pending, self._video_pending):
            for key in list(cache):
                if now - cache[key]["ts"] >= _SPEECH_CACHE_TTL:
                    cache.pop(key)
            while len(cache) > 64:
                cache.pop(next(iter(cache)))
        total = sum(
            len(c[0]) for entry in self._speech_pending.values() for c in entry.get("chunks", [])
        )
        while total > _AUDIO_MAX_BYTES and self._speech_pending:
            entry = self._speech_pending.pop(next(iter(self._speech_pending)))
            total -= sum(len(c[0]) for c in entry.get("chunks", []))

    async def _upload_audio_to_owui(
        self, request, user, metadata, audio_bytes: bytes, content_type: str = "audio/mpeg"
    ) -> Optional[tuple]:
        """Store generated audio bytes via OWUI's file-upload helper."""
        return await self._owui_upload_bytes(
            request, user, metadata, audio_bytes, content_type, "Audio"
        )

    @staticmethod
    def _wrap_pcm16_as_wav(pcm_bytes: bytes, sample_rate: int = 24000, channels: int = 1) -> bytes:
        """Wrap raw signed-16-bit PCM audio in a minimal RIFF/WAVE container.

        OpenAI gpt-audio streaming returns raw little-endian PCM samples
        with no container; browsers cannot play that via ``<audio>`` so we
        prepend a 44-byte WAV header. Defaults match OpenAI's spec
        (24 kHz, mono).
        """
        byte_rate = sample_rate * channels * 2  # 16-bit = 2 bytes per sample
        block_align = channels * 2
        data_size = len(pcm_bytes)
        # RIFF/WAVE header for PCM (format code 1), 16-bit samples.
        header = b"RIFF"
        header += struct.pack("<I", 36 + data_size)
        header += b"WAVEfmt "
        header += struct.pack("<I", 16)  # fmt chunk size
        header += struct.pack("<H", 1)  # PCM
        header += struct.pack("<H", channels)
        header += struct.pack("<I", sample_rate)
        header += struct.pack("<I", byte_rate)
        header += struct.pack("<H", block_align)
        header += struct.pack("<H", 16)  # bits per sample
        header += b"data"
        header += struct.pack("<I", data_size)
        return header + pcm_bytes

    async def _materialize_audio_output(
        self,
        audio_b64: str,
        valves,
        request,
        user,
        metadata,
        audio_format: Optional[str] = None,
    ) -> str:
        """Decode collected base64 audio, upload to OWUI, return the embed.

        ``audio_format`` is what the caller requested in the upstream
        payload (``payload.audio.format``). It overrides the valve default
        because per-model overrides (e.g. forcing pcm16 for openai/gpt-audio)
        change at request time. Returns ``""`` if bytes can't be decoded or
        the upload fails — the stream caller treats that as "no embed".
        """
        if not isinstance(audio_b64, str) or len(audio_b64) > ((_AUDIO_MAX_BYTES + 2) // 3) * 4:
            return ""
        try:
            padded = audio_b64 + "=" * (-len(audio_b64) % 4)
            audio_bytes = base64.b64decode(padded)
        except Exception as exc:
            _log_error("Audio base64 decode failed", exc)
            return ""
        if not audio_bytes:
            return ""
        # Enforce the audio byte cap symmetrically with the video path.
        if len(audio_bytes) > _AUDIO_MAX_BYTES:
            print(
                f"[OpenRouter Pipe] Audio payload {len(audio_bytes)} bytes "
                f"exceeds cap {_AUDIO_MAX_BYTES} — rejected."
            )
            return ""
        fmt = (audio_format or valves.AUDIO_OUTPUT_FORMAT or "mp3").lower()
        # Raw PCM has no container; wrap in WAV so the browser can play it.
        if fmt == "pcm16":
            audio_bytes = self._wrap_pcm16_as_wav(audio_bytes)
        content_type = _AUDIO_FORMAT_TO_MIME.get(fmt, "audio/mpeg")
        # Defence-in-depth: the format string came from the per-request
        # payload, but reject anything that resolved to a non-whitelisted
        # MIME so a future format-table edit can't accidentally let
        # text/* or image/* leak through.
        if content_type not in _AUDIO_MIME_WHITELIST:
            print(
                f"[OpenRouter Pipe] Audio content_type {content_type!r} not in "
                "whitelist — rejected."
            )
            return ""
        upload = await self._upload_audio_to_owui(
            request, user, metadata, audio_bytes, content_type=content_type
        )
        if not upload:
            return ""
        _file_id, new_url = upload
        clean_url = new_url.split("?", 1)[0]
        # Same block-HTML pattern as video: wrap in <div> so marked emits a
        # block html token; OWUI's HtmlToken.svelte then captures the inner
        # URL text via /<audio[^>]*>([\\s\\S]*?)<\\/audio>/ and renders a
        # real <audio controls> element.
        return f"\n\n<div><audio>{clean_url}</audio></div>\n\n"

    async def _upload_video_to_owui(
        self, request, user, metadata, video_bytes: bytes, content_type: str = "video/mp4"
    ) -> Optional[tuple]:
        """Store generated video bytes via OWUI's file-upload helper."""
        return await self._owui_upload_bytes(
            request, user, metadata, video_bytes, content_type, "Video"
        )

    @staticmethod
    def _pcm_rate_from_ct(content_type: str) -> int:
        """Parse the sample rate from a raw-PCM Content-Type.

        e.g. ``audio/pcm; rate=24000`` → 24000. Defaults to 24000 (the
        OpenAI/Gemini PCM default) when unspecified — matches OWUI's transcode.
        """
        for part in (content_type or "").split(";"):
            part = part.strip().lower()
            if part.startswith("rate="):
                try:
                    r = int(part.split("=", 1)[1])
                    if r > 0:
                        return r
                except (ValueError, IndexError):
                    pass
        return 24000

    def _tts_footer(
        self,
        valves: "Pipe.Valves",
        gen_id: Union[str, List[str]],
        usage: Optional[dict] = None,
    ) -> str:
        """Build the optional gen-id + remaining-credit footer for a TTS reply."""
        footer = ""
        if valves.SHOW_COST_INFO and usage:
            footer += _format_cost_info(usage)
        if valves.SHOW_GENERATION_ID and gen_id:
            # Shared helper sanitizes the upstream-supplied ID (strips
            # backticks/newlines) before embedding it in the code span.
            ids = gen_id if isinstance(gen_id, list) else [gen_id]
            rendered = [re.sub(r"[`\r\n]", "", str(gid)) for gid in ids if gid]
            if rendered:
                footer += "\n\n---\n*Generation ID" + ("s" if len(rendered) > 1 else "")
                footer += ": " + ", ".join(f"`{gid}`" for gid in rendered) + "*"
        if valves.SHOW_REMAINING_CREDIT:
            credit_line = self._format_credit_info(
                self._credit_balance_cached(valves), valves.COST_CURRENCY
            )
            if credit_line:
                footer += credit_line
        return footer

    def _tts_fetch_chunk(
        self,
        chunk_text,
        model_id,
        voice,
        speed,
        headers,
        valves,
        max_bytes,
        request_options=None,
    ) -> tuple:
        """POST one text chunk to /audio/speech in a worker thread.

        Returns ``(error_or_None, audio_bytes, content_type, gen_id)``. Reads
        are capped at ``max_bytes`` (the remaining cumulative budget) so a long
        multi-chunk narration can't blow past ``_AUDIO_MAX_BYTES``.
        """
        audio_format = "pcm" if model_id in self._tts_pcm_models else "mp3"
        send_voice = bool(voice) and model_id not in self._tts_voiceless_models
        payload: dict = {
            "model": model_id,
            "input": chunk_text,
            "response_format": audio_format,
        }
        if send_voice:
            payload["voice"] = voice
        payload.update(copy.deepcopy(request_options or self._media_preferences({}, valves)))
        if speed is not None:
            payload["speed"] = speed
        resp = None
        try:
            try:
                resp = self._session.post(
                    self.speech_url,
                    headers=headers,
                    json=payload,
                    timeout=valves.REQUEST_TIMEOUT,
                    stream=True,
                    allow_redirects=False,
                )
            except requests.exceptions.Timeout:
                return (
                    f"OpenRouter Error: Speech synthesis timed out after {valves.REQUEST_TIMEOUT}s.",
                    b"",
                    "",
                    "",
                )
            except requests.exceptions.RequestException as exc:
                _log_error("Speech synthesis request failed", exc)
                return (
                    "OpenRouter Error: Speech synthesis request failed (see server logs).",
                    b"",
                    "",
                    "",
                )

            if resp.status_code in (401, 403):
                return (
                    f"OpenRouter Error: Authentication failed (HTTP {resp.status_code}). Check OPENROUTER_API_KEY.",
                    b"",
                    "",
                    "",
                )
            if resp.status_code == 402:
                return (
                    "OpenRouter Error: Insufficient credits (HTTP 402). Top up your OpenRouter account or pick a cheaper TTS model.",
                    b"",
                    "",
                    "",
                )
            if resp.status_code == 429:
                return (
                    "OpenRouter Error: Rate limited (HTTP 429). Try again in a moment.",
                    b"",
                    "",
                    "",
                )
            if 300 <= resp.status_code < 400:
                return ("OpenRouter Error: Speech synthesis redirect rejected.", b"", "", "")
            if resp.status_code >= 400:
                detail = ""
                try:
                    err = resp.json().get("error", {})
                    detail = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                except Exception:
                    detail = (resp.text or "")[:300]
                # Some providers reject mp3 (Gemini TTS) or any voice (Qwen Audio
                # TTS Next) before synthesizing. Remember that per model and retry.
                reason = str(detail).lower() if resp.status_code == 400 else ""
                adapted = None
                if audio_format == "mp3" and "response_format" in reason and "pcm" in reason:
                    adapted = self._tts_pcm_models
                elif send_voice and "no voice catalog" in reason:
                    adapted = self._tts_voiceless_models
                if adapted is not None:
                    adapted.add(model_id)
                    return self._tts_fetch_chunk(
                        chunk_text,
                        model_id,
                        voice,
                        speed,
                        headers,
                        valves,
                        max_bytes,
                        request_options,
                    )
                return (
                    f"OpenRouter Error: Speech synthesis failed (HTTP {resp.status_code}). {detail}",
                    b"",
                    "",
                    "",
                )

            gen_id = resp.headers.get("X-Generation-Id") or ""
            content_type = resp.headers.get("Content-Type") or ""
            try:
                _declared = int(resp.headers.get("Content-Length") or "0")
            except (TypeError, ValueError):
                _declared = 0
            if _declared > max_bytes:
                return (
                    "OpenRouter Error: Speech download rejected — declared size "
                    f"{_declared} bytes exceeds the {_AUDIO_MAX_BYTES} byte cap.",
                    b"",
                    "",
                    "",
                )
            buf = bytearray()
            try:
                for part in resp.iter_content(chunk_size=64 * 1024):
                    if not part:
                        continue
                    buf.extend(part)
                    if len(buf) > max_bytes:
                        return (
                            f"OpenRouter Error: Speech download exceeded the {_AUDIO_MAX_BYTES} byte cap.",
                            b"",
                            "",
                            "",
                        )
            except requests.exceptions.RequestException as exc:
                _log_error("Speech download failed", exc)
                return ("OpenRouter Error: Speech download failed (see server logs).", b"", "", "")
            return (None, bytes(buf), content_type, gen_id)
        finally:
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass

    async def _speech_file_exists(self, file_id: str) -> bool:
        """Check cached OWUI file metadata without blocking the event loop."""
        try:
            from open_webui.models.files import Files

            if inspect.iscoroutinefunction(Files.get_file_by_id):
                file_item = await Files.get_file_by_id(file_id)
            else:
                file_item = await asyncio.to_thread(Files.get_file_by_id, file_id)
                if inspect.isawaitable(file_item):
                    file_item = await file_item
            return file_item is not None
        except Exception:
            # A missing runtime/helper or database failure must not make a
            # stale file look valid. Regenerate rather than return a dead URL.
            return False

    async def _run_speech_generation(
        self,
        body: dict,
        model_id: str,
        valves: "Pipe.Valves",
        emitter: Optional[Callable],
        request: object,
        user: Optional[dict],
        metadata: Optional[dict],
    ) -> str:
        """Single-flight identical requests within an authenticated ownership scope."""
        uid = user.get("id") if isinstance(user, dict) else None
        chat = metadata.get("chat_id") if isinstance(metadata, dict) else None
        if not uid or not chat:
            return await self._synthesize_speech(
                body, model_id, valves, emitter, request, user, metadata
            )
        scope = [
            self.speech_url,
            str(uid),
            str(chat),
            model_id,
            body,
            self._media_preferences(body, valves),
            {
                k: getattr(valves, k)
                for k in (
                    "AUDIO_OUTPUT_VOICE",
                    "AUDIO_OUTPUT_SPEED",
                    "AUDIO_TTS_SPLIT",
                    "TTS_SOURCE",
                    "SHOW_COST_INFO",
                    "SHOW_GENERATION_ID",
                    "SHOW_REMAINING_CREDIT",
                )
            },
            self._credential_fingerprint(self._build_headers(valves=valves)["Authorization"]),
        ]
        key = hashlib.sha256(json.dumps(scope, sort_keys=True, default=str).encode()).hexdigest()
        task = self._speech_inflight.get(key)
        if task is None:
            if len(self._speech_inflight) >= 256:
                return "OpenRouter Error: Speech request queue is full. Try again later."
            task = asyncio.create_task(
                self._synthesize_speech(body, model_id, valves, emitter, request, user, metadata)
            )
            self._speech_inflight[key] = task

            def finished(done):
                if self._speech_inflight.get(key) is done:
                    self._speech_inflight.pop(key, None)
                if not done.cancelled():
                    done.exception()  # Retrieve exceptions if the consumer disconnected.

            task.add_done_callback(finished)
        # A disconnected consumer must not release the in-flight submission
        # while its worker still generates a billable clip.
        return await asyncio.shield(task)

    def _generation_usage(
        self,
        generation_id: str,
        valves: "Pipe.Valves",
    ) -> Optional[dict]:
        """Read actual TTS billing; never estimate a price as though it were billed."""
        response = None
        try:
            response = self._session.get(
                f"{self._base}/generation",
                params={"id": generation_id},
                headers=self._build_headers(include_content_type=False, valves=valves),
                timeout=min(valves.REQUEST_TIMEOUT, 15),
                allow_redirects=False,
            )
            if response.status_code != 200:
                return None
            envelope = response.json()
            data = envelope.get("data") if isinstance(envelope, dict) else None
            if not isinstance(data, dict):
                return None
            if data.get("total_cost") is None:
                return None
            cost = float(data["total_cost"])
            if not math.isfinite(cost) or cost < 0:
                return None
            result = {"cost": cost}
            for source, target in (
                ("tokens_prompt", "prompt_tokens"),
                ("tokens_completion", "completion_tokens"),
            ):
                if data.get(source) is not None:
                    result[target] = data[source]
            return result
        except (requests.exceptions.RequestException, TypeError, ValueError):
            return None
        finally:
            if response is not None:
                response.close()

    async def _synthesize_speech(
        self, body, model_id, valves, emitter, request, user, metadata
    ) -> str:
        """Serialize recovery buffers for one authenticated owner/chat/model."""
        uid = user.get("id") if isinstance(user, dict) else None
        chat = metadata.get("chat_id") if isinstance(metadata, dict) else None
        if not uid or not chat:
            return await self._synthesize_speech_impl(
                body, model_id, valves, emitter, request, user, metadata
            )
        scope = (
            self.speech_url,
            uid,
            chat,
            model_id,
            self._credential_fingerprint(self._build_headers(valves=valves)["Authorization"]),
        )
        queue = self._speech_queues.get(scope)
        if queue is None:
            if len(self._speech_queues) >= 256:
                return "OpenRouter Error: Speech request queue is full. Try again later."
            queue = {"lock": asyncio.Lock(), "users": 0}
            self._speech_queues[scope] = queue
        queue["users"] += 1
        try:
            async with queue["lock"]:
                return await self._synthesize_speech_impl(
                    body, model_id, valves, emitter, request, user, metadata
                )
        finally:
            queue["users"] -= 1
            if not queue["users"]:
                self._speech_queues.pop(scope, None)

    async def _synthesize_speech_impl(
        self,
        body: dict,
        model_id: str,
        valves,
        emitter,
        request,
        user,
        metadata,
    ) -> str:
        """Synthesize speech via OpenRouter's /audio/speech endpoint.

        TTS (speech-output) models — kokoro, deepgram/aura, gemini-tts, etc. —
        are NOT served by /chat/completions. They use the dedicated
        ``POST /api/v1/audio/speech`` endpoint (``{model, input, voice,
        response_format}`` → raw audio byte stream + ``X-Generation-Id`` header).

        Pipeline (modeled on Open WebUI's native TTS):
          1. Pick the text to speak per ``TTS_SOURCE`` (auto/user/assistant).
          2. Honour a per-message ``[voice=NAME]`` directive.
          3. Clean markup/emoji/code/LaTeX so the voice speaks prose, not
             "asterisk asterisk" or a URL read character-by-character.
          4. Split texts longer than ~1500 chars and concatenate the
             synthesized chunks back into ONE clip (we can't stream progressive
             players like OWUI's speaker button — we return a single message).
          5. Cache the hosted clip so identical text isn't re-billed/re-synthesized.

        We request ``response_format="mp3"`` (universally playable + naively
        concatenable). Providers that reject mp3 (Gemini TTS) are retried as raw
        PCM. PCM samples, requested or not, are concatenated and wrapped in a
        single WAV container — raw PCM concatenation is exact.
        """
        source = getattr(valves, "TTS_SOURCE", None) or "auto"
        catalog_id = self._catalog_id(model_id)
        is_seed_audio = catalog_id == "bytedance-seed/seed-audio-1-0"
        if is_seed_audio and source == "auto":
            source = "user"
        raw_text = self._extract_tts_text(body, source)
        # Parse + strip the voice directive BEFORE cleaning so it isn't spoken.
        directive_voice, raw_text = self._parse_voice_directive(raw_text)
        # Seed Audio interprets a prompt, not literal prose to read aloud.
        try:
            input_text = raw_text.strip() if is_seed_audio else self._clean_tts_text(raw_text)
        except ValueError as exc:
            return f"OpenRouter Error: {exc}"
        if not input_text:
            return (
                "OpenRouter Error: Text-to-speech requires a non-empty text prompt "
                "(nothing speakable remained after stripping markup/code)."
            )

        # Resolve the voice: per-message directive or valve, validated against
        # the model's advertised supported_voices (provider-specific names), with
        # a fallback to the model's first voice, or 'alloy' when no list exists.
        configured = (directive_voice or valves.AUDIO_OUTPUT_VOICE or "").strip()
        supported = self._speech_voices.get(catalog_id) or []
        if supported:
            voice = configured if configured in supported else supported[0]
        else:
            voice = (
                None
                if is_seed_audio and not directive_voice and configured in ("", "alloy")
                else (configured or "alloy")
            )

        # Speed: a per-request body 'speed' wins, else the AUDIO_OUTPUT_SPEED valve.
        speed = None
        b_speed = body.get("speed")
        if b_speed is not None and (
            isinstance(b_speed, bool)
            or not isinstance(b_speed, (int, float))
            or not math.isfinite(b_speed)
            or b_speed <= 0
        ):
            return (
                "OpenRouter Error: Seed Audio speed must be between 0.5 and 2.0."
                if is_seed_audio
                else "OpenRouter Error: Speech speed must be finite and positive."
            )
        if (
            is_seed_audio
            and b_speed is not None
            and (
                isinstance(b_speed, bool)
                or not isinstance(b_speed, (int, float))
                or not 0.5 <= b_speed <= 2.0
            )
        ):
            return "OpenRouter Error: Seed Audio speed must be between 0.5 and 2.0."
        if isinstance(b_speed, (int, float)) and not isinstance(b_speed, bool) and b_speed > 0:
            speed = float(b_speed)
        else:
            v_speed = getattr(valves, "AUDIO_OUTPUT_SPEED", None)
            if isinstance(v_speed, (int, float)) and not isinstance(v_speed, bool) and v_speed > 0:
                speed = float(v_speed)

        split_mode = getattr(valves, "AUDIO_TTS_SPLIT", None) or "punctuation"
        if is_seed_audio and speed is not None and not 0.5 <= speed <= 2.0:
            return "OpenRouter Error: Seed Audio speed must be between 0.5 and 2.0."
        if is_seed_audio and len(input_text) > 3000:
            return "OpenRouter Error: Seed Audio prompts are limited to 3000 characters; shorten the prompt."
        chunks = (
            [input_text]
            if is_seed_audio
            else self._split_tts_text(input_text, _TTS_MAX_CHARS, split_mode)
        )
        if not chunks:
            return "OpenRouter Error: Text-to-speech requires a non-empty text prompt."
        preflight = await self._media_preflight(request, user, metadata)
        if preflight:
            return preflight

        headers = self._build_headers(model_id=model_id, valves=valves)
        request_options = self._media_preferences(body, valves)
        user_id = user.get("id") if isinstance(user, dict) else None
        chat_id = metadata.get("chat_id") if isinstance(metadata, dict) else None
        # No cache without an ownership context. Hash resolved credentials,
        # not randomized Fernet ciphertext, so re-saving the same key works.
        cache_key = None
        if user_id and chat_id:
            key_hash = self._credential_fingerprint(headers.get("Authorization", ""))
            cache_key = hashlib.sha256(
                json.dumps(
                    [
                        str(user_id),
                        str(chat_id),
                        self.speech_url,
                        key_hash,
                        model_id,
                        voice,
                        "mp3",
                        speed,
                        split_mode,
                        input_text,
                        request_options,
                    ],
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            cached = self._speech_cache.get(cache_key)
            if cached:
                file_id, cached_url, created_at = cached
                if (
                    time.monotonic() - created_at < _SPEECH_CACHE_TTL
                    and await self._speech_file_exists(file_id)
                ):
                    await self._prefetch_credit_if_enabled(valves)
                    return f"\n\n<div><audio>{cached_url}</audio></div>\n\n" + self._tts_footer(
                        valves, "", {"cost": 0} if valves.SHOW_COST_INFO else None
                    )
                self._speech_cache.pop(cache_key, None)

        if emitter:
            try:
                await emitter(
                    {
                        "type": "status",
                        "data": {"description": "Generating speech...", "done": False},
                    }
                )
            except Exception:
                pass

        self._trim_pending_media()
        recovery_key = cache_key or secrets.token_hex(16)
        pending = self._speech_pending.setdefault(
            recovery_key, {"chunks": [], "ts": time.monotonic()}
        )
        if pending.get("blocked"):
            return "OpenRouter Error: Previous speech submission has an unknown outcome; check OpenRouter history before generating again."
        combined = bytearray()
        generation_ids = []
        total_usage: dict = {}
        pcm_ct = ""  # first raw-PCM Content-Type seen (drives WAV wrapping + rate)
        total = len(chunks)
        for idx, chunk in enumerate(chunks):
            if emitter and total > 1:
                try:
                    await emitter(
                        {
                            "type": "status",
                            "data": {
                                "description": f"Generating speech ({idx + 1}/{total})...",
                                "done": False,
                            },
                        }
                    )
                except Exception:
                    pass
            remaining = _AUDIO_MAX_BYTES - len(combined)
            saved = pending["chunks"]
            if idx < len(saved):
                audio_bytes, content_type, cg = saved[idx]
                err = None
            else:
                err, audio_bytes, content_type, cg = await self._io(
                    self._tts_fetch_chunk,
                    chunk,
                    model_id,
                    voice,
                    speed,
                    headers,
                    valves,
                    remaining,
                    request_options,
                )
                if not err and audio_bytes:
                    saved.append((audio_bytes, content_type, cg))
                    # The recovery window starts at the latest paid chunk.
                    pending["ts"] = time.monotonic()
            if err:
                pending["blocked"] = any(
                    s in err for s in ("timed out", "request failed", "download failed")
                )
                return (
                    err
                    + " Completed chunks are retained briefly; retry resumes only known successful work."
                )
            if not audio_bytes:
                return "OpenRouter Error: Speech synthesis returned 0 bytes."
            if cg:
                generation_ids.append(cg)
            if valves.SHOW_COST_INFO:
                usage = await self._io(self._generation_usage, cg, valves) if cg else None
                if usage is None and cg:
                    for delay in (0.1, 0.3):
                        await asyncio.sleep(delay)
                        usage = await self._io(self._generation_usage, cg, valves)
                        if usage is not None:
                            break
                if usage is None:
                    total_usage["cost_incomplete"] = True
                else:
                    _add_usage(total_usage, usage)
            ct_main = content_type.split(";", 1)[0].strip().lower()
            if any(tok in ct_main for tok in _TTS_PCM_CT_TOKENS):
                pcm_ct = pcm_ct or content_type
            combined.extend(audio_bytes)

        if not combined:
            return "OpenRouter Error: Speech synthesis returned 0 bytes."

        # Finalize. mp3 (the common case) is served as concatenated frames; raw
        # PCM is wrapped once in a WAV container (exact, no ffmpeg needed).
        if pcm_ct:
            audio_out = self._wrap_pcm16_as_wav(
                bytes(combined), sample_rate=self._pcm_rate_from_ct(pcm_ct)
            )
            out_ct = "audio/wav"
        else:
            audio_out = bytes(combined)
            out_ct = "audio/mpeg"
        if len(audio_out) > _AUDIO_MAX_BYTES:
            return (
                f"OpenRouter Error: Speech output {len(audio_out)} bytes exceeds "
                f"the {_AUDIO_MAX_BYTES} byte cap."
            )

        upload = await self._upload_audio_to_owui(
            request, user, metadata, audio_out, content_type=out_ct
        )
        if not upload:
            pending["ts"] = time.monotonic()
            return (
                "OpenRouter Error: Speech generated but could not be persisted to "
                "Open WebUI storage. Retry the same request within five minutes to retry storage without new synthesis."
            )
        file_id, new_url = upload
        clean_url = new_url.split("?", 1)[0]
        # Bounded cache of hosted URLs — clear wholesale past the cap (same
        # strategy as the auth-header cache) so it can't grow unboundedly.
        if cache_key:
            if len(self._speech_cache) >= 256:
                self._speech_cache.clear()
            self._speech_cache[cache_key] = (file_id, clean_url, time.monotonic())
        self._speech_pending.pop(recovery_key, None)

        # Same block-HTML pattern as the audio-gen / video flows: wrap in <div>
        # so marked emits a block html token and OWUI renders a real
        # <audio controls> element.
        audio_tag = f"\n\n<div><audio>{clean_url}</audio></div>\n\n"
        await self._prefetch_credit_if_enabled(valves)
        return f"{audio_tag}{self._tts_footer(valves, generation_ids, total_usage)}"

    def _video_submit_job(self, payload: dict, headers: dict, valves) -> tuple:
        """Submit a video job and close its response, entirely off-loop."""
        response = None
        try:
            response = self._session.post(
                self.videos_url,
                headers=headers,
                json=payload,
                timeout=valves.REQUEST_TIMEOUT,
                allow_redirects=False,
            )
            if response.status_code in (401, 403):
                return (
                    f"OpenRouter Error: Authentication failed (HTTP {response.status_code}). Check OPENROUTER_API_KEY.",
                    None,
                )
            if response.status_code == 402:
                try:
                    detail = response.json()
                except ValueError:
                    detail = None
                return (_media_credit_error(detail), None)
            if response.status_code == 429:
                return ("OpenRouter Error: Rate limited (HTTP 429). Try again in a moment.", None)
            if 300 <= response.status_code < 400:
                return ("OpenRouter Error: Video submit redirect rejected.", None)
            if response.status_code >= 400:
                try:
                    err = response.json().get("error", {})
                    detail = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                except Exception:
                    detail = (response.text or "")[:300]
                return (
                    f"OpenRouter Error: Failed to start video job (HTTP {response.status_code}). {detail}",
                    None,
                )
            try:
                job = response.json()
            except Exception as exc:
                return (f"OpenRouter Error: Video submit returned non-JSON response: {exc}", None)
            if not isinstance(job, dict):
                return ("OpenRouter Error: Video submit returned an invalid job.", None)
            return (None, job)
        except requests.exceptions.Timeout:
            return (
                f"OpenRouter Error: Video submit timed out after {valves.REQUEST_TIMEOUT}s.",
                None,
            )
        except requests.exceptions.RequestException as exc:
            _log_error("Video submit failed", exc)
            return (
                "OpenRouter Error: Video submit failed; outcome may be unknown. Check OpenRouter history before resubmitting.",
                None,
            )
        finally:
            if response is not None:
                response.close()

    def _video_poll_job(self, url: str, headers: dict, valves) -> tuple:
        """Read and close one polling response in a worker thread."""
        response = None
        try:
            response = self._session.get(
                url,
                headers=headers,
                timeout=valves.REQUEST_TIMEOUT,
                allow_redirects=False,
            )
            if 300 <= response.status_code < 400:
                return ("OpenRouter Error: Video polling redirect rejected.", None)
            response.raise_for_status()
            job = response.json()
            if not isinstance(job, dict):
                return ("OpenRouter Error: Video polling returned an invalid job.", None)
            return (None, job)
        except requests.exceptions.RequestException as exc:
            error_response = exc.response
            status = error_response.status_code if error_response is not None else None
            label = f"HTTP {status}" if status else type(exc).__name__
            return (f"OpenRouter Error: Video polling failed ({label}).", None)
        except ValueError:
            return ("OpenRouter Error: Video polling returned non-JSON response.", None)
        finally:
            if response is not None:
                response.close()

    def _video_download(self, url: str, headers: dict, valves) -> tuple:
        """Download bounded video bytes; transport and iteration stay off-loop."""
        response = None
        try:
            response = self._session.get(
                url,
                headers=headers,
                timeout=valves.REQUEST_TIMEOUT,
                stream=True,
                allow_redirects=False,
            )
            if 300 <= response.status_code < 400:
                return ("OpenRouter Error: Video download redirect rejected.", b"", "")
            response.raise_for_status()
            try:
                declared_len = int(response.headers.get("Content-Length") or "0")
            except (TypeError, ValueError):
                declared_len = 0
            if declared_len > _VIDEO_MAX_BYTES:
                return (
                    "OpenRouter Error: Video download rejected — declared size "
                    f"{declared_len} bytes exceeds {_VIDEO_MAX_BYTES} byte cap.",
                    b"",
                    "",
                )
            buf = bytearray()
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if chunk:
                    buf.extend(chunk)
                    if len(buf) > _VIDEO_MAX_BYTES:
                        return (
                            "OpenRouter Error: Video download exceeded "
                            f"{_VIDEO_MAX_BYTES} byte cap mid-stream.",
                            b"",
                            "",
                        )
            if not buf:
                return ("OpenRouter Error: Video download returned 0 bytes.", b"", "")
            content_type = (
                (response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            )
            if content_type not in _VIDEO_MIME_WHITELIST:
                if content_type == "application/octet-stream" and bytes(buf[4:8]) == b"ftyp":
                    content_type = "video/mp4"
                elif (
                    content_type == "application/octet-stream"
                    and bytes(buf[:4]) == b"\x1aE\xdf\xa3"
                ):
                    content_type = "video/webm"
                else:
                    return (
                        "OpenRouter Error: Video download returned an unsupported content type.",
                        b"",
                        "",
                    )
            return (None, bytes(buf), content_type)
        except requests.exceptions.RequestException as exc:
            _log_error("Video download failed", exc)
            return ("OpenRouter Error: Video download failed (see server logs).", b"", "")
        finally:
            if response is not None:
                response.close()

    @staticmethod
    def _latest_user_media(body: dict) -> dict:
        """Collect image, audio and video inputs from the latest user message.

        Open WebUI inlines attached images, and audio/video when the matching
        model capability is on. It has already checked file access, so only
        inline data and public http(s) URLs are accepted here.
        """
        media: dict = {"image": [], "audio": [], "video": []}
        message = next(
            (
                m
                for m in reversed(body.get("messages") or [])
                if isinstance(m, dict) and m.get("role") == "user"
            ),
            {},
        )
        content = message.get("content")
        for part in content if isinstance(content, list) else []:
            if not isinstance(part, dict):
                continue
            kind = part.get("type")
            block = part.get(kind) if isinstance(kind, str) else None
            if not isinstance(block, dict):
                continue
            if kind == "input_audio":
                data, fmt = block.get("data"), block.get("format")
                if isinstance(data, str) and data and isinstance(fmt, str) and fmt:
                    media["audio"].append({"data": data, "format": fmt.lower()})
            elif kind in ("image_url", "video_url"):
                url = block.get("url")
                if isinstance(url, str) and url.lower().startswith(
                    ("data:", "https://", "http://")
                ):
                    media[kind.removesuffix("_url")].append(url)
        return media

    @staticmethod
    def _take_media_links(prompt: str, media: dict) -> str:
        """Move https links to audio/video files from the prompt into ``media``.

        Most video models accept these inputs only as public links. OpenRouter
        or the provider downloads them; the pipe never fetches them.
        """

        def take(match):
            kind = "video" if match.group(1).lower() in _VIDEO_LINK_EXTENSIONS else "audio"
            media[kind].append(match.group(0))
            return ""

        return _MEDIA_LINK_RE.sub(take, prompt).strip()

    @staticmethod
    def _video_inputs(media: dict, meta: dict) -> dict:
        """Map attached media to the /videos `frame_images` / `input_references`.

        Several providers reject both fields together, so only one is sent. One
        image is the first frame and two are the first and last frame when the
        model accepts them; everything else is a reference.
        """
        images = media["image"]
        # Unknown metadata: the first frame is the most widely supported input.
        frames = meta.get("supported_frame_images") if meta else ["first_frame"]
        wanted = ["first_frame", "last_frame"][: len(images)]
        if (
            images
            and len(images) <= 2
            and not media["audio"]
            and not media["video"]
            and all(frame in (frames or []) for frame in wanted)
        ):
            return {
                "frame_images": [
                    {"type": "image_url", "image_url": {"url": url}, "frame_type": frame}
                    for url, frame in zip(images, wanted)
                ]
            }
        references = [{"type": "image_url", "image_url": {"url": url}} for url in images]
        references += [{"type": "video_url", "video_url": {"url": url}} for url in media["video"]]
        for audio in media["audio"]:
            url = audio
            if isinstance(audio, dict):
                mime = _AUDIO_FORMAT_TO_MIME.get(audio["format"], "audio/" + audio["format"])
                url = f"data:{mime};base64,{audio['data']}"
            references.append({"type": "audio_url", "audio_url": {"url": url}})
        return {"input_references": references} if references else {}

    def _video_model_meta(self, catalog_id: str, valves) -> dict:
        """Return the /videos/models entry, or {} when discovery is unavailable."""
        if not self._video_meta or time.monotonic() - self._video_meta_ts > _VIDEO_META_TTL:
            response = None
            try:
                response = self._session.get(
                    f"{self.videos_url}/models",
                    headers=self._build_headers(include_content_type=False, valves=valves),
                    timeout=min(valves.REQUEST_TIMEOUT, 15),
                    allow_redirects=False,
                )
                data = response.json().get("data") if response.status_code == 200 else None
                if isinstance(data, list):
                    self._video_meta = {
                        entry["id"]: entry
                        for entry in data
                        if isinstance(entry, dict) and entry.get("id")
                    }
                    self._video_meta_ts = time.monotonic()
            except Exception as exc:
                _log_error("Video model discovery failed", exc)
            finally:
                if response is not None:
                    response.close()
        return self._video_meta.get(catalog_id) or {}

    def _media_post_json(
        self, label: str, url: str, headers: dict, payload: dict, timeout, max_bytes: int
    ) -> tuple:
        """POST a billable media request once and return ``(error, json_object)``.

        Runs in a worker thread. Nothing is retried: a lost response may already
        have been billed.
        """
        response = None
        unknown = " Its outcome is unknown; check OpenRouter history before retrying."
        try:
            response = self._session.post(
                url,
                headers=headers,
                json=payload,
                timeout=timeout,
                stream=True,
                allow_redirects=False,
            )
            status = response.status_code
            if status in (401, 403):
                return (
                    f"OpenRouter Error: Authentication failed (HTTP {status}). Check OPENROUTER_API_KEY.",
                    None,
                )
            if status == 429:
                return ("OpenRouter Error: Rate limited (HTTP 429). Try again in a moment.", None)
            if 300 <= status < 400:
                return (f"OpenRouter Error: {label} redirect rejected.", None)
            body = bytearray()
            for part in response.iter_content(chunk_size=64 * 1024):
                body.extend(part)
                if len(body) > max_bytes:
                    return (f"OpenRouter Error: {label} response is too large.", None)
            try:
                data = json.loads(bytes(body))
            except ValueError:
                data = None
            if status == 402:
                return (_media_credit_error(data), None)
            if status >= 400:
                err = data.get("error") if isinstance(data, dict) else None
                detail = err.get("message") if isinstance(err, dict) else err
                return (
                    f"OpenRouter Error: {label} failed (HTTP {status}). {_safe_detail(detail or '')}",
                    None,
                )
            if not isinstance(data, dict):
                return (f"OpenRouter Error: {label} returned an invalid response.", None)
            return (None, data)
        except requests.exceptions.Timeout:
            return (f"OpenRouter Error: {label} timed out after {timeout}s.{unknown}", None)
        except requests.exceptions.RequestException as exc:
            _log_error(f"{label} request failed", exc)
            return (f"OpenRouter Error: {label} request failed (see server logs).{unknown}", None)
        finally:
            if response is not None:
                response.close()

    @staticmethod
    def _uses_images_endpoint(model_meta: dict) -> bool:
        """True when the catalog lists /images but no chat endpoint for a model."""
        endpoints = model_meta.get("endpoints")
        if not isinstance(endpoints, list):
            return False
        paths = [path for path in endpoints if isinstance(path, str)]
        return any(path.endswith(_API_PATH_IMAGES) for path in paths) and not any(
            path.endswith(_API_PATH_CHAT) for path in paths
        )

    async def _run_image_generation(
        self, body: dict, model_id: str, valves, emitter, request, user, metadata
    ) -> str:
        """Generate or edit images through /images and return their markdown.

        The prompt and the reference images come from the latest user message.
        """
        prompt = self._extract_video_prompt(body)
        references = self._latest_user_media(body)["image"]
        if not prompt and not references:
            return "OpenRouter Error: Image generation requires a text prompt or an image."
        preflight = await self._media_preflight(request, user, metadata)
        if preflight:
            return preflight
        try:
            routed = self._prepare_payload(body, valves)
        except ValueError as exc:
            return f"OpenRouter Error: {exc}"

        payload: dict = {"model": model_id}
        if prompt:
            payload["prompt"] = prompt
        if references:
            payload["input_references"] = [
                {"type": "image_url", "image_url": {"url": url}} for url in references
            ]
        for key in _IMAGE_BODY_KEYS:
            if body.get(key) is not None:
                payload[key] = body[key]
        provider = {
            key: value
            for key, value in (routed.get("provider") or {}).items()
            if key in _IMAGE_PROVIDER_KEYS
        }
        if provider:
            payload["provider"] = provider
        if body.get("openrouter_session_id"):
            payload["session_id"] = body["openrouter_session_id"]

        if emitter:
            await emitter(
                {"type": "status", "data": {"description": "Generating image...", "done": False}}
            )
        error, data = await self._io(
            self._media_post_json,
            "Image generation",
            self.images_url,
            self._build_headers(model_id=model_id, valves=valves),
            payload,
            max(valves.REQUEST_TIMEOUT, _MEDIA_MIN_TIMEOUT),
            _IMAGE_MAX_BYTES * 4,
        )
        if error:
            return error
        images = []
        for item in data.get("data") or []:
            encoded = item.get("b64_json") if isinstance(item, dict) else None
            if isinstance(encoded, str) and encoded:
                mime = item.get("media_type") or "image/png"
                images.append({"image_url": {"url": f"data:{mime};base64,{encoded}"}})
        message: dict = {"content": None, "images": images}
        try:
            await self._emit_image_files(emitter, message, request, user, metadata)
        except ValueError:
            return "OpenRouter Error: Generated images exceeded their size/count limit."
        if not _format_image_output(message["images"]):
            return "OpenRouter Error: Image generation returned no displayable image."
        await self._prefetch_credit_if_enabled(valves)
        result = {"choices": [{"message": message}], "usage": data.get("usage") or {}}
        return self._format_final_message(result, payload, valves)

    async def _attached_audio(self, files, user) -> tuple:
        """Load the last audio file attached to the chat as ``(error, audio)``.

        ``files`` comes from the client, so the stored owner must match the user.
        """
        user_id = user.get("id") if isinstance(user, dict) else None
        for item in reversed(files or []):
            if not isinstance(item, dict) or not item.get("id"):
                continue
            try:
                from open_webui.models.files import Files
                from open_webui.storage.provider import Storage

                record = await asyncio.to_thread(Files.get_file_by_id, item["id"])
                if inspect.isawaitable(record):
                    record = await record
                if record is None or not user_id or record.user_id != user_id or not record.path:
                    continue
                mime = str((record.meta or {}).get("content_type") or "")
                fmt = _TRANSCRIPTION_FORMATS.get(mime.split(";", 1)[0].strip().lower())
                if not fmt:
                    continue

                def read(path):
                    with open(Storage.get_file(path), "rb") as handle:
                        return handle.read(_TRANSCRIPTION_MAX_BYTES + 1)

                raw = await asyncio.to_thread(read, record.path)
            except Exception as exc:
                _log_error("Attached audio could not be read", exc)
                return ("OpenRouter Error: The attached audio could not be read.", None)
            return (None, {"data": base64.b64encode(raw).decode("ascii"), "format": fmt})
        return (None, None)

    async def _run_transcription(self, body, model_id, valves, emitter, user, files) -> str:
        """Transcribe the audio attached to the latest user message."""
        inline = self._latest_user_media(body)["audio"]
        error, audio = (None, inline[-1]) if inline else await self._attached_audio(files, user)
        if error:
            return error
        if not audio:
            return (
                f"OpenRouter Error: '{model_id}' transcribes speech. "
                "Attach an audio file to your message."
            )
        if len(audio["data"]) > (_TRANSCRIPTION_MAX_BYTES + 2) // 3 * 4:
            limit = _TRANSCRIPTION_MAX_BYTES // (1024 * 1024)
            return f"OpenRouter Error: The attached audio is larger than {limit} MB."
        payload = {"model": model_id, "input_audio": audio}
        payload.update(self._media_preferences(body, valves))
        if isinstance(body.get("language"), str) and body["language"]:
            payload["language"] = body["language"]
        if emitter:
            await emitter(
                {"type": "status", "data": {"description": "Transcribing audio...", "done": False}}
            )
        error, data = await self._io(
            self._media_post_json,
            "Transcription",
            self.transcriptions_url,
            self._build_headers(model_id=model_id, valves=valves),
            payload,
            max(valves.REQUEST_TIMEOUT, _MEDIA_MIN_TIMEOUT),
            _TRANSCRIPTION_MAX_BYTES,
        )
        if error:
            return error
        text = data.get("text")
        if not isinstance(text, str):
            return "OpenRouter Error: Transcription returned an invalid response."
        await self._prefetch_credit_if_enabled(valves)
        result = {
            "choices": [{"message": {"content": text.strip() or "(No speech detected.)"}}],
            "usage": data.get("usage") or {},
        }
        return self._format_final_message(result, payload, valves)

    async def _run_video_generation(
        self,
        body: dict,
        model_id: str,
        valves,
        emitter,
        request,
        user,
        metadata,
    ) -> str:
        """Submit + poll an OpenRouter video generation job, return chat content.

        OpenRouter video-output models (veo, kling, sora, seedance, etc.) are
        NOT served via /chat/completions — that endpoint returns HTTP 500 for
        them. Instead, video gen uses an async POST /videos endpoint that
        returns a job id and a polling URL; the caller polls until the job
        finishes and then downloads the resulting MP4 from a signed content
        URL. This method drives that flow and returns chat-message content
        ready to be persisted (an HTML ``<video>`` tag pointing at the
        re-hosted OWUI file URL, optionally followed by a cost footer).
        """
        preferences = self._media_preferences(body, valves)
        provider = preferences.get("provider") or {}
        if provider.get("zdr") or provider.get("data_collection") == "deny":
            return "OpenRouter Error: Video generation retains data and cannot satisfy the requested privacy policy."
        prompt = self._extract_video_prompt(body)
        media = self._latest_user_media(body)
        prompt = self._take_media_links(prompt, media)
        if not prompt and not any(media.values()):
            return "OpenRouter Error: Video generation requires a non-empty text prompt."
        preflight = await self._media_preflight(request, user, metadata)
        if preflight:
            return preflight

        headers = self._build_headers(model_id=model_id, valves=valves)
        # /videos expects flat params, not chat messages. Forward only the
        # video-specific knobs OpenRouter recognizes if the caller set them.
        payload: dict = {"model": model_id}
        if prompt:
            payload["prompt"] = prompt
        if any(media.values()):
            meta = await self._io(self._video_model_meta, self._catalog_id(model_id), valves)
            payload.update(self._video_inputs(media, meta))
        if provider.get("options"):
            payload["provider"] = {"options": provider["options"]}
        if preferences.get("session_id"):
            payload["session_id"] = preferences["session_id"]
        for key in (
            "duration",
            "resolution",
            "aspect_ratio",
            "generate_audio",
            "seed",
            "size",
            "quality",
            "task",
            "upscale_factor",
            "creativity",
        ):
            if key in body and body[key] is not None:
                payload[key] = body[key]

        self._trim_pending_media()
        recovery_key = hashlib.sha256(
            json.dumps(
                [
                    (user or {}).get("id"),
                    (metadata or {}).get("chat_id"),
                    self.videos_url,
                    self._credential_fingerprint(headers["Authorization"]),
                    payload,
                ],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        pending = self._video_pending.get(recovery_key)
        if pending and pending.get("blocked"):
            return "OpenRouter Error: Previous video submission has an unknown outcome; check OpenRouter history before resubmitting."
        if pending:
            job = pending["job"]
        else:
            error, job = await self._io(self._video_submit_job, payload, headers, valves)
            if error:
                if "timed out" in error or "outcome may be unknown" in error:
                    self._video_pending[recovery_key] = {"ts": time.monotonic(), "blocked": True}
                if re.search(r"requires? \w+ input|input is required", error):
                    error += (
                        " Attach the file to your message. For audio and video files, also enable"
                        " this model's 'Audio Input' or 'Video Input' capability in Open WebUI."
                    )
                elif "Only HTTPS URLs are allowed" in error:
                    error += (
                        " This model does not accept attached audio or video files. Write a public"
                        " https:// link to the file in your message instead."
                    )
                return error
            pending = {"ts": time.monotonic(), "job": job}
            self._video_pending[recovery_key] = pending

        job_id = job.get("id")
        upstream_polling = job.get("polling_url")
        if upstream_polling is not None and not self._is_openrouter_url(upstream_polling):
            # Refuse to send the Authorization bearer to a host the upstream
            # JSON dictates — protects against SSRF / key exfiltration if
            # the OpenRouter relay (or a downstream provider) is ever
            # compromised. Fall back to the canonical id-based URL.
            print(
                "[OpenRouter Pipe] Ignoring non-OpenRouter polling_url; falling back to canonical /videos/<id>"
            )
            upstream_polling = None
        polling_url = upstream_polling or (f"{self.videos_url}/{job_id}" if job_id else None)
        if not polling_url:
            return "OpenRouter Error: Video submit returned no polling URL."

        deadline = time.monotonic() + max(30, int(valves.VIDEO_GENERATION_TIMEOUT))
        poll_interval = max(2.0, float(valves.VIDEO_POLL_INTERVAL))
        final = None
        consecutive_errors = 0
        last_status_label: Optional[str] = None
        while time.monotonic() < deadline:
            if emitter:
                status_label = job.get("status") or "pending"
                # Skip the emit when nothing changed — frontend re-renders
                # cost ~free, but it avoids polluting the status history
                # with hundreds of identical "pending..." lines on long
                # jobs.
                if status_label != last_status_label:
                    last_status_label = status_label
                    try:
                        await emitter(
                            {
                                "type": "status",
                                "data": {
                                    "description": f"Generating video ({status_label})...",
                                    "done": False,
                                },
                            }
                        )
                    except Exception:
                        pass
            if (job.get("status") or "") == "completed":
                final = job
                break
            await asyncio.sleep(min(poll_interval, max(0, deadline - time.monotonic())))
            error, polled = await self._io(self._video_poll_job, polling_url, headers, valves)
            if error:
                consecutive_errors += 1
                transient = any(
                    token in error
                    for token in (
                        "HTTP 429",
                        "HTTP 500",
                        "HTTP 502",
                        "HTTP 503",
                        "HTTP 504",
                        "Timeout",
                        "ConnectionError",
                    )
                )
                if transient and consecutive_errors <= 3:
                    continue
                return error + f" (job id {job_id}; retry resumes this job)."
            consecutive_errors = 0
            job = polled
            pending["job"] = job
            # A job may outlive the recovery window counted from its submission;
            # an expired entry would make a retry submit (and bill) a new job.
            pending["ts"] = time.monotonic()

            status = job.get("status")
            if not isinstance(status, str):
                return f"OpenRouter Error: Invalid video status (job id {job_id})."
            status = status.lower()
            if status == "completed":
                final = job
                break
            if status in ("failed", "cancelled", "expired"):
                self._video_pending.pop(recovery_key, None)
                err = job.get("error") or {}
                msg = err.get("message", "unknown") if isinstance(err, dict) else str(err)
                return f"OpenRouter Error: Video generation {status}: {msg} (job id {job_id})."

        if final is None:
            # Don't leak the upstream polling URL to the chat bubble; the
            # job id alone is enough for the operator to look it up.
            return (
                f"OpenRouter Error: Video generation timed out after "
                f"{valves.VIDEO_GENERATION_TIMEOUT}s (job id {job_id})."
            )

        unsigned = final.get("unsigned_urls") or []
        if not unsigned or not isinstance(unsigned[0], str):
            return "OpenRouter Error: Video completed but no download URL was returned."
        # Refuse to send our bearer to a non-OpenRouter host — same SSRF
        # guard as the polling step above.
        if not self._is_openrouter_url(unsigned[0]):
            print("[OpenRouter Pipe] Refusing to download video from non-OpenRouter host.")
            return "OpenRouter Error: Video download URL rejected (untrusted host)."

        error, video_bytes, content_type = await self._io(
            self._video_download,
            unsigned[0],
            headers,
            valves,
        )
        if error:
            return error + f" (job id {job_id}; retry resumes this job)."

        upload = await self._upload_video_to_owui(
            request, user, metadata, video_bytes, content_type=content_type
        )
        if not upload:
            pending["ts"] = time.monotonic()
            # No OWUI runtime context (rare) — fall back to an explanatory
            # message rather than embedding a signed OpenRouter URL that
            # would 401 once the user's browser tries to load it.
            return (
                "OpenRouter Error: Video generated but could not be persisted to "
                f"Open WebUI storage (job id {job_id}). Retry the same request within five minutes to recover this job."
            )
        file_id, new_url = upload
        self._video_pending.pop(recovery_key, None)

        # OWUI's Markdown component (HtmlToken.svelte) only handles
        # ``token.type === 'html'``. Marked produces that token type ONLY
        # for block-level HTML — and per CommonMark rule 7, ``<video>`` is
        # in the inline tag list, so a bare ``<video>...</video>`` paragraph
        # is tokenised as a plain text paragraph and shows up escaped
        # (``&lt;video&gt;...``). Wrapping in ``<div>`` (which IS a
        # block-level tag in marked's HTML detection) flips the line to a
        # block ``html`` token. HtmlToken then sees ``<video`` inside the
        # html string, regex-matches ``<video[^>]*>([\\s\\S]*?)<\\/video>``,
        # and uses capture group 1 (whatever sits between the tags) as the
        # final video ``src``. Surround with blank lines so marked closes
        # the surrounding paragraph cleanly before the html block starts.
        clean_url = new_url.split("?", 1)[0]
        video_tag = f"\n\n<div><video>{clean_url}</video></div>\n\n"

        footer = ""
        usage = final.get("usage") or {}
        cost = usage.get("cost") if isinstance(usage, dict) else None
        if valves.SHOW_COST_INFO and cost is not None:
            try:
                cost_val = float(cost)
                symbol = "$"
                if not math.isfinite(cost_val) or cost_val < 0:
                    raise ValueError
                if cost_val < 0.0001:
                    cost_str = f"{symbol}{cost_val:.6f}"
                else:
                    cost_str = f"{symbol}{cost_val:.4f}"
                footer = f"\n\n---\n***Video cost:** {cost_str}*"
            except (TypeError, ValueError):
                pass

        if valves.SHOW_REMAINING_CREDIT:
            await self._prefetch_credit_if_enabled(valves)
            credit_line = self._format_credit_info(
                self._credit_balance_cached(valves), valves.COST_CURRENCY
            )
            if credit_line:
                footer += credit_line
        if valves.SHOW_GENERATION_ID:
            footer += _format_generation_id(final.get("generation_id"))

        return f"{video_tag}{footer}"

    async def _emit_image_files(
        self, _emitter, message, request=None, user=None, metadata=None
    ) -> bool:
        """Materialize generated image ``data:`` URLs into Open WebUI internal file URLs.

        Each base64 image in ``message.images`` is uploaded via the shared
        ``_owui_upload_bytes`` helper and the entry is rewritten in place
        with the resulting OWUI internal URL. The downstream markdown
        formatter (``_format_image_output``) then produces a compact
        ``![Generated image](/api/v1/files/.../content)`` link that OWUI
        renders inline. Without the OWUI runtime context, ``message.images``
        is left untouched (formatter falls back to the original data URL —
        may not render but never crashes).

        ``_emitter`` is accepted (and ignored) for back-compat with prior
        wiring; no event is emitted.

        Returns True when at least one URL was materialized into an OWUI file.
        """
        if not isinstance(message, dict):
            return False
        images = self._merge_stream_images([], message.get("images") or [])
        if not images:
            return False
        # The merge returns copies: the formatter must read the rewritten ones.
        message["images"] = images
        changed = False
        for img in images:
            if not isinstance(img, dict):
                continue
            image_url_obj = img.get("image_url")
            url = image_url_obj.get("url", "") if isinstance(image_url_obj, dict) else ""
            if not isinstance(url, str) or not url.lower().startswith("data:image/"):
                continue
            m = _DATA_IMAGE_RE.match(url)
            if not m:
                continue
            if m.group(1).lower() not in {
                "image/png",
                "image/jpeg",
                "image/jpg",
                "image/webp",
                "image/gif",
                # Vector models return only SVG. Open WebUI serves it as an
                # attachment, so it renders as an image but never as a document.
                "image/svg+xml",
            }:
                continue
            if len(m.group(2)) > ((_IMAGE_MAX_BYTES + 2) // 3) * 4:
                continue
            try:
                content_type = m.group(1)
                image_bytes = base64.b64decode(m.group(2))
                if len(image_bytes) > _IMAGE_MAX_BYTES:
                    continue
            except Exception as exc:
                _log_error("Image decode failed", exc)
                continue
            upload = await self._owui_upload_bytes(
                request, user, metadata, image_bytes, content_type, "Image"
            )
            if upload is None:
                continue
            _file_id, new_url = upload
            if isinstance(image_url_obj, dict):
                image_url_obj["url"] = new_url
            else:
                img["image_url"] = {"url": new_url}
            changed = True
        return changed

    async def _emit_citation_events(self, emitter, citations) -> None:
        """Emit one Open WebUI 'citation' event per URL when an emitter is provided.

        Markdown citations still ship in the final footer; this adds a structured
        event so OWUI can render citations as native footnotes. No-op when the
        emitter is missing or citations are empty; emitter exceptions are
        swallowed so a misbehaving consumer never breaks a response.
        """
        if not emitter or not citations:
            return
        for url in citations:
            if not isinstance(url, str) or not url:
                continue
            # Defence-in-depth: refuse to emit citation events for URLs
            # whose scheme isn't http(s). OWUI renders citation URLs as
            # native links — letting ``javascript:``, ``data:``, or
            # ``vbscript:`` through would let an attacker-controlled
            # upstream citation execute script in the chat UI.
            try:
                _scheme = urlsplit(url).scheme.lower()
            except Exception:
                continue
            if _scheme not in _CITATION_ALLOWED_SCHEMES:
                continue
            try:
                await emitter(
                    {
                        "type": "citation",
                        "data": {
                            "source": {"name": url, "url": url},
                            "document": [url],
                            "metadata": [{"source": url, "name": url}],
                        },
                    }
                )
            except Exception:
                pass

    async def _prefetch_credit_if_enabled(self, valves) -> None:
        """Pre-warm the credit cache off the event loop, so the synchronous
        _fetch_credit_balance call inside a footer hits the cache (no blocking I/O).
        """
        if valves.SHOW_REMAINING_CREDIT:
            await asyncio.to_thread(self._fetch_credit_balance, valves)

    def _format_final_message(self, res: dict, payload: dict, valves) -> str:
        """Format a completed OpenRouter response dict into the user-facing string.

        Shared by the plain non-stream path and the tool-loop final round.
        """
        if not isinstance(res, dict) or not res.get("choices"):
            return "OpenRouter Error: Empty response. The model may be temporarily unavailable."
        if not isinstance(res["choices"], list) or not isinstance(res["choices"][0], dict):
            return "OpenRouter Error: Invalid completion choices."
        choice = res["choices"][0]
        message = choice.get("message", {})
        if not isinstance(message, dict):
            return "OpenRouter Error: Invalid completion message."
        citations = _collect_citations(res, message)
        raw_reasoning = message.get("reasoning") or message.get("reasoning_content") or ""
        raw_content = message.get("content") or ""
        if not isinstance(raw_reasoning, str) or not isinstance(raw_content, str):
            return "OpenRouter Error: Invalid completion text."

        reasoning = _insert_citations(raw_reasoning, citations)
        content = _insert_citations(raw_content, citations)
        rendered_citations = _format_citation_list(citations)

        audio_obj = message.get("audio") or {}
        if isinstance(audio_obj, dict) and audio_obj and not content:
            transcript = audio_obj.get("transcript", "")
            content = (
                transcript
                if isinstance(transcript, str) and transcript
                else "*[Audio response — transcript not available.]*"
            )

        image_md = _format_image_output(message.get("images") or [])

        final_parts = []
        if reasoning:
            final_parts.append(f"<think>\n{reasoning}\n</think>\n")
        if content:
            final_parts.append(content)
        if image_md:
            prefix = "\n\n" if final_parts else ""
            final_parts.append(prefix + image_md)

        actual_model = res.get("model", "")
        requested_model = payload.get("model", "")
        if payload.get("models") and actual_model and actual_model != requested_model:
            safe_model = re.sub(r"[`\r\n\]\[()]", "", str(actual_model))
            final_parts.append(f"\n\n---\n*Responded by: {safe_model}*")

        if rendered_citations:
            final_parts.append(rendered_citations)

        if valves.SHOW_COST_INFO:
            cost_info = _format_cost_info(res.get("usage", {}), valves.COST_CURRENCY)
            if cost_info:
                final_parts.append(cost_info)

        if valves.SHOW_GENERATION_ID:
            for gid in res.get("generation_ids") or [res.get("id")]:
                gen_footer = _format_generation_id(gid)
                if gen_footer:
                    final_parts.append(gen_footer)

        if valves.SHOW_REMAINING_CREDIT:
            credit_line = self._format_credit_info(
                self._credit_balance_cached(valves), valves.COST_CURRENCY
            )
            if credit_line:
                final_parts.append(credit_line)

        return "".join(final_parts)

    def _non_stream_fetch(self, headers: dict, payload: dict, valves):
        """Send a non-streaming request, return the parsed res dict or an
        error string. Sync (run via asyncio.to_thread from async callers).
        """
        try:
            response = self._retryable_request(headers, payload, stream=False, valves=valves)
            try:
                res = response.json()
            finally:
                response.close()
            if not isinstance(res, dict):
                return "OpenRouter Error: Invalid completion response."
            if "error" in res and not res.get("choices"):
                err = res["error"]
                msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                return f"OpenRouter Error: {_safe_detail(msg)}"
            if not res.get("choices"):
                return "OpenRouter Error: Empty response. The model may be temporarily unavailable."
            if not isinstance(res["choices"], list) or not isinstance(res["choices"][0], dict):
                return "OpenRouter Error: Invalid completion choices."
            return res
        except requests.exceptions.Timeout:
            return f"OpenRouter Error: Request timed out after {valves.REQUEST_TIMEOUT}s. Try increasing REQUEST_TIMEOUT or retry."
        except requests.exceptions.HTTPError as exc:
            return self._format_http_error(exc)
        except Exception as exc:  # pragma: no cover
            # Log raw detail to operator stdout only; surface a generic
            # message to the client so internal Python error text doesn't
            # leak into chat history.
            _log_error("Non-stream fetch error", exc)
            return "OpenRouter Error: Internal request error (see server logs)."

    async def _non_stream_with_events(
        self, headers: dict, payload: dict, valves, emitter, request=None, user=None, metadata=None
    ) -> str:
        """Wrap _non_stream_fetch with image-files + citation event emits and
        credit prefetch, then format. Used by pipe()'s no-tools non-stream
        path so generated images render as native OWUI attachments rather
        than huge inline markdown links.
        """
        res = await self._io(self._non_stream_fetch, headers, payload, valves)
        if isinstance(res, str):
            return res
        choices = res.get("choices") or []
        message = choices[0].get("message", {}) if choices else {}
        try:
            await self._emit_image_files(emitter, message, request, user, metadata)
        except ValueError:
            return "OpenRouter Error: Generated images exceeded their size/count limit."
        await self._emit_citation_events(emitter, _collect_citations(res, message))
        await self._prefetch_credit_if_enabled(valves)
        return self._format_final_message(res, payload, valves)

    def _non_stream_response(self, headers: dict, payload: dict, valves) -> str:
        """Compatibility wrapper using the same fetcher as the public path."""
        result = self._non_stream_fetch(headers, payload, valves)
        return (
            result
            if isinstance(result, str)
            else self._format_final_message(result, payload, valves)
        )

    async def _run_tools_nonstream(
        self,
        headers,
        payload,
        valves,
        __tools__,
        __event_emitter__,
        __request__=None,
        __user__=None,
        __metadata__=None,
    ) -> str:
        """Drive the non-streaming native-tool loop: request → execute → repeat."""
        max_iter = max(int(getattr(valves, "MAX_TOOL_ITERATIONS", 5) or 5), 1)
        total_usage: dict = {}
        generation_ids = []

        def account(res):
            usage = res.get("usage") or {}
            _add_usage(total_usage, usage)
            if valves.SHOW_COST_INFO and not _reported_cost(usage):
                total_usage["cost_incomplete"] = True
            if res.get("id") and res["id"] not in generation_ids:
                generation_ids.append(res["id"])
            res["usage"] = copy.deepcopy(total_usage)
            res["generation_ids"] = list(generation_ids)

        async def finish(res):
            message = res["choices"][0].get("message")
            try:
                await self._emit_image_files(
                    __event_emitter__, message, __request__, __user__, __metadata__
                )
            except ValueError:
                return "OpenRouter Error: Generated images exceeded their size/count limit."
            await self._emit_citation_events(__event_emitter__, _collect_citations(res, message))
            await self._prefetch_credit_if_enabled(valves)
            return self._format_final_message(res, payload, valves)

        for _ in range(max_iter):
            res = await self._io(self._non_stream_fetch, headers, payload, valves)
            if isinstance(res, str):
                return res

            account(res)
            message = res["choices"][0].get("message")
            tool_calls = message.get("tool_calls") if isinstance(message, dict) else None
            if not tool_calls:
                return await finish(res)

            tool_msgs = await self._execute_tool_calls(tool_calls, __tools__, __event_emitter__)
            # Build a clean assistant message instead of forwarding the
            # raw upstream dict: it can carry provider-specific keys
            # (``refusal``, legacy ``function_call``, ``annotations``,
            # response decoration) that downstream models reject. Replay
            # signed/encrypted reasoning as protocol data, unmodified.
            assistant_msg = _assistant_tool_message(message, tool_calls)
            payload.setdefault("messages", []).append(assistant_msg)
            payload["messages"].extend(tool_msgs)

        # Cap reached while still requesting tools: one last call, then a note.
        final_payload = copy.deepcopy(payload)
        final_payload.pop("tools", None)
        final_payload.pop("tool_choice", None)
        res = await self._io(self._non_stream_fetch, headers, final_payload, valves)
        if isinstance(res, str):
            return res
        account(res)
        final = await finish(res)
        if final.startswith("OpenRouter Error:"):
            return final
        return final + "\n\n---\n*Tool calling stopped: reached MAX_TOOL_ITERATIONS.*"

    def _stream_one_round(self, headers, payload, valves, state: dict):
        """Stream ONE model round. Yield user-facing content; record into `state`:
        tool_calls (assembled by index), usage, generation_id, citations,
        finish_reason, plus any image/audio bytes the upstream model emits
        (so the tool-loop caller can materialize them after the round
        finishes — without this, tool-stream + image/audio models lose
        their generated media). <think> handling mirrors _stream_response.
        """
        in_think = False
        tool_acc: dict = {}
        latest_images: Optional[list] = None
        audio_b64_parts: List[str] = []
        audio_size = 0

        def _close_think():
            nonlocal in_think
            if in_think:
                in_think = False
                return "\n</think>\n"
            return ""

        response = None
        try:
            response = self._retryable_request(headers, payload, stream=True, valves=valves)
            useful = False
            for chunk in _iter_sse(response):
                if chunk.get("error") is not None:
                    err = chunk["error"]
                    msg = _safe_detail(
                        err.get("message", str(err)) if isinstance(err, dict) else err
                    )
                    ct = _close_think()
                    if ct:
                        yield ct
                    yield f"\n\nOpenRouter Error: {msg}"
                    state["error"] = True
                    return

                gid = chunk.get("id")
                if gid and not state.get("generation_id"):
                    state["generation_id"] = gid
                if chunk.get("usage"):
                    state["usage"] = chunk["usage"]
                cits = chunk.get("citations")
                if cits is not None:
                    state["citations"] = cits

                choices = chunk.get("choices") or []
                first = choices[0] if choices and isinstance(choices[0], dict) else {}
                if first.get("finish_reason"):
                    state["finish_reason"] = first["finish_reason"]
                delta = first.get("delta") or {}
                if not isinstance(delta, dict):
                    raise ValueError("Invalid stream delta")
                new_citations = _collect_citations(chunk, delta, first.get("message"))
                state["citations"] = list(
                    dict.fromkeys((state.get("citations") or []) + new_citations)
                )

                for tc in delta.get("tool_calls") or []:
                    if not isinstance(tc, dict):
                        raise ValueError("Invalid tool call")
                    idx = tc.get("index", 0)
                    if not isinstance(idx, int) or idx < 0 or idx > 127:
                        raise ValueError("Invalid tool call index")
                    slot = tool_acc.setdefault(
                        idx,
                        {"id": None, "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    if tc.get("extra_content") is not None:
                        slot["extra_content"] = copy.deepcopy(tc["extra_content"])
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["function"]["name"] = fn["name"]
                    if fn.get("arguments"):
                        args = fn["arguments"]
                        slot["function"]["arguments"] += (
                            args if isinstance(args, str) else json.dumps(args)
                        )

                _accumulate_reasoning(state, delta.get("reasoning_details"))
                reasoning = delta.get("reasoning") or delta.get("reasoning_content") or ""
                content = delta.get("content") or ""
                if not isinstance(reasoning, str) or not isinstance(content, str):
                    raise ValueError("Invalid text delta")
                if reasoning:
                    state["reasoning"] = state.get("reasoning", "") + reasoning
                if content:
                    state["content"] = state.get("content", "") + content

                # Capture media-output payloads (image data URLs, audio
                # base64 chunks) so the tool-loop caller can materialize
                # them after the round completes. Same shape as
                # _stream_response uses for the plain-stream path.
                _msg_obj = first.get("message") if isinstance(first.get("message"), dict) else None
                _imgs = delta.get("images") or (
                    _msg_obj.get("images") if isinstance(_msg_obj, dict) else None
                )
                if isinstance(_imgs, list) and _imgs:
                    latest_images = self._merge_stream_images(latest_images or [], _imgs)
                audio_delta = delta.get("audio") or {}
                if (
                    isinstance(audio_delta, dict)
                    and isinstance(audio_delta.get("data"), str)
                    and audio_delta["data"]
                ):
                    audio_size += len(audio_delta["data"])
                    if audio_size > ((_AUDIO_MAX_BYTES + 2) // 3) * 4:
                        raise ValueError("Audio stream exceeded its size limit")
                    audio_b64_parts.append(audio_delta["data"])
                if not content and isinstance(audio_delta, dict):
                    content = audio_delta.get("transcript", "") or ""
                useful = useful or bool(
                    reasoning or content or tool_acc or latest_images or audio_b64_parts
                )

                if reasoning:
                    if not in_think:
                        yield "<think>\n"
                        in_think = True
                    yield _insert_citations(reasoning, state.get("citations") or [])
                if content:
                    ct = _close_think()
                    if ct:
                        yield ct
                    yield _insert_citations(content, state.get("citations") or [])

            if not useful:
                raise ValueError("Stream contained no usable completion events")
            ct = _close_think()
            if ct:
                yield ct
        except requests.exceptions.Timeout:
            ct = _close_think()
            if ct:
                yield ct
            yield f"OpenRouter Error: Request timed out after {valves.REQUEST_TIMEOUT}s. Try increasing REQUEST_TIMEOUT or retry."
            state["error"] = True
        except requests.exceptions.HTTPError as exc:
            ct = _close_think()
            if ct:
                yield ct
            # The errored response is the streaming response from
            # _retryable_request (which does not close it on the final
            # raise). Cache its body then close it so the pooled
            # connection isn't leaked — mirrors _stream_response.
            if exc.response is not None:
                try:
                    _ = exc.response.content
                except Exception:
                    pass
                try:
                    exc.response.close()
                except Exception:
                    pass
            yield self._format_http_error(exc)
            state["error"] = True
        except Exception as exc:  # pragma: no cover
            _log_error("Stream round error", exc)
            ct = _close_think()
            if ct:
                yield ct
            yield "OpenRouter Error: Internal stream error (see server logs)."
            state["error"] = True
        finally:
            if tool_acc:
                state["tool_calls"] = [tool_acc[k] for k in sorted(tool_acc)]
            if latest_images:
                state["images"] = latest_images
            if audio_b64_parts:
                state["audio_b64"] = "".join(audio_b64_parts)
            if isinstance(payload.get("audio"), dict):
                _af = payload["audio"].get("format")
                if isinstance(_af, str) and _af:
                    state["audio_format"] = _af
            if response is not None:
                response.close()

    @staticmethod
    def _merge_stream_images(existing: list, incoming: list) -> list:
        """Accumulate incremental images with bounded encoded bytes and count."""
        result = list(existing)
        urls = {
            item.get("image_url", {}).get("url")
            for item in result
            if isinstance(item, dict) and isinstance(item.get("image_url"), dict)
        }
        for item in incoming:
            block = item.get("image_url") if isinstance(item, dict) else None
            url = block.get("url") if isinstance(block, dict) else None
            if not isinstance(url, str) or not url or url in urls:
                continue
            if len(url) > ((_IMAGE_MAX_BYTES + 2) // 3) * 4 or len(result) >= _IMAGE_MAX_COUNT:
                raise ValueError("Image stream exceeded its size/count limit")
            result.append(copy.deepcopy(item))
            urls.add(url)
        if sum(len(url) for url in urls if isinstance(url, str)) > 50 * 1024 * 1024:
            raise ValueError("Images exceeded their aggregate size limit")
        return result

    async def _stream_media_embeds(self, state: dict, valves, request, user, metadata) -> str:
        """Materialize captured stream media (images, audio) and return their
        markdown/HTML embeds as a single string. Used by both ``_wrap_stream``
        (plain-stream path) and ``_run_tools_stream`` (tool-loop path) so
        image- and audio-output models render correctly in both flows.
        Returns ``""`` when ``state`` has no media or the OWUI runtime
        context is missing.
        """
        parts: List[str] = []
        images = state.get("images") or []
        if images:
            fake_msg = {"images": images}
            await self._emit_image_files(None, fake_msg, request, user, metadata)
            image_md = _format_image_output(fake_msg.get("images") or [])
            if image_md:
                parts.append(f"\n\n{image_md}\n")
        audio_b64 = state.get("audio_b64") or ""
        if audio_b64:
            audio_embed = await self._materialize_audio_output(
                audio_b64,
                valves,
                request,
                user,
                metadata,
                audio_format=state.get("audio_format"),
            )
            if audio_embed:
                parts.append(audio_embed)
        return "".join(parts)

    async def _run_tools_stream(
        self,
        headers,
        payload,
        valves,
        __tools__,
        __event_emitter__,
        __request__=None,
        __user__=None,
        __metadata__=None,
    ):
        """Async generator: stream rounds, executing tools between them."""
        max_iter = max(int(getattr(valves, "MAX_TOOL_ITERATIONS", 5) or 5), 1)
        total_usage: dict = {}
        generation_ids = []

        def account(state):
            usage = state.get("usage") or {}
            _add_usage(total_usage, usage)
            if valves.SHOW_COST_INFO and not _reported_cost(usage):
                total_usage["cost_incomplete"] = True
            if state.get("generation_id") and state["generation_id"] not in generation_ids:
                generation_ids.append(state["generation_id"])
            state["usage"] = copy.deepcopy(total_usage)
            state["generation_ids"] = list(generation_ids)

        for _ in range(max_iter):
            state: dict = {}
            it = iter(self._stream_one_round(headers, payload, valves, state))
            async for piece in self._iterate_stream(it):
                yield piece
            if state.get("error"):
                return
            account(state)
            tool_calls = state.get("tool_calls")
            if not tool_calls:
                media_md = await self._stream_media_embeds(
                    state, valves, __request__, __user__, __metadata__
                )
                if media_md:
                    yield media_md
                await self._emit_citation_events(__event_emitter__, state.get("citations") or [])
                await self._prefetch_credit_if_enabled(valves)
                yield self._stream_footer(state, valves)
                return
            tool_msgs = await self._execute_tool_calls(tool_calls, __tools__, __event_emitter__)
            assistant_msg = _assistant_tool_message(state, tool_calls)
            payload.setdefault("messages", []).append(assistant_msg)
            payload["messages"].extend(tool_msgs)

        state = {}
        final_payload = copy.deepcopy(payload)
        final_payload.pop("tools", None)
        final_payload.pop("tool_choice", None)
        it = iter(self._stream_one_round(headers, final_payload, valves, state))
        async for piece in self._iterate_stream(it):
            yield piece
        if not state.get("error"):
            account(state)
            media_md = await self._stream_media_embeds(
                state, valves, __request__, __user__, __metadata__
            )
            if media_md:
                yield media_md
            await self._emit_citation_events(__event_emitter__, state.get("citations") or [])
            await self._prefetch_credit_if_enabled(valves)
            yield self._stream_footer(state, valves)
            yield "\n\n---\n*Tool calling stopped: reached MAX_TOOL_ITERATIONS.*"

    def _stream_footer(self, state: dict, valves) -> str:
        """Build the citations/cost/generation-id footer for a streamed answer."""
        parts = []
        rendered = _format_citation_list(state.get("citations") or [])
        if rendered:
            parts.append(rendered)
        if valves.SHOW_COST_INFO:
            ci = _format_cost_info(state.get("usage") or {}, valves.COST_CURRENCY)
            if ci:
                parts.append(ci)
        if valves.SHOW_GENERATION_ID:
            for gid in state.get("generation_ids") or [state.get("generation_id")]:
                gf = _format_generation_id(gid)
                if gf:
                    parts.append(gf)
        if valves.SHOW_REMAINING_CREDIT:
            credit_line = self._format_credit_info(
                self._credit_balance_cached(valves), valves.COST_CURRENCY
            )
            if credit_line:
                parts.append(credit_line)
        return "".join(parts)

    def _stream_response(
        self, headers: dict, payload: dict, valves, state: Optional[dict] = None
    ) -> Generator[str, None, None]:
        """Stream SSE chunks with <think> block management and mid-stream error recovery.

        When ``state`` is provided, image-output payloads (``delta.images`` or
        ``choices[0].message.images`` — emitted by image models like flux even
        when ``stream=True``) are captured under ``state["images"]`` so the
        async caller can materialize URLs + render markdown after the stream
        completes.
        """
        result = state if state is not None else {}
        yield from self._stream_one_round(headers, payload, valves, result)
        if not result.get("error") and not result.get("defer_footer"):
            yield self._stream_footer(result, valves)

    @staticmethod
    def _parse_retry_after(value) -> Optional[float]:
        """Parse a Retry-After header (integer seconds or HTTP-date) into seconds.

        Clamped to [0, _MAX_RETRY_AFTER]. Returns None when absent/unparseable.
        """
        if not value:
            return None
        value = str(value).strip()
        try:
            secs = float(value)
        except ValueError:
            parsed = email.utils.parsedate_tz(value)
            if not parsed:
                return None
            try:
                secs = email.utils.mktime_tz(parsed) - time.time()
            except (TypeError, ValueError, OverflowError):
                return None
        return max(0.0, min(secs, _MAX_RETRY_AFTER))

    @staticmethod
    def _backoff_delay(attempt: int) -> float:
        """Exponential backoff with jitter, capped at 30s."""
        return min(2**attempt + random.uniform(0, 1), 30)

    def _retryable_request(
        self, headers: dict, payload: dict, stream: bool, valves
    ) -> requests.Response:
        """Send a POST request with automatic retry and exponential backoff.

        Retries pre-submission connect timeouts and transient HTTP
        429/5xx (honouring Retry-After when present) — within the MAX_RETRIES
        budget. Non-transient 4xx fail fast.
        """
        last_exc: Optional[Exception] = None
        for attempt in range(valves.MAX_RETRIES + 1):
            try:
                response = self._session.post(
                    self.chat_url,
                    headers=headers,
                    json=payload,
                    timeout=valves.REQUEST_TIMEOUT,
                    stream=stream,
                    allow_redirects=False,
                )
                response.raise_for_status()
                return response
            except requests.exceptions.ConnectTimeout as exc:
                last_exc = exc
                _log_error(f"Connect attempt {attempt + 1} failed", exc)
                if attempt == valves.MAX_RETRIES:
                    raise
                time.sleep(self._backoff_delay(attempt))
            except requests.exceptions.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else None
                if status not in _RETRYABLE_STATUS or attempt == valves.MAX_RETRIES:
                    raise
                delay = None
                if exc.response is not None:
                    delay = self._parse_retry_after(exc.response.headers.get("Retry-After"))
                    try:
                        exc.response.close()
                    except Exception:
                        pass
                if delay is None:
                    delay = self._backoff_delay(attempt)
                last_exc = exc
                print(
                    f"[OpenRouter Pipe] HTTP {status} on attempt {attempt + 1}; retrying in {delay:.1f}s"
                )
                time.sleep(delay)
            except Exception as exc:
                # Read failures may occur after acceptance; never resubmit.
                _log_error("Request failed; not resubmitted", exc)
                raise
        if last_exc:
            raise last_exc  # pragma: no cover
        raise RuntimeError("OpenRouter Error: request not completed")  # pragma: no cover

    def _format_http_error(self, exc: requests.exceptions.HTTPError) -> str:
        """Format an HTTP error into a user-friendly message."""
        status = exc.response.status_code if exc.response is not None else "?"

        # Specific messages for common error codes
        if status == 429:
            base = "OpenRouter Error: Rate limit exceeded (HTTP 429). Please wait a moment and try again."
        elif status == 402:
            base = "OpenRouter Error: Insufficient credits (HTTP 402). Check your OpenRouter account balance."
        elif status == 401:
            base = "OpenRouter Error: Invalid API key (HTTP 401). Check your OPENROUTER_API_KEY."
        elif status == 403:
            base = "OpenRouter Error: Access denied (HTTP 403). Your API key may not have permission for this model."
        elif status == 404:
            base = (
                "OpenRouter Error: Model or endpoint not found (HTTP 404). The "
                "model may be unavailable, or the request used a capability the "
                "model's endpoints don't support (e.g. tool calling)."
            )
        elif status == 408:
            base = "OpenRouter Error: Request timed out on the server (HTTP 408). Try again."
        elif status == 413:
            base = "OpenRouter Error: Request too large (HTTP 413). The prompt or context likely exceeds the model's limit."
        elif status == 500:
            base = "OpenRouter Error: Provider error (HTTP 500). The upstream model provider failed; try again or pick another model."
        elif status == 502:
            base = "OpenRouter Error: Bad gateway (HTTP 502). The upstream provider is unreachable; try again."
        elif status == 503:
            base = "OpenRouter Error: Service unavailable (HTTP 503). The provider is overloaded; try again shortly."
        elif status == 504:
            base = "OpenRouter Error: Upstream timeout (HTTP 504). The provider took too long; try again."
        else:
            base = f"OpenRouter Error: HTTP {status}"

        if exc.response is not None:
            try:
                err = exc.response.json().get("error", {})
                detail = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                if detail:
                    base += f" — {_safe_detail(detail)}"
            except Exception:
                pass
        return base


__all__ = ["Pipe"]
