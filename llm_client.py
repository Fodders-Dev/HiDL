"""Конфигурируемый асинхронный LLM-клиент для HiDL.

Поддерживает OpenAI, OpenAI-compatible, DeepSeek и Qwen через единый
OpenAI-совместимый `/chat/completions`, прокси, ретраи на временных сбоях
и опциональный failover-маршрут.
"""

from __future__ import annotations

import asyncio
import contextvars
import datetime as dt
import json
import logging
import re
import time
import weakref
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Optional

import aiohttp

from config import LLMRouteSettings, LLMSettings, get_llm_daily_limit, get_llm_settings, get_owner_telegram_id
from utils.logger import log_error, log_info

logger = logging.getLogger(__name__)
_REAL_CLIENT_SESSION = aiohttp.ClientSession
_SHARED_SESSIONS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, aiohttp.ClientSession] = (
    weakref.WeakKeyDictionary()
)


async def get_shared_session() -> Optional[aiohttp.ClientSession]:
    """Вернуть переиспользуемую aiohttp.ClientSession для текущего event loop (если aiohttp не замокан)."""
    if aiohttp.ClientSession is not _REAL_CLIENT_SESSION:
        return None
    loop = asyncio.get_running_loop()
    sess = _SHARED_SESSIONS.get(loop)
    if sess is None or sess.closed:
        sess = _REAL_CLIENT_SESSION()
        _SHARED_SESSIONS[loop] = sess
    return sess


async def close_shared_sessions() -> None:
    """Корректно закрыть все кэшированные aiohttp-сессии при остановке бота."""
    sessions = list(_SHARED_SESSIONS.values())
    _SHARED_SESSIONS.clear()
    for sess in sessions:
        if sess is not None and not sess.closed:
            try:
                await sess.close()
            except Exception:
                pass


@asynccontextmanager
async def _http_session_scope(timeout: aiohttp.ClientTimeout):
    shared = await get_shared_session()
    if shared is not None:
        yield shared, True
        return
    async with aiohttp.ClientSession(timeout=timeout) as session:
        yield session, False

ATTEMPTS = 3
RETRY_BACKOFF_SEC = (0.3, 0.8)
_JSON_OPEN_TO_CLOSE = {"{": "}", "[": "]"}

_CURRENT_LLM_TG_USER_ID: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "hidl_llm_tg_user_id",
    default=None,
)
_DAILY_USER_COUNTS: dict[tuple[str, int], int] = {}


def set_current_llm_user(tg_user_id: Optional[int]) -> contextvars.Token:
    """Bind current Telegram user ID to async context for per-user LLM quota tracking."""
    val = int(tg_user_id) if tg_user_id is not None else None
    return _CURRENT_LLM_TG_USER_ID.set(val)


def reset_current_llm_user(token: contextvars.Token) -> None:
    """Restore previous Telegram user ID context."""
    _CURRENT_LLM_TG_USER_ID.reset(token)


def _today_utc_str() -> str:
    return dt.datetime.now(dt.timezone.utc).date().isoformat()


def get_user_daily_llm_usage(tg_user_id: int, utc_date: Optional[str] = None) -> int:
    """Return counted LLM calls for tg_user_id on utc_date (defaults to today UTC)."""
    day = utc_date or _today_utc_str()
    return int(_DAILY_USER_COUNTS.get((day, int(tg_user_id)), 0))


def reset_daily_quota_counters() -> None:
    """Clear in-memory daily LLM counters (intended for unit tests)."""
    _DAILY_USER_COUNTS.clear()


def _prune_old_quota_days(today_utc: str) -> None:
    stale = [key for key in _DAILY_USER_COUNTS if key[0] != today_utc]
    for key in stale:
        _DAILY_USER_COUNTS.pop(key, None)


