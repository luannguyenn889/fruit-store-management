"""Gemini SDK, streaming theo lượt, chuyển model và thống kê token."""

import asyncio
import os
import httpx
from functools import lru_cache
from collections.abc import AsyncGenerator
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from google import genai
from google.genai import types

from app.core.config import settings
from app.services.chat_budget import ChatBudget


MODEL_COOLDOWN_SECONDS = 120.0
_KEY_COOLDOWN = {}


def configured_keys():
    keys = (settings.GEMINI_API_KEY, settings.GEMINI_API_KEY_2, settings.GEMINI_API_KEY_3)
    return list(dict.fromkeys(k.strip() for k in keys if k.strip()))


def _key_error(exc):
    return str(getattr(exc, "code", "")) in {"401", "403", "429"} or any(
        marker in str(exc).upper() for marker in (
            "API_KEY_INVALID", "API KEY NOT VALID", "API_KEY_EXPIRED", "UNAUTHENTICATED",
            "PERMISSION_DENIED", "RESOURCE_EXHAUSTED", "429", "401", "403",
        )
    )


class KeyPool:
    def __init__(self, factory):
        self.factory = factory

    def candidates(self):
        keys = configured_keys()
        ready = [key for key in keys if _KEY_COOLDOWN.get(key, 0) <= time.monotonic()]
        return ready or keys

GeminiClientFactory = Callable[[str], Any]

_CLIENT_CACHE: Dict[str, Any] = {}
_MODEL_COOLDOWN_UNTIL: Dict[str, float] = {}
_STREAM_END_SENTINEL = object()


def _default_client_factory(api_key: str) -> genai.Client:
    cached = _CLIENT_CACHE.get(api_key)
    if cached is None:
        options = {"api_version": "v1beta"}
        if os.getenv("GEMINI_SERVICE_SECRET"):
            options.update(base_url="https://generativelanguage.googleapis.com",
                           timeout=15000, retry_options={"attempts": 1})
        cached = genai.Client(api_key=api_key, http_options=options)
        _CLIENT_CACHE[api_key] = cached
    return cached


@lru_cache(maxsize=1)
def _render_client():
    url = os.environ["GEMINI_SERVICE_URL"].rstrip("/")
    secret = os.environ["GEMINI_SERVICE_SECRET"]
    if url != "https://fruit-store-gemini.onrender.com" or secret in configured_keys():
        raise ValueError("Invalid Render endpoint or shared secret")
    return genai.Client(api_key=secret, http_options={
        "api_version": "v1beta", "base_url": url, "retry_options": {"attempts": 1},
    })


def _try_render(exc):
    if not os.getenv("GEMINI_SERVICE_SECRET") or not os.getenv("GEMINI_SERVICE_URL"):
        return False
    return ("user location is not supported" in str(exc).lower()
            or isinstance(exc, (httpx.TransportError, TimeoutError, ConnectionError))
            or _key_error(exc) or _is_retryable_model_error(exc))


def clear_model_cooldowns() -> None:
    """Xóa trạng thái cooldown của các model (dùng trong unit test)."""
    _MODEL_COOLDOWN_UNTIL.clear()
    _KEY_COOLDOWN.clear()


def _model_candidates() -> List[str]:
    raw = [settings.GEMINI_MODEL] + [
        m.strip() for m in settings.GEMINI_FALLBACK_MODELS.split(",") if m.strip()
    ]
    unique: List[str] = []
    for m in raw:
        if m and m not in unique:
            unique.append(m)

    now = time.monotonic()
    available = [m for m in unique if _MODEL_COOLDOWN_UNTIL.get(m, 0.0) <= now]
    return available if available else unique


def _is_retryable_model_error(exc: Exception) -> bool:
    msg = str(exc)
    err_type = type(exc).__name__
    return (
        "ServerError" in err_type
        or "429" in msg
        or "RESOURCE_EXHAUSTED" in msg
        or "404" in msg
        or "NOT_FOUND" in msg
        or "500" in msg
        or "502" in msg
        or "503" in msg
        or "504" in msg
        or "UNAVAILABLE" in msg
        or "INTERNAL" in msg
    )


