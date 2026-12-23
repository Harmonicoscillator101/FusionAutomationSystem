"""Chat Completions adapters for the FAS AI plugin layer.

The adapters use the Chat Completions protocol through the official
``openai`` SDK, translates the orchestrator's neutral message/tool shapes into
chat completions payloads, and normalises the reply into
:class:`backend.ai.schemas.ModelResponse`.

The provider never executes tools and never retries a whole analysis turn; the
SDK's ``max_retries=1`` is the only retry budget.  Every failure surfaces as a
:class:`ProviderError` with a short, safe message and a small ``code`` so the
orchestrator can fall back to the deterministic Mock path.  Raw SDK exceptions
are deliberately not chained, because provider error bodies may echo request
details; the mapped message only carries the exception class and HTTP status.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any, Protocol, runtime_checkable

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    OpenAI,
    OpenAIError,
    PermissionDeniedError,
    RateLimitError,
)
from pydantic import ValidationError

from .config import AIConfig
from .schemas import ModelResponse, ToolCall

__all__ = ["DeepSeekProvider", "OpenAIProvider", "ModelProvider", "ProviderError", "build_provider"]


# Markdown code fence, with an optional language tag such as ```json.
_FENCE_PATTERN = re.compile(r"```[ \t]*(?:[A-Za-z0-9_+-]+)?\s*(.*?)```", re.DOTALL)
_DEFAULT_PARAMETERS: dict[str, Any] = {"type": "object", "properties": {}}
_MAX_DETAIL_LENGTH = 120


class ProviderError(RuntimeError):
    """A classified, browser-safe model provider failure.

    ``code`` is one of ``timeout``, ``rate_limit``, ``auth``, ``connection``,
    ``invalid_response``, ``bad_request`` or ``provider_error``.  ``retryable``
    only marks errors that a later request might survive (timeouts, rate
    limits, connection drops and 5xx responses); the provider itself never
    retries a whole turn.
    """

    def __init__(self, message: str, *, code: str = "provider_error", retryable: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.retryable = retryable

    def __repr__(self) -> str:
        return f"ProviderError(code={self.code!r}, retryable={self.retryable!r}, message={self.message!r})"


@runtime_checkable
class ModelProvider(Protocol):
    """Minimal interface the orchestrator uses to talk to any model vendor."""

    def respond(self, *, system: str, input: list[dict], tools: list[dict]) -> ModelResponse:
        """Run one model turn and return native tool calls or a final decision."""
        ...


# ---------------------------------------------------------------------------
# Small normalisation helpers
# ---------------------------------------------------------------------------


def _lookup(source: Any, name: str, default: Any = None) -> Any:
    """Read ``name`` from a mapping or an SDK object (tests may use either)."""

    if source is None:
        return default
    if isinstance(source, Mapping):
        return source.get(name, default)
    return getattr(source, name, default)


def _to_mapping(value: Any) -> Mapping[str, Any] | None:
    """Best-effort conversion of a tool, message or tool call to a mapping."""

    if isinstance(value, Mapping):
        return value
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        try:
            dumped = model_dump()
        except Exception:  # pragma: no cover - defensive against odd objects
            dumped = None
        if isinstance(dumped, Mapping):
            return dumped
    attributes = getattr(value, "__dict__", None)
    if isinstance(attributes, Mapping):
        return attributes
    return None


def _message_content(value: Any) -> str:
    """Coerce neutral message content into plain chat-completions text."""

    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return "".join(_message_content(item) for item in value)
    if isinstance(value, Mapping):
        for key in ("text", "content"):
            nested = value.get(key)
            if isinstance(nested, str):
                return nested
        return json.dumps(dict(value), ensure_ascii=False, default=str)
    return str(value)


def _tool_content(value: Any) -> str:
    """Tool results are always sent as a string (usually a JSON document)."""

    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def _arguments_to_json(value: Any) -> str:
    """Render tool-call arguments as the JSON string chat completions expect."""

    if value is None:
        return "{}"
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return json.dumps({"_raw": value}, ensure_ascii=False)
        return json.dumps(parsed, ensure_ascii=False, default=str)
    return json.dumps(value, ensure_ascii=False, default=str)


def _parse_arguments(raw: Any) -> dict[str, Any]:
    """Parse native tool-call arguments into a plain dict for ``ToolCall``."""

    if raw is None:
        return {}
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return {"_raw": raw}
        if isinstance(parsed, dict):
            return parsed
        return {"value": parsed}
    return {"value": raw}


# ---------------------------------------------------------------------------
# Input / tool / payload translation
# ---------------------------------------------------------------------------


def _format_tool(tool: Any) -> dict[str, Any]:
    """Convert one internal tool definition into a chat-completions function tool.

    Both flat ``{"name", "description", "parameters"}`` definitions and already
    nested OpenAI-style ``{"type": "function", "function": {...}}`` definitions
    are accepted.  ``input_schema`` / ``schema`` are tolerated aliases for
    ``parameters`` so tool modules can keep a neutral shape.
    """

    mapping = _to_mapping(tool)
    if mapping is None:
        raise ProviderError("工具定义格式无效（需要 dict）", code="bad_request")
    nested = _to_mapping(mapping.get("function"))
    body = nested if nested is not None else mapping

    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ProviderError("工具定义缺少 name 字段", code="bad_request")
    description = body.get("description")
    parameters = body.get("parameters")
    if parameters is None:
        parameters = body.get("input_schema")
    if parameters is None:
        parameters = body.get("schema")
    if not isinstance(parameters, Mapping):
        parameters = _DEFAULT_PARAMETERS

    return {
        "type": "function",
        "function": {
            "name": name.strip(),
            "description": description if isinstance(description, str) else "",
            "parameters": dict(parameters),
        },
    }


def _format_tools(tools: Sequence[Any] | None) -> list[dict[str, Any]]:
    if not tools:
        return []
    return [_format_tool(tool) for tool in tools]


def _translate_message(message: Mapping[str, Any], position: int) -> dict[str, Any]:
    """Translate one neutral input message into chat-completions format."""

    role = str(message.get("role") or "user").strip().lower()
    if role == "tool":
        translated: dict[str, Any] = {
            "role": "tool",
            "tool_call_id": str(message.get("tool_call_id") or message.get("id") or ""),
            "content": _tool_content(message.get("content")),
        }
        name = message.get("name")
        if isinstance(name, str) and name.strip():
            translated["name"] = name.strip()
        return translated

    if role == "assistant":
        translated = {"role": "assistant", "content": _message_content(message.get("content"))}
        raw_calls = message.get("tool_calls")
        if isinstance(raw_calls, Sequence) and not isinstance(raw_calls, (str, bytes, bytearray)):
            calls: list[dict[str, Any]] = []
            for index, raw_call in enumerate(raw_calls):
                call = _to_mapping(raw_call)
                if call is None:
                    continue
                function = _to_mapping(call.get("function"))
                if function is not None:
                    name = function.get("name")
                    arguments = function.get("arguments")
                else:
                    name = call.get("name")
                    arguments = call.get("arguments")
                call_id = call.get("id") or f"call_{position}_{index}"
                calls.append(
                    {
                        "id": str(call_id),
                        "type": "function",
                        "function": {
                            "name": str(name or "").strip(),
                            "arguments": _arguments_to_json(arguments),
                        },
                    }
                )
            if calls:
                translated["tool_calls"] = calls
        return translated

    if role == "system":
        return {"role": "system", "content": _message_content(message.get("content"))}

    # ``user`` and any unknown role are sent as user content so a future
    # orchestrator message kind does not break an otherwise valid request.
    return {"role": "user", "content": _message_content(message.get("content"))}


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------


def _loads_object(candidate: str) -> dict[str, Any] | None:
    if not candidate:
        return None
    try:
        parsed = json.loads(candidate)
    except (json.JSONDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _scan_json_objects(text: str) -> dict[str, Any] | None:
    """Last-resort scan for JSON objects embedded in arbitrary prose."""

    decoder = json.JSONDecoder()
    fallback: dict[str, Any] | None = None
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            parsed, _ = decoder.raw_decode(text, index)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(parsed, dict):
            continue
        if "decision" in parsed or "tool_calls" in parsed:
            return parsed
        if fallback is None:
            fallback = parsed
    return fallback


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """Extract the decision JSON object from a model content string.

    Order: the whole string, markdown code fences, the first ``{`` to the last
    ``}``, then a raw-decode scan.  Returning ``None`` means the content did not
    contain a JSON object at all.
    """

    stripped = text.strip().lstrip("\ufeff")
    direct = _loads_object(stripped)
    if direct is not None:
        return direct

    for block in _FENCE_PATTERN.findall(stripped):
        parsed = _loads_object(block.strip())
        if parsed is not None:
            return parsed

    start = stripped.find("{")
    end = stripped.rfind("}")
    if 0 <= start < end:
        parsed = _loads_object(stripped[start : end + 1])
        if parsed is not None:
            return parsed

    return _scan_json_objects(stripped)


def _validation_detail(error: ValidationError) -> str:
    """Describe a schema failure without echoing the model's raw content."""

    errors = error.errors()
    if not errors:
        return type(error).__name__
    first = errors[0]
    location = ".".join(str(part) for part in first.get("loc", ())) or "response"
    message = str(first.get("msg", "invalid"))
    detail = f"{location}: {message}"
    if len(detail) > _MAX_DETAIL_LENGTH:
        detail = detail[: _MAX_DETAIL_LENGTH - 3] + "..."
    return detail