@dataclass(frozen=True)
class LLMRoute:
    provider: str
    base_url: str
    api_key: str
    model: str
    proxy_url: str = ""
    reasoning_effort: str = "none"

    @classmethod
    def from_settings(cls, route: LLMRouteSettings) -> "LLMRoute":
        return cls(
            provider=route.provider,
            base_url=route.base_url.rstrip("/"),
            api_key=route.api_key,
            model=route.model,
            proxy_url=route.proxy_url,
            reasoning_effort=route.reasoning_effort,
        )

    @property
    def is_ready(self) -> bool:
        return bool(self.provider and self.base_url and self.api_key and self.model)


@dataclass
class LLMResult:
    ok: bool
    text: str = ""
    data: Optional[dict[str, Any]] = None
    provider: str = ""
    model: str = ""
    error: Optional[str] = None
    usage: Optional[dict[str, Any]] = None


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str = ""


@dataclass
class ToolCompletionResult:
    text: str
    tool_calls: list[ToolCall]
    provider: str = ""
    model: str = ""
    raw_message: dict[str, Any] | None = None
    latency_ms: int = 0
    error: str = ""


def strip_json_fence(text: str) -> str:
    raw = str(text or "").strip()
    raw = re.sub(r"^\s*(?:```|~~~)[a-zA-Z0-9_-]*\s*", "", raw, count=1)
    raw = re.sub(r"\s*(?:```|~~~)\s*$", "", raw, count=1).strip()
    return raw


def _balanced_json_end(raw: str, start: int) -> Optional[int]:
    stack: list[str] = []
    in_string = False
    escaped = False
    for idx in range(start, len(raw)):
        char = raw[idx]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
            continue
        if char in _JSON_OPEN_TO_CLOSE:
            stack.append(_JSON_OPEN_TO_CLOSE[char])
            continue
        if char in ("}", "]"):
            if not stack or char != stack[-1]:
                return None
            stack.pop()
            if not stack:
                return idx
    return None


def _repair_truncated_json(raw: str, start: int) -> Optional[str]:
    stack: list[str] = []
    in_string = False
    escaped = False
    for idx in range(start, len(raw)):
        char = raw[idx]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
            continue
        if char in _JSON_OPEN_TO_CLOSE:
            stack.append(_JSON_OPEN_TO_CLOSE[char])
            continue
        if char in ("}", "]"):
            if not stack or char != stack[-1]:
                return None
            stack.pop()
    if in_string or not stack:
        return None
    candidate = raw[start:].rstrip()
    candidate = re.sub(r",\s*$", "", candidate)
    candidate += "".join(reversed(stack))
    candidate = re.sub(r",\s*([}\]])", r"\1", candidate)
    return candidate


def extract_json_object(text: str) -> Optional[dict[str, Any]]:
    """Extract and parse the first valid JSON object from model output."""
    raw = strip_json_fence(text)
    for start, char in enumerate(raw):
        if char != "{":
            continue
        candidates: list[str] = []
        end = _balanced_json_end(raw, start)
        if end is not None:
            candidates.append(raw[start : end + 1])
        else:
            repaired = _repair_truncated_json(raw, start)
            if repaired:
                candidates.append(repaired)
        for candidate in candidates:
            try:
                parsed = json.loads(candidate)
            except Exception:
                continue
            if isinstance(parsed, dict):
                return parsed
    return None


def _retryable_status(status: int) -> bool:
    return status == 429 or 500 <= int(status) < 600


def _build_request_body(
    route: LLMRoute,
    *,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    max_tokens: int,
    response_format: Optional[dict[str, Any]] = None,
    image_data_urls: Optional[list[str]] = None,
) -> dict[str, Any]:
    urls = [str(u).strip() for u in (image_data_urls or []) if str(u or "").strip()]
    user_content: Any = (
        [{"type": "text", "text": user_prompt}]
        + [{"type": "image_url", "image_url": {"url": url}} for url in urls]
        if urls
        else user_prompt
    )
    body: dict[str, Any] = {
        "model": route.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        "temperature": max(0.0, min(1.5, float(temperature))),
        "max_tokens": max(64, int(max_tokens)),
        "stream": False,
    }
    if response_format is not None:
        body["response_format"] = response_format

    provider = (route.provider or "").lower()
    if provider == "openai":
        body["max_completion_tokens"] = body.pop("max_tokens")
        effort = (route.reasoning_effort or "none").lower()
        body["reasoning_effort"] = effort
        if effort != "none":
            body.pop("temperature", None)
        body["store"] = False
    elif provider == "deepseek":
        body["thinking"] = {"type": "disabled"}
    elif provider == "qwen":
        body["enable_thinking"] = False
    return body


