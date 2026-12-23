"""Tests for the DeepSeek provider adapter.

Offline tests inject a fake OpenAI-compatible client; one real test at the end
calls DeepSeek with the project's ``.env`` configuration (skipped when live
mode is not configured).  No API key is ever printed by these tests.
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from typing import Any

import openai
from openai.types.chat import ChatCompletion, ChatCompletionMessage
from openai.types.chat.chat_completion import Choice
from openai.types.chat.chat_completion_message_tool_call import ChatCompletionMessageToolCall, Function

try:  # openai 3.74+ talks HTTP through ``httpx2``; older releases use ``httpx``.
    import httpx2 as _httpx
except ImportError:  # pragma: no cover - compatibility with other openai builds
    import httpx as _httpx  # type: ignore[no-redef]

from backend.ai.config import AIConfig, get_config, load_config
from backend.ai.providers import DeepSeekProvider, ModelProvider, OpenAIProvider, ProviderError, build_provider

SECRET_KEY = "sk-secret-provider-test-key-do-not-leak"
BASE_URL = "https://api.deepseek.com"
TOOL_NAME = "read_city_supply"
SYSTEM_PROMPT = "你是 FAS 安全分析协调器，只输出 JSON。"
USER_CONTENT = '{"event_id": "evt-1", "tearing_signal": 0.42, "shortfall_mw": 0.0}'
FINAL_PAYLOAD: dict[str, Any] = {
    "decision": "warn",
    "confidence": 0.72,
    "event_id": "evt-1",
    "reason": "撕裂模信号持续上升，建议先预警",
    "handoff": "safety",
}
TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": TOOL_NAME,
            "description": "读取并网点、城市需求和缺口",
            "parameters": {
                "type": "object",
                "properties": {"run_id": {"type": "string"}},
                "required": ["run_id"],
            },
        },
    }
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_config(**overrides: Any) -> AIConfig:
    values: dict[str, Any] = {
        "requested_mode": "live",
        "mode": "live",
        "provider": "deepseek",
        "model": "deepseek-flash",
        "api_key": SECRET_KEY,
        "base_url": BASE_URL,
        "timeout_seconds": 5.0,
        "max_output_tokens": 800,
    }
    values.update(overrides)
    return AIConfig(**values)


class FakeCompletions:
    """Records ``chat.completions.create`` calls and replays one fake result."""

    def __init__(self, *, result: Any = None, error: BaseException | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._result = result
        self._error = error

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        return self._result


class FakeClient:
    def __init__(self, *, result: Any = None, error: BaseException | None = None) -> None:
        self.completions = FakeCompletions(result=result, error=error)
        self.chat = SimpleNamespace(completions=self.completions)


def make_tool_call(
    call_id: str = "call_1",
    name: str = TOOL_NAME,
    arguments: str = '{"run_id": "run-1"}',
) -> SimpleNamespace:
    return SimpleNamespace(
        id=call_id,
        type="function",
        function=SimpleNamespace(name=name, arguments=arguments),
    )


def make_completion(
    *,
    content: Any = None,
    tool_calls: list[Any] | None = None,
    refusal: Any = None,
    finish_reason: str = "stop",
) -> SimpleNamespace:
    message = SimpleNamespace(
        role="assistant",
        content=content,
        tool_calls=tool_calls,
        refusal=refusal,
    )
    choice = SimpleNamespace(index=0, message=message, finish_reason=finish_reason)
    return SimpleNamespace(
        id="chatcmpl-test",
        object="chat.completion",
        model="deepseek-flash",
        choices=[choice],
    )


def make_provider(
    *,
    config: AIConfig | None = None,
    result: Any = None,
    error: BaseException | None = None,
) -> tuple[DeepSeekProvider, FakeClient]:
    client = FakeClient(result=result, error=error)
    return DeepSeekProvider(config or make_config(), client=client), client


def http_request() -> Any:
    """Build a request carrying a dummy credential so leak checks are meaningful."""

    return _httpx.Request(
        "POST",
        "https://api.deepseek.com/chat/completions",
        headers={"Authorization": f"Bearer {SECRET_KEY}", "X-Api-Key": SECRET_KEY},
    )


def http_response(status: int) -> Any:
    return _httpx.Response(status, request=http_request(), headers={"x-request-id": "req-test"})


def status_error(error_cls: type[Exception], status: int, message: str) -> Exception:
    return error_cls(message, response=http_response(status), body={"error": {"message": message}})


# ---------------------------------------------------------------------------
# build_provider
# ---------------------------------------------------------------------------


class BuildProviderTest(unittest.TestCase):
    def test_default_mock_config_returns_none(self) -> None:
        config = AIConfig()
        self.assertFalse(config.live)
        self.assertFalse(config.configured)
        self.assertIsNone(build_provider(config))

    def test_mock_config_with_key_returns_none(self) -> None:
        config = AIConfig(requested_mode="mock", mode="mock", api_key=SECRET_KEY)
        self.assertFalse(config.live)
        self.assertIsNone(build_provider(config))

    def test_live_config_without_key_returns_none(self) -> None:
        config = AIConfig(requested_mode="live", mode="live", api_key="")
        self.assertTrue(config.live)
        self.assertFalse(config.configured)
        self.assertIsNone(build_provider(config))

    def test_live_request_without_key_falls_back_to_mock(self) -> None:
        config = load_config(
            env={
                "FAS_AI_MODE": "live",
                "FAS_AI_PROVIDER": "deepseek",
                "FAS_AI_MODEL": "deepseek-flash",
                "FAS_AI_API_KEY": "",
                "DEEPSEEK_API_KEY": "",
                "FAS_AI_ENV_FILE": "",
            }
        )
        self.assertEqual(config.requested_mode, "live")
        self.assertEqual(config.mode, "mock")
        self.assertFalse(config.live)
        self.assertFalse(config.configured)
        self.assertIsNotNone(config.fallback_reason)
        self.assertIsNone(build_provider(config))

    def test_live_configured_config_returns_deepseek_provider(self) -> None:
        config = make_config()
        provider = build_provider(config)
        self.assertIsInstance(provider, DeepSeekProvider)
        self.assertIsInstance(provider, ModelProvider)
        self.assertIs(provider.config, config)
        client = provider._client
        self.assertEqual(type(client).__name__, "OpenAI")
        self.assertEqual(client.max_retries, 1)
        self.assertEqual(client.base_url, BASE_URL)
        self.assertEqual(client.timeout, config.timeout_seconds)

    def test_live_config_from_env_returns_provider(self) -> None:
        config = load_config(
            env={
                "FAS_AI_MODE": "live",
                "FAS_AI_PROVIDER": "deepseek",
                "FAS_AI_MODEL": "deepseek-flash",
                "FAS_AI_API_KEY": SECRET_KEY,
                "FAS_AI_ENV_FILE": "",
            }
        )
        self.assertTrue(config.live)
        self.assertTrue(config.configured)
        provider = build_provider(config)
        self.assertIsInstance(provider, DeepSeekProvider)
        self.assertEqual(provider.config.model, "deepseek-flash")

    def test_openai_provider_uses_official_endpoint(self) -> None:
        config = load_config({
            "FAS_AI_ENV_FILE": "", "FAS_AI_MODE": "live", "FAS_AI_PROVIDER": "openai",
            "FAS_AI_OPENAI_API_KEY": SECRET_KEY, "FAS_AI_OPENAI_BASE_URL": "https://api.openai.com/v1",
        })
        provider = build_provider(config)
        self.assertIsInstance(provider, OpenAIProvider)
        self.assertEqual(str(provider._client.base_url), "https://api.openai.com/v1/")

    def test_openai_uses_native_tool_calls_and_json_decisions(self) -> None:
        config = make_config(provider="openai", model="gpt-5-mini")
        client = FakeClient(result=make_completion(tool_calls=[make_tool_call()]))
        provider = OpenAIProvider(config, client=client)
        messages = [{"role": "user", "content": USER_CONTENT}]
        tool_turn = provider.respond(system=SYSTEM_PROMPT, input=messages, tools=TOOLS)
        self.assertEqual(tool_turn.tool_calls[0].id, "call_1")
        request = client.completions.calls[0]
        self.assertEqual(request["max_completion_tokens"], config.max_output_tokens)
        self.assertEqual(request["reasoning_effort"], "minimal")
        self.assertNotIn("extra_body", request)
        self.assertNotIn("max_tokens", request)

        client.completions._result = make_completion(content=json.dumps(FINAL_PAYLOAD))
        messages.extend([
            {"role": "assistant", "tool_calls": [tool_turn.tool_calls[0].model_dump()]},
            {"role": "tool", "tool_call_id": "call_1", "name": TOOL_NAME, "content": "{}"},
        ])
        result = provider.respond(system=SYSTEM_PROMPT, input=messages, tools=[])
        self.assertEqual(result.decision, "warn")
        request = client.completions.calls[1]
        self.assertEqual(request["response_format"], {"type": "json_object"})
        self.assertEqual(request["messages"][-1], {"role": "tool", "tool_call_id": "call_1", "content": "{}"})

    def test_direct_construction_without_key_raises_auth_error(self) -> None:
        with self.assertRaises(ProviderError) as caught:
            DeepSeekProvider(AIConfig())
        self.assertEqual(caught.exception.code, "auth")
        self.assertFalse(caught.exception.retryable)
        self.assertNotIn(SECRET_KEY, str(caught.exception))

    def test_injected_client_allows_offline_construction(self) -> None:
        completion = make_completion(content=json.dumps(FINAL_PAYLOAD, ensure_ascii=False))
        provider = DeepSeekProvider(AIConfig(), client=FakeClient(result=completion))
        response = provider.respond(
            system=SYSTEM_PROMPT,
            input=[{"role": "user", "content": USER_CONTENT}],
            tools=[],
        )
        self.assertEqual(response.decision, "warn")


# ---------------------------------------------------------------------------
# Request translation
# ---------------------------------------------------------------------------


class DeepSeekProviderRequestTest(unittest.TestCase):
    def test_final_turn_payload_without_tools(self) -> None:
        completion = make_completion(content=json.dumps(FINAL_PAYLOAD, ensure_ascii=False))
        provider, client = make_provider(result=completion)

        response = provider.respond(
            system=SYSTEM_PROMPT,
            input=[{"role": "user", "content": USER_CONTENT}],
            tools=[],
        )

        self.assertEqual(response.decision, "warn")
        self.assertEqual(len(client.completions.calls), 1)
        kwargs = client.completions.calls[0]
        self.assertEqual(kwargs["model"], "deepseek-flash")
        self.assertEqual(kwargs["max_tokens"], 800)
        self.assertEqual(kwargs["extra_body"], {"thinking": {"type": "disabled"}})
        self.assertEqual(
            kwargs["messages"],
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": USER_CONTENT},
            ],
        )
        self.assertEqual(kwargs["response_format"], {"type": "json_object"})
        self.assertNotIn("tools", kwargs)
        self.assertNotIn("tool_choice", kwargs)

    def test_tools_are_formatted_and_disable_response_format(self) -> None:
        completion = make_completion(content=json.dumps(FINAL_PAYLOAD, ensure_ascii=False))
        provider, client = make_provider(result=completion)

        provider.respond(
            system=SYSTEM_PROMPT,
            input=[{"role": "user", "content": USER_CONTENT}],
            tools=TOOLS,
        )

        kwargs = client.completions.calls[0]
        self.assertEqual(kwargs["tools"], TOOLS)
        self.assertEqual(kwargs["tool_choice"], "auto")
        self.assertNotIn("response_format", kwargs)
        self.assertEqual(kwargs["extra_body"], {"thinking": {"type": "disabled"}})

    def test_flat_tool_definitions_are_accepted(self) -> None:
        flat_tools = [
            {
                "name": "read_all_telemetry",
                "description": "读取全部装置遥测",
                "schema": {"type": "object", "properties": {"run_id": {"type": "string"}}},
            }
        ]
        completion = make_completion(content=json.dumps(FINAL_PAYLOAD, ensure_ascii=False))
        provider, client = make_provider(result=completion)

        provider.respond(
            system=SYSTEM_PROMPT,
            input=[{"role": "user", "content": USER_CONTENT}],
            tools=flat_tools,
        )

        kwargs = client.completions.calls[0]
        self.assertEqual(
            kwargs["tools"],
            [
                {
                    "type": "function",
                    "function": {
                        "name": "read_all_telemetry",
                        "description": "读取全部装置遥测",
                        "parameters": {"type": "object", "properties": {"run_id": {"type": "string"}}},
                    },
                }
            ],
        )
        self.assertEqual(kwargs["tool_choice"], "auto")
        self.assertNotIn("response_format", kwargs)

    def test_tool_definition_without_name_raises_bad_request(self) -> None:
        completion = make_completion(content=json.dumps(FINAL_PAYLOAD, ensure_ascii=False))
        provider, client = make_provider(result=completion)

        with self.assertRaises(ProviderError) as caught:
            provider.respond(
                system=SYSTEM_PROMPT,
                input=[{"role": "user", "content": USER_CONTENT}],
                tools=[{"description": "缺少 name", "parameters": {"type": "object"}}],
            )

        self.assertEqual(caught.exception.code, "bad_request")
        self.assertEqual(client.completions.calls, [])

    def test_tool_history_is_translated_to_chat_completions_messages(self) -> None:
        history = [
            {"role": "user", "content": USER_CONTENT},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "call_1", "name": TOOL_NAME, "arguments": {"run_id": "run-7"}},
                    {"id": "call_2", "name": "read_all_telemetry", "arguments": '{"run_id": "run-8"}'},
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_1",
                "name": TOOL_NAME,
                "content": '{"shortfall_mw": 0.0}',
            },
            {
                "role": "tool",
                "tool_call_id": "call_2",
                "name": "read_all_telemetry",
                "content": '{"shortfall_mw": 1.2}',
            },
            {"role": "assistant", "content": "缺口 1.2 MW", "tool_calls": []},
            {"role": "user", "content": "请给出最终决策"},
        ]
        completion = make_completion(content=json.dumps(FINAL_PAYLOAD, ensure_ascii=False))
        provider, client = make_provider(result=completion)

        provider.respond(system=SYSTEM_PROMPT, input=history, tools=TOOLS)

        messages = client.completions.calls[0]["messages"]
        self.assertEqual(messages[0], {"role": "system", "content": SYSTEM_PROMPT})
        self.assertEqual(messages[1], {"role": "user", "content": USER_CONTENT})

        assistant = messages[2]
        self.assertEqual(assistant["role"], "assistant")
        self.assertEqual(assistant["content"], "")
        self.assertEqual(len(assistant["tool_calls"]), 2)
        for call in assistant["tool_calls"]:
            self.assertEqual(call["type"], "function")
            self.assertIsInstance(call["function"]["arguments"], str)
        self.assertEqual(assistant["tool_calls"][0]["id"], "call_1")
        self.assertEqual(assistant["tool_calls"][0]["function"]["name"], TOOL_NAME)
        self.assertEqual(
            json.loads(assistant["tool_calls"][0]["function"]["arguments"]),
            {"run_id": "run-7"},
        )
        self.assertEqual(
            json.loads(assistant["tool_calls"][1]["function"]["arguments"]),
            {"run_id": "run-8"},
        )

        self.assertEqual(
            messages[3],
            {
                "role": "tool",
                "tool_call_id": "call_1",
                "name": TOOL_NAME,
                "content": '{"shortfall_mw": 0.0}',
            },
        )
        self.assertEqual(messages[4]["tool_call_id"], "call_2")
        self.assertEqual(messages[4]["name"], "read_all_telemetry")

        self.assertEqual(messages[5], {"role": "assistant", "content": "缺口 1.2 MW"})
        self.assertNotIn("tool_calls", messages[5])
        self.assertEqual(messages[6], {"role": "user", "content": "请给出最终决策"})

    def test_tool_history_arguments_without_id_get_a_placeholder_id(self) -> None:
        history = [
            {"role": "user", "content": USER_CONTENT},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"name": TOOL_NAME, "arguments": {"run_id": "run-1"}}],
            },
            {"role": "tool", "tool_call_id": "call_0_0", "name": TOOL_NAME, "content": "{}"},
        ]
        completion = make_completion(content=json.dumps(FINAL_PAYLOAD, ensure_ascii=False))
        provider, client = make_provider(result=completion)

        provider.respond(system=SYSTEM_PROMPT, input=history, tools=TOOLS)

        assistant = client.completions.calls[0]["messages"][2]
        self.assertEqual(assistant["tool_calls"][0]["id"], "call_1_0")

    def test_blank_request_raises_bad_request(self) -> None:
        completion = make_completion(content=json.dumps(FINAL_PAYLOAD, ensure_ascii=False))
        provider, client = make_provider(result=completion)

        with self.assertRaises(ProviderError) as caught:
            provider.respond(system="   ", input=[], tools=[])

        self.assertEqual(caught.exception.code, "bad_request")
        self.assertEqual(client.completions.calls, [])


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------


class DeepSeekProviderResponseTest(unittest.TestCase):
    def test_native_tool_calls_return_a_tool_turn(self) -> None:
        completion = make_completion(
            content=None,
            tool_calls=[
                make_tool_call("call_1", TOOL_NAME, '{"run_id": "run-42", "city": "chengdu"}'),
                make_tool_call("call_2", "read_all_telemetry", ""),
                make_tool_call("call_3", "read_device_telemetry", "not-json"),
            ],
        )
        provider, client = make_provider(result=completion)

        response = provider.respond(
            system=SYSTEM_PROMPT,
            input=[{"role": "user", "content": USER_CONTENT}],
            tools=TOOLS,
        )

        self.assertIsNone(response.decision)
        self.assertTrue(response.is_tool_turn)
        self.assertEqual(response.confidence, 0.0)
        self.assertEqual(response.event_id, "")
        self.assertEqual(response.reason, "")
        self.assertEqual(len(response.tool_calls), 3)

        first, second, third = response.tool_calls
        self.assertEqual(first.id, "call_1")
        self.assertEqual(first.name, TOOL_NAME)
        self.assertEqual(first.arguments, {"run_id": "run-42", "city": "chengdu"})
        self.assertEqual(second.id, "call_2")
        self.assertEqual(second.name, "read_all_telemetry")
        self.assertEqual(second.arguments, {})
        self.assertEqual(third.id, "call_3")
        self.assertEqual(third.arguments, {"_raw": "not-json"})

        kwargs = client.completions.calls[0]
        self.assertEqual(kwargs["tools"], TOOLS)
        self.assertEqual(kwargs["tool_choice"], "auto")
        self.assertNotIn("response_format", kwargs)

    def test_tool_calls_take_precedence_over_json_content(self) -> None:
        completion = make_completion(
            content=json.dumps(FINAL_PAYLOAD, ensure_ascii=False),
            tool_calls=[make_tool_call()],
        )
        provider, _client = make_provider(result=completion)

        response = provider.respond(
            system=SYSTEM_PROMPT,
            input=[{"role": "user", "content": USER_CONTENT}],
            tools=TOOLS,
        )

        self.assertIsNone(response.decision)
        self.assertTrue(response.is_tool_turn)
        self.assertEqual(len(response.tool_calls), 1)

    def test_native_tool_call_without_name_raises_invalid_response(self) -> None:
        completion = make_completion(
            tool_calls=[make_tool_call("call_1", "", '{"run_id": "run-1"}')],
        )
        provider, _client = make_provider(result=completion)

        with self.assertRaises(ProviderError) as caught:
            provider.respond(
                system=SYSTEM_PROMPT,
                input=[{"role": "user", "content": USER_CONTENT}],
                tools=TOOLS,
            )

        self.assertEqual(caught.exception.code, "invalid_response")

    def test_empty_tool_calls_fall_back_to_json_content(self) -> None:
        completion = make_completion(
            content=json.dumps(FINAL_PAYLOAD, ensure_ascii=False),
            tool_calls=[],
        )
        provider, _client = make_provider(result=completion)

        response = provider.respond(
            system=SYSTEM_PROMPT,
            input=[{"role": "user", "content": USER_CONTENT}],
            tools=TOOLS,
        )

        self.assertEqual(response.decision, "warn")
        self.assertEqual(response.tool_calls, [])

    def test_dict_completion_payload_is_accepted(self) -> None:
        # Fake clients in other test suites may return plain dicts instead of
        # SDK objects; the parser treats mappings and attributes alike.
        completion = {
            "id": "chatcmpl-dict",
            "object": "chat.completion",
            "model": "deepseek-flash",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_dict",
                                "type": "function",
                                "function": {
                                    "name": TOOL_NAME,
                                    "arguments": '{"run_id": "run-dict"}',
                                },
                            }
                        ],
                    },
                }
            ],
        }
        provider, _client = make_provider(result=completion)

        response = provider.respond(
            system=SYSTEM_PROMPT,
            input=[{"role": "user", "content": USER_CONTENT}],
            tools=TOOLS,
        )

        self.assertTrue(response.is_tool_turn)
        self.assertEqual(len(response.tool_calls), 1)
        call = response.tool_calls[0]
        self.assertEqual(call.id, "call_dict")
        self.assertEqual(call.name, TOOL_NAME)
        self.assertEqual(call.arguments, {"run_id": "run-dict"})

    def test_dict_final_completion_is_validated(self) -> None:
        completion = {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(FINAL_PAYLOAD, ensure_ascii=False),
                    }
                }
            ]
        }
        provider, _client = make_provider(result=completion)

        response = provider.respond(
            system=SYSTEM_PROMPT,
            input=[{"role": "user", "content": USER_CONTENT}],
            tools=[],
        )

        self.assertEqual(response.decision, "warn")
        self.assertEqual(response.event_id, "evt-1")

    def test_real_openai_sdk_completion_objects_are_parsed(self) -> None:
        sdk_tool_call = ChatCompletionMessageToolCall(
            id="call_sdk_1",
            type="function",
            function=Function(name=TOOL_NAME, arguments='{"run_id": "run-sdk"}'),
        )
        completion = ChatCompletion(
            id="chatcmpl-sdk",
            choices=[
                Choice(
                    index=0,
                    finish_reason="tool_calls",
                    message=ChatCompletionMessage(
                        role="assistant",
                        content=None,
                        tool_calls=[sdk_tool_call],
                    ),
                )
            ],
            created=0,
            model="deepseek-flash",
            object="chat.completion",
        )
        provider, _client = make_provider(result=completion)

        response = provider.respond(
            system=SYSTEM_PROMPT,
            input=[{"role": "user", "content": USER_CONTENT}],
            tools=TOOLS,
        )

        self.assertTrue(response.is_tool_turn)
        self.assertEqual(len(response.tool_calls), 1)
        call = response.tool_calls[0]
        self.assertEqual(call.id, "call_sdk_1")
        self.assertEqual(call.name, TOOL_NAME)
        self.assertEqual(call.arguments, {"run_id": "run-sdk"})

    def test_plain_json_final_response(self) -> None:
        completion = make_completion(content=json.dumps(FINAL_PAYLOAD, ensure_ascii=False))
        provider, _client = make_provider(result=completion)

        response = provider.respond(
            system=SYSTEM_PROMPT,
            input=[{"role": "user", "content": USER_CONTENT}],
            tools=[],
        )

        self.assertEqual(response.decision, "warn")
        self.assertEqual(response.confidence, 0.72)
        self.assertEqual(response.event_id, "evt-1")
        self.assertEqual(response.reason, FINAL_PAYLOAD["reason"])
        self.assertEqual(response.handoff, "safety")
        self.assertEqual(response.tool_calls, [])
        self.assertFalse(response.is_tool_turn)

    def test_markdown_fenced_json_is_parsed(self) -> None:
        fenced = (
            "分析完成，结果如下：\n"
            "```json\n"
            + json.dumps(FINAL_PAYLOAD, ensure_ascii=False, indent=2)
            + "\n```\n"
            "请策略层按规则处理。"
        )
        completion = make_completion(content=fenced)
        provider, _client = make_provider(result=completion)

        response = provider.respond(
            system=SYSTEM_PROMPT,
            input=[{"role": "user", "content": USER_CONTENT}],
            tools=[],
        )

        self.assertEqual(response.decision, "warn")
        self.assertEqual(response.confidence, 0.72)
        self.assertEqual(response.event_id, "evt-1")
        self.assertEqual(response.reason, FINAL_PAYLOAD["reason"])

    def test_json_with_surrounding_prose_is_extracted(self) -> None:
        payload = {"decision": "observe", "confidence": "0.91", "event_id": "evt-2", "reason": "信号平稳"}
        content = "最终结论：" + json.dumps(payload, ensure_ascii=False) + " 以上。"
        completion = make_completion(content=content)
        provider, _client = make_provider(result=completion)

        response = provider.respond(
            system=SYSTEM_PROMPT,
            input=[{"role": "user", "content": USER_CONTENT}],
            tools=[],
        )

        self.assertEqual(response.decision, "observe")
        self.assertEqual(response.confidence, 0.91)
        self.assertEqual(response.event_id, "evt-2")
        self.assertEqual(response.handoff, "safety")

    def test_json_prose_with_decoy_braces_is_extracted(self) -> None:
        payload = {"decision": "protect", "confidence": 0.88, "event_id": "evt-3", "reason": "触发保护"}
        content = "示意 {不是 JSON} 之后是最终结果 " + json.dumps(payload, ensure_ascii=False)
        completion = make_completion(content=content)
        provider, _client = make_provider(result=completion)

        response = provider.respond(
            system=SYSTEM_PROMPT,
            input=[{"role": "user", "content": USER_CONTENT}],
            tools=[],
        )

        self.assertEqual(response.decision, "protect")
        self.assertEqual(response.confidence, 0.88)

    def test_final_json_may_contain_tool_calls_array(self) -> None:
        payload = {
            "decision": "warn",
            "confidence": 0.7,
            "event_id": "evt-9",
            "reason": "先读取城市供电再决定",
            "handoff": "electrical",
            "tool_calls": [
                {"id": "call_9", "name": TOOL_NAME, "arguments": {"run_id": "run-9"}},
            ],
        }
        completion = make_completion(content=json.dumps(payload, ensure_ascii=False))
        provider, _client = make_provider(result=completion)

        response = provider.respond(
            system=SYSTEM_PROMPT,
            input=[{"role": "user", "content": USER_CONTENT}],
            tools=[],
        )

        self.assertEqual(response.decision, "warn")
        self.assertFalse(response.is_tool_turn)
        self.assertEqual(len(response.tool_calls), 1)
        self.assertEqual(response.tool_calls[0].id, "call_9")
        self.assertEqual(response.tool_calls[0].name, TOOL_NAME)
        self.assertEqual(response.tool_calls[0].arguments, {"run_id": "run-9"})
        self.assertEqual(response.handoff, "electrical")

    def test_invalid_json_raises_invalid_response(self) -> None:
        provider, _client = make_provider(result=make_completion(content="这不是 JSON，只是说明文字。"))

        with self.assertRaises(ProviderError) as caught:
            provider.respond(
                system=SYSTEM_PROMPT,
                input=[{"role": "user", "content": USER_CONTENT}],
                tools=[],
            )

        self.assertEqual(caught.exception.code, "invalid_response")
        self.assertFalse(caught.exception.retryable)
        self.assertIn("不是合法 JSON", str(caught.exception))

    def test_invalid_and_incomplete_responses_raise_invalid_response(self) -> None:
        prose_tool_calls = {
            "confidence": 0.9,
            "event_id": "evt-1",
            "tool_calls": [{"id": "call_1", "name": TOOL_NAME, "arguments": {}}],
        }
        cases: list[tuple[str, Any, str]] = [
            ("json_array", make_completion(content="[1, 2, 3]"), "不是合法 JSON"),
            ("empty_object", make_completion(content="{}"), "缺少 decision"),
            ("null_decision", make_completion(content='{"decision": null, "confidence": 0.9}'), "缺少 decision"),
            ("empty_decision", make_completion(content='{"decision": "", "confidence": 0.9}'), "缺少 decision"),
            (
                "missing_decision_with_tool_calls",
                make_completion(content=json.dumps(prose_tool_calls)),
                "缺少 decision",
            ),
            (
                "unknown_decision",
                make_completion(content='{"decision": "launch", "confidence": 0.9}'),
                "结构校验",
            ),
            (
                "confidence_out_of_range",
                make_completion(content='{"decision": "observe", "confidence": 2.5}'),
                "结构校验",
            ),
            (
                "confidence_not_numeric",
                make_completion(content='{"decision": "observe", "confidence": "高"}'),
                "结构校验",
            ),
            ("empty_content", make_completion(content="   "), "content 为空"),
            ("missing_content", make_completion(content=None), "缺少 content"),
            ("empty_choices", SimpleNamespace(choices=[]), "缺少 choices"),
            ("missing_message", SimpleNamespace(choices=[SimpleNamespace()]), "缺少 message"),
        ]
        for label, completion, fragment in cases:
            with self.subTest(case=label):
                provider, _client = make_provider(result=completion)
                with self.assertRaises(ProviderError) as caught:
                    provider.respond(
                        system=SYSTEM_PROMPT,
                        input=[{"role": "user", "content": USER_CONTENT}],
                        tools=[],
                    )
                self.assertEqual(caught.exception.code, "invalid_response")
                self.assertFalse(caught.exception.retryable)
                self.assertIn(fragment, str(caught.exception))

    def test_refusal_without_content_raises_invalid_response(self) -> None:
        completion = make_completion(content=None, refusal="I cannot help with that.")
        provider, _client = make_provider(result=completion)

        with self.assertRaises(ProviderError) as caught:
            provider.respond(
                system=SYSTEM_PROMPT,
                input=[{"role": "user", "content": USER_CONTENT}],
                tools=[],
            )

        self.assertEqual(caught.exception.code, "invalid_response")
        self.assertIn("拒绝回答", str(caught.exception))


# ---------------------------------------------------------------------------
# Error mapping and safety
# ---------------------------------------------------------------------------


class DeepSeekProviderErrorTest(unittest.TestCase):
    def test_sdk_errors_are_classified_without_leaking_details(self) -> None:
        cases: list[tuple[str, BaseException, str, bool, str, int | None]] = [
            (
                "timeout",
                openai.APITimeoutError(request=http_request()),
                "timeout",
                True,
                "APITimeoutError",
                None,
            ),
            (
                "rate_limit",
                status_error(openai.RateLimitError, 429, f"Rate limit reached for key {SECRET_KEY}"),
                "rate_limit",
                True,
                "RateLimitError",
                429,
            ),
            (
                "auth",
                status_error(openai.AuthenticationError, 401, f"Incorrect API key provided: {SECRET_KEY}"),
                "auth",
                False,
                "AuthenticationError",
                401,
            ),
            (
                "permission",
                status_error(openai.PermissionDeniedError, 403, f"Forbidden key {SECRET_KEY}"),
                "auth",
                False,
                "PermissionDeniedError",
                403,
            ),
            (
                "connection",
                openai.APIConnectionError(request=http_request()),
                "connection",
                True,
                "APIConnectionError",
                None,
            ),
            (
                "bad_request",
                status_error(openai.BadRequestError, 400, f"Invalid request with key {SECRET_KEY}"),
                "bad_request",
                False,
                "BadRequestError",
                400,
            ),
            (
                "server_error",
                status_error(openai.InternalServerError, 500, f"Upstream failed for {SECRET_KEY}"),
                "provider_error",
                True,
                "InternalServerError",
                500,
            ),
            (
                "sdk_error",
                openai.OpenAIError(f"SDK failure for {SECRET_KEY}"),
                "provider_error",
                False,
                "OpenAIError",
                None,
            ),
            (
                "unexpected_error",
                RuntimeError(f"boom {SECRET_KEY}"),
                "provider_error",
                False,
                "RuntimeError",
                None,
            ),
        ]

        for label, error, expected_code, expected_retryable, class_name, status in cases:
            with self.subTest(case=label):
                provider, client = make_provider(error=error)
                with self.assertRaises(ProviderError) as caught:
                    provider.respond(
                        system=SYSTEM_PROMPT,
                        input=[{"role": "user", "content": USER_CONTENT}],
                        tools=[],
                    )

                raised = caught.exception
                self.assertEqual(raised.code, expected_code)
                self.assertEqual(raised.retryable, expected_retryable)
                self.assertIn(class_name, str(raised))
                if status is not None:
                    self.assertIn(f"status={status}", str(raised))
                # No credential, header or raw provider body text leaks out.
                text = str(raised)
                self.assertNotIn(SECRET_KEY, text)
                self.assertNotIn("Bearer", text)
                self.assertNotIn("Authorization", text)
                self.assertNotIn("X-Api-Key", text)
                self.assertIsNone(raised.__cause__)
                # The provider does not retry a whole turn; exactly one SDK call.
                self.assertEqual(len(client.completions.calls), 1)

    def test_auth_error_message_is_short_and_contains_only_class_and_status(self) -> None:
        error = status_error(
            openai.AuthenticationError,
            401,
            f"Incorrect API key provided: {SECRET_KEY}. Please check your key.",
        )
        provider, _client = make_provider(error=error)

        with self.assertRaises(ProviderError) as caught:
            provider.respond(
                system=SYSTEM_PROMPT,
                input=[{"role": "user", "content": USER_CONTENT}],
                tools=[],
            )

        raised = caught.exception
        self.assertEqual(raised.code, "auth")
        self.assertEqual(str(raised), "DeepSeek 鉴权失败（AuthenticationError，status=401）")
        self.assertNotIn("Incorrect API key", str(raised))
        self.assertNotIn("Please check", str(raised))


# ---------------------------------------------------------------------------
# Real DeepSeek call (skipped when live mode is not configured)
# ---------------------------------------------------------------------------


class RealDeepSeekTest(unittest.TestCase):
    """One real call against the project's configured DeepSeek model."""

    def test_live_deepseek_returns_a_decision(self) -> None:
        config = get_config()
        if not (config.live and config.configured):
            self.skipTest(
                "未配置 live DeepSeek（FAS_AI_MODE!=live 或缺少 FAS_AI_API_KEY），跳过真实调用"
            )

        provider = build_provider(config)
        self.assertIsInstance(provider, DeepSeekProvider)
        assert provider is not None

        system_prompt = (
            "你是 Fusion Automation System 的安全分析协调器。"
            "根据用户提供的遥测快照判断撕裂模风险，只输出一个 JSON 对象，不要输出 markdown 或额外文字。"
            'JSON 字段：decision 取值 "observe" | "warn" | "protect"；confidence 为 0 到 1 的数字；'
            'event_id 为快照中的事件编号；reason 为不超过 60 字的中文说明；'
            'handoff 取值 "plasma" | "magnet" | "thermal" | "electrical" | "safety" | "human"。'
        )
        snapshot = {
            "event_id": "evt-provider-live-check",
            "target_device_id": "tokamak-01",
            "sampled_at": "2026-12-21T10:00:00Z",
            "devices": [
                {
                    "device_id": "tokamak-01",
                    "phase": "plasma",
                    "te_kev": 12.4,
                    "ti_kev": 11.8,
                    "ne_1e19": 8.2,
                    "tearing_signal": 0.42,
                    "fusion_mw": 310.0,
                }
            ],
            "mock_tearing_signal": 0.42,
            "mock_threshold_since_seconds": 1.5,
            "protection_used": False,
            "allowed_actions": ["trigger_tearing_warning", "propose_protection"],
        }

        response = provider.respond(
            system=system_prompt,
            input=[{"role": "user", "content": json.dumps(snapshot, ensure_ascii=False)}],
            tools=[],
        )

        self.assertIn(response.decision, {"observe", "warn", "protect"})
        self.assertGreaterEqual(response.confidence, 0.0)
        self.assertLessEqual(response.confidence, 1.0)
        self.assertIsInstance(response.event_id, str)
        self.assertIsInstance(response.reason, str)
        self.assertFalse(response.is_tool_turn)
        # Safe summary for the test log; never includes credentials.
        print(
            "\n[real DeepSeek] "
            f"decision={response.decision} "
            f"confidence={response.confidence:.2f} "
            f"event_id={response.event_id!r} "
            f"handoff={response.handoff!r} "
            f"reason={response.reason[:160]!r}"
        )


if __name__ == "__main__":
    unittest.main()