# ---------------------------------------------------------------------------
# SDK error mapping
# ---------------------------------------------------------------------------


def _status_code(error: BaseException) -> int | None:
    status = getattr(error, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(error, "response", None)
    candidate = getattr(response, "status_code", None)
    return candidate if isinstance(candidate, int) else None


def _translate_error(error: BaseException, provider: str = "DeepSeek") -> ProviderError:
    """Map an SDK/transport exception to a safe :class:`ProviderError`.

    Messages contain only the exception class name and, when available, the
    numeric HTTP status; the raw exception text (which may echo credentials or
    request details) is never copied.
    """

    name = type(error).__name__
    status = _status_code(error)
    suffix = f"，status={status}" if status is not None else ""

    if isinstance(error, APITimeoutError):
        return ProviderError(f"{provider} 请求超时（{name}）", code="timeout", retryable=True)
    if isinstance(error, RateLimitError):
        return ProviderError(f"{provider} 请求被限流（{name}{suffix}）", code="rate_limit", retryable=True)
    if isinstance(error, (AuthenticationError, PermissionDeniedError)):
        return ProviderError(f"{provider} 鉴权失败（{name}{suffix}）", code="auth", retryable=False)
    if isinstance(error, APIConnectionError):
        return ProviderError(f"无法连接 {provider}（{name}）", code="connection", retryable=True)
    if isinstance(error, BadRequestError):
        return ProviderError(f"{provider} 请求参数无效（{name}{suffix}）", code="bad_request", retryable=False)
    if isinstance(error, APIStatusError):
        retryable = status is None or status >= 500
        return ProviderError(
            f"{provider} 返回错误状态（{name}{suffix}）", code="provider_error", retryable=retryable
        )
    if isinstance(error, OpenAIError):
        return ProviderError(f"{provider} SDK 调用失败（{name}）", code="provider_error", retryable=False)
    return ProviderError(f"{provider} 调用失败（{name}）", code="provider_error", retryable=False)


# ---------------------------------------------------------------------------
# DeepSeek provider
# ---------------------------------------------------------------------------


class ChatCompletionsProvider:
    provider_label: str

    def __init__(self, config: AIConfig, client: Any = None) -> None:
        """Create the provider; ``client`` is injectable for offline tests."""

        self.config = config
        if client is None:
            if not config.api_key:
                raise ProviderError(f"缺少 {self.provider_label} API key，无法创建客户端", code="auth")
            if not config.model:
                raise ProviderError(f"缺少 {self.provider_label} 模型配置", code="bad_request")
            try:
                client = OpenAI(
                    api_key=config.api_key,
                    base_url=config.base_url,
                    timeout=config.timeout_seconds,
                    max_retries=1,
                )
            except Exception as error:  # pragma: no cover - SDK init rarely fails
                raise _translate_error(error, self.provider_label) from None
        self._client = client

    def verify_connection(self) -> None:
        prompt = 'Reply with this JSON object: {"status":"ok"}.'
        request = self._build_request([{"role": "user", "content": prompt}], [])
        with self._client:
            try:
                completion = self._client.with_options(max_retries=0).chat.completions.create(**request)
            except Exception as error:
                raise _translate_error(error, self.provider_label) from None
        if not completion.choices:
            raise ProviderError(f"{self.provider_label} 未返回有效的测试响应。", code="invalid_response")

    # -- public API ---------------------------------------------------------

    def respond(self, *, system: str, input: list[dict], tools: list[dict]) -> ModelResponse:
        """Run one Chat Completions turn.

        Returns a tool-call turn (``decision=None`` plus ``tool_calls``) when
        the model asks for tools, otherwise a schema-validated final decision.
        Raises :class:`ProviderError` for transport, protocol and schema
        failures; it never executes tools and never retries the turn.
        """

        messages = self._build_messages(system, input)
        request = self._build_request(messages, tools)
        try:
            completion = self._client.chat.completions.create(**request)
        except ProviderError:
            raise
        except Exception as error:
            # ``from None`` keeps raw provider text (and any echoed credentials)
            # out of logs/tracebacks; the mapped message has class + status.
            raise _translate_error(error, self.provider_label) from None
        return self._parse_completion(completion)

    # -- request building ---------------------------------------------------

    @staticmethod
    def _build_messages(system: str, input: list[dict]) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        system_text = system if isinstance(system, str) else ""
        if system_text.strip():
            messages.append({"role": "system", "content": system_text})
        for position, raw_message in enumerate(input or []):
            mapping = _to_mapping(raw_message)
            if mapping is None:
                raise ProviderError(f"input 消息格式无效（第 {position + 1} 条）", code="bad_request")
            messages.append(_translate_message(mapping, position))
        if not messages:
            raise ProviderError("模型请求缺少 system 或 input 消息", code="bad_request")
        return messages

    def _build_request(self, messages: list[dict[str, Any]], tools: list[dict]) -> dict[str, Any]:
        request: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
        }
        formatted_tools = _format_tools(tools)
        if formatted_tools:
            # Native function calling: DeepSeek picks tools; the final decision
            # arrives in a later turn after the orchestrator runs them.
            request["tools"] = formatted_tools
            request["tool_choice"] = "auto"
        else:
            # Final decision turn: force a JSON object; no tools may be offered.
            request["response_format"] = {"type": "json_object"}
        return request

    # -- response parsing ---------------------------------------------------

    def _parse_completion(self, completion: Any) -> ModelResponse:
        choices = _lookup(completion, "choices")
        if not choices:
            raise ProviderError("模型响应缺少 choices", code="invalid_response")
        message = _lookup(choices[0], "message")
        if message is None:
            raise ProviderError("模型响应缺少 message", code="invalid_response")

        native_calls = _lookup(message, "tool_calls")
        if native_calls:
            return self._parse_tool_turn(native_calls)
        return self._parse_final_message(message)

    def _parse_tool_turn(self, raw_calls: Sequence[Any]) -> ModelResponse:
        calls: list[ToolCall] = []
        for raw_call in raw_calls:
            call = _to_mapping(raw_call)
            if call is None:
                raise ProviderError("模型工具调用格式无效", code="invalid_response")
            function = _to_mapping(call.get("function"))
            if function is not None:
                name = function.get("name")
                raw_arguments = function.get("arguments")
            else:
                name = call.get("name")
                raw_arguments = call.get("arguments")
            if not isinstance(name, str) or not name.strip():
                raise ProviderError("模型工具调用缺少 function.name", code="invalid_response")
            call_id = call.get("id")
            calls.append(
                ToolCall(
                    id=str(call_id) if call_id is not None else None,
                    name=name.strip(),
                    arguments=_parse_arguments(raw_arguments),
                )
            )
        if not calls:
            raise ProviderError("模型工具调用列表为空", code="invalid_response")
        return ModelResponse(
            tool_calls=calls,
            decision=None,
            confidence=0.0,
            event_id="",
            reason="",
        )

    def _parse_final_message(self, message: Any) -> ModelResponse:
        content = _lookup(message, "content")
        if content is None:
            if _lookup(message, "refusal"):
                raise ProviderError("模型拒绝回答（refusal）", code="invalid_response")
            raise ProviderError("模型响应缺少 content", code="invalid_response")
        text = _message_content(content)
        if not text.strip():
            raise ProviderError("模型响应 content 为空", code="invalid_response")

        payload = _extract_json_object(text)
        if payload is None:
            raise ProviderError("模型响应不是合法 JSON 对象", code="invalid_response")
        decision = payload.get("decision")
        if decision is None or (isinstance(decision, str) and not decision.strip()):
            raise ProviderError("模型响应 JSON 缺少 decision 字段", code="invalid_response")

        try:
            response = ModelResponse.model_validate(payload)
        except ValidationError as error:
            raise ProviderError(
                f"模型响应未通过结构校验（{_validation_detail(error)}）",
                code="invalid_response",
            ) from error
        if response.decision is None:
            raise ProviderError("模型响应 JSON 缺少 decision 字段", code="invalid_response")
        return response


