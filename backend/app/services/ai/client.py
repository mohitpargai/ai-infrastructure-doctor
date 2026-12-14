from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from app.core.config import Settings
from app.services.fetcher import PinnedTransport
from app.services.ssrf import SSRFError, validate_llm_base_url

MAX_RESPONSE_BYTES = 2_097_152


class LlmTransportError(RuntimeError):
    def __init__(self, message: str, *, code: str):
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass
class LlmCallResult:
    status: Literal["success", "error", "timeout"]
    status_code: int | None
    content: str | None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: int
    error_code: str | None = None
    error_message: str | None = None


@dataclass
class LlmHealthResult:
    status: str
    latency_ms: int
    error: str | None = None


def normalize_base_url(url: str) -> str:
    value = url.strip().rstrip("/")
    suffix = "/chat/completions"
    if value.lower().endswith(suffix):
        value = value[: -len(suffix)]
    return value.rstrip("/")


def provider_url(base_url: str, path: str) -> str:
    base = normalize_base_url(base_url)
    return base + "/" + path.lstrip("/")


async def _request_bytes(
    method: str,
    url: str,
    *,
    settings: Settings,
    headers: dict[str, str],
    payload: dict[str, Any] | None = None,
) -> tuple[int, bytes]:
    try:
        validated = await validate_llm_base_url(url, settings)
    except SSRFError as exc:
        raise LlmTransportError(exc.message, code=exc.code) from exc

    timeout = httpx.Timeout(
        connect=settings.ssrf_connect_timeout_seconds,
        read=settings.llm_timeout_seconds,
        write=settings.llm_timeout_seconds,
        pool=settings.ssrf_connect_timeout_seconds,
    )
    client_kwargs: dict[str, Any] = {
        "timeout": timeout,
        "follow_redirects": False,
        "trust_env": False,
    }
    if validated.ip is not None:
        client_kwargs["transport"] = PinnedTransport(validated, settings)

    try:
        async with asyncio.timeout(settings.llm_timeout_seconds + 2):
            async with httpx.AsyncClient(**client_kwargs) as client:
                async with client.stream(method, url, headers=headers, json=payload) as response:
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                            body.extend(chunk[: MAX_RESPONSE_BYTES - len(body)])
                            break
                        body.extend(chunk)
                    return response.status_code, bytes(body)
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise LlmTransportError("LLM request timed out", code="timeout") from exc
    except httpx.ConnectError as exc:
        raise LlmTransportError("LLM connection failed", code="connect_error") from exc
    except httpx.HTTPError as exc:
        raise LlmTransportError("LLM transport failed", code="http_error") from exc


def _usage(data: dict[str, Any]) -> tuple[int, int, int]:
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return 0, 0, 0
    prompt = usage.get("prompt_tokens") or 0
    completion = usage.get("completion_tokens") or 0
    total = usage.get("total_tokens") or (prompt + completion)
    try:
        return int(prompt or 0), int(completion or 0), int(total or 0)
    except (TypeError, ValueError):
        return 0, 0, 0


def _content(message: Any) -> str | None:
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts) if parts else None
    return None


async def chat_completion(
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    settings: Settings,
) -> LlmCallResult:
    url = provider_url(base_url, "chat/completions")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": settings.user_agent,
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": settings.llm_max_output_tokens,
    }

    started = time.perf_counter()
    try:
        status_code, body = await _request_bytes(
            "POST", url, settings=settings, headers=headers, payload=payload
        )
    except LlmTransportError as exc:
        return LlmCallResult(
            status="timeout" if exc.code == "timeout" else "error",
            status_code=None,
            content=None,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            latency_ms=int((time.perf_counter() - started) * 1000),
            error_code=exc.code,
            error_message=exc.message,
        )

    latency = int((time.perf_counter() - started) * 1000)
    if not 200 <= status_code < 300:
        code = "http_error"
        if status_code in {401, 403}:
            code = "auth_failed"
        elif status_code == 429:
            code = "rate_limited"
        return LlmCallResult(
            status="error",
            status_code=status_code,
            content=None,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            latency_ms=latency,
            error_code=code,
            error_message=f"LLM provider returned HTTP {status_code}",
        )

    try:
        data = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return LlmCallResult(
            status="error",
            status_code=status_code,
            content=None,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            latency_ms=latency,
            error_code="invalid_response",
            error_message="LLM provider response was not JSON",
        )

    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices:
        return LlmCallResult(
            status="error",
            status_code=status_code,
            content=None,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            latency_ms=latency,
            error_code="invalid_response",
            error_message="LLM provider response had no choices",
        )
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    content = _content(message)
    if not content:
        return LlmCallResult(
            status="error",
            status_code=status_code,
            content=None,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            latency_ms=latency,
            error_code="invalid_response",
            error_message="LLM provider response had no message content",
        )

    prompt_tokens, completion_tokens, total_tokens = _usage(data)
    return LlmCallResult(
        status="success",
        status_code=status_code,
        content=content,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        latency_ms=latency,
    )


async def provider_health(
    *, base_url: str, api_key: str, settings: Settings
) -> LlmHealthResult:
    url = provider_url(base_url, "models")
    headers = {
        "Accept": "application/json",
        "User-Agent": settings.user_agent,
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    started = time.perf_counter()
    try:
        status_code, _ = await _request_bytes("GET", url, settings=settings, headers=headers)
    except LlmTransportError as exc:
        return LlmHealthResult(
            status="error",
            latency_ms=int((time.perf_counter() - started) * 1000),
            error=exc.message,
        )
    latency = int((time.perf_counter() - started) * 1000)
    if 200 <= status_code < 300:
        return LlmHealthResult(status="healthy", latency_ms=latency)
    if status_code in {401, 403}:
        return LlmHealthResult(
            status="auth_failed", latency_ms=latency, error=f"HTTP {status_code}"
        )
    if status_code == 404:
        return LlmHealthResult(
            status="unsupported",
            latency_ms=latency,
            error="The provider has no /models endpoint",
        )
    return LlmHealthResult(
        status="error", latency_ms=latency, error=f"HTTP {status_code}"
    )