def _extract_usage(response: Any) -> Optional[Dict[str, int]]:
    meta = getattr(response, "usage_metadata", None)
    if not meta:
        return None
    prompt_t = getattr(meta, "prompt_token_count", None)
    cand_t = getattr(meta, "candidates_token_count", None)
    total_t = getattr(meta, "total_token_count", None)
    if prompt_t is None and cand_t is None and total_t is None:
        return None
    return {
        "prompt_tokens": int(prompt_t or 0),
        "candidates_tokens": int(cand_t or 0),
        "total_tokens": int(total_t or 0),
    }


def _merge_usage(
    accumulated: Optional[Dict[str, int]], turn_usage: Optional[Dict[str, int]]
) -> Optional[Dict[str, int]]:
    """Cộng dồn token usage qua các lượt gọi Gemini trong cùng 1 câu hỏi."""
    if not turn_usage:
        return accumulated
    if accumulated is None:
        return dict(turn_usage)
    return {
        "prompt_tokens": accumulated["prompt_tokens"] + turn_usage["prompt_tokens"],
        "candidates_tokens": accumulated["candidates_tokens"] + turn_usage["candidates_tokens"],
        "total_tokens": accumulated["total_tokens"] + turn_usage["total_tokens"],
    }


async def _call_model_once(
    client: Any,
    model_name: str,
    contents: List[types.Content],
    config: types.GenerateContentConfig,
) -> Any:
    aio = getattr(client, "aio", None)
    if aio is not None and hasattr(getattr(aio, "models", None), "generate_content"):
        return await aio.models.generate_content(
            model=model_name,
            contents=contents,
            config=config,
        )
    return await asyncio.to_thread(
        client.models.generate_content,
        model=model_name,
        contents=contents,
        config=config,
    )


async def _generate_with_fallback(
    client: Any,
    contents: List[types.Content],
    config: types.GenerateContentConfig,
    budget: ChatBudget,
) -> Tuple[Any, str]:
    if isinstance(client, KeyPool):
        keys = client.candidates()
        for key in keys:
            try:
                return await _generate_with_fallback(client.factory(key), contents, config, budget)
            except Exception as exc:
                if _key_error(exc):
                    _KEY_COOLDOWN[key] = time.monotonic() + MODEL_COOLDOWN_SECONDS
                    if key != keys[-1]:
                        continue
                if _try_render(exc):
                    return await _generate_with_fallback(_render_client(), contents, config, budget)
                raise
    candidates = _model_candidates()
    last_exc: Optional[Exception] = None
    for model_name in candidates:
        budget.use_model_attempt()
        try:
            resp = await budget.wait(_call_model_once(client, model_name, contents, config))
            return resp, model_name
        except Exception as exc:
            last_exc = exc
            if _is_retryable_model_error(exc):
                _MODEL_COOLDOWN_UNTIL[model_name] = time.monotonic() + MODEL_COOLDOWN_SECONDS
                continue
            raise
    assert last_exc is not None
    raise last_exc


def _next_sync_chunk(iterator: Any) -> Any:
    return next(iterator, _STREAM_END_SENTINEL)


def _append_chunk_parts(chunk: Any, collected_parts: List[Any], last_content_ref: List[Any]) -> None:
    cands = getattr(chunk, "candidates", None) or []
    if not cands:
        return
    content = getattr(cands[0], "content", None)
    if content is None:
        return
    last_content_ref[0] = content
    parts = getattr(content, "parts", None) or []
    if parts:
        collected_parts.extend(parts)