async def _attempt_completion(
    route: LLMRoute,
    *,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    max_tokens: int,
    timeout_sec: float,
    response_format: Optional[dict[str, Any]] = None,
    image_data_urls: Optional[list[str]] = None,
    attempts: int = ATTEMPTS,
) -> LLMResult:
    url = f"{route.base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {route.api_key}",
        "Content-Type": "application/json",
    }
    body = _build_request_body(
        route,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        temperature=temperature,
        max_tokens=max_tokens,
        response_format=response_format,
        image_data_urls=image_data_urls,
    )
    timeout = aiohttp.ClientTimeout(total=max(1.0, float(timeout_sec)))
    request_options: dict[str, Any] = {"proxy": route.proxy_url} if route.proxy_url else {}
    last_error = "unknown_error"
    max_attempts = max(1, int(attempts))

    for attempt in range(max_attempts):
        t0 = time.monotonic()
        try:
            async with _http_session_scope(timeout) as (session, pass_timeout):
                post_opts = dict(request_options)
                if pass_timeout:
                    post_opts["timeout"] = timeout
                async with session.post(url, headers=headers, json=body, **post_opts) as resp:
                    status = resp.status
                    try:
                        payload = await resp.json(content_type=None)
                    except Exception:
                        payload = None
                        if status == 200:
                            logger.info(
                                "[llm] provider=%s model=%s ok=False err=bad_response ms=%d",
                                route.provider,
                                route.model,
                                int((time.monotonic() - t0) * 1000),
                            )
                            return LLMResult(
                                ok=False,
                                provider=route.provider,
                                model=route.model,
                                error="bad_response",
                            )
                    if status == 200:
                        parsed_res = _parse_success_payload(route, payload)
                        logger.info(
                            "[llm] provider=%s model=%s ok=%s err=%s ms=%d",
                            route.provider,
                            route.model,
                            parsed_res.ok,
                            parsed_res.error or "-",
                            int((time.monotonic() - t0) * 1000),
                        )
                        return parsed_res
                    last_error = f"http_{status}"
                    if not _retryable_status(status):
                        logger.info(
                            "[llm] provider=%s model=%s ok=False err=%s ms=%d",
                            route.provider,
                            route.model,
                            last_error,
                            int((time.monotonic() - t0) * 1000),
                        )
                        return LLMResult(
                            ok=False,
                            provider=route.provider,
                            model=route.model,
                            error=last_error,
                        )
        except asyncio.TimeoutError:
            logger.info(
                "[llm] provider=%s model=%s ok=False err=timeout ms=%d",
                route.provider,
                route.model,
                int((time.monotonic() - t0) * 1000),
            )
            return LLMResult(
                ok=False,
                provider=route.provider,
                model=route.model,
                error="timeout",
            )
        except aiohttp.ClientError as exc:
            last_error = exc.__class__.__name__
        except Exception as exc:  # noqa: BLE001
            logger.info(
                "[llm] provider=%s model=%s ok=False err=%s ms=%d",
                route.provider,
                route.model,
                exc.__class__.__name__,
                int((time.monotonic() - t0) * 1000),
            )
            return LLMResult(
                ok=False,
                provider=route.provider,
                model=route.model,
                error=exc.__class__.__name__,
            )

        if attempt + 1 >= max_attempts:
            logger.info(
                "[llm] provider=%s model=%s ok=False err=%s ms=%d",
                route.provider,
                route.model,
                last_error,
                int((time.monotonic() - t0) * 1000),
            )
            return LLMResult(
                ok=False,
                provider=route.provider,
                model=route.model,
                error=last_error,
            )
        backoff = RETRY_BACKOFF_SEC[min(attempt, len(RETRY_BACKOFF_SEC) - 1)]
        await asyncio.sleep(backoff)

    return LLMResult(ok=False, provider=route.provider, model=route.model, error=last_error)