class DeepSeekProvider(ChatCompletionsProvider):
    provider_label = "DeepSeek"

    def _build_request(self, messages, tools):
        request = super()._build_request(messages, tools)
        request["max_tokens"] = self.config.max_output_tokens
        request["extra_body"] = {"thinking": {"type": "disabled"}}
        return request


class OpenAIProvider(ChatCompletionsProvider):
    provider_label = "OpenAI"

    def _build_request(self, messages, tools):
        for message in messages:
            if message["role"] == "tool":
                message.pop("name", None)
        request = super()._build_request(messages, tools)
        request["max_completion_tokens"] = self.config.max_output_tokens
        if self.config.model == "gpt-5-mini" or self.config.model.startswith("gpt-5-mini-"):
            request["reasoning_effort"] = "minimal"
        return request


def build_provider(config: AIConfig) -> ModelProvider | None:
    """Return the selected live adapter when it is configured."""
    if not (config.live and config.configured):
        return None
    adapter = {"deepseek": DeepSeekProvider, "openai": OpenAIProvider}.get(config.provider)
    return adapter(config) if adapter else None


def verify_connection(config: AIConfig) -> None:
    adapter = {"deepseek": DeepSeekProvider, "openai": OpenAIProvider}[config.provider]
    probe_config = replace(config, max_output_tokens=128, timeout_seconds=min(config.timeout_seconds, 12))
    adapter(probe_config).verify_connection()