async def _stream_turn_with_fallback(
    client: Any,
    contents: List[types.Content],
    config: types.GenerateContentConfig,
    budget: ChatBudget,
) -> AsyncGenerator[Dict[str, Any], None]:
    """
    Stream một lượt Gemini hỗ trợ cả `text` lẫn `function_calls` và fallback model khi lỗi.
    Yield các dict:
    - `{"type": "delta", "text": "..."}`
    - `{"type": "turn_end", "function_calls": [...], "model_content": ..., "usage": ...}`
    """
    if isinstance(client, KeyPool):
        keys = client.candidates()
        for key in keys:
            emitted = False
            try:
                async for part in _stream_turn_with_fallback(client.factory(key), contents, config, budget):
                    emitted = True
                    yield part
                return
            except Exception as exc:
                if emitted:
                    raise
                if _key_error(exc):
                    _KEY_COOLDOWN[key] = time.monotonic() + MODEL_COOLDOWN_SECONDS
                    if key != keys[-1]:
                        continue
                if _try_render(exc):
                    async for part in _stream_turn_with_fallback(_render_client(), contents, config, budget):
                        yield part
                    return
                raise
    aio = getattr(client, "aio", None)
    has_aio_stream = aio is not None and hasattr(getattr(aio, "models", None), "generate_content_stream")
    sync_models = getattr(client, "models", None)
    has_sync_stream = sync_models is not None and hasattr(sync_models, "generate_content_stream")

    if has_aio_stream or has_sync_stream:
        candidates = _model_candidates()
        last_exc: Optional[Exception] = None
        for model_name in candidates:
            budget.use_model_attempt()
            emitted_text = False
            collected_calls: List[Any] = []
            collected_parts: List[Any] = []
            last_content_ref: List[Any] = [None]
            last_usage: Optional[Dict[str, int]] = None
            try:
                if has_aio_stream:
                    stream = await aio.models.generate_content_stream(
                        model=model_name, contents=contents, config=config
                    )
                    async for chunk in stream:
                        usage = _extract_usage(chunk)
                        if usage:
                            last_usage = usage
                        fcs = getattr(chunk, "function_calls", None) or []
                        if fcs:
                            collected_calls.extend(fcs)
                        _append_chunk_parts(chunk, collected_parts, last_content_ref)
                        txt = getattr(chunk, "text", None) or ""
                        if txt:
                            emitted_text = True
                            yield {"type": "delta", "text": txt}
                else:
                    iterator = iter(
                        await asyncio.to_thread(
                            sync_models.generate_content_stream,
                            model=model_name,
                            contents=contents,
                            config=config,
                        )
                    )
                    while True:
                        chunk = await asyncio.to_thread(_next_sync_chunk, iterator)
                        if chunk is _STREAM_END_SENTINEL:
                            break
                        usage = _extract_usage(chunk)
                        if usage:
                            last_usage = usage
                        fcs = getattr(chunk, "function_calls", None) or []
                        if fcs:
                            collected_calls.extend(fcs)
                        _append_chunk_parts(chunk, collected_parts, last_content_ref)
                        txt = getattr(chunk, "text", None) or ""
                        if txt:
                            emitted_text = True
                            yield {"type": "delta", "text": txt}

                if collected_parts:
                    model_content = types.Content(role="model", parts=collected_parts)
                else:
                    model_content = last_content_ref[0]

                yield {
                    "type": "turn_end",
                    "function_calls": collected_calls,
                    "model_content": model_content,
                    "usage": last_usage,
                }
                return
            except Exception as exc:
                last_exc = exc
                if not emitted_text and _is_retryable_model_error(exc):
                    _MODEL_COOLDOWN_UNTIL[model_name] = time.monotonic() + MODEL_COOLDOWN_SECONDS
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    # Fallback cho mock client chỉ cài đặt `generate_content`
    resp, _ = await _generate_with_fallback(client, contents, config, budget)
    usage = _extract_usage(resp)
    fcs = getattr(resp, "function_calls", None) or []
    cands = getattr(resp, "candidates", None) or []
    model_content = cands[0].content if cands and getattr(cands[0], "content", None) else None
    if not fcs:
        full_text = (getattr(resp, "text", None) or "").strip()
        if full_text:
            chunk_size = 32
            for idx in range(0, len(full_text), chunk_size):
                yield {"type": "delta", "text": full_text[idx : idx + chunk_size]}
    yield {
        "type": "turn_end",
        "function_calls": list(fcs),
        "model_content": model_content,
        "usage": usage,
    }