def _parse_success_payload(route: LLMRoute, payload: Any) -> LLMResult:
    try:
        choice = payload["choices"][0]
        content = choice["message"]["content"]
        if isinstance(content, list):
            content = "".join(
                str(part.get("text") or "") for part in content if isinstance(part, dict)
            )
        usage = payload.get("usage") if isinstance(payload, dict) else None
        usage = usage if isinstance(usage, dict) else None
        if not isinstance(content, str) or not content.strip():
            return LLMResult(
                ok=False,
                provider=route.provider,
                model=route.model,
                error="empty_content",
                usage=usage,
            )
        return LLMResult(
            ok=True,
            text=content.strip(),
            provider=route.provider,
            model=route.model,
            usage=usage,
        )
    except Exception:
        return LLMResult(
            ok=False,
            provider=route.provider,
            model=route.model,
            error="bad_response",
        )


def _apply_provider_body_options(route: LLMRoute, body: dict[str, Any]) -> dict[str, Any]:
    provider = (route.provider or "").lower()
    if provider == "openai":
        body["max_completion_tokens"] = body.pop("max_tokens")
        effort = (route.reasoning_effort or "none").lower()
        body["reasoning_effort"] = effort
        if effort != "none":
            body.pop("temperature", None)
        body["store"] = False
    elif provider == "deepseek":
        body["thinking"] = {"type": "disabled"}
    elif provider == "qwen":
        body["enable_thinking"] = False
    return body


def _build_tool_request_body(
    route: LLMRoute,
    *,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    tool_choice: str = "auto",
    temperature: float = 0.2,
    max_tokens: int = 900,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": route.model,
        "messages": list(messages),
        "temperature": max(0.0, min(1.5, float(temperature))),
        "max_tokens": max(64, int(max_tokens)),
        "stream": False,
    }
    if tools:
        body["tools"] = list(tools)
        body["tool_choice"] = tool_choice
    return _apply_provider_body_options(route, body)


def _parse_tool_calls(raw_tool_calls: Any) -> list[ToolCall]:
    if not isinstance(raw_tool_calls, list):
        return []
    parsed_calls: list[ToolCall] = []
    for idx, item in enumerate(raw_tool_calls):
        if not isinstance(item, dict):
            continue
        fn = item.get("function")
        if not isinstance(fn, dict):
            continue
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        call_id = str(item.get("id") or f"call_{idx}").strip() or f"call_{idx}"
        raw_args = fn.get("arguments")
        args_dict: dict[str, Any] = {}
        raw_args_str = ""
        if isinstance(raw_args, dict):
            args_dict = dict(raw_args)
            try:
                raw_args_str = json.dumps(raw_args, ensure_ascii=False)
            except Exception:
                raw_args_str = ""
        elif isinstance(raw_args, str):
            raw_args_str = raw_args
            stripped = raw_args.strip()
            if stripped:
                try:
                    loaded = json.loads(stripped)
                    if isinstance(loaded, dict):
                        args_dict = loaded
                except Exception:
                    recovered = extract_json_object(stripped)
                    if isinstance(recovered, dict):
                        args_dict = recovered
        elif raw_args is not None:
            raw_args_str = str(raw_args)
        parsed_calls.append(
            ToolCall(id=call_id, name=name, arguments=args_dict, raw_arguments=raw_args_str)
        )
    return parsed_calls


def _parse_tool_success_payload(
    route: LLMRoute,
    payload: Any,
    latency_ms: int,
) -> ToolCompletionResult:
    try:
        choice = payload["choices"][0]
        msg = choice["message"]
        if not isinstance(msg, dict):
            raise TypeError("message is not a dict")
        content = msg.get("content")
        if content is None:
            text = ""
        elif isinstance(content, list):
            text = "".join(
                str(part.get("text") or "") for part in content if isinstance(part, dict)
            ).strip()
        else:
            text = str(content).strip()
        tool_calls = _parse_tool_calls(msg.get("tool_calls"))
        raw_message = dict(msg)
        if not raw_message.get("role"):
            raw_message["role"] = "assistant"
        if not text and not tool_calls:
            return ToolCompletionResult(
                text="",
                tool_calls=[],
                provider=route.provider,
                model=route.model,
                raw_message=raw_message,
                latency_ms=latency_ms,
                error="empty_content",
            )
        return ToolCompletionResult(
            text=text,
            tool_calls=tool_calls,
            provider=route.provider,
            model=route.model,
            raw_message=raw_message,
            latency_ms=latency_ms,
            error="",
        )
    except Exception:
        return ToolCompletionResult(
            text="",
            tool_calls=[],
            provider=route.provider,
            model=route.model,
            latency_ms=latency_ms,
            error="bad_response",
        )


async def _attempt_tool_completion(
    route: LLMRoute,
    *,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    tool_choice: str = "auto",
    temperature: float = 0.2,
    max_tokens: int = 900,
    timeout_sec: float = 20.0,
    attempts: int = ATTEMPTS,
) -> ToolCompletionResult:
    url = f"{route.base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {route.api_key}",
        "Content-Type": "application/json",
    }
    body = _build_tool_request_body(
        route,
        messages=messages,
        tools=tools,
        tool_choice=tool_choice,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    timeout = aiohttp.ClientTimeout(total=max(1.0, float(timeout_sec)))
    request_options: dict[str, Any] = {"proxy": route.proxy_url} if route.proxy_url else {}
    last_error = "unknown_error"
    max_attempts = max(1, int(attempts))
    t_start = time.monotonic()

    for attempt in range(max_attempts):
        try:
            async with _http_session_scope(timeout) as (session, pass_timeout):
                post_opts = dict(request_options)
                if pass_timeout:
                    post_opts["timeout"] = timeout
                async with session.post(url, headers=headers, json=body, **post_opts) as resp:
                    status = resp.status
                    try:
                        payload = await resp.json(content_type=None)
                    except Exception:
                        payload = None
                        if status == 200:
                            ms = int((time.monotonic() - t_start) * 1000)
                            logger.info(
                                "[llm-tools] provider=%s model=%s ok=False calls=0 err=bad_response ms=%d",
                                route.provider,
                                route.model,
                                ms,
                            )
                            return ToolCompletionResult(
                                text="",
                                tool_calls=[],
                                provider=route.provider,
                                model=route.model,
                                latency_ms=ms,
                                error="bad_response",
                            )
                    if status == 200:
                        ms = int((time.monotonic() - t_start) * 1000)
                        parsed_res = _parse_tool_success_payload(route, payload, ms)
                        logger.info(
                            "[llm-tools] provider=%s model=%s ok=%s calls=%d err=%s ms=%d",
                            route.provider,
                            route.model,
                            not parsed_res.error,
                            len(parsed_res.tool_calls),
                            parsed_res.error or "-",
                            ms,
                        )
                        return parsed_res
                    last_error = f"http_{status}"
                    if not _retryable_status(status):
                        ms = int((time.monotonic() - t_start) * 1000)
                        logger.info(
                            "[llm-tools] provider=%s model=%s ok=False calls=0 err=%s ms=%d",
                            route.provider,
                            route.model,
                            last_error,
                            ms,
                        )
                        return ToolCompletionResult(
                            text="",
                            tool_calls=[],
                            provider=route.provider,
                            model=route.model,
                            latency_ms=ms,
                            error=last_error,
                        )
        except asyncio.TimeoutError:
            ms = int((time.monotonic() - t_start) * 1000)
            logger.info(
                "[llm-tools] provider=%s model=%s ok=False calls=0 err=timeout ms=%d",
                route.provider,
                route.model,
                ms,
            )
            return ToolCompletionResult(
                text="",
                tool_calls=[],
                provider=route.provider,
                model=route.model,
                latency_ms=ms,
                error="timeout",
            )
        except aiohttp.ClientError as exc:
            last_error = exc.__class__.__name__
        except Exception as exc:  # noqa: BLE001
            ms = int((time.monotonic() - t_start) * 1000)
            logger.info(
                "[llm-tools] provider=%s model=%s ok=False calls=0 err=%s ms=%d",
                route.provider,
                route.model,
                exc.__class__.__name__,
                ms,
            )
            return ToolCompletionResult(
                text="",
                tool_calls=[],
                provider=route.provider,
                model=route.model,
                latency_ms=ms,
                error=exc.__class__.__name__,
            )

        if attempt + 1 >= max_attempts:
            ms = int((time.monotonic() - t_start) * 1000)
            logger.info(
                "[llm-tools] provider=%s model=%s ok=False calls=0 err=%s ms=%d",
                route.provider,
                route.model,
                last_error,
                ms,
            )
            return ToolCompletionResult(
                text="",
                tool_calls=[],
                provider=route.provider,
                model=route.model,
                latency_ms=ms,
                error=last_error,
            )
        backoff = RETRY_BACKOFF_SEC[min(attempt, len(RETRY_BACKOFF_SEC) - 1)]
        await asyncio.sleep(backoff)

    ms = int((time.monotonic() - t_start) * 1000)
    return ToolCompletionResult(
        text="",
        tool_calls=[],
        provider=route.provider,
        model=route.model,
        latency_ms=ms,
        error=last_error,
    )


class LLMClient:
    """Async chat-completions client with env-driven routing and failover."""

    def __init__(
        self,
        model: Optional[str] = None,
        *,
        route: Optional[LLMRoute] = None,
        failover_route: Optional[LLMRoute] = None,
        timeout_sec: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ):
        self._explicit_model = model
        self._explicit_route = route
        self._explicit_failover = failover_route
        self._timeout_override = timeout_sec
        self._max_tokens_override = max_tokens

    def _resolve_routes(self) -> tuple[bool, list[LLMRoute], float, int]:
        if self._explicit_route is not None:
            routes: list[LLMRoute] = []
            if self._explicit_route.is_ready:
                routes.append(self._explicit_route)
            if self._explicit_failover is not None and self._explicit_failover.is_ready:
                routes.append(self._explicit_failover)
            timeout_sec = self._timeout_override or 15.0
            max_tokens = self._max_tokens_override or 1200
            return bool(routes), routes, timeout_sec, max_tokens

        settings: LLMSettings = get_llm_settings()
        routes = []
        primary = LLMRoute.from_settings(settings.primary)
        if self._explicit_model and not primary.model:
            primary = LLMRoute(
                provider=primary.provider,
                base_url=primary.base_url,
                api_key=primary.api_key,
                model=self._explicit_model,
                proxy_url=primary.proxy_url,
                reasoning_effort=primary.reasoning_effort,
            )
        if primary.is_ready:
            routes.append(primary)
        if settings.failover is not None:
            failover = LLMRoute.from_settings(settings.failover)
            if failover.is_ready:
                routes.append(failover)

        timeout_sec = self._timeout_override or settings.timeout_sec
        max_tokens = self._max_tokens_override or settings.max_tokens
        return bool(settings.enabled and routes), routes, timeout_sec, max_tokens

    @property
    def model(self) -> str:
        _, routes, _, _ = self._resolve_routes()
        if routes:
            return routes[0].model
        return self._explicit_model or ""

    def is_configured(self) -> bool:
        enabled, routes, _, _ = self._resolve_routes()
        return enabled and bool(routes)

    def _consume_daily_quota_if_needed(self, explicit_user_id: Optional[int] = None) -> bool:
        """Return True if request is allowed, False if daily per-user LLM quota is exceeded."""
        if self._explicit_route is not None:
            return True
        tg_uid = _CURRENT_LLM_TG_USER_ID.get()
        if tg_uid is None and explicit_user_id is not None:
            tg_uid = int(explicit_user_id)
        if tg_uid is None:
            return True
        limit = get_llm_daily_limit()
        owner_id = get_owner_telegram_id()
        if limit > 0 and (not owner_id or int(tg_uid) != owner_id):
            today_utc = _today_utc_str()
            _prune_old_quota_days(today_utc)
            key = (today_utc, int(tg_uid))
            used = _DAILY_USER_COUNTS.get(key, 0)
            if used >= limit:
                log_info(f"[llm] daily quota exceeded tg_user_id={tg_uid} limit={limit}")
                return False
            _DAILY_USER_COUNTS[key] = used + 1
        return True

    async def complete_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.2,
        max_tokens: Optional[int] = None,
        response_format: Optional[dict[str, Any]] = None,
        image_data_urls: Optional[list[str]] = None,
    ) -> LLMResult:
        enabled, routes, timeout_sec, default_max_tokens = self._resolve_routes()
        if not enabled or not routes:
            return LLMResult(ok=False, error="llm_not_configured")

        if not self._consume_daily_quota_if_needed():
            return LLMResult(ok=False, error="daily_quota_exceeded")

        effective_tokens = max_tokens or default_max_tokens
        last_result = LLMResult(ok=False, error="llm_not_configured")

        for idx, route in enumerate(routes):
            res = await _attempt_completion(
                route,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
                max_tokens=effective_tokens,
                timeout_sec=timeout_sec,
                response_format=response_format,
                image_data_urls=image_data_urls,
            )
            if res.ok:
                if idx > 0:
                    log_info(f"[llm] served by failover provider={route.provider} model={route.model}")
                return res
            last_result = res
            log_error(
                f"[llm] attempt failed provider={route.provider} model={route.model} err={res.error}"
            )
        return last_result

    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.1,
        max_tokens: Optional[int] = None,
        image_data_urls: Optional[list[str]] = None,
    ) -> LLMResult:
        res = await self.complete_text(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
            image_data_urls=image_data_urls,
        )
        if not res.ok:
            return res
        parsed = extract_json_object(res.text)
        if parsed is None:
            return LLMResult(
                ok=False,
                text=res.text,
                provider=res.provider,
                model=res.model,
                error="invalid_json",
                usage=res.usage,
            )
        return LLMResult(
            ok=True,
            text=res.text,
            data=parsed,
            provider=res.provider,
            model=res.model,
            usage=res.usage,
        )

    async def complete_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        tool_choice: str = "auto",
        temperature: float = 0.2,
        max_tokens: int = 900,
        timeout_sec: float = 20.0,
        user_id: int | None = None,
    ) -> ToolCompletionResult:
        enabled, routes, _default_timeout, _default_max_tokens = self._resolve_routes()
        if not enabled or not routes:
            return ToolCompletionResult(text="", tool_calls=[], error="llm_not_configured")

        if not self._consume_daily_quota_if_needed(explicit_user_id=user_id):
            return ToolCompletionResult(text="", tool_calls=[], error="daily_quota_exceeded")

        last_result = ToolCompletionResult(text="", tool_calls=[], error="llm_not_configured")
        for idx, route in enumerate(routes):
            res = await _attempt_tool_completion(
                route,
                messages=messages,
                tools=tools,
                tool_choice=tool_choice,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout_sec=timeout_sec,
            )
            if not res.error:
                if idx > 0:
                    log_info(
                        f"[llm-tools] served by failover provider={route.provider} model={route.model}"
                    )
                return res
            last_result = res
            log_error(
                f"[llm-tools] attempt failed provider={route.provider} model={route.model} err={res.error}"
            )
        return last_result

    async def search_web_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: Optional[int] = None,
        timeout_sec: Optional[float] = None,
    ) -> LLMResult:
        """Выполнить запрос с веб-поиском через OpenAI Responses API (/responses) и извлечь JSON."""
        enabled, routes, default_timeout, default_tokens = self._resolve_routes()
        if not enabled or not routes:
            return LLMResult(ok=False, error="llm_not_configured")

        openai_route = next(
            (r for r in routes if (r.provider or "").lower() == "openai" and r.is_ready),
            None,
        )
        if openai_route is None:
            return LLMResult(ok=False, error="web_search_requires_openai_route")

        url = f"{openai_route.base_url.rstrip('/')}/responses"
        headers = {
            "Authorization": f"Bearer {openai_route.api_key}",
            "Content-Type": "application/json",
        }
        body: dict[str, Any] = {
            "model": openai_route.model,
            "tools": [{"type": "web_search"}],
            "reasoning": {"effort": "low"},
            "instructions": system_prompt,
            "input": user_prompt,
            "max_output_tokens": max(1200, int(max_tokens or default_tokens or 1400)),
            "store": False,
        }
        timeout = aiohttp.ClientTimeout(total=max(5.0, float(timeout_sec or max(22.0, default_timeout))))
        request_options: dict[str, Any] = (
            {"proxy": openai_route.proxy_url} if openai_route.proxy_url else {}
        )
        try:
            async with _http_session_scope(timeout) as (session, pass_timeout):
                post_opts = dict(request_options)
                if pass_timeout:
                    post_opts["timeout"] = timeout
                status = 0
                payload: Any = None
                for attempt in range(2):
                    async with session.post(url, headers=headers, json=body, **post_opts) as resp:
                        status = resp.status
                        try:
                            payload = await resp.json(content_type=None)
                        except Exception:
                            payload = None
                    if (
                        attempt == 0
                        and status == 400
                        and "reasoning" in body
                        and "reasoning" in str(payload or "").lower()
                    ):
                        body.pop("reasoning", None)
                        continue
                    break
                if status != 200 or not isinstance(payload, dict):
                    return LLMResult(
                        ok=False,
                        provider=openai_route.provider,
                        model=openai_route.model,
                        error=f"http_{status}",
                    )
        except asyncio.TimeoutError:
            return LLMResult(
                ok=False,
                provider=openai_route.provider,
                model=openai_route.model,
                error="timeout",
            )
        except Exception as exc:  # noqa: BLE001
            return LLMResult(
                ok=False,
                provider=openai_route.provider,
                model=openai_route.model,
                error=exc.__class__.__name__,
            )

        out_txt = str(payload.get("output_text") or "").strip()
        need_text = not out_txt
        text_parts: list[str] = []
        citations: list[str] = []
        for item in payload.get("output") or []:
            if not isinstance(item, dict):
                continue
            for part in item.get("content") or []:
                if not isinstance(part, dict):
                    continue
                if need_text and part.get("text"):
                    text_parts.append(str(part.get("text") or ""))
                for ann in part.get("annotations") or []:
                    if isinstance(ann, dict) and ann.get("type") == "url_citation":
                        u = str(ann.get("url") or "").strip()
                        if u and u not in citations and len(citations) < 3:
                            citations.append(u)
        if need_text:
            out_txt = "".join(text_parts).strip()
        parsed = extract_json_object(out_txt)
        if parsed is None:
            return LLMResult(
                ok=False,
                text=out_txt,
                provider=openai_route.provider,
                model=openai_route.model,
                error="invalid_json",
            )
        if citations and "_citations" not in parsed:
            parsed["_citations"] = citations
        return LLMResult(
            ok=True,
            text=out_txt,
            data=parsed,
            provider=openai_route.provider,
            model=openai_route.model,
        )

    async def ask(self, prompt: str, user_context: Optional[str] = None) -> str:
        """Backward-compatible helper for short conversational replies."""
        if not self.is_configured():
            return "Модель пока не настроена — работаю по базовым правилам без потери записей."
        system_prompt = (
            "Ты — HiDL, заботливая личная помощница. Отвечай коротко (2-4 предложения), "
            "по-русски, в женском роде, без давления и лишней воды."
        )
        user_msg = prompt if not user_context else f"{prompt}\n\nКонтекст: {user_context}"
        res = await self.complete_text(system_prompt, user_msg, temperature=0.3, max_tokens=280)
        if res.ok and res.text:
            return res.text
        return "Сейчас не удалось связаться с моделью, но я рядом — попробуй чуть позже или через кнопки меню."


client = LLMClient()
