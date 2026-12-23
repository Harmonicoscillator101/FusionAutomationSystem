"""Offline unit and integration tests for the FAS AI plugin layer.

The tests cover configuration, Mock analysis, the deterministic policy layer,
the whitelisted tools, the Coordinator/sub-agent orchestrator (with an injected
fake provider), the HTTP route functions, the automatic supervisor and the
audit log.  Every test isolates the environment from the project ``.env`` and
redirects the audit log into the git-ignored ``tests/__pycache__`` directory, so
no live model call is made and no real audit file is touched.

The real DeepSeek acceptance test lives in ``tests/test_ai_e2e.py``.
"""

from __future__ import annotations

import atexit
import copy
import json
import os
import re
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from time import monotonic
from unittest.mock import patch

from fastapi import HTTPException

from backend import demo, device_agents, digital_twin
from backend.ai import mock, orchestrator, policy, routes, runtime
from backend.ai.audit import AuditLog, audit_log
from backend.ai.config import (
    AIConfig, AIConfigError, DEFAULT_BASE_URLS, DEFAULT_MODELS, DEFAULT_PROVIDER,
    get_config, load_config, read_dotenv,
)
from backend.ai.orchestrator import AnalysisBusy, build_observation, run_analysis
from backend.ai.policy import apply_decision, auto_required_decision
from backend.ai.providers import ProviderError
from backend.ai.schemas import (
    AgentRunResult, AnalyzeRequest, DeviceObservation, IncidentObservation, ModelResponse,
    Observation, TakeoverRequest,
)
from backend.ai.tools import (
    TOOL_DEFINITIONS, TOOL_NAMES, ToolContext, execute_tool, tool_definitions,
)


def _select_artifact_dir() -> Path:
    """Pick a writable home for throw-away test artifacts.

    Under the DSH sandbox the project sub-directory is read-only for child
    Python processes while the workspace root stays writable, so fall back to
    an ignored directory beside the project when ``tests/__pycache__`` cannot
    be written.  With full access the project-local directory is used.
    """

    project_local = Path(__file__).resolve().parent / "__pycache__"
    workspace_fallback = Path(__file__).resolve().parents[2] / ".fas-ai-test-artifacts"
    for candidate in (project_local, workspace_fallback):
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / f".write-probe-{uuid.uuid4().hex}"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return candidate
        except OSError:
            continue
    return workspace_fallback


ARTIFACT_DIR = _select_artifact_dir()


def _remove_empty_artifact_dir() -> None:
    try:
        ARTIFACT_DIR.rmdir()
    except OSError:
        pass


atexit.register(_remove_empty_artifact_dir)

DUMMY_KEY = "sk-test-dummy-key-never-sent-anywhere"
READ_ONLY_TOOLS = frozenset({
    "read_device_telemetry", "read_all_telemetry", "read_device_agent", "read_city_supply",
})
EXPECTED_ROLES = ["plasma", "magnet", "thermal", "electrical", "safety"]
MANAGED_ENV_EXACT = {"DEEPSEEK_API_KEY", "OPENAI_API_KEY"}


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------


def artifact_path(stem: str, suffix: str = ".jsonl") -> Path:
    """Return a unique artifact path inside the ignored tests/__pycache__ dir.

    The DSH sandbox blocks tempfile sub-directories, so tests keep throw-away
    files in the already-ignored ``__pycache__`` directory instead.
    """

    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    return ARTIFACT_DIR / f"fas-ai-{stem}-{uuid.uuid4().hex}{suffix}"


def unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def write_artifact(content: str, suffix: str = ".env") -> Path:
    path = artifact_path("env", suffix)
    path.write_text(content, encoding="utf-8")
    return path


def _is_managed_env(key: str) -> bool:
    return key.startswith("FAS_AI_") or key in MANAGED_ENV_EXACT


@contextmanager
def clean_ai_environ(**overrides: str):
    """Run with no inherited AI variables and ``FAS_AI_ENV_FILE`` disabled.

    Real environment variables always win over ``.env`` inside the config
    loader, so a developer shell exporting ``FAS_AI_MODE=live`` must not leak
    into the offline tests.  The original environment is restored on exit.
    """

    saved = {key: os.environ.pop(key) for key in list(os.environ) if _is_managed_env(key)}
    os.environ["FAS_AI_ENV_FILE"] = ""
    os.environ.update(overrides)
    try:
        yield
    finally:
        for key in [key for key in os.environ if _is_managed_env(key)]:
            del os.environ[key]
        os.environ.update(saved)


def advance_pulse(device_id: str = "tokamak-01", seconds: float = 11.0) -> None:
    state = digital_twin.current_state(digital_twin.device_metadata(device_id))
    if state.pulse is None:
        raise AssertionError(f"{device_id} 没有运行中的脉冲")
    state.pulse.started -= seconds


def standalone_observation(
    *,
    signal: float | None = 0.0,
    dwell: float | None = None,
    protection_used: bool = False,
    incident: IncidentObservation | None = None,
    elapsed: float = 12.0,
    scenario: str = "auto_tearing_mode",
    phase: str = "flat_top",
    shortfall: float = 0.0,
    event_id: str = "evt-mock",
) -> Observation:
    """Build an Observation directly for exact Mock threshold boundary tests."""

    target = DeviceObservation(
        device_id="tokamak-01",
        name="托卡马克 01",
        type="tokamak",
        type_label="托卡马克",
        phase=phase,
        condition={"fuel": "dt", "te": 8.0, "ti": 15.0, "ne": 12.0},
        outputs={
            "fusion_mw": 100.0, "neutron_mw": 80.0,
            "gross_electric_mwe": 0.8, "auxiliary_mw": 0.048,
            "net_electric_mwe": 0.752, "plasma_thermal_energy_mj": 20.0,
            "electric_efficiency": 0.4,
        },
        pulse={"phase": phase, "elapsed_seconds": elapsed, "actual_inputs": {}},
        tearing_signal=signal if scenario == "auto_tearing_mode" else None,
    )
    return Observation(
        event_id=event_id,
        run_id="run-mock",
        active=True,
        scenario=scenario,
        sampled_at="2026-01-01T00:00:00+00:00",
        elapsed_seconds=elapsed,
        target_device_id="tokamak-01",
        devices=[target],
        grid={
            "city": "示范城市", "virtual_grid_point": "虚拟并网点",
            "demand_mw": 6.0, "supply_mw": round(6.0 - shortfall, 3),
            "shortfall_mw": shortfall, "gross_mwe": 6.0,
            "demand_mode": "manual", "device_count": 4,
        },
        incident=incident,
        mock_tearing_signal=signal,
        mock_threshold_since_seconds=None if dwell is None else elapsed - dwell,
        protection_used=protection_used,
        takeover=False,
        allowed_actions=["observe", "warn", "protect"],
    )


def make_run_result(audit_id: str, event_id: str = "evt-audit") -> AgentRunResult:
    return AgentRunResult(
        event_id=event_id,
        audit_id=audit_id,
        started_at="2026-01-01T00:00:00+00:00",
        finished_at="2026-01-01T00:00:01+00:00",
        decision="warn",
        confidence=0.9,
        source="mock",
        fallback=False,
    )


def _first_json_payload(messages: list[dict]) -> dict:
    for message in messages or []:
        content = message.get("content")
        if not isinstance(content, str) or not content.lstrip().startswith("{"):
            continue
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return {}


class FakeProvider:
    """Scripted ModelProvider used to exercise the real orchestrator offline.

    The fake distinguishes sub-agent calls from Coordinator calls from the
    system prompt, echoes the observation event ID, and can replay native tool
    turns, final JSON decisions, invalid decisions and provider failures.  It
    records every call (with a deep copy of the messages) for assertions.
    """

    COORDINATOR_MARKER = "Coordinator"

    def __init__(
        self,
        coordinator_script: list[dict] | None = None,
        *,
        subagent_decision: str = "observe",
        subagent_confidence: float = 0.90,
        subagent_answers: dict[str, dict] | None = None,
        error: object | None = None,
    ) -> None:
        self.coordinator_script = list(coordinator_script or [])
        self.subagent_decision = subagent_decision
        self.subagent_confidence = subagent_confidence
        self.subagent_answers = subagent_answers or {}
        self.error = error
        self._lock = Lock()
        self.calls: list[dict] = []
        self.subagent_calls: list[dict] = []
        self.coordinator_calls: list[dict] = []
        self._coordinator_index = 0

    # -- recording helpers --------------------------------------------------

    def _record(self, kind: str, role: str | None, system: str, messages: list[dict], tools: list[dict]) -> int:
        payload = _first_json_payload(messages)
        event_match = re.search(r"事件 ID：([0-9a-fA-F]+)", system)
        record = {
            "kind": kind,
            "role": role,
            "system": system,
            "tools": [item["function"]["name"] for item in tools],
            "input": copy.deepcopy(messages),
            "payload": payload,
            "event_id": payload.get("event_id") or (event_match.group(1) if event_match else ""),
        }
        with self._lock:
            self.calls.append(record)
            if kind == "subagent":
                self.subagent_calls.append(record)
                index = len(self.subagent_calls) - 1
            else:
                self.coordinator_calls.append(record)
                index = self._coordinator_index
                self._coordinator_index += 1
        return index

    def _failure(self, kind: str, role: str | None, index: int):
        error = self.error
        if error is None:
            return None
        if callable(error):
            return error(kind, role, index)
        return error

    # -- ModelProvider protocol --------------------------------------------

    def respond(self, *, system: str, input: list[dict], tools: list[dict]) -> ModelResponse:
        kind = "coordinator" if self.COORDINATOR_MARKER in system else "subagent"
        payload = _first_json_payload(input)
        role = payload.get("role") if kind == "subagent" else None
        index = self._record(kind, role, system, input, tools)
        failure = self._failure(kind, role, index)
        if failure is not None:
            raise failure

        if kind == "subagent":
            return self._subagent_response(role or "plasma", payload)
        return self._coordinator_response(index)

    def _subagent_response(self, role: str, payload: dict) -> ModelResponse:
        answer = self.subagent_answers.get(role, {})
        evidence = answer.get("evidence", [
            f"{role} 证据：输入快照中阶段为 {payload.get('target', {}).get('phase')}",
            f"{role} 证据：未发现超出阈值的异常",
        ])
        return ModelResponse(
            decision=answer.get("decision", self.subagent_decision),
            confidence=answer.get("confidence", self.subagent_confidence),
            event_id=payload.get("event_id", ""),
            reason=answer.get("reason", f"{role} 子 Agent 已完成分析。"),
            handoff=answer.get("handoff", "safety"),
            role=role,
            evidence=evidence,
            recommendation=answer.get("recommendation", f"{role} 建议继续监测。"),
        )

    def _coordinator_response(self, index: int) -> ModelResponse:
        if not self.coordinator_script:
            return ModelResponse(
                decision="observe", confidence=0.9, reason="默认 observe。", handoff="safety",
            )
        if index >= len(self.coordinator_script):
            raise ProviderError("FakeProvider Coordinator 脚本已耗尽", code="invalid_response")
        entry = self.coordinator_script[index]
        kind = entry.get("kind", "final")
        if kind == "tool":
            calls = entry.get("calls", [])
            return ModelResponse(
                tool_calls=[
                    {"id": item.get("id"), "name": item["name"], "arguments": item.get("arguments", {})}
                    for item in calls
                ],
                decision=None,
            )
        if kind == "construct":
            # Bypass validation to simulate a model emitting an illegal decision.
            return ModelResponse.model_construct(
                decision=entry["decision"],
                confidence=entry.get("confidence", 0.9),
                event_id=entry.get("event_id", ""),
                reason=entry.get("reason", "构造的非法决策"),
                handoff=entry.get("handoff", "safety"),
                tool_calls=[],
                role=None,
                evidence=[],
                recommendation="",
            )
        final: dict = {
            "decision": entry["decision"],
            "confidence": entry.get("confidence", 0.85),
            "event_id": entry.get("event_id", ""),
            "reason": entry.get("reason", "协调器综合子 Agent 证据得出最终建议。"),
            "handoff": entry.get("handoff", "safety"),
        }
        if "tool_calls" in entry:
            final["tool_calls"] = entry["tool_calls"]
        return ModelResponse(**final)


class AITestCase(unittest.TestCase):
    """Shared isolation: reset twin/demo state, supervisor and the audit log."""

    def setUp(self) -> None:
        digital_twin.reset_device_states()
        demo.run = None
        digital_twin.clear_external_faults()
        runtime.reset_supervisor()
        self.audit_path = artifact_path("audit", ".jsonl")
        audit_log.reset(path=self.audit_path)
        self.addCleanup(self._restore_global_state)

    def _restore_global_state(self) -> None:
        if demo.run is not None and demo.run.active:
            try:
                demo.stop_demo(demo.run.id)
            except HTTPException:
                pass
        demo.run = None
        digital_twin.clear_external_faults()
        digital_twin.reset_device_states()
        runtime.reset_supervisor()
        unlink_quietly(self.audit_path)
        audit_log.reset()

    def use_env(self, **overrides: str) -> None:
        context = clean_ai_environ(**overrides)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def start_demo(
        self,
        *,
        scenario: str = "manual",
        demand_mw: float = 6.0,
        advance: float = 11.0,
        signal: float = 0.0,
        dwell: float | None = None,
    ):
        """Start a demo and place tokamak-01 into flat-top deterministically.

        ``advance`` shifts both the session start and the pulse start back by
        the same amount, so observation elapsed time and pulse elapsed time
        stay consistent while no wall-clock waiting is needed.
        """

        demo.start_demo(demo.DemoStartSettings(demand_mw=demand_mw, scenario=scenario))
        run = demo.run
        assert run is not None
        if advance:
            run.started -= advance
            advance_pulse("tokamak-01", advance)
        run.mock_signal = signal
        run.mock_threshold_since = monotonic() - dwell if dwell is not None else None
        return run

    def observation(self, event_id: str = "evt-test", device_id: str = "tokamak-01") -> Observation:
        return build_observation(device_id, event_id)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


class ConfigTest(unittest.TestCase):
    """Config parsing, defaults, live fallback and validation boundaries."""

    def load(self, **values: str) -> AIConfig:
        with clean_ai_environ():
            return load_config({"FAS_AI_ENV_FILE": "", **values})

    def get(self, **values: str) -> AIConfig:
        with clean_ai_environ(**values):
            return get_config()

    def test_defaults_are_safe_mock(self) -> None:
        config = self.load()
        self.assertEqual(config.requested_mode, "mock")
        self.assertEqual(config.mode, "mock")
        self.assertEqual(config.provider, DEFAULT_PROVIDER)
        self.assertEqual(config.provider, "deepseek")
        self.assertEqual(config.model, DEFAULT_MODELS["deepseek"])
        self.assertEqual(config.base_url, DEFAULT_BASE_URLS["deepseek"])
        self.assertEqual(config.api_key, "")
        self.assertEqual(config.timeout_seconds, 20.0)
        self.assertEqual(config.max_output_tokens, 1200)
        self.assertEqual(config.min_confidence, 0.60)
        self.assertEqual(config.max_tool_rounds, 3)
        self.assertEqual(config.max_retries, 1)
        self.assertTrue(config.auto_enabled)
        self.assertEqual(config.auto_interval_seconds, 2.0)
        self.assertTrue(config.policy_guard)
        self.assertIsNone(config.fallback_reason)
        self.assertIsNone(config.env_file)
        self.assertFalse(config.configured)
        self.assertFalse(config.live)
        self.assertFalse(config.fallback)

    def test_explicit_mock_overrides_are_parsed_and_trimmed(self) -> None:
        config = self.load(
            FAS_AI_MODE="  MOCK ",
            FAS_AI_PROVIDER=" DeepSeek ",
            FAS_AI_MODEL=" deepseek-chat ",
            FAS_AI_BASE_URL="https://example.test/v1///",
            FAS_AI_API_KEY="  sk-file-key  ",
            FAS_AI_TIMEOUT_SECONDS="7.5",
            FAS_AI_MAX_OUTPUT_TOKENS="2048",
            FAS_AI_MIN_CONFIDENCE="0.75",
            FAS_AI_MAX_TOOL_ROUNDS="2",
            FAS_AI_RETRIES="2",
            FAS_AI_AUTO="false",
            FAS_AI_AUTO_INTERVAL_SECONDS="4",
            FAS_AI_POLICY_GUARD="off",
        )
        self.assertEqual(config.requested_mode, "mock")
        self.assertEqual(config.mode, "mock")
        self.assertEqual(config.provider, "deepseek")
        self.assertEqual(config.model, "deepseek-chat")
        self.assertEqual(config.base_url, "https://example.test/v1")
        self.assertEqual(config.api_key, "sk-file-key")
        self.assertEqual(config.timeout_seconds, 7.5)
        self.assertEqual(config.max_output_tokens, 2048)
        self.assertEqual(config.min_confidence, 0.75)
        self.assertEqual(config.max_tool_rounds, 2)
        self.assertEqual(config.max_retries, 2)
        self.assertFalse(config.auto_enabled)
        self.assertEqual(config.auto_interval_seconds, 4.0)
        self.assertFalse(config.policy_guard)
        # A mock request is not "configured live" even when a key is present.
        self.assertFalse(config.configured)
        self.assertFalse(config.live)

    def test_live_with_key_is_configured(self) -> None:
        config = self.load(FAS_AI_MODE="live", FAS_AI_API_KEY=DUMMY_KEY)
        self.assertEqual(config.requested_mode, "live")
        self.assertEqual(config.mode, "live")
        self.assertTrue(config.live)
        self.assertTrue(config.configured)
        self.assertFalse(config.fallback)
        self.assertIsNone(config.fallback_reason)
        summary = config.safe_summary()
        self.assertNotIn("api_key", summary)
        self.assertNotIn(DUMMY_KEY, json.dumps(summary, ensure_ascii=False))
        self.assertEqual(summary["provider"], "deepseek")
        self.assertEqual(summary["mode"], "live")
        self.assertTrue(summary["configured"])

    def test_deepseek_key_alias_and_fas_key_precedence(self) -> None:
        from_alias = self.load(FAS_AI_MODE="live", DEEPSEEK_API_KEY="sk-alias-key")
        self.assertTrue(from_alias.configured)
        self.assertEqual(from_alias.api_key, "sk-alias-key")
        both = self.load(
            FAS_AI_MODE="live", FAS_AI_API_KEY="sk-primary-key", DEEPSEEK_API_KEY="sk-alias-key",
        )
        self.assertEqual(both.api_key, "sk-primary-key")
        # Alias only applies to the matching provider; unrelated keys are ignored.
        ignored = self.load(FAS_AI_MODE="live", OPENAI_API_KEY="sk-openai-key")
        self.assertFalse(ignored.configured)
        self.assertTrue(ignored.fallback)
        self.assertIn("FAS_AI_API_KEY", ignored.fallback_reason or "")

    def test_live_without_key_falls_back_to_mock(self) -> None:
        config = self.load(FAS_AI_MODE="live")
        self.assertEqual(config.requested_mode, "live")
        self.assertEqual(config.mode, "mock")
        self.assertTrue(config.fallback)
        self.assertFalse(config.live)
        self.assertFalse(config.configured)
        self.assertIn("缺少 FAS_AI_API_KEY", config.fallback_reason or "")
        self.assertIn("Mock", config.fallback_reason or "")
        # get_config() exposes the same safe fallback.
        via_get = self.get(FAS_AI_MODE="live")
        self.assertEqual(via_get.mode, "mock")
        self.assertTrue(via_get.fallback)
        self.assertIn("缺少 FAS_AI_API_KEY", via_get.fallback_reason or "")
        self.assertNotIn("api_key", via_get.safe_summary())

    def test_live_with_blank_model_falls_back(self) -> None:
        config = self.load(FAS_AI_MODE="live", FAS_AI_API_KEY=DUMMY_KEY, FAS_AI_MODEL="   ")
        self.assertEqual(config.requested_mode, "live")
        self.assertEqual(config.mode, "mock")
        self.assertTrue(config.fallback)
        self.assertFalse(config.configured)
        self.assertIn("缺少 FAS_AI_MODEL", config.fallback_reason or "")

    def test_blank_values_use_defaults(self) -> None:
        config = self.load(
            FAS_AI_MODE="", FAS_AI_PROVIDER="", FAS_AI_MODEL="", FAS_AI_BASE_URL="",
            FAS_AI_TIMEOUT_SECONDS="", FAS_AI_MAX_OUTPUT_TOKENS="", FAS_AI_MIN_CONFIDENCE="",
            FAS_AI_MAX_TOOL_ROUNDS="", FAS_AI_AUTO="", FAS_AI_AUTO_INTERVAL_SECONDS="",
            FAS_AI_RETRIES="", FAS_AI_POLICY_GUARD="",
        )
        self.assertEqual(config.requested_mode, "mock")
        self.assertEqual(config.model, DEFAULT_MODELS["deepseek"])
        self.assertEqual(config.timeout_seconds, 20.0)
        self.assertEqual(config.max_output_tokens, 1200)
        self.assertEqual(config.min_confidence, 0.60)
        self.assertEqual(config.max_tool_rounds, 3)
        self.assertEqual(config.max_retries, 1)
        self.assertTrue(config.auto_enabled)
        self.assertEqual(config.auto_interval_seconds, 2.0)
        self.assertTrue(config.policy_guard)

    def test_invalid_mode_raises_from_load_and_get_config_falls_back(self) -> None:
        with self.assertRaises(AIConfigError) as caught:
            self.load(FAS_AI_MODE="cloud")
        self.assertIn("FAS_AI_MODE", str(caught.exception))
        config = self.get(FAS_AI_MODE="cloud")
        self.assertEqual(config.mode, "mock")
        self.assertEqual(config.requested_mode, "mock")
        self.assertFalse(config.fallback)
        self.assertIn("FAS_AI_MODE", config.fallback_reason or "")
        self.assertFalse(config.configured)

    def test_only_deepseek_provider_is_accepted(self) -> None:
        for provider in ("openai", "chatgpt", "anthropic"):
            with self.subTest(provider=provider):
                with self.assertRaises(AIConfigError) as caught:
                    self.load(FAS_AI_MODE="live", FAS_AI_PROVIDER=provider, FAS_AI_API_KEY=DUMMY_KEY)
                message = str(caught.exception)
                self.assertIn("FAS_AI_PROVIDER", message)
                self.assertIn("deepseek", message)
                config = self.get(
                    FAS_AI_MODE="live", FAS_AI_PROVIDER=provider, FAS_AI_API_KEY=DUMMY_KEY,
                )
                self.assertEqual(config.mode, "mock")
                self.assertEqual(config.requested_mode, "live")
                self.assertTrue(config.fallback)
                self.assertIn("FAS_AI_PROVIDER", config.fallback_reason or "")
                self.assertFalse(config.configured)

    def test_invalid_auto_flag_falls_back(self) -> None:
        with self.assertRaises(AIConfigError) as caught:
            self.load(FAS_AI_AUTO="maybe")
        self.assertIn("FAS_AI_AUTO", str(caught.exception))
        self.assertIn("true", str(caught.exception))
        config = self.get(FAS_AI_MODE="live", FAS_AI_API_KEY=DUMMY_KEY, FAS_AI_AUTO="maybe")
        self.assertEqual(config.requested_mode, "live")
        self.assertEqual(config.mode, "mock")
        self.assertTrue(config.fallback)
        self.assertIn("FAS_AI_AUTO", config.fallback_reason or "")
        self.assertFalse(config.configured)

    def test_boolean_parsing(self) -> None:
        truthy = ("1", "true", "TRUE", "yes", "On", " true ")
        falsy = ("0", "false", "FALSE", "no", "Off", " false ")
        for raw in truthy:
            with self.subTest(raw=raw, expected=True):
                config = self.load(FAS_AI_AUTO=raw, FAS_AI_POLICY_GUARD=raw)
                self.assertTrue(config.auto_enabled)
                self.assertTrue(config.policy_guard)
        for raw in falsy:
            with self.subTest(raw=raw, expected=False):
                config = self.load(FAS_AI_AUTO=raw, FAS_AI_POLICY_GUARD=raw)
                self.assertFalse(config.auto_enabled)
                self.assertFalse(config.policy_guard)

    def test_numeric_bounds_are_enforced(self) -> None:
        invalid = {
            "FAS_AI_TIMEOUT_SECONDS": ("0.5", "121", "abc"),
            "FAS_AI_MAX_OUTPUT_TOKENS": ("127", "8193", "1.5"),
            "FAS_AI_MIN_CONFIDENCE": ("-0.1", "1.01", "x"),
            "FAS_AI_MAX_TOOL_ROUNDS": ("-1", "9", "1.5"),
            "FAS_AI_RETRIES": ("-1", "4", "1.5"),
            "FAS_AI_AUTO_INTERVAL_SECONDS": ("0.4", "60.5", "x"),
        }
        for name, values in invalid.items():
            for raw in values:
                with self.subTest(name=name, raw=raw):
                    with self.assertRaises(AIConfigError) as caught:
                        self.load(**{name: raw})
                    self.assertIn(name, str(caught.exception))
                    config = self.get(FAS_AI_MODE="live", FAS_AI_API_KEY=DUMMY_KEY, **{name: raw})
                    self.assertEqual(config.mode, "mock")
                    self.assertTrue(config.fallback)
                    self.assertIn(name, config.fallback_reason or "")

    def test_boundary_values_are_accepted(self) -> None:
        cases = (
            ("FAS_AI_TIMEOUT_SECONDS", "1.0", 1.0),
            ("FAS_AI_TIMEOUT_SECONDS", "120", 120.0),
            ("FAS_AI_MAX_OUTPUT_TOKENS", "128", 128),
            ("FAS_AI_MAX_OUTPUT_TOKENS", "8192", 8192),
            ("FAS_AI_MIN_CONFIDENCE", "0", 0.0),
            ("FAS_AI_MIN_CONFIDENCE", "1", 1.0),
            ("FAS_AI_MAX_TOOL_ROUNDS", "0", 0),
            ("FAS_AI_MAX_TOOL_ROUNDS", "8", 8),
            ("FAS_AI_RETRIES", "0", 0),
            ("FAS_AI_RETRIES", "3", 3),
            ("FAS_AI_AUTO_INTERVAL_SECONDS", "0.5", 0.5),
            ("FAS_AI_AUTO_INTERVAL_SECONDS", "60", 60.0),
        )
        for name, raw, expected in cases:
            with self.subTest(name=name, raw=raw):
                config = self.load(**{name: raw})
                attribute = {"FAS_AI_RETRIES": "max_retries"}.get(
                    name, name.removeprefix("FAS_AI_").lower(),
                )
                self.assertEqual(getattr(config, attribute), expected)

    def test_get_config_falls_back_for_invalid_boolean_and_numbers(self) -> None:
        for name, raw in (
            ("FAS_AI_POLICY_GUARD", "sometimes"),
            ("FAS_AI_MAX_TOOL_ROUNDS", "many"),
            ("FAS_AI_TIMEOUT_SECONDS", "-5"),
        ):
            with self.subTest(name=name):
                config = self.get(FAS_AI_MODE="live", FAS_AI_API_KEY=DUMMY_KEY, **{name: raw})
                self.assertEqual(config.mode, "mock")
                self.assertEqual(config.requested_mode, "live")
                self.assertTrue(config.fallback)
                self.assertFalse(config.configured)
                self.assertIn(name, config.fallback_reason or "")

    def test_read_dotenv_syntax(self) -> None:
        path = write_artifact(
            "\ufeff# comment\n"
            "\n"
            "FAS_AI_MODE=live\n"
            "export FAS_AI_MODEL='deepseek-chat'\n"
            'FAS_AI_API_KEY="sk-quoted-value"\n'
            "FAS_AI_BASE_URL=https://example.test/v1 # inline comment\n"
            "FAS_AI_TIMEOUT_SECONDS=9\n"
            "FAS_AI_TIMEOUT_SECONDS=11\n"
            "NO_EQUALS_LINE\n"
            "=missing-key\n"
            "FAS_AI_EMPTY=\n"
            "FAS_AI_HASH=https://example.test/#frag\n",
        )
        self.addCleanup(unlink_quietly, path)
        values = read_dotenv(path)
        self.assertEqual(values["FAS_AI_MODE"], "live")
        self.assertEqual(values["FAS_AI_MODEL"], "deepseek-chat")
        self.assertEqual(values["FAS_AI_API_KEY"], "sk-quoted-value")
        self.assertEqual(values["FAS_AI_BASE_URL"], "https://example.test/v1")
        self.assertEqual(values["FAS_AI_TIMEOUT_SECONDS"], "11")
        self.assertEqual(values["FAS_AI_EMPTY"], "")
        self.assertEqual(values["FAS_AI_HASH"], "https://example.test/#frag")
        self.assertNotIn("NO_EQUALS_LINE", values)
        self.assertNotIn("", values)

    def test_env_file_is_loaded_and_real_env_wins(self) -> None:
        path = write_artifact(
            "FAS_AI_MODE=live\n"
            "FAS_AI_API_KEY=sk-from-dotenv-file\n"
            "FAS_AI_MODEL=deepseek-from-file\n"
            "FAS_AI_TIMEOUT_SECONDS=9\n"
            "FAS_AI_MIN_CONFIDENCE=0.7\n",
        )
        self.addCleanup(unlink_quietly, path)
        with clean_ai_environ():
            from_file = load_config({"FAS_AI_ENV_FILE": str(path)})
            self.assertEqual(from_file.mode, "live")
            self.assertTrue(from_file.configured)
            self.assertEqual(from_file.api_key, "sk-from-dotenv-file")
            self.assertEqual(from_file.model, "deepseek-from-file")
            self.assertEqual(from_file.timeout_seconds, 9.0)
            self.assertEqual(from_file.min_confidence, 0.7)
            self.assertEqual(from_file.env_file, str(path))
            # Explicit environment variables take precedence over the file.
            overridden = load_config({
                "FAS_AI_ENV_FILE": str(path),
                "FAS_AI_API_KEY": "sk-from-environment",
                "FAS_AI_MODEL": "deepseek-from-env",
            })
            self.assertEqual(overridden.api_key, "sk-from-environment")
            self.assertEqual(overridden.model, "deepseek-from-env")
            self.assertEqual(overridden.env_file, str(path))
        # get_config() with only the environment pointing at the file behaves the same.
        with clean_ai_environ(FAS_AI_ENV_FILE=str(path)):
            via_get = get_config()
            self.assertEqual(via_get.mode, "live")
            self.assertTrue(via_get.configured)
            self.assertEqual(via_get.env_file, str(path))
            self.assertNotIn("sk-from-dotenv-file", json.dumps(via_get.safe_summary()))

    def test_empty_or_missing_env_file_disables_dotenv(self) -> None:
        path = write_artifact("FAS_AI_MODE=live\nFAS_AI_API_KEY=sk-from-dotenv-file\n")
        self.addCleanup(unlink_quietly, path)
        with clean_ai_environ():
            disabled = load_config({"FAS_AI_ENV_FILE": ""})
            self.assertEqual(disabled.requested_mode, "mock")
            self.assertEqual(disabled.mode, "mock")
            self.assertIsNone(disabled.env_file)
            missing = load_config({"FAS_AI_ENV_FILE": str(path) + ".missing"})
            self.assertEqual(missing.mode, "mock")
            self.assertIsNone(missing.env_file)
        # A blank FAS_AI_ENV_FILE in os.environ also disables the project default .env.
        with clean_ai_environ(FAS_AI_ENV_FILE=""):
            self.assertEqual(get_config().mode, "mock")

    def test_get_config_uses_os_environ_for_live(self) -> None:
        with clean_ai_environ(FAS_AI_MODE="live", FAS_AI_API_KEY=DUMMY_KEY):
            config = get_config()
            self.assertTrue(config.live)
            self.assertTrue(config.configured)
            self.assertEqual(config.requested_mode, "live")
            self.assertEqual(config.api_key, DUMMY_KEY)
            self.assertNotIn(DUMMY_KEY, json.dumps(config.safe_summary(), ensure_ascii=False))

    def test_ai_config_properties_and_fallback_config(self) -> None:
        live = AIConfig(requested_mode="live", mode="live", api_key="k")
        self.assertTrue(live.live)
        self.assertTrue(live.configured)
        self.assertFalse(live.fallback)
        mock_fallback = AIConfig(requested_mode="live", mode="mock", api_key="k")
        self.assertFalse(mock_fallback.live)
        self.assertFalse(mock_fallback.configured)
        self.assertTrue(mock_fallback.fallback)
        no_key = AIConfig(requested_mode="live", mode="live", api_key="")
        self.assertFalse(no_key.configured)
        no_model = AIConfig(requested_mode="live", mode="live", api_key="k", model="")
        self.assertFalse(no_model.configured)
        requested_mock = AIConfig(requested_mode="mock", mode="mock", api_key="k")
        self.assertFalse(requested_mock.configured)
        self.assertFalse(requested_mock.fallback)
        degraded = live.fallback_config("缺少 key")
        self.assertEqual(degraded.mode, "mock")
        self.assertEqual(degraded.requested_mode, "live")
        self.assertTrue(degraded.fallback)
        self.assertEqual(degraded.fallback_reason, "缺少 key")
        self.assertEqual(degraded.api_key, "k")
        self.assertEqual(set(live.safe_summary()), {
            "requested_mode", "mode", "provider", "model", "configured", "live", "fallback",
            "reason", "auto_enabled", "auto_interval_seconds", "min_confidence", "max_retries",
            "policy_guard",
        })


# ---------------------------------------------------------------------------
# Mock analysis
# ---------------------------------------------------------------------------


class MockAnalysisTest(unittest.TestCase):
    """Deterministic Mock rule boundaries, independent of the demo clock."""

    def test_signal_below_warning_is_observe(self) -> None:
        for signal in (None, 0.0, 0.1, 0.34, 0.349):
            with self.subTest(signal=signal):
                result = mock.analyze(standalone_observation(signal=signal))
                self.assertEqual(result.decision, "observe")
                self.assertEqual(result.confidence, 0.88)
                self.assertEqual(result.handoff, "safety")
                self.assertIn("未越限", result.reason)
                self.assertEqual([finding.role for finding in result.findings], EXPECTED_ROLES)
                self.assertEqual(
                    [finding.severity for finding in result.findings],
                    ["observe", "observe", "observe", "observe", "observe"],
                )

    def test_warning_threshold_and_no_premature_protection(self) -> None:
        cases = (
            (0.35, None),
            (0.5, None),
            (0.699, 5.0),
            (0.70, None),
            (0.70, 0.5),
            (0.70, 0.999),
            (1.0, 0.0),
        )
        for signal, dwell in cases:
            with self.subTest(signal=signal, dwell=dwell):
                result = mock.analyze(standalone_observation(signal=signal, dwell=dwell))
                self.assertEqual(result.decision, "warn")
                self.assertEqual(result.confidence, 0.94)
                self.assertEqual(result.handoff, "safety")
                self.assertIn("0.35", result.reason)
                self.assertEqual(
                    [finding.severity for finding in result.findings],
                    ["warn", "warn", "observe", "observe", "warn"],
                )

    def test_protection_requires_threshold_and_dwell(self) -> None:
        for signal, dwell in ((0.70, 1.0), (0.75, 1.5), (1.0, 5.0), (1.0, 1.0)):
            with self.subTest(signal=signal, dwell=dwell):
                result = mock.analyze(standalone_observation(signal=signal, dwell=dwell))
                self.assertEqual(result.decision, "protect")
                self.assertEqual(result.confidence, 0.97)
                self.assertEqual(result.handoff, "human")
                self.assertIn("保护阈值", result.reason)
                self.assertIn("持续", result.reason)
                self.assertEqual(
                    [finding.severity for finding in result.findings],
                    ["protect", "protect", "warn", "warn", "protect"],
                )

    def test_existing_protection_keeps_observing(self) -> None:
        result = mock.analyze(standalone_observation(signal=1.0, dwell=5.0, protection_used=True))
        self.assertEqual(result.decision, "observe")
        self.assertEqual(result.confidence, 0.96)
        self.assertEqual(result.handoff, "safety")
        self.assertIn("已处于保护", result.reason)
        self.assertEqual({finding.severity for finding in result.findings}, {"observe"})

    def test_existing_warning_suppresses_a_duplicate_warning(self) -> None:
        incident = IncidentObservation(
            event_id="evt-existing", device_id="tokamak-01", severity="warn", source="agent",
        )
        result = mock.analyze(standalone_observation(signal=0.1, incident=incident))
        self.assertEqual(result.decision, "observe")
        self.assertEqual(result.confidence, 0.90)
        self.assertIn("已有撕裂模事件", result.reason)
        magnet = result.findings[1]
        self.assertIn("evt-existing", " ".join(magnet.evidence))
        self.assertTrue(any("当前事件 evt-existing" in item for item in magnet.evidence))

    def test_observe_reason_mentions_city_shortfall(self) -> None:
        result = mock.analyze(standalone_observation(signal=0.1, shortfall=0.5))
        self.assertIn("缺口 0.500 MW", result.reason)
        electrical = result.findings[3]
        self.assertEqual(electrical.severity, "warn")
        self.assertTrue(any("缺口 0.500 MW" in item for item in electrical.evidence))

    def test_findings_contract_for_every_decision(self) -> None:
        cases = (
            ("observe", standalone_observation(signal=0.1)),
            ("warn", standalone_observation(signal=0.5)),
            ("protect", standalone_observation(signal=1.0, dwell=2.0)),
        )
        for expected, observation in cases:
            with self.subTest(decision=expected):
                result = mock.analyze(observation)
                self.assertEqual(result.decision, expected)
                self.assertEqual([finding.role for finding in result.findings], EXPECTED_ROLES)
                for finding in result.findings:
                    self.assertEqual(finding.event_id, observation.event_id)
                    self.assertEqual(finding.device_id, observation.target_device_id)
                    self.assertGreaterEqual(finding.confidence, 0.0)
                    self.assertLessEqual(finding.confidence, 1.0)
                    self.assertTrue(finding.evidence, finding.role)
                    self.assertTrue(finding.recommendation, finding.role)
                self.assertTrue(all(isinstance(item, str) for finding in result.findings for item in finding.evidence))
                self.assertLessEqual(max(len(finding.evidence) for finding in result.findings), 4)


# ---------------------------------------------------------------------------
# Observation snapshot built from the real demo state
# ---------------------------------------------------------------------------


class ObservationTest(AITestCase):
    """build_observation() snapshots the real demo and digital-twin state."""

    def test_auto_observation_fields(self) -> None:
        run = self.start_demo(scenario="auto_tearing_mode", demand_mw=6.0, signal=0.4)
        observation = self.observation("evt-auto")
        self.assertTrue(observation.active)
        self.assertEqual(observation.event_id, "evt-auto")
        self.assertEqual(observation.run_id, run.id)
        self.assertEqual(observation.scenario, "auto_tearing_mode")
        self.assertEqual(observation.target_device_id, "tokamak-01")
        self.assertEqual(len(observation.devices), len(digital_twin.DEVICES))
        target = next(item for item in observation.devices if item.device_id == "tokamak-01")
        self.assertEqual(target.phase, "flat_top")
        self.assertEqual(target.type, "tokamak")
        self.assertEqual(target.fault, False)
        self.assertEqual(target.tearing_signal, 0.4)
        self.assertGreater(target.outputs["net_electric_mwe"], 0.0)
        self.assertEqual(observation.mock_tearing_signal, 0.4)
        self.assertIsNone(observation.mock_threshold_since_seconds)
        self.assertFalse(observation.protection_used)
        self.assertFalse(observation.takeover)
        self.assertIsNone(observation.incident)
        self.assertEqual(observation.allowed_actions, ["observe", "warn", "protect"])
        self.assertEqual(observation.grid["city"], demo.CITY_NAME)
        self.assertEqual(observation.grid["virtual_grid_point"], demo.VIRTUAL_GRID_POINT)
        self.assertEqual(observation.grid["demand_mw"], 6.0)
        self.assertEqual(observation.grid["demand_mode"], "manual")
        self.assertEqual(observation.grid["device_count"], len(digital_twin.DEVICES))
        self.assertAlmostEqual(
            observation.grid["supply_mw"],
            round(sum(item.outputs["net_electric_mwe"] or 0.0 for item in observation.devices), 3),
            places=3,
        )
        self.assertGreaterEqual(observation.grid["shortfall_mw"], 0.0)
        self.assertGreater(observation.elapsed_seconds, 10.0)
        # Only tokamak-01 carries the scripted Mock tearing signal.
        others = [item for item in observation.devices if item.device_id != "tokamak-01"]
        self.assertTrue(all(item.tearing_signal is None for item in others))

    def test_manual_observation_has_no_mock_signal(self) -> None:
        self.start_demo(scenario="manual")
        observation = self.observation("evt-manual")
        self.assertEqual(observation.scenario, "manual")
        self.assertIsNone(observation.mock_tearing_signal)
        self.assertIsNone(observation.mock_threshold_since_seconds)
        target = next(item for item in observation.devices if item.device_id == "tokamak-01")
        self.assertIsNone(target.tearing_signal)
        self.assertEqual(target.phase, "flat_top")
        self.assertEqual(observation.allowed_actions, ["observe", "warn", "protect"])

    def test_signal_rounding_and_threshold_dwell(self) -> None:
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.12345)
        run.mock_threshold_since = monotonic() - 1.25
        observation = self.observation("evt-round")
        self.assertEqual(observation.mock_tearing_signal, 0.123)
        target = next(item for item in observation.devices if item.device_id == "tokamak-01")
        self.assertEqual(target.tearing_signal, 0.123)
        dwell = observation.elapsed_seconds - observation.mock_threshold_since_seconds
        self.assertAlmostEqual(dwell, 1.25, delta=0.02)

    def test_takeover_restricts_allowed_actions(self) -> None:
        run = self.start_demo(scenario="manual")
        self.assertEqual(self.observation().allowed_actions, ["observe", "warn", "protect"])
        run.ai_takeover = True
        observation = self.observation()
        self.assertTrue(observation.takeover)
        self.assertEqual(observation.allowed_actions, ["observe"])

    def test_operator_warning_incident_is_visible(self) -> None:
        run = self.start_demo(scenario="manual")
        demo.inject_tearing_mode(run.id, severity="warning")
        incident = run.tearing_mode
        assert incident is not None
        observation = self.observation()
        self.assertIsNotNone(observation.incident)
        assert observation.incident is not None
        self.assertEqual(observation.incident.event_id, incident.id)
        self.assertEqual(observation.incident.device_id, "tokamak-01")
        self.assertEqual(observation.incident.severity, "warn")
        self.assertEqual(observation.incident.source, "operator")
        # warning_until is stored on the monotonic clock; the observation
        # reports it in demo seconds (elapsed + WARNING_SECONDS).
        self.assertAlmostEqual(
            observation.incident.warning_until_seconds,
            observation.elapsed_seconds + demo.WARNING_SECONDS,
            delta=0.2,
        )
        self.assertFalse(observation.protection_used)
        self.assertEqual(observation.allowed_actions, ["observe", "warn", "protect"])

    def test_operator_protection_restricts_and_marks_protection_used(self) -> None:
        run = self.start_demo(scenario="manual")
        demo.inject_tearing_mode(run.id)
        incident = run.tearing_mode
        assert incident is not None
        observation = self.observation()
        self.assertTrue(observation.protection_used)
        self.assertIsNotNone(observation.incident)
        assert observation.incident is not None
        self.assertEqual(observation.incident.severity, "protect")
        self.assertEqual(observation.incident.source, "operator")
        self.assertEqual(observation.incident.event_id, incident.id)
        self.assertEqual(observation.allowed_actions, ["observe"])
        target = next(item for item in observation.devices if item.device_id == "tokamak-01")
        self.assertNotEqual(target.phase, "flat_top")
        self.assertIsNotNone(run.fault_at)

    def test_standby_observation_fields(self) -> None:
        observation = self.observation("evt-standby")
        self.assertFalse(observation.active)
        self.assertIsNone(observation.run_id)
        self.assertIsNone(observation.scenario)
        self.assertIsNone(observation.elapsed_seconds)
        self.assertIsNone(observation.incident)
        self.assertIsNone(observation.mock_tearing_signal)
        self.assertIsNone(observation.mock_threshold_since_seconds)
        self.assertFalse(observation.protection_used)
        self.assertFalse(observation.takeover)
        self.assertEqual(observation.allowed_actions, ["observe"])
        self.assertEqual(observation.grid["demand_mw"], None)
        self.assertEqual(observation.grid["supply_mw"], None)
        self.assertEqual(observation.grid["shortfall_mw"], None)
        self.assertEqual(observation.grid["device_count"], len(digital_twin.DEVICES))
        target = next(item for item in observation.devices if item.device_id == "tokamak-01")
        self.assertEqual(target.phase, "idle")

    def test_stopped_demo_observation_is_standby(self) -> None:
        run = self.start_demo(scenario="manual")
        demo.stop_demo(run.id)
        observation = self.observation()
        self.assertFalse(observation.active)
        self.assertIsNone(observation.run_id)
        self.assertIsNone(observation.scenario)
        self.assertEqual(observation.allowed_actions, ["observe"])

    def test_unknown_target_device_raises_404(self) -> None:
        self.start_demo(scenario="manual")
        with self.assertRaises(HTTPException) as caught:
            build_observation("ghost-device", "evt-ghost")
        self.assertEqual(caught.exception.status_code, 404)


class MockAgainstDemoTest(AITestCase):
    """Mock rules fed by build_observation() over the real demo timeline."""

    def test_mock_decisions_follow_real_signal_and_dwell(self) -> None:
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.34)
        self.assertEqual(mock.analyze(self.observation()).decision, "observe")
        run.mock_signal = 0.35
        self.assertEqual(mock.analyze(self.observation()).decision, "warn")
        run.mock_signal = 0.70
        run.mock_threshold_since = monotonic() - 0.5
        self.assertEqual(mock.analyze(self.observation()).decision, "warn")
        run.mock_threshold_since = monotonic() - 1.5
        self.assertEqual(mock.analyze(self.observation()).decision, "protect")

    def test_mock_protection_does_not_repeat(self) -> None:
        self.use_env(FAS_AI_MODE="mock")
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.75, dwell=2.0)
        observation = self.observation("evt-first-protect")
        result = apply_decision(
            observation, decision="protect", confidence=0.95, reason="Mock 保护",
            config=AIConfig(requested_mode="mock", mode="mock"),
        )
        self.assertEqual(result.status, "applied")
        first_event_id = run.tearing_mode.id
        first_fault_at = run.fault_at
        first_events = len(run.events)
        self.assertIsNotNone(first_fault_at)
        self.assertEqual(first_event_id, "evt-first-protect")

        after_protection = mock.analyze(self.observation("evt-after-protection"))
        self.assertEqual(after_protection.decision, "observe")
        self.assertEqual(after_protection.confidence, 0.96)
        self.assertIn("已处于保护", after_protection.reason)

        second = run_analysis(target_device_id="tokamak-01", run_id=run.id)
        self.assertEqual(second.decision, "observe")
        self.assertEqual(second.source, "mock")
        self.assertFalse(second.fallback)
        self.assertEqual(second.policy.status, "skipped")
        self.assertTrue(second.policy.allowed)
        self.assertEqual(second.policy.action, "none")
        # Same protection event, same fault time, no duplicate action.
        self.assertEqual(run.tearing_mode.id, first_event_id)
        self.assertEqual(run.fault_at, first_fault_at)
        self.assertEqual(run.latest["risk"]["state"], "protection")
        self.assertEqual(run.latest["risk"]["event_id"], first_event_id)
        self.assertEqual(len(run.events), first_events + 1)
        self.assertFalse(any(event.get("event_id") == second.event_id for event in run.events))
        last = run.events[-1]
        self.assertEqual(last["actor"], "系统管理 Agent")
        self.assertIn("Mock Agent 分析完成：建议 观察", last["event"])
        self.assertEqual(last["ai"]["policy_status"], "skipped")
        self.assertEqual(last["ai"]["decision"], "observe")


# ---------------------------------------------------------------------------
# Deterministic policy layer
# ---------------------------------------------------------------------------


class PolicyDecisionTest(AITestCase):
    """apply_decision() re-checks live state and is the only mutation path."""

    def config(self, **overrides) -> AIConfig:
        return AIConfig(requested_mode="mock", mode="mock", **overrides)

    def apply(
        self, observation: Observation, decision: str, *, confidence: float = 0.9,
        reason: str = "模型判断", apply: bool = True, config: AIConfig | None = None,
        metadata: dict | None = None,
    ):
        return apply_decision(
            observation, decision=decision, confidence=confidence, reason=reason,
            config=config or self.config(), apply=apply, metadata=metadata,
        )

    def test_auto_required_decision_table(self) -> None:
        cases = (
            (dict(scenario="auto_tearing_mode", signal=0.34), "observe"),
            (dict(scenario="auto_tearing_mode", signal=0.35), "warn"),
            (dict(scenario="auto_tearing_mode", signal=0.70, dwell=0.5), "warn"),
            (dict(scenario="auto_tearing_mode", signal=0.70, dwell=1.0), "protect"),
            (dict(scenario="auto_tearing_mode", signal=1.0, dwell=2.0), "protect"),
            (dict(scenario="auto_tearing_mode", signal=1.0, dwell=2.0, protection_used=True), "observe"),
            (dict(scenario="manual", signal=1.0, dwell=2.0), None),
            (dict(scenario="auto_tearing_mode", signal=None), None),
        )
        for kwargs, expected in cases:
            with self.subTest(kwargs=kwargs):
                self.assertEqual(auto_required_decision(standalone_observation(**kwargs)), expected)

    def test_observe_is_always_allowed_and_never_mutates(self) -> None:
        run = self.start_demo(scenario="manual", advance=0.0)
        before_events = len(run.events)
        observation = self.observation("evt-observe")
        result = self.apply(observation, "observe", confidence=0.05, reason="观察")
        self.assertTrue(result.allowed)
        self.assertEqual(result.status, "skipped")
        self.assertEqual(result.action, "none")
        self.assertEqual(result.event_id, "evt-observe")
        self.assertEqual(result.device_id, "tokamak-01")
        self.assertIn("继续观察", result.message)
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)
        self.assertEqual(len(run.events), before_events)

    def test_non_tokamak_is_denied(self) -> None:
        run = self.start_demo(scenario="manual")
        observation = self.observation("evt-stellarator", device_id="stellarator-01")
        target = next(item for item in observation.devices if item.device_id == "stellarator-01")
        self.assertEqual(target.type, "stellarator")
        before_events = len(run.events)
        result = self.apply(observation, "warn", metadata={"source": "model"})
        self.assertFalse(result.allowed)
        self.assertEqual(result.status, "denied")
        self.assertEqual(result.action, "trigger_tearing_warning")
        self.assertIn("仅适用于托卡马克", result.message)
        self.assertIsNone(run.tearing_mode)
        self.assertEqual(len(run.events), before_events)
        self.assertEqual(demo.read_demo()["risk"]["state"], "monitoring")

    def test_not_started_or_stopped_is_denied(self) -> None:
        # No active demo at all.
        observation = self.observation("evt-standby")
        result = self.apply(observation, "warn")
        self.assertFalse(result.allowed)
        self.assertEqual(result.status, "denied")
        self.assertIn("未启动或已结束", result.message)
        # A stopped session must also be refused.
        run = self.start_demo(scenario="manual")
        stopped_observation = self.observation("evt-stopped")
        demo.stop_demo(run.id)
        result = self.apply(stopped_observation, "warn")
        self.assertFalse(result.allowed)
        self.assertEqual(result.status, "denied")
        self.assertIn("未启动或已结束", result.message)
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)

    def test_not_flat_top_is_denied(self) -> None:
        run = self.start_demo(scenario="manual", advance=0.0)
        observation = self.observation("evt-ramp-up")
        target = next(item for item in observation.devices if item.device_id == "tokamak-01")
        self.assertEqual(target.phase, "ramp_up")
        for decision in ("warn", "protect"):
            with self.subTest(decision=decision):
                result = self.apply(observation, decision)
                self.assertFalse(result.allowed)
                self.assertEqual(result.status, "denied")
                self.assertIn("未处于平顶期", result.message)
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)

    def test_manual_takeover_denies_actions(self) -> None:
        run = self.start_demo(scenario="manual")
        run.ai_takeover = True
        observation = self.observation("evt-takeover")
        self.assertTrue(observation.takeover)
        self.assertEqual(observation.allowed_actions, ["observe"])
        for decision in ("warn", "protect"):
            with self.subTest(decision=decision):
                result = self.apply(observation, decision, metadata={"source": "model"})
                self.assertFalse(result.allowed)
                self.assertEqual(result.status, "denied")
                self.assertIn("人工接管", result.message)
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)

    def test_low_confidence_is_denied_and_exact_threshold_is_allowed(self) -> None:
        run = self.start_demo(scenario="manual")
        observation = self.observation("evt-confidence")
        denied = self.apply(observation, "warn", confidence=0.59, reason="不确定")
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.status, "denied")
        self.assertIn("0.59 低于阈值 0.60", denied.message)
        self.assertIsNone(run.tearing_mode)
        allowed = self.apply(observation, "warn", confidence=0.60, reason="恰好达到阈值")
        self.assertTrue(allowed.allowed)
        self.assertEqual(allowed.status, "applied")
        self.assertEqual(allowed.event_id, "evt-confidence")
        self.assertEqual(run.tearing_mode.id, "evt-confidence")

    def test_custom_min_confidence_is_enforced(self) -> None:
        run = self.start_demo(scenario="manual")
        observation = self.observation("evt-custom-confidence")
        config = self.config(min_confidence=0.80)
        denied = self.apply(observation, "warn", confidence=0.79, config=config)
        self.assertFalse(denied.allowed)
        self.assertIn("0.79 低于阈值 0.80", denied.message)
        self.assertIsNone(run.tearing_mode)
        allowed = self.apply(observation, "warn", confidence=0.80, config=config)
        self.assertTrue(allowed.allowed)
        self.assertEqual(allowed.status, "applied")
        self.assertEqual(run.tearing_mode.id, "evt-custom-confidence")

    def test_apply_false_proposes_without_mutating_state(self) -> None:
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        before_events = len(run.events)
        observation = self.observation("evt-proposed-warn")
        warn = self.apply(observation, "warn", apply=False)
        self.assertTrue(warn.allowed)
        self.assertEqual(warn.status, "proposed")
        self.assertEqual(warn.action, "trigger_tearing_warning")
        self.assertEqual(warn.event_id, "evt-proposed-warn")
        self.assertEqual(warn.severity, "warn")
        self.assertIn("apply=false", warn.message)
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)
        self.assertEqual(len(run.events), before_events)
        self.assertEqual(demo.read_demo()["risk"]["state"], "monitoring")

        run.mock_signal = 0.75
        run.mock_threshold_since = monotonic() - 2.0
        protect_observation = self.observation("evt-proposed-protect")
        protect = self.apply(protect_observation, "protect", apply=False)
        self.assertTrue(protect.allowed)
        self.assertEqual(protect.status, "proposed")
        self.assertEqual(protect.action, "trigger_tearing_protection")
        self.assertEqual(protect.event_id, "evt-proposed-protect")
        self.assertEqual(protect.severity, "protect")
        self.assertIn("保护建议", protect.message)
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)
        self.assertEqual(len(run.events), before_events)
        self.assertEqual(demo.read_demo()["risk"]["state"], "monitoring")

    def test_apply_false_protect_on_existing_warning_reuses_event_id(self) -> None:
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        warn = self.apply(self.observation("evt-warning-existing"), "warn")
        self.assertEqual(warn.status, "applied")
        run.mock_signal = 0.75
        run.mock_threshold_since = monotonic() - 2.0
        observation = self.observation("evt-protect-proposal")
        proposed = self.apply(observation, "protect", apply=False)
        self.assertTrue(proposed.allowed)
        self.assertEqual(proposed.status, "proposed")
        self.assertEqual(proposed.event_id, "evt-warning-existing")
        self.assertEqual(proposed.incident, {
            "event_id": "evt-warning-existing", "device_id": "tokamak-01",
            "severity": "warning", "source": "agent",
        })
        self.assertEqual(run.tearing_mode.id, "evt-warning-existing")
        self.assertEqual(run.tearing_mode.severity, "warning")
        self.assertIsNone(run.fault_at)

    def test_warn_applies_event_and_all_read_models_agree(self) -> None:
        run = self.start_demo(scenario="auto_tearing_mode", demand_mw=6.0, signal=0.4)
        event_id = "evt-warn-consistency"
        observation = self.observation(event_id)
        metadata = {
            "event_id": event_id, "audit_id": "audit-warn-consistency",
            "source": "model", "trigger": "manual", "stage": "policy",
        }
        result = self.apply(
            observation, "warn", confidence=0.92, reason="信号超过预警阈值", metadata=metadata,
        )
        self.assertTrue(result.allowed)
        self.assertEqual(result.status, "applied")
        self.assertEqual(result.action, "trigger_tearing_warning")
        self.assertEqual(result.event_id, event_id)
        self.assertEqual(result.severity, "warn")
        self.assertEqual(result.message, "策略层已执行撕裂模预警：保持当前工况并观察。")
        self.assertEqual(result.incident, {
            "event_id": event_id, "device_id": "tokamak-01",
            "severity": "warning", "source": "agent",
        })
        self.assertIsNotNone(run.tearing_mode)
        assert run.tearing_mode is not None
        self.assertEqual(run.tearing_mode.id, event_id)
        self.assertEqual(run.tearing_mode.severity, "warning")
        self.assertEqual(run.tearing_mode.source, "agent")
        self.assertEqual(run.tearing_mode.device_id, "tokamak-01")
        self.assertIsNone(run.tearing_mode.warning_until)
        self.assertIsNone(run.fault_at)

        demo_frame = demo.read_demo()
        risk = demo_frame["risk"]
        self.assertEqual(risk["state"], "warning")
        self.assertEqual(risk["event_id"], event_id)
        self.assertEqual(risk["device_id"], "tokamak-01")
        self.assertEqual(risk["source"], "agent")
        self.assertIn("撕裂模预警", risk["summary"])
        self.assertIsNone(risk["fault_time_seconds"])
        self.assertEqual(demo.read_supply()["risk"], risk)

        agents = device_agents.list_device_agents()
        self.assertEqual(agents["run_id"], run.id)
        self.assertTrue(agents["active"])
        self.assertEqual(agents["scenario"], "auto_tearing_mode")
        self.assertFalse(agents["ai_takeover"])
        self.assertFalse(agents["protection_used"])
        events = [event for event in agents["events"] if event.get("event_id") == event_id]
        self.assertEqual([event["actor"] for event in events], ["磁体子 Agent", "等离子体 Agent"])
        for event in events:
            self.assertEqual(event["ai"], metadata)
            self.assertEqual(event["source"], "agent")
            self.assertEqual(event["severity"], "warning")
            self.assertIsNotNone(event["snapshot"])
        self.assertEqual(events[0]["event"], "系统管理 Agent 检测到撕裂模风险，触发预警。")
        self.assertEqual(events[1]["event"], "已上报预警，保持当前工况并持续观察。")
        self.assertEqual(run.events, agents["events"])
        tokamak = next(item for item in agents["devices"] if item["device"]["id"] == "tokamak-01")
        self.assertEqual(tokamak["plasma"]["status"], "warning")
        self.assertEqual(tokamak["plasma"]["children"][0]["status"], "fault_signal")
        self.assertTrue(tokamak["tearing_warning"])
        self.assertFalse(tokamak["can_inject_tearing_mode"])
        self.assertEqual(tokamak["plasma"]["children"][0]["parameters"]["mock_tearing_signal"], 0.4)

    def test_warn_then_protect_reuses_event_id_and_changes_power(self) -> None:
        run = self.start_demo(scenario="auto_tearing_mode", demand_mw=6.0, signal=0.4)
        warn_id = "evt-warn-chain"
        warn_metadata = {"event_id": warn_id, "audit_id": "audit-warn-chain", "source": "model"}
        warn = self.apply(
            self.observation(warn_id), "warn", confidence=0.92, reason="预警", metadata=warn_metadata,
        )
        self.assertEqual(warn.status, "applied")
        self.assertEqual(warn.event_id, warn_id)
        before = demo.frame_at(run, monotonic(), observe_mock=False)
        self.assertEqual(before["risk"]["state"], "warning")
        before_generation = before["grid"]["generation_mw"]
        before_deficit = before["grid"]["generation_deficit_mw"]

        run.mock_signal = 0.75
        run.mock_threshold_since = monotonic() - 2.0
        protect_observation = self.observation("evt-protect-chain")
        protect_metadata = {
            "event_id": "evt-protect-chain", "audit_id": "audit-protect-chain",
            "source": "model",
        }
        protect = self.apply(
            protect_observation, "protect", confidence=0.96, reason="升级保护",
            metadata=protect_metadata,
        )
        self.assertTrue(protect.allowed)
        self.assertEqual(protect.status, "applied")
        self.assertEqual(protect.action, "trigger_tearing_protection")
        self.assertEqual(protect.event_id, warn_id)
        self.assertEqual(protect.severity, "protect")
        self.assertEqual(protect.incident, {
            "event_id": warn_id, "device_id": "tokamak-01",
            "severity": "protection", "source": "agent",
        })
        self.assertIsNotNone(run.tearing_mode)
        assert run.tearing_mode is not None
        self.assertEqual(run.tearing_mode.id, warn_id)
        self.assertEqual(run.tearing_mode.severity, "protection")
        self.assertEqual(run.tearing_mode.source, "agent")
        self.assertIsNotNone(run.fault_at)

        after = demo.frame_at(run, monotonic() + 3.5, observe_mock=False)
        self.assertEqual(after["risk"]["state"], "protection")
        self.assertEqual(after["risk"]["event_id"], warn_id)
        self.assertEqual(after["risk"]["source"], "agent")
        self.assertIsNotNone(after["risk"]["fault_time_seconds"])
        self.assertIn("撕裂模保护降功率", after["risk"]["summary"])
        self.assertLess(after["grid"]["generation_mw"], before_generation)
        self.assertGreater(after["grid"]["generation_deficit_mw"], before_deficit)
        self.assertGreater(after["grid"]["storage"]["discharge_mw"], 0.0)
        self.assertEqual(demo.read_demo()["risk"]["event_id"], warn_id)
        supply = demo.read_supply()
        self.assertEqual(supply["risk"]["state"], "protection")
        self.assertEqual(supply["risk"]["event_id"], warn_id)

        agents = device_agents.list_device_agents()
        self.assertTrue(agents["protection_used"])
        self.assertFalse(agents["ai_takeover"])
        ai_events = [
            event for event in agents["events"]
            if event.get("event_id") == warn_id and event.get("ai")
        ]
        self.assertEqual(len(ai_events), 5)
        self.assertEqual(
            [event["actor"] for event in ai_events],
            ["磁体子 Agent", "等离子体 Agent", "磁体子 Agent", "安全子 Agent", "等离子体 Agent"],
        )
        self.assertEqual(ai_events[0]["ai"], warn_metadata)
        self.assertEqual(ai_events[1]["ai"], warn_metadata)
        for event in ai_events[2:]:
            self.assertEqual(event["ai"], protect_metadata)
        self.assertEqual(ai_events[0]["event"], "系统管理 Agent 检测到撕裂模风险，触发预警。")
        self.assertEqual(ai_events[2]["event"], "系统管理 Agent 判断撕裂模风险升级，触发保护降功率。")
        self.assertEqual(ai_events[3]["event"], "触发模拟保护降功率，锁定后续脉冲。")
        tokamak = next(item for item in agents["devices"] if item["device"]["id"] == "tokamak-01")
        self.assertEqual(tokamak["plasma"]["status"], "protecting")
        self.assertFalse(tokamak["tearing_warning"])
        self.assertTrue(tokamak["plasma"]["children"][0]["parameters"]["tearing_mode_injected"])
        self.assertIn(tokamak["phase"], {"ramp_down", "cooldown", "protected"})

    def test_existing_other_device_event_blocks_new_action(self) -> None:
        run = self.start_demo(scenario="manual")
        advance_pulse("tokamak-02", 11.0)
        demo.inject_tearing_mode(run.id, "tokamak-02", "warning")
        foreign = run.tearing_mode
        assert foreign is not None
        observation = self.observation("evt-foreign-incident")
        self.assertIsNotNone(observation.incident)
        assert observation.incident is not None
        self.assertEqual(observation.incident.device_id, "tokamak-02")
        before_events = len(run.events)
        result = self.apply(observation, "warn", metadata={"source": "model"})
        self.assertFalse(result.allowed)
        self.assertEqual(result.status, "denied")
        self.assertIn("已有其他装置（tokamak-02）", result.message)
        self.assertEqual(run.tearing_mode.device_id, "tokamak-02")
        self.assertEqual(run.tearing_mode.id, foreign.id)
        self.assertEqual(len(run.events), before_events)

    def test_already_protected_skips_all_actions(self) -> None:
        run = self.start_demo(scenario="manual")
        demo.inject_tearing_mode(run.id)
        incident = run.tearing_mode
        assert incident is not None
        fault_at = run.fault_at
        before_events = len(run.events)
        observation = self.observation("evt-after-protection")
        for decision in ("warn", "protect"):
            with self.subTest(decision=decision):
                result = self.apply(observation, decision)
                self.assertFalse(result.allowed)
                self.assertEqual(result.status, "skipped")
                self.assertIn("本轮已触发保护降功率", result.message)
                self.assertEqual(result.event_id, incident.id)
                self.assertEqual(result.severity, "protect")
                self.assertEqual(result.incident, {
                    "event_id": incident.id, "device_id": "tokamak-01",
                    "severity": "protection", "source": "operator",
                })
        self.assertEqual(run.tearing_mode.id, incident.id)
        self.assertEqual(run.fault_at, fault_at)
        self.assertEqual(len(run.events), before_events)
        self.assertEqual(demo.read_demo()["risk"]["state"], "protection")

    def test_existing_warning_is_skipped_and_reuses_event_id(self) -> None:
        run = self.start_demo(scenario="manual")
        demo.inject_tearing_mode(run.id, severity="warning")
        incident = run.tearing_mode
        assert incident is not None
        before_events = len(run.events)
        result = self.apply(self.observation("evt-duplicate-warning"), "warn")
        self.assertTrue(result.allowed)
        self.assertEqual(result.status, "skipped")
        self.assertEqual(result.action, "trigger_tearing_warning")
        self.assertEqual(result.event_id, incident.id)
        self.assertEqual(result.severity, "warn")
        self.assertIn("已有撕裂模预警", result.message)
        self.assertEqual(result.incident, {
            "event_id": incident.id, "device_id": "tokamak-01",
            "severity": "warning", "source": "operator",
        })
        self.assertEqual(run.tearing_mode.id, incident.id)
        self.assertEqual(run.tearing_mode.severity, "warning")
        self.assertEqual(len(run.events), before_events)

    def test_stale_observation_is_denied_after_demo_replaced(self) -> None:
        first_run = self.start_demo(scenario="manual")
        stale_observation = self.observation("evt-stale")
        demo.stop_demo(first_run.id)
        second_run = self.start_demo(scenario="manual", advance=0.0)
        self.assertNotEqual(second_run.id, first_run.id)
        result = self.apply(stale_observation, "warn")
        self.assertFalse(result.allowed)
        self.assertEqual(result.status, "denied")
        self.assertIn("未启动或已结束", result.message)
        self.assertIsNone(second_run.tearing_mode)
        self.assertIsNone(second_run.fault_at)

    def test_auto_guard_denies_warn_below_signal_threshold(self) -> None:
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.2)
        result = self.apply(self.observation("evt-early-warn"), "warn", confidence=0.95)
        self.assertFalse(result.allowed)
        self.assertEqual(result.status, "denied")
        self.assertIn("尚未达到预警阈值 0.35", result.message)
        self.assertIsNone(run.tearing_mode)
        self.assertEqual(demo.read_demo()["risk"]["state"], "monitoring")

    def test_auto_guard_denies_protect_below_signal_threshold(self) -> None:
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        result = self.apply(self.observation("evt-early-protect"), "protect", confidence=0.95)
        self.assertFalse(result.allowed)
        self.assertEqual(result.status, "denied")
        self.assertIn("尚未达到保护阈值 0.70", result.message)
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)

    def test_auto_guard_denies_protect_without_dwell(self) -> None:
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.75)
        run.mock_threshold_since = monotonic()
        result = self.apply(self.observation("evt-no-dwell"), "protect", confidence=0.95)
        self.assertFalse(result.allowed)
        self.assertEqual(result.status, "denied")
        self.assertIn("持续时间不足 1 演示秒", result.message)
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)

    def test_auto_guard_allows_warn_at_exact_threshold(self) -> None:
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.35)
        result = self.apply(self.observation("evt-exact-warn"), "warn", confidence=0.9)
        self.assertTrue(result.allowed)
        self.assertEqual(result.status, "applied")
        self.assertEqual(result.event_id, "evt-exact-warn")
        self.assertEqual(run.tearing_mode.id, "evt-exact-warn")
        self.assertEqual(run.tearing_mode.severity, "warning")

    def test_protect_at_threshold_with_dwell_uses_observation_event_id(self) -> None:
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.70, dwell=1.5)
        observation = self.observation("evt-protect-fresh")
        result = self.apply(observation, "protect", confidence=0.95)
        self.assertTrue(result.allowed)
        self.assertEqual(result.status, "applied")
        self.assertEqual(result.action, "trigger_tearing_protection")
        self.assertEqual(result.event_id, "evt-protect-fresh")
        self.assertEqual(result.incident, {
            "event_id": "evt-protect-fresh", "device_id": "tokamak-01",
            "severity": "protection", "source": "agent",
        })
        self.assertIsNotNone(run.tearing_mode)
        assert run.tearing_mode is not None
        self.assertEqual(run.tearing_mode.id, "evt-protect-fresh")
        self.assertEqual(run.tearing_mode.severity, "protection")
        self.assertIsNotNone(run.fault_at)
        risk = demo.read_demo()["risk"]
        self.assertEqual(risk["state"], "protection")
        self.assertEqual(risk["event_id"], "evt-protect-fresh")
        self.assertEqual(risk["source"], "agent")

    def test_policy_guard_can_be_disabled(self) -> None:
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.2)
        config = self.config(policy_guard=False)
        warn = self.apply(self.observation("evt-unguarded-warn"), "warn", confidence=0.9, config=config)
        self.assertTrue(warn.allowed)
        self.assertEqual(warn.status, "applied")
        self.assertEqual(run.tearing_mode.id, "evt-unguarded-warn")
        run.mock_signal = 0.4
        run.mock_threshold_since = None
        protect = self.apply(
            self.observation("evt-unguarded-protect"), "protect", confidence=0.9, config=config,
        )
        self.assertTrue(protect.allowed)
        self.assertEqual(protect.status, "applied")
        # Guard disabled: protection escalates the existing warning even though
        # signal is below 0.70 and dwell is unset.
        self.assertEqual(protect.event_id, "evt-unguarded-warn")
        self.assertEqual(run.tearing_mode.severity, "protection")
        self.assertIsNotNone(run.fault_at)


# ---------------------------------------------------------------------------
# Whitelisted tools
# ---------------------------------------------------------------------------


class ToolWhitelistTest(AITestCase):
    """Tools are whitelisted, read-only where advertised, and never bypass policy."""

    EXPECTED_TOOLS = {
        "read_device_telemetry", "read_all_telemetry", "read_device_agent", "read_city_supply",
        "propose_protection", "trigger_tearing_warning", "trigger_tearing_protection",
        "record_agent_event",
    }

    def context(self, run=None, *, device_id: str = "tokamak-01", event_id: str = "evt-tool") -> ToolContext:
        return ToolContext(
            event_id=event_id,
            target_device_id=device_id,
            run_id=run.id if run is not None else None,
            trigger="manual",
            apply=True,
            config=AIConfig(requested_mode="mock", mode="mock"),
            ai_metadata={"source": "model", "event_id": event_id, "stage": "tool"},
        )

    def test_definitions_are_whitelisted_and_deep_copied(self) -> None:
        self.assertEqual(TOOL_NAMES, frozenset(self.EXPECTED_TOOLS))
        self.assertEqual({item["function"]["name"] for item in TOOL_DEFINITIONS}, self.EXPECTED_TOOLS)
        for item in TOOL_DEFINITIONS:
            self.assertEqual(item["type"], "function")
            function = item["function"]
            self.assertTrue(function["description"].strip())
            self.assertEqual(function["parameters"]["type"], "object")
            self.assertIs(function["parameters"]["additionalProperties"], False)
            self.assertIsInstance(function["parameters"]["properties"], dict)
            for required in function["parameters"]["required"]:
                self.assertIn(required, function["parameters"]["properties"])
        copied = tool_definitions()
        copied[0]["function"]["description"] = "被篡改"
        copied[0]["function"]["name"] = "hacked"
        self.assertNotEqual(TOOL_DEFINITIONS[0]["function"]["description"], "被篡改")
        self.assertIn(TOOL_DEFINITIONS[0]["function"]["name"], self.EXPECTED_TOOLS)
        self.assertNotIn("hacked", TOOL_NAMES)

    def test_unknown_tool_is_rejected_without_raising(self) -> None:
        for name in ("shell", "run_command", "", "read_device_telemetry "):
            with self.subTest(name=name):
                execution = execute_tool(name, {"command": "whoami"}, self.context())
                self.assertFalse(execution.ok)
                self.assertFalse(execution.proposed)
                self.assertFalse(execution.result["ok"])
                self.assertIn("白名单", execution.result["error"])
                self.assertIn("拒绝未知工具", execution.summary)

    def test_read_tools_return_snapshots_and_do_not_mutate(self) -> None:
        run = self.start_demo(scenario="auto_tearing_mode", demand_mw=6.0, signal=0.4)
        context = self.context(run)
        before_events = len(run.events)
        before_signal = run.mock_signal

        telemetry = execute_tool("read_device_telemetry", {"device_id": "tokamak-01"}, context)
        self.assertTrue(telemetry.ok)
        self.assertFalse(telemetry.proposed)
        self.assertEqual(telemetry.result["device"]["id"], "tokamak-01")
        self.assertEqual(telemetry.result["phase"], "flat_top")
        self.assertEqual(telemetry.result["demo"]["run_id"], run.id)
        self.assertGreater(telemetry.result["outputs"]["net_electric_mwe"], 0.0)
        self.assertIn("托卡马克 01", telemetry.summary)
        self.assertIn("净出力", telemetry.summary)

        default_target = execute_tool("read_device_telemetry", {}, context)
        self.assertTrue(default_target.ok)
        self.assertEqual(default_target.result["device"]["id"], "tokamak-01")

        all_telemetry = execute_tool("read_all_telemetry", None, context)
        self.assertTrue(all_telemetry.ok)
        self.assertEqual(len(all_telemetry.result["devices"]), len(digital_twin.DEVICES))
        self.assertIn("读取全部 4 台装置遥测", all_telemetry.summary)

        agent = execute_tool("read_device_agent", {"device_id": "tokamak-01"}, context)
        self.assertTrue(agent.ok)
        self.assertEqual(agent.result["device"]["id"], "tokamak-01")
        self.assertEqual(agent.result["run_id"], run.id)
        self.assertEqual(agent.result["plasma"]["id"], "tokamak-01:plasma")
        self.assertEqual(
            [child["role"] for child in agent.result["plasma"]["children"]],
            ["magnet", "thermal", "electrical", "safety"],
        )
        self.assertFalse(agent.result["can_inject_tearing_mode"])

        supply = execute_tool("read_city_supply", {}, context)
        self.assertTrue(supply.ok)
        self.assertTrue(supply.result["active"])
        self.assertEqual(supply.result["run_id"], run.id)
        self.assertEqual(supply.result["city"]["demand_mw"], 6.0)
        self.assertEqual(supply.result["risk"]["state"], "monitoring")
        self.assertIn("读取城市供电：需求 6.0 MW", supply.summary)

        # Read tools are strictly observational.
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)
        self.assertEqual(run.mock_signal, before_signal)
        self.assertEqual(len(run.events), before_events)

    def test_read_tool_errors_are_contained(self) -> None:
        run = self.start_demo(scenario="manual")
        context = self.context(run)
        cases = (
            ("read_device_telemetry", {"device_id": "ghost"}, "Unknown fusion device"),
            ("read_device_telemetry", {"device_id": ""}, "device_id"),
            ("read_device_telemetry", {"device_id": 7}, "device_id"),
            ("read_device_agent", {"device_id": "ghost"}, "Unknown fusion device"),
        )
        for name, arguments, expected in cases:
            with self.subTest(name=name, arguments=arguments):
                execution = execute_tool(name, arguments, context)
                self.assertFalse(execution.ok)
                self.assertFalse(execution.proposed)
                self.assertFalse(execution.result["ok"])
                self.assertIn(expected, execution.result["error"])
                self.assertIn("执行失败", execution.summary)

    def test_proposal_tools_only_register_proposals(self) -> None:
        run = self.start_demo(scenario="manual")
        context = self.context(run)
        before_events = len(run.events)
        for name in ("propose_protection", "trigger_tearing_warning", "trigger_tearing_protection"):
            with self.subTest(name=name):
                execution = execute_tool(name, {"reason": "验证提案"}, context)
                self.assertTrue(execution.ok)
                self.assertTrue(execution.proposed)
                self.assertEqual(execution.result["status"], "proposed")
                self.assertEqual(execution.result["action"], name)
                self.assertEqual(execution.result["device_id"], "tokamak-01")
                self.assertEqual(execution.result["event_id"], context.event_id)
                self.assertEqual(execution.result["reason"], "验证提案")
                self.assertIn("策略层", execution.result["policy"])
                self.assertIn("等待策略层确认", execution.summary)
        explicit = execute_tool(
            "trigger_tearing_warning", {"device_id": "tokamak-02"}, context,
        )
        self.assertTrue(explicit.proposed)
        self.assertEqual(explicit.result["device_id"], "tokamak-02")
        self.assertEqual(explicit.result["reason"], "模型请求")
        long_reason = "原因" * 400
        truncated = execute_tool("propose_protection", {"reason": long_reason}, context)
        self.assertEqual(len(truncated.result["reason"]), 500)
        # Proposals never change the demonstration or write events.
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)
        self.assertEqual(len(run.events), before_events)

    def test_record_agent_event_requires_active_demo_and_attaches_ai_metadata(self) -> None:
        context = self.context(None)
        inactive = execute_tool("record_agent_event", {"message": "未启动"}, context)
        self.assertFalse(inactive.ok)
        self.assertFalse(inactive.result["ok"])
        self.assertIn("演示未启动", inactive.summary)

        run = self.start_demo(scenario="manual")
        active_context = self.context(run, event_id="evt-record")
        recorded = execute_tool("record_agent_event", {"message": "  测试事件记录  "}, active_context)
        self.assertTrue(recorded.ok)
        self.assertEqual(recorded.result, {
            "ok": True, "event_id": "evt-record", "message": "测试事件记录",
        })
        self.assertEqual(recorded.summary, "已写入统一事件记录。")
        last = run.events[-1]
        self.assertEqual(last["actor"], "系统管理 Agent")
        self.assertEqual(last["event"], "测试事件记录")
        self.assertEqual(last["ai"], active_context.ai_metadata)
        self.assertIsNotNone(last["snapshot"])
        self.assertEqual(last["snapshot"]["phase"], "flat_top")

        stale_context = self.context(run, event_id="evt-stale-record")
        stale_context.run_id = "another-run"
        stale = execute_tool("record_agent_event", {"message": "过期"}, stale_context)
        self.assertFalse(stale.ok)
        self.assertIn("演示已替换", stale.summary)

        for arguments in ({}, {"message": "   "}, {"message": 5}):
            with self.subTest(arguments=arguments):
                invalid = execute_tool("record_agent_event", arguments, active_context)
                self.assertFalse(invalid.ok)
                self.assertIn("message", invalid.result["error"])

        long_message = "长" * 350
        truncated = execute_tool("record_agent_event", {"message": long_message}, active_context)
        self.assertTrue(truncated.ok)
        self.assertEqual(len(truncated.result["message"]), 300)
        self.assertEqual(run.events[-1]["event"], "长" * 300)


# ---------------------------------------------------------------------------
# Orchestrator: sub-agents, Coordinator tool loop, policy, events, fallback
# ---------------------------------------------------------------------------


class OrchestratorModelPathTest(AITestCase):
    """run_analysis() with an injected FakeProvider (no network access)."""

    def live_env(self, **overrides: str) -> None:
        self.use_env(
            FAS_AI_MODE="live",
            FAS_AI_API_KEY=DUMMY_KEY,
            FAS_AI_MODEL="deepseek-flash",
            **overrides,
        )

    def run_with_fake(
        self, fake: FakeProvider, *, target: str | None = "tokamak-01",
        run_id: str | None = None, trigger: str = "manual", apply: bool = True,
    ):
        with patch("backend.ai.orchestrator.build_provider", return_value=fake):
            return run_analysis(
                target_device_id=target, run_id=run_id, apply=apply, trigger=trigger,
            )

    def system_ai_event(self, event_id: str) -> dict:
        events = device_agents.list_device_agents()["events"]
        matches = [
            event for event in events
            if event.get("ai") and event.get("actor") == "系统管理 Agent"
            and event.get("ai", {}).get("event_id") == event_id
        ]
        self.assertEqual(len(matches), 1, "应恰好有一条系统管理 Agent 汇总事件")
        return matches[0]

    def test_model_path_runs_subagents_tools_and_policy(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="auto_tearing_mode", demand_mw=6.0, signal=0.4)
        run.ai_auto_defer = True
        run.ai_auto_deadline = monotonic() + 60
        fake = FakeProvider(
            [
                {
                    "kind": "tool",
                    "calls": [
                        {"id": "call-city", "name": "read_city_supply", "arguments": {}},
                        {
                            "id": "call-agent", "name": "read_device_agent",
                            "arguments": {"device_id": "tokamak-01"},
                        },
                        {
                            "id": "call-warn", "name": "trigger_tearing_warning",
                            "arguments": {"reason": "提案：信号上升"},
                        },
                    ],
                },
                {
                    "kind": "final", "decision": "warn", "confidence": 0.86,
                    "reason": "协调器判断预警。", "handoff": "safety",
                },
            ],
            subagent_answers={
                "magnet": {
                    "decision": "warn", "evidence": ["信号 0.40", "热储能稳定"],
                    "recommendation": "上报预警并准备保护。",
                },
                "safety": {"decision": "warn", "evidence": ["安全证据"], "recommendation": "上报预警"},
            },
        )

        result = self.run_with_fake(fake, run_id=run.id, trigger="auto")

        # --- result identity ------------------------------------------------
        self.assertRegex(result.event_id, r"^[0-9a-f]{32}$")
        self.assertRegex(result.audit_id, r"^[0-9a-f]{32}$")
        self.assertNotEqual(result.event_id, result.audit_id)
        self.assertEqual(result.source, "model")
        self.assertFalse(result.fallback)
        self.assertIsNone(result.fallback_reason)
        self.assertEqual(result.mode, "live")
        self.assertEqual(result.requested_mode, "live")
        self.assertEqual(result.provider, "deepseek")
        self.assertEqual(result.model, "deepseek-flash")
        self.assertEqual(result.trigger, "auto")
        self.assertEqual(result.target_device_id, "tokamak-01")
        self.assertEqual(result.run_id, run.id)
        self.assertEqual(result.decision, "warn")
        self.assertEqual(result.confidence, 0.86)
        self.assertEqual(result.reason, "协调器判断预警。")
        self.assertEqual(result.handoff, "safety")
        self.assertFalse(result.takeover)
        self.assertGreaterEqual(result.elapsed_ms, 0)
        self.assertTrue(result.started_at)
        self.assertTrue(result.finished_at)

        # --- findings: five roles in fixed order ---------------------------
        self.assertEqual([finding.role for finding in result.findings], EXPECTED_ROLES)
        self.assertEqual(
            [finding.severity for finding in result.findings],
            ["observe", "warn", "observe", "observe", "warn"],
        )
        for finding in result.findings:
            self.assertEqual(finding.event_id, result.event_id)
            self.assertEqual(finding.device_id, "tokamak-01")
            self.assertEqual(finding.confidence, 0.90)
            self.assertTrue(finding.evidence)
            self.assertTrue(finding.recommendation)
        self.assertEqual(result.findings[1].evidence, ["信号 0.40", "热储能稳定"])
        self.assertEqual(result.findings[1].recommendation, "上报预警并准备保护。")

        # --- provider call graph: plasma -> (parallel) -> safety -> coord --
        self.assertEqual(len(fake.calls), 7)
        self.assertEqual(len(fake.subagent_calls), 5)
        self.assertEqual(len(fake.coordinator_calls), 2)
        self.assertEqual(fake.calls[0]["role"], "plasma")
        self.assertEqual(fake.calls[4]["role"], "safety")
        self.assertEqual(
            {call["role"] for call in fake.calls[1:4]}, {"magnet", "thermal", "electrical"},
        )
        for call in fake.subagent_calls:
            self.assertEqual(call["tools"], [])
            self.assertEqual(call["event_id"], result.event_id)
            self.assertIn("子 Agent", call["system"])
            self.assertNotIn("Coordinator", call["system"])
        self.assertEqual(
            fake.calls[5]["kind"], "coordinator",
        )
        safety_payload = fake.calls[4]["payload"]
        self.assertEqual(safety_payload["role"], "safety")
        prior = safety_payload["sub_agent_findings"]
        self.assertEqual([item["role"] for item in prior], EXPECTED_ROLES[:4])
        self.assertEqual(
            [item["severity"] for item in prior], ["observe", "warn", "observe", "observe"],
        )
        self.assertTrue(all(item["event_id"] == result.event_id for item in prior))
        self.assertEqual(safety_payload["mock_tearing_signal"], 0.4)
        self.assertEqual(safety_payload["allowed_actions"], ["observe", "warn", "protect"])
        self.assertFalse(safety_payload["takeover"])
        self.assertFalse(safety_payload["protection_used"])

        # --- Coordinator: tool turn -> tool results -> final JSON ----------
        expected_tools = [item["function"]["name"] for item in TOOL_DEFINITIONS]
        self.assertEqual(fake.coordinator_calls[0]["tools"], expected_tools)
        self.assertTrue(fake.coordinator_calls[1]["tools"])
        first_payload = fake.coordinator_calls[0]["payload"]
        self.assertEqual(first_payload["event_id"], result.event_id)
        self.assertEqual(first_payload["target_device_id"], "tokamak-01")
        self.assertEqual(
            [item["role"] for item in first_payload["sub_agent_findings"]], EXPECTED_ROLES,
        )
        self.assertEqual(first_payload["constraints"], {
            "min_confidence": 0.60,
            "allowed_actions": ["observe", "warn", "protect"],
            "scenario": "auto_tearing_mode",
            "protection_used": False,
            "takeover": False,
            "policy_guard": True,
        })
        self.assertIn("请先调用至少一个只读工具", first_payload["instruction"])

        second_input = fake.coordinator_calls[1]["input"]
        self.assertEqual(
            [message["role"] for message in second_input],
            ["user", "assistant", "tool", "tool", "tool", "user"],
        )
        assistant_turn = second_input[1]
        self.assertEqual(
            [call["id"] for call in assistant_turn["tool_calls"]],
            ["call-city", "call-agent", "call-warn"],
        )
        self.assertEqual(
            [call["name"] for call in assistant_turn["tool_calls"]],
            ["read_city_supply", "read_device_agent", "trigger_tearing_warning"],
        )
        self.assertEqual(assistant_turn["tool_calls"][1]["arguments"], {"device_id": "tokamak-01"})
        tool_messages = [message for message in second_input if message["role"] == "tool"]
        self.assertEqual(
            [message["tool_call_id"] for message in tool_messages],
            ["call-city", "call-agent", "call-warn"],
        )
        self.assertEqual(
            [message["name"] for message in tool_messages],
            ["read_city_supply", "read_device_agent", "trigger_tearing_warning"],
        )
        city_result = json.loads(tool_messages[0]["content"])
        self.assertTrue(city_result["active"])
        self.assertEqual(city_result["run_id"], run.id)
        self.assertEqual(city_result["risk"]["state"], "monitoring")
        self.assertEqual(city_result["city"]["demand_mw"], 6.0)
        agent_result = json.loads(tool_messages[1]["content"])
        self.assertEqual(agent_result["device"]["id"], "tokamak-01")
        self.assertEqual(agent_result["run_id"], run.id)
        self.assertEqual(agent_result["plasma"]["id"], "tokamak-01:plasma")
        proposal_result = json.loads(tool_messages[2]["content"])
        self.assertEqual(proposal_result["status"], "proposed")
        self.assertEqual(proposal_result["action"], "trigger_tearing_warning")
        self.assertEqual(proposal_result["event_id"], result.event_id)
        self.assertEqual(proposal_result["device_id"], "tokamak-01")
        self.assertIn("工具结果已返回", second_input[-1]["content"])
        self.assertIn("不要重复调用", second_input[-1]["content"])
        self.assertEqual(second_input[0]["content"], fake.coordinator_calls[0]["input"][0]["content"])

        # --- recorded tool calls -------------------------------------------
        self.assertEqual(
            [(record.id, record.name) for record in result.tool_calls],
            [
                ("call-city", "read_city_supply"),
                ("call-agent", "read_device_agent"),
                ("call-warn", "trigger_tearing_warning"),
            ],
        )
        city_record, agent_record, warn_record = result.tool_calls
        self.assertTrue(city_record.ok)
        self.assertFalse(city_record.proposed)
        self.assertEqual(city_record.arguments, {})
        self.assertIn("读取城市供电：需求 6.0 MW", city_record.summary)
        self.assertTrue(agent_record.ok)
        self.assertFalse(agent_record.proposed)
        self.assertEqual(agent_record.arguments, {"device_id": "tokamak-01"})
        self.assertEqual(agent_record.summary, "读取 tokamak-01 的 Agent 树与事件。")
        self.assertTrue(warn_record.ok)
        self.assertTrue(warn_record.proposed)
        self.assertEqual(warn_record.arguments, {"reason": "提案：信号上升"})
        self.assertIn("提议对 tokamak-01 触发撕裂模预警", warn_record.summary)

        # --- policy applied with the same event ID -------------------------
        self.assertTrue(result.policy.allowed)
        self.assertEqual(result.policy.status, "applied")
        self.assertEqual(result.policy.action, "trigger_tearing_warning")
        self.assertEqual(result.policy.event_id, result.event_id)
        self.assertEqual(result.policy.severity, "warn")
        self.assertEqual(result.policy.incident, {
            "event_id": result.event_id, "device_id": "tokamak-01",
            "severity": "warning", "source": "agent",
        })
        self.assertIsNotNone(run.tearing_mode)
        assert run.tearing_mode is not None
        self.assertEqual(run.tearing_mode.id, result.event_id)
        self.assertEqual(run.tearing_mode.severity, "warning")
        self.assertEqual(run.tearing_mode.source, "agent")
        self.assertIsNone(run.fault_at)

        # --- same event ID through every read model ------------------------
        risk = demo.read_demo()["risk"]
        self.assertEqual(risk["state"], "warning")
        self.assertEqual(risk["event_id"], result.event_id)
        self.assertEqual(demo.read_supply()["risk"]["event_id"], result.event_id)
        agents = device_agents.list_device_agents()
        self.assertEqual(agents["run_id"], run.id)
        self.assertFalse(agents["protection_used"])
        ai_events = [
            event for event in agents["events"]
            if event.get("ai", {}).get("event_id") == result.event_id
        ]
        self.assertEqual(
            [event["actor"] for event in ai_events],
            ["磁体子 Agent", "等离子体 Agent", "系统管理 Agent"],
        )
        self.assertTrue(all(event["event_id"] == result.event_id for event in ai_events))

        # --- AI Mission event and metadata ---------------------------------
        system_event = self.system_ai_event(result.event_id)
        expected_tool_names = ["read_city_supply", "read_device_agent", "trigger_tearing_warning"]
        ai = system_event["ai"]
        self.assertEqual(ai, {
            "event_id": result.event_id,
            "audit_id": result.audit_id,
            "trigger": "auto",
            "mode": "live",
            "requested_mode": "live",
            "provider": "deepseek",
            "model": "deepseek-flash",
            "source": "model",
            "fallback": False,
            "fallback_reason": None,
            "decision": "warn",
            "confidence": 0.86,
            "reason": "协调器判断预警。",
            "handoff": "safety",
            "target_device_id": "tokamak-01",
            "tool_calls": expected_tool_names,
            "policy_action": "trigger_tearing_warning",
            "policy_status": "applied",
            "policy_event_id": result.event_id,
        })
        self.assertIn(
            "deepseek/deepseek-flash 系统管理 Agent 分析完成：建议 预警（置信度 0.86）。协调器判断预警。",
            system_event["event"],
        )
        self.assertIn("策略层已执行：策略层已执行撕裂模预警：保持当前工况并观察。", system_event["event"])
        self.assertEqual(system_event["event_id"], result.event_id)
        self.assertEqual(system_event["source"], "agent")
        self.assertEqual(system_event["severity"], "warning")
        for event in ai_events:
            self.assertEqual(event["ai"]["source"], "model")
            self.assertEqual(event["ai"]["policy_status"], "applied")
            self.assertEqual(event["ai"]["tool_calls"], expected_tool_names)

        # --- auto management lease refreshed after a model warning ---------
        self.assertTrue(run.ai_auto_defer)
        self.assertFalse(run.ai_auto_disabled)
        self.assertGreater(run.ai_auto_deadline, monotonic() + 20.0)

        # --- audit + no key leakage ----------------------------------------
        last = audit_log.last()
        assert last is not None
        self.assertEqual(last["audit_id"], result.audit_id)
        self.assertEqual(last["event_id"], result.event_id)
        self.assertEqual(last["source"], "model")
        self.assertFalse(last["fallback"])
        self.assertEqual(last["policy"]["status"], "applied")
        self.assertEqual(len(last["findings"]), 5)
        self.assertEqual(
            [record["name"] for record in last["tool_calls"]], expected_tool_names,
        )
        dumped = json.dumps(
            {"result": result.model_dump(mode="json"), "events": agents["events"]},
            ensure_ascii=False, default=str,
        )
        self.assertNotIn(DUMMY_KEY, dumped)

    def test_final_json_tool_calls_are_recorded_and_duplicates_skipped(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        fake = FakeProvider([{
            "kind": "final", "decision": "warn", "confidence": 0.90, "reason": "最终 JSON 携带提案。",
            "tool_calls": [
                {"name": "propose_protection", "arguments": {"reason": "建议保护"}},
                {"name": "read_city_supply", "arguments": {}},
                {"name": "read_city_supply", "arguments": {}},
                {"name": "trigger_tearing_warning", "arguments": {"reason": "登记预警提案"}},
            ],
        }])
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(len(fake.coordinator_calls), 1)
        self.assertEqual(
            [record.name for record in result.tool_calls],
            ["propose_protection", "read_city_supply", "trigger_tearing_warning"],
        )
        self.assertTrue(result.tool_calls[0].proposed)
        self.assertFalse(result.tool_calls[1].proposed)
        self.assertTrue(result.tool_calls[2].proposed)
        self.assertEqual(result.source, "model")
        self.assertFalse(result.fallback)
        # The final JSON's tool calls never bypass the policy layer.
        self.assertEqual(result.policy.status, "applied")
        self.assertEqual(result.policy.action, "trigger_tearing_warning")
        self.assertEqual(run.tearing_mode.severity, "warning")
        self.assertIsNone(run.fault_at)
        self.assertEqual(run.tearing_mode.id, result.event_id)

    def test_multi_round_tool_loop_forces_final_json_turn(self) -> None:
        self.live_env(FAS_AI_MAX_TOOL_ROUNDS="2")
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        fake = FakeProvider([
            {"kind": "tool", "calls": [
                {"id": "call-1", "name": "read_city_supply", "arguments": {}},
            ]},
            {"kind": "tool", "calls": [
                {"id": "call-2", "name": "read_device_telemetry", "arguments": {"device_id": "tokamak-01"}},
            ]},
            {"kind": "final", "decision": "warn", "confidence": 0.84, "reason": "两轮工具后决定预警。"},
        ])
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(len(fake.coordinator_calls), 3)
        self.assertEqual([len(call["tools"]) for call in fake.coordinator_calls], [8, 8, 0])
        first_input = fake.coordinator_calls[1]["input"]
        self.assertEqual(
            [message["role"] for message in first_input],
            ["user", "assistant", "tool", "user"],
        )
        self.assertEqual(first_input[1]["tool_calls"][0]["id"], "call-1")
        self.assertEqual(first_input[2]["tool_call_id"], "call-1")
        second_input = fake.coordinator_calls[2]["input"]
        self.assertEqual(
            [message["role"] for message in second_input],
            ["user", "assistant", "tool", "user", "assistant", "tool", "user"],
        )
        self.assertEqual(
            [message["tool_call_id"] for message in second_input if message["role"] == "tool"],
            ["call-1", "call-2"],
        )
        self.assertIn("工具结果已返回", second_input[-1]["content"])
        self.assertEqual(
            [(record.id, record.name) for record in result.tool_calls],
            [("call-1", "read_city_supply"), ("call-2", "read_device_telemetry")],
        )
        self.assertEqual(result.source, "model")
        self.assertFalse(result.fallback)
        self.assertEqual(result.decision, "warn")
        self.assertEqual(result.policy.status, "applied")
        self.assertEqual(run.tearing_mode.id, result.event_id)
        self.assertEqual(
            [finding.role for finding in result.findings], EXPECTED_ROLES,
        )

    def test_model_exceeding_tool_budget_falls_back(self) -> None:
        self.live_env(FAS_AI_MAX_TOOL_ROUNDS="1")
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        fake = FakeProvider([
            {"kind": "tool", "calls": [
                {"id": "call-1", "name": "read_city_supply", "arguments": {}},
            ]},
            # The second (tool-free) round still asks for a tool: invalid protocol.
            {"kind": "tool", "calls": [
                {"id": "call-2", "name": "read_device_telemetry", "arguments": {"device_id": "tokamak-01"}},
            ]},
        ])
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(len(fake.coordinator_calls), 2)
        self.assertEqual([len(call["tools"]) for call in fake.coordinator_calls], [8, 0])
        self.assertEqual(result.source, "fallback")
        self.assertTrue(result.fallback)
        self.assertIn("工具调用轮次上限", result.fallback_reason or "")
        self.assertIn("invalid_response", result.fallback_reason or "")
        self.assertEqual(result.decision, "warn")
        self.assertEqual(result.confidence, 0.94)
        self.assertEqual(result.policy.status, "applied")
        self.assertEqual(run.tearing_mode.id, result.event_id)
        self.assertEqual(run.tearing_mode.severity, "warning")
        # _run_coordinator() raises before returning its records, so a protocol
        # failure falls back with an empty tool-call list; the fallback still
        # applies the deterministic Mock decision.
        self.assertEqual(result.tool_calls, [])
        self.assertEqual([finding.role for finding in result.findings], EXPECTED_ROLES)
        system_event = self.system_ai_event(result.event_id)
        self.assertIn("模型不可用，已使用确定性回退：模型在工具调用轮次上限内没有给出最终决策（invalid_response）。", system_event["event"])
        self.assertEqual(system_event["ai"]["source"], "fallback")
        self.assertTrue(system_event["ai"]["fallback"])
        self.assertEqual(system_event["ai"]["tool_calls"], [])

    def test_provider_timeout_falls_back_and_applies_mock_warn(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="auto_tearing_mode", demand_mw=6.0, signal=0.4)
        run.ai_auto_defer = True
        run.ai_auto_deadline = monotonic() + 60
        fake = FakeProvider(error=ProviderError("模拟超时", code="timeout"))
        result = self.run_with_fake(fake, run_id=run.id, trigger="auto")

        self.assertEqual(len(fake.calls), 1, "timeout 不在重试白名单内，只应调用一次")
        self.assertEqual(result.source, "fallback")
        self.assertTrue(result.fallback)
        self.assertEqual(result.fallback_reason, "模拟超时（timeout）")
        self.assertEqual(result.mode, "live")
        self.assertEqual(result.requested_mode, "live")
        self.assertEqual(result.trigger, "auto")
        self.assertEqual(result.decision, "warn")
        self.assertEqual(result.confidence, 0.94)
        self.assertEqual(result.handoff, "safety")
        self.assertTrue(result.policy.allowed)
        self.assertEqual(result.policy.status, "applied")
        self.assertEqual(result.policy.action, "trigger_tearing_warning")
        self.assertEqual(result.policy.event_id, result.event_id)
        self.assertEqual(result.tool_calls, [])
        self.assertEqual([finding.role for finding in result.findings], EXPECTED_ROLES)
        self.assertEqual(
            [finding.severity for finding in result.findings],
            ["warn", "warn", "observe", "observe", "warn"],
        )
        self.assertEqual(run.tearing_mode.id, result.event_id)
        self.assertEqual(run.tearing_mode.severity, "warning")
        self.assertIsNone(run.fault_at)
        # A fallback hands the automatic scenario back to the Mock thresholds.
        self.assertTrue(run.ai_auto_disabled)
        self.assertFalse(run.ai_auto_defer)

        events = device_agents.list_device_agents()["events"]
        ai_events = [event for event in events if event.get("ai")]
        self.assertEqual(len(ai_events), 3)
        self.assertTrue(all(event["ai"]["source"] == "fallback" for event in ai_events))
        system_event = self.system_ai_event(result.event_id)
        self.assertIn(
            "模型不可用，已使用确定性回退：模拟超时（timeout）。回退建议 预警（置信度 0.94）。",
            system_event["event"],
        )
        self.assertIn("策略层已执行：策略层已执行撕裂模预警", system_event["event"])
        self.assertEqual(system_event["ai"]["fallback"], True)
        self.assertEqual(system_event["ai"]["fallback_reason"], "模拟超时（timeout）")
        self.assertEqual(system_event["ai"]["decision"], "warn")
        self.assertEqual(system_event["ai"]["audit_id"], result.audit_id)
        self.assertEqual(system_event["ai"]["tool_calls"], [])
        self.assertEqual(system_event["ai"]["policy_status"], "applied")
        self.assertEqual(demo.read_demo()["risk"]["state"], "warning")
        self.assertEqual(demo.read_demo()["risk"]["event_id"], result.event_id)
        self.assertEqual(demo.read_supply()["risk"]["event_id"], result.event_id)
        # Mock-generated warning messages use the deterministic default text.
        self.assertEqual(ai_events[0]["event"], "检测到 Mock 撕裂模信号超过预警阈值。")

    def test_coordinator_failure_falls_back_and_discards_model_findings(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="manual")
        fake = FakeProvider(
            [{"kind": "final", "decision": "warn", "confidence": 0.9}],
            subagent_answers={"magnet": {"decision": "warn"}},
            error=lambda kind, role, index: (
                ProviderError("协调器超时", code="timeout") if kind == "coordinator" else None
            ),
        )
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(len(fake.subagent_calls), 5)
        self.assertEqual(len(fake.coordinator_calls), 1)
        self.assertEqual(result.source, "fallback")
        self.assertTrue(result.fallback)
        self.assertEqual(result.fallback_reason, "协调器超时（timeout）")
        # Manual flat-top Mock fallback is observe; model findings are discarded.
        self.assertEqual(result.decision, "observe")
        self.assertEqual(result.confidence, 0.88)
        self.assertEqual([finding.role for finding in result.findings], EXPECTED_ROLES)
        self.assertEqual({finding.severity for finding in result.findings}, {"observe"})
        self.assertEqual(result.tool_calls, [])
        self.assertEqual(result.policy.status, "skipped")
        self.assertTrue(result.policy.allowed)
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)
        system_event = self.system_ai_event(result.event_id)
        self.assertIn("模型不可用，已使用确定性回退：协调器超时（timeout）。回退建议 观察（置信度 0.88）。", system_event["event"])
        self.assertEqual(system_event["ai"]["source"], "fallback")
        self.assertEqual(system_event["ai"]["decision"], "observe")
        self.assertEqual(system_event["ai"]["policy_status"], "skipped")

    def test_provider_construction_failure_falls_back(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        error = ProviderError("缺少 DeepSeek API key，无法创建客户端", code="auth")
        with patch("backend.ai.orchestrator.build_provider", side_effect=error):
            result = run_analysis(target_device_id="tokamak-01", run_id=run.id)

        self.assertEqual(result.source, "fallback")
        self.assertTrue(result.fallback)
        self.assertEqual(result.fallback_reason, "缺少 DeepSeek API key，无法创建客户端")
        self.assertEqual(result.decision, "warn")
        self.assertEqual(result.policy.status, "applied")
        self.assertEqual(result.policy.event_id, result.event_id)
        self.assertEqual(run.tearing_mode.id, result.event_id)
        self.assertEqual(result.tool_calls, [])
        self.assertEqual([finding.role for finding in result.findings], EXPECTED_ROLES)
        system_event = self.system_ai_event(result.event_id)
        self.assertIn("模型不可用，已使用确定性回退：缺少 DeepSeek API key，无法创建客户端。", system_event["event"])
        self.assertEqual(system_event["ai"]["source"], "fallback")

    def test_generic_provider_exception_falls_back_without_leaking_message(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        fake = FakeProvider(error=RuntimeError("secret-internal-detail-123"))
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(result.source, "fallback")
        self.assertTrue(result.fallback)
        self.assertEqual(result.fallback_reason, "模型调用异常（RuntimeError）")
        self.assertNotIn("secret-internal-detail-123", result.fallback_reason or "")
        self.assertEqual(result.decision, "warn")
        self.assertEqual(result.policy.status, "applied")
        self.assertEqual(run.tearing_mode.id, result.event_id)
        system_event = self.system_ai_event(result.event_id)
        self.assertIn("模型不可用，已使用确定性回退：模型调用异常（RuntimeError）。", system_event["event"])
        self.assertNotIn("secret-internal-detail-123", json.dumps(system_event, ensure_ascii=False, default=str))

    def test_transient_connection_error_is_retried_then_recovers(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="manual")
        fake = FakeProvider(
            [{"kind": "final", "decision": "observe", "confidence": 0.9, "reason": "观察"}],
            error=lambda kind, role, index: (
                ProviderError("连接抖动", code="connection")
                if kind == "subagent" and index == 0 else None
            ),
        )
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(result.source, "model")
        self.assertFalse(result.fallback)
        self.assertEqual(result.decision, "observe")
        self.assertEqual(len(fake.subagent_calls), 6)  # 5 roles + 1 retry of plasma
        plasma_calls = [call for call in fake.subagent_calls if call["role"] == "plasma"]
        self.assertEqual(len(plasma_calls), 2)
        self.assertEqual(len(fake.coordinator_calls), 1)
        self.assertEqual(result.policy.status, "skipped")
        self.assertEqual(result.fallback_reason, None)
        self.assertEqual([finding.role for finding in result.findings], EXPECTED_ROLES)

    def test_connection_error_exhausts_retry_budget_then_falls_back(self) -> None:
        self.live_env()  # default FAS_AI_RETRIES=1 -> two attempts
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        fake = FakeProvider(error=ProviderError("连接中断", code="connection"))
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(result.source, "fallback")
        self.assertTrue(result.fallback)
        self.assertEqual(result.fallback_reason, "连接中断（connection）")
        self.assertEqual(result.decision, "warn")
        self.assertEqual(result.policy.status, "applied")
        self.assertEqual(run.tearing_mode.id, result.event_id)
        self.assertEqual([finding.role for finding in result.findings], EXPECTED_ROLES)

    def test_retry_can_be_disabled(self) -> None:
        self.live_env(FAS_AI_RETRIES="0")
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        fake = FakeProvider(error=ProviderError("连接中断", code="connection"))
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(result.source, "fallback")
        self.assertTrue(result.fallback)
        self.assertEqual(result.fallback_reason, "连接中断（connection）")
        self.assertEqual(result.decision, "warn")
        self.assertEqual(result.policy.status, "applied")

    def test_low_confidence_model_decision_falls_back(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="manual")
        fake = FakeProvider([{
            "kind": "final", "decision": "warn", "confidence": 0.35, "reason": "不太确定",
        }])
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(result.source, "fallback")
        self.assertTrue(result.fallback)
        self.assertIn("模型置信度 0.35 低于阈值 0.60", result.fallback_reason or "")
        self.assertIn("invalid_response", result.fallback_reason or "")
        # Deterministic manual flat-top analysis is observe, so nothing is applied.
        self.assertEqual(result.decision, "observe")
        self.assertEqual(result.confidence, 0.88)
        self.assertEqual(result.policy.status, "skipped")
        self.assertTrue(result.policy.allowed)
        self.assertIsNone(run.tearing_mode)
        self.assertEqual([finding.role for finding in result.findings], EXPECTED_ROLES)
        system_event = self.system_ai_event(result.event_id)
        self.assertIn(
            "模型不可用，已使用确定性回退：模型置信度 0.35 低于阈值 0.60（invalid_response）。",
            system_event["event"],
        )
        self.assertEqual(system_event["ai"]["source"], "fallback")
        self.assertEqual(system_event["ai"]["decision"], "observe")

    def test_custom_min_confidence_env_is_enforced(self) -> None:
        self.live_env(FAS_AI_MIN_CONFIDENCE="0.90")
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        fake = FakeProvider([{
            "kind": "final", "decision": "warn", "confidence": 0.85, "reason": "置信度不足",
        }])
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(result.source, "fallback")
        self.assertTrue(result.fallback)
        self.assertEqual(
            result.fallback_reason, "模型置信度 0.85 低于阈值 0.90（invalid_response）",
        )
        self.assertEqual(result.decision, "warn")
        self.assertEqual(result.policy.status, "applied")
        self.assertEqual(run.tearing_mode.id, result.event_id)

    def test_observe_does_not_require_min_confidence(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="manual")
        fake = FakeProvider([{
            "kind": "final", "decision": "observe", "confidence": 0.05, "reason": "低置信度观察",
        }])
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(result.source, "model")
        self.assertFalse(result.fallback)
        self.assertEqual(result.decision, "observe")
        self.assertEqual(result.confidence, 0.05)
        self.assertEqual(result.policy.status, "skipped")
        self.assertIsNone(run.tearing_mode)

    def test_illegal_model_decision_falls_back(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="manual")
        fake = FakeProvider([{
            "kind": "construct", "decision": "shutdown", "confidence": 0.9,
        }])
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(result.source, "fallback")
        self.assertTrue(result.fallback)
        self.assertIn("模型 decision 非法：shutdown", result.fallback_reason or "")
        self.assertIn("invalid_response", result.fallback_reason or "")
        self.assertEqual(result.decision, "observe")
        self.assertEqual(result.policy.status, "skipped")
        self.assertIsNone(run.tearing_mode)

    def test_auto_guard_upgrades_observe_to_fallback_warn(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="auto_tearing_mode", demand_mw=6.0, signal=0.4)
        run.ai_auto_defer = True
        run.ai_auto_deadline = monotonic() + 60
        fake = FakeProvider([{
            "kind": "final", "decision": "observe", "confidence": 0.9, "reason": "模型认为无需动作",
        }])
        result = self.run_with_fake(fake, run_id=run.id, trigger="auto")

        self.assertEqual(result.source, "fallback")
        self.assertTrue(result.fallback)
        self.assertIn("低于安全阈值要求 预警", result.fallback_reason or "")
        self.assertIn("使用确定性回退", result.fallback_reason or "")
        self.assertIn("invalid_response", result.fallback_reason or "")
        self.assertEqual(result.decision, "warn")
        self.assertEqual(result.confidence, 0.94)
        self.assertEqual(result.policy.status, "applied")
        self.assertEqual(result.policy.action, "trigger_tearing_warning")
        self.assertEqual(run.tearing_mode.id, result.event_id)
        self.assertEqual(run.tearing_mode.severity, "warning")
        self.assertIsNone(run.fault_at)
        self.assertTrue(run.ai_auto_disabled)
        self.assertFalse(run.ai_auto_defer)
        self.assertEqual(
            [finding.severity for finding in result.findings],
            ["warn", "warn", "observe", "observe", "warn"],
        )
        system_event = self.system_ai_event(result.event_id)
        self.assertIn("低于安全阈值要求 预警", system_event["event"])
        self.assertIn("回退建议 预警（置信度 0.94）", system_event["event"])
        self.assertEqual(system_event["ai"]["source"], "fallback")
        self.assertEqual(system_event["ai"]["decision"], "warn")
        self.assertEqual(system_event["ai"]["policy_status"], "applied")

    def test_explicit_live_scene_accepts_model_observe_above_warning_threshold(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        run.decision_mode = "live"
        run.ai_auto_defer = True
        run.ai_auto_deadline = monotonic() + 60
        fake = FakeProvider([{
            "kind": "final", "decision": "observe", "confidence": 0.9, "reason": "继续观察信号",
        }])
        result = self.run_with_fake(fake, run_id=run.id, trigger="auto")

        self.assertEqual(result.source, "model")
        self.assertEqual(result.decision, "observe")
        self.assertIsNone(run.tearing_mode)
        self.assertTrue(run.ai_auto_defer)

    def test_auto_guard_clamps_model_protect_down_to_warn(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        fake = FakeProvider([{
            "kind": "final", "decision": "protect", "confidence": 0.95,
            "reason": "模型想提前保护", "handoff": "human",
        }])
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(result.source, "model")
        self.assertFalse(result.fallback)
        self.assertEqual(result.decision, "warn")
        self.assertEqual(result.reason, "模型想提前保护（策略安全网将动作限制为预警）")
        self.assertEqual(result.handoff, "safety")
        self.assertEqual(result.confidence, 0.95)
        self.assertEqual(result.policy.status, "applied")
        self.assertEqual(result.policy.action, "trigger_tearing_warning")
        self.assertEqual(result.policy.severity, "warn")
        self.assertEqual(run.tearing_mode.id, result.event_id)
        self.assertEqual(run.tearing_mode.severity, "warning")
        self.assertIsNone(run.fault_at)
        self.assertNotEqual(demo.read_demo()["risk"]["state"], "protection")
        system_event = self.system_ai_event(result.event_id)
        self.assertIn(
            "deepseek/deepseek-flash 系统管理 Agent 分析完成：建议 预警（置信度 0.95）。"
            "模型想提前保护（策略安全网将动作限制为预警）",
            system_event["event"],
        )
        self.assertEqual(system_event["ai"]["source"], "model")
        self.assertFalse(system_event["ai"]["fallback"])
        self.assertEqual(system_event["ai"]["decision"], "warn")
        self.assertEqual(system_event["ai"]["policy_action"], "trigger_tearing_warning")
        self.assertEqual(system_event["ai"]["policy_status"], "applied")
        self.assertEqual(run.ai_auto_defer, False)  # trigger was manual

    def test_auto_guard_upgrades_observe_to_fallback_protect(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="auto_tearing_mode", signal=1.0, dwell=2.0)
        fake = FakeProvider([{
            "kind": "final", "decision": "observe", "confidence": 0.9, "reason": "模型过于保守",
        }])
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(result.source, "fallback")
        self.assertTrue(result.fallback)
        self.assertIn("低于安全阈值要求 保护", result.fallback_reason or "")
        self.assertEqual(result.decision, "protect")
        self.assertEqual(result.confidence, 0.97)
        self.assertEqual(result.handoff, "human")
        self.assertTrue(result.policy.allowed)
        self.assertEqual(result.policy.status, "applied")
        self.assertEqual(result.policy.action, "trigger_tearing_protection")
        self.assertEqual(result.policy.event_id, result.event_id)
        self.assertEqual(
            [finding.severity for finding in result.findings],
            ["protect", "protect", "warn", "warn", "protect"],
        )
        self.assertIsNotNone(run.fault_at)
        self.assertEqual(run.tearing_mode.id, result.event_id)
        self.assertEqual(run.tearing_mode.severity, "protection")
        risk = demo.read_demo()["risk"]
        self.assertEqual(risk["state"], "protection")
        self.assertEqual(risk["event_id"], result.event_id)
        self.assertEqual(demo.read_supply()["risk"]["event_id"], result.event_id)
        system_event = self.system_ai_event(result.event_id)
        self.assertIn("回退建议 保护（置信度 0.97）", system_event["event"])
        self.assertIn("策略层已执行：策略层已执行保护降功率", system_event["event"])
        self.assertEqual(system_event["ai"]["source"], "fallback")
        self.assertEqual(system_event["ai"]["decision"], "protect")
        self.assertEqual(system_event["ai"]["handoff"], "human")
        self.assertEqual(system_event["ai"]["policy_action"], "trigger_tearing_protection")

    def test_auto_guard_accepts_model_warn_at_threshold(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        fake = FakeProvider(
            [{"kind": "final", "decision": "warn", "confidence": 0.88, "reason": "信号越过预警阈值"}],
            subagent_answers={"magnet": {"decision": "warn"}},
        )
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(result.source, "model")
        self.assertFalse(result.fallback)
        self.assertEqual(result.decision, "warn")
        self.assertEqual(result.reason, "信号越过预警阈值")
        self.assertNotIn("策略安全网", result.reason)
        self.assertEqual(result.handoff, "safety")
        self.assertEqual(result.policy.status, "applied")
        self.assertEqual(result.policy.action, "trigger_tearing_warning")
        self.assertEqual(run.tearing_mode.id, result.event_id)
        self.assertEqual(run.tearing_mode.severity, "warning")
        self.assertIsNone(run.fault_at)
        system_event = self.system_ai_event(result.event_id)
        self.assertIn("系统管理 Agent 分析完成：建议 预警（置信度 0.88）。信号越过预警阈值", system_event["event"])
        self.assertEqual(system_event["ai"]["source"], "model")
        self.assertFalse(system_event["ai"]["fallback"])
        self.assertEqual(system_event["ai"]["decision"], "warn")
        self.assertEqual(system_event["ai"]["policy_status"], "applied")

    def test_auto_guard_accepts_model_protect_with_dwell(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.8, dwell=2.0)
        fake = FakeProvider(
            [{
                "kind": "final", "decision": "protect", "confidence": 0.92,
                "reason": "信号持续超过保护阈值", "handoff": "human",
            }],
            subagent_answers={"magnet": {"decision": "protect"}},
        )
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(result.source, "model")
        self.assertFalse(result.fallback)
        self.assertEqual(result.decision, "protect")
        self.assertEqual(result.reason, "信号持续超过保护阈值")
        self.assertEqual(result.handoff, "human")
        self.assertEqual(result.policy.status, "applied")
        self.assertEqual(result.policy.action, "trigger_tearing_protection")
        self.assertEqual(result.policy.event_id, result.event_id)
        self.assertIsNotNone(run.fault_at)
        self.assertEqual(run.tearing_mode.id, result.event_id)
        self.assertEqual(run.tearing_mode.severity, "protection")
        self.assertEqual(result.findings[1].severity, "protect")
        system_event = self.system_ai_event(result.event_id)
        self.assertIn("系统管理 Agent 分析完成：建议 保护（置信度 0.92）。信号持续超过保护阈值", system_event["event"])
        self.assertEqual(system_event["ai"]["source"], "model")
        self.assertEqual(system_event["ai"]["decision"], "protect")
        self.assertEqual(system_event["ai"]["policy_action"], "trigger_tearing_protection")

    def test_auto_guard_can_be_disabled(self) -> None:
        self.live_env(FAS_AI_POLICY_GUARD="false")
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        fake = FakeProvider([{
            "kind": "final", "decision": "observe", "confidence": 0.9, "reason": "模型保守观察",
        }])
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(result.source, "model")
        self.assertFalse(result.fallback)
        self.assertEqual(result.decision, "observe")
        self.assertEqual(result.reason, "模型保守观察")
        self.assertEqual(result.policy.status, "skipped")
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)
        self.assertEqual(demo.read_demo()["risk"]["state"], "monitoring")

    def test_manual_scenario_is_not_guarded(self) -> None:
        self.live_env()
        run = self.start_demo(scenario="manual")
        fake = FakeProvider(
            [{"kind": "final", "decision": "warn", "confidence": 0.9, "reason": "手动场景判断预警"}],
            subagent_answers={"magnet": {"decision": "warn"}},
        )
        result = self.run_with_fake(fake, run_id=run.id)

        self.assertEqual(result.source, "model")
        self.assertFalse(result.fallback)
        self.assertEqual(result.decision, "warn")
        self.assertEqual(result.reason, "手动场景判断预警")
        self.assertEqual(result.policy.status, "applied")
        self.assertEqual(run.tearing_mode.id, result.event_id)
        self.assertEqual(run.tearing_mode.severity, "warning")

    def test_standby_model_analysis_returns_observe(self) -> None:
        self.live_env()
        fake = FakeProvider([{
            "kind": "final", "decision": "observe", "confidence": 0.9,
            "reason": "演示未启动，保持观察。",
        }])
        result = self.run_with_fake(fake, target=None)

        self.assertEqual(result.source, "model")
        self.assertFalse(result.fallback)
        self.assertEqual(result.decision, "observe")
        self.assertEqual(result.reason, "演示未启动，保持观察。")
        self.assertIsNone(result.run_id)
        self.assertEqual(result.target_device_id, "tokamak-01")
        self.assertTrue(result.policy.allowed)
        self.assertEqual(result.policy.status, "skipped")
        self.assertEqual(result.policy.action, "none")
        self.assertEqual(result.policy.event_id, result.event_id)
        self.assertEqual([finding.role for finding in result.findings], EXPECTED_ROLES)
        self.assertIsNone(demo.run)
        coordinator_payload = fake.coordinator_calls[0]["payload"]
        self.assertEqual(coordinator_payload["constraints"]["allowed_actions"], ["observe"])
        self.assertFalse(coordinator_payload["observation"]["active"])
        self.assertEqual(audit_log.last()["audit_id"], result.audit_id)

    def test_standby_model_warn_is_denied_by_policy(self) -> None:
        self.live_env()
        fake = FakeProvider([{
            "kind": "final", "decision": "warn", "confidence": 0.9, "reason": "误报预警",
        }])
        result = self.run_with_fake(fake, target=None)

        self.assertEqual(result.source, "model")
        self.assertFalse(result.fallback)
        self.assertEqual(result.decision, "warn")
        self.assertIsNone(result.run_id)
        self.assertFalse(result.policy.allowed)
        self.assertEqual(result.policy.status, "denied")
        self.assertIn("未启动或已结束", result.policy.message)
        self.assertIsNone(demo.run)
        self.assertEqual(audit_log.last()["policy"]["status"], "denied")

    def test_standby_mock_analysis_returns_observe(self) -> None:
        self.use_env(FAS_AI_MODE="mock")
        self.assertIsNone(demo.run)
        result = run_analysis(target_device_id=None, run_id=None)

        self.assertEqual(result.source, "mock")
        self.assertFalse(result.fallback)
        self.assertEqual(result.decision, "observe")
        self.assertEqual(result.confidence, 0.88)
        self.assertIsNone(result.run_id)
        self.assertEqual(result.target_device_id, "tokamak-01")
        self.assertTrue(result.policy.allowed)
        self.assertEqual(result.policy.status, "skipped")
        self.assertEqual(result.policy.action, "none")
        self.assertEqual(result.tool_calls, [])
        self.assertEqual([finding.role for finding in result.findings], EXPECTED_ROLES)
        self.assertEqual(audit_log.last()["audit_id"], result.audit_id)
        self.assertIsNone(demo.run)


# ---------------------------------------------------------------------------
# HTTP route functions (called directly; httpx/TestClient is not installed)
# ---------------------------------------------------------------------------


class AIRoutesTest(AITestCase):
    """read_status/analyze/list_runs/set_takeover called as plain functions."""

    STATUS_KEYS = {
        "requested_mode", "mode", "provider", "model", "configured", "live", "fallback",
        "reason", "auto_enabled", "auto_interval_seconds", "min_confidence", "max_retries",
        "policy_guard", "takeover", "active_run_id", "auto_managed", "busy", "last_run",
    }

    def test_status_in_mock_mode_before_any_run(self) -> None:
        self.use_env(FAS_AI_MODE="mock")
        status = routes.read_status()
        self.assertEqual(set(status), self.STATUS_KEYS)
        self.assertEqual(status["requested_mode"], "mock")
        self.assertEqual(status["mode"], "mock")
        self.assertEqual(status["provider"], "deepseek")
        self.assertEqual(status["model"], "deepseek-flash")
        self.assertFalse(status["configured"])
        self.assertFalse(status["live"])
        self.assertFalse(status["fallback"])
        self.assertIsNone(status["reason"])
        self.assertTrue(status["auto_enabled"])
        self.assertEqual(status["auto_interval_seconds"], 2.0)
        self.assertEqual(status["min_confidence"], 0.60)
        self.assertEqual(status["max_retries"], 1)
        self.assertTrue(status["policy_guard"])
        self.assertFalse(status["takeover"])
        self.assertIsNone(status["active_run_id"])
        self.assertFalse(status["auto_managed"])
        self.assertFalse(status["busy"])
        self.assertIsNone(status["last_run"])

    def test_status_in_live_mode_hides_key_and_reports_auto_managed(self) -> None:
        self.use_env(FAS_AI_MODE="live", FAS_AI_API_KEY=DUMMY_KEY)
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        run.ai_auto_defer = True
        status = routes.read_status()
        self.assertEqual(set(status), self.STATUS_KEYS)
        self.assertEqual(status["requested_mode"], "live")
        self.assertEqual(status["mode"], "live")
        self.assertEqual(status["provider"], "deepseek")
        self.assertEqual(status["model"], "deepseek-flash")
        self.assertTrue(status["configured"])
        self.assertTrue(status["live"])
        self.assertFalse(status["fallback"])
        self.assertIsNone(status["reason"])
        self.assertTrue(status["auto_enabled"])
        self.assertTrue(status["policy_guard"])
        self.assertFalse(status["takeover"])
        self.assertEqual(status["active_run_id"], run.id)
        self.assertTrue(status["auto_managed"])
        self.assertFalse(status["busy"])
        self.assertIsNone(status["last_run"])
        self.assertNotIn("api_key", status)
        self.assertNotIn(DUMMY_KEY, json.dumps(status, ensure_ascii=False, default=str))

    def test_status_reports_live_fallback_and_invalid_env(self) -> None:
        self.use_env(FAS_AI_MODE="live")
        fallback = routes.read_status()
        self.assertEqual(fallback["requested_mode"], "live")
        self.assertEqual(fallback["mode"], "mock")
        self.assertTrue(fallback["fallback"])
        self.assertFalse(fallback["configured"])
        self.assertFalse(fallback["live"])
        self.assertIn("缺少 FAS_AI_API_KEY", fallback["reason"] or "")

        self.use_env(FAS_AI_MODE="cloud")
        invalid = routes.read_status()
        self.assertEqual(invalid["requested_mode"], "mock")
        self.assertEqual(invalid["mode"], "mock")
        self.assertFalse(invalid["fallback"])
        self.assertFalse(invalid["configured"])
        self.assertIn("FAS_AI_MODE", invalid["reason"] or "")

    def test_analyze_manual_mock_run_records_audit_and_events(self) -> None:
        self.use_env(FAS_AI_MODE="mock")
        run = self.start_demo(scenario="manual")
        result = routes.analyze(AnalyzeRequest(run_id=run.id))

        self.assertRegex(result.event_id, r"^[0-9a-f]{32}$")
        self.assertEqual(result.source, "mock")
        self.assertFalse(result.fallback)
        self.assertIsNone(result.fallback_reason)
        self.assertEqual(result.mode, "mock")
        self.assertEqual(result.requested_mode, "mock")
        self.assertEqual(result.provider, "deepseek")
        self.assertEqual(result.model, "deepseek-flash")
        self.assertEqual(result.trigger, "manual")
        self.assertEqual(result.run_id, run.id)
        self.assertEqual(result.target_device_id, "tokamak-01")
        self.assertEqual(result.decision, "observe")
        self.assertEqual(result.confidence, 0.88)
        self.assertEqual(result.handoff, "safety")
        self.assertFalse(result.takeover)
        self.assertTrue(result.policy.allowed)
        self.assertEqual(result.policy.status, "skipped")
        self.assertEqual(result.policy.action, "none")
        self.assertEqual(result.policy.event_id, result.event_id)
        self.assertEqual(result.tool_calls, [])
        self.assertEqual([finding.role for finding in result.findings], EXPECTED_ROLES)

        event = run.events[-1]
        self.assertEqual(event["actor"], "系统管理 Agent")
        self.assertIn("Mock Agent 分析完成：建议 观察（置信度 0.88）。", event["event"])
        self.assertIn("当前 Mock 撕裂模信号未越限", event["event"])
        self.assertNotIn("event_id", event)
        ai = event["ai"]
        self.assertEqual(ai["event_id"], result.event_id)
        self.assertEqual(ai["audit_id"], result.audit_id)
        self.assertEqual(ai["trigger"], "manual")
        self.assertEqual(ai["mode"], "mock")
        self.assertEqual(ai["requested_mode"], "mock")
        self.assertEqual(ai["provider"], "deepseek")
        self.assertEqual(ai["model"], "deepseek-flash")
        self.assertEqual(ai["source"], "mock")
        self.assertFalse(ai["fallback"])
        self.assertIsNone(ai["fallback_reason"])
        self.assertEqual(ai["decision"], "observe")
        self.assertEqual(ai["confidence"], 0.88)
        self.assertEqual(ai["handoff"], "safety")
        self.assertEqual(ai["target_device_id"], "tokamak-01")
        self.assertEqual(ai["tool_calls"], [])
        self.assertEqual(ai["policy_action"], "none")
        self.assertEqual(ai["policy_status"], "skipped")
        self.assertEqual(ai["policy_event_id"], result.event_id)
        self.assertEqual(demo.read_demo()["risk"]["state"], "monitoring")
        self.assertEqual(demo.read_supply()["risk"]["state"], "monitoring")

        # Audit trail: in-memory, on disk and through the routes.
        last = routes.read_status()["last_run"]
        self.assertEqual(last["audit_id"], result.audit_id)
        self.assertEqual(last["event_id"], result.event_id)
        runs = routes.list_runs(limit=5)
        self.assertEqual([entry["audit_id"] for entry in runs["runs"]], [result.audit_id])
        self.assertEqual(routes.read_run(result.audit_id)["event_id"], result.event_id)
        with self.assertRaises(HTTPException) as missing:
            routes.read_run("does-not-exist")
        self.assertEqual(missing.exception.status_code, 404)
        lines = self.audit_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["audit_id"], result.audit_id)
        self.assertEqual(audit_log.recent(10)[0]["audit_id"], result.audit_id)

        # A second run is returned newest-first; the limit clamps the result.
        second = routes.analyze(AnalyzeRequest(run_id=run.id))
        self.assertNotEqual(second.audit_id, result.audit_id)
        newest = routes.list_runs(limit=1)["runs"]
        self.assertEqual([entry["audit_id"] for entry in newest], [second.audit_id])
        both = routes.list_runs(limit=5)["runs"]
        self.assertEqual(
            [entry["audit_id"] for entry in both],
            [second.audit_id, result.audit_id],
        )
        self.assertEqual(routes.read_status()["last_run"]["audit_id"], second.audit_id)
        self.assertEqual(routes.read_run(result.audit_id)["audit_id"], result.audit_id)
        self.assertEqual(len(self.audit_path.read_text(encoding="utf-8").splitlines()), 2)

    def test_analyze_auto_mock_warn_via_route(self) -> None:
        self.use_env(FAS_AI_MODE="mock")
        run = self.start_demo(scenario="auto_tearing_mode", demand_mw=6.0, signal=0.4)
        result = routes.analyze(AnalyzeRequest(run_id=run.id))

        self.assertEqual(result.source, "mock")
        self.assertEqual(result.decision, "warn")
        self.assertEqual(result.confidence, 0.94)
        self.assertEqual(result.policy.status, "applied")
        self.assertEqual(result.policy.action, "trigger_tearing_warning")
        self.assertEqual(result.policy.event_id, result.event_id)
        self.assertEqual(run.tearing_mode.id, result.event_id)
        self.assertEqual(run.tearing_mode.severity, "warning")
        self.assertIsNone(run.fault_at)
        risk = demo.read_demo()["risk"]
        self.assertEqual(risk["state"], "warning")
        self.assertEqual(risk["event_id"], result.event_id)
        self.assertEqual(demo.read_supply()["risk"]["event_id"], result.event_id)

        agents = device_agents.list_device_agents()
        ai_events = [event for event in agents["events"] if event.get("ai")]
        self.assertEqual(
            [event["actor"] for event in ai_events],
            ["磁体子 Agent", "等离子体 Agent", "系统管理 Agent"],
        )
        self.assertTrue(all(event["event_id"] == result.event_id for event in ai_events))
        self.assertTrue(all(event["ai"]["source"] == "mock" for event in ai_events))
        self.assertTrue(all(event["ai"]["policy_status"] == "applied" for event in ai_events))
        self.assertEqual(ai_events[0]["event"], "检测到 Mock 撕裂模信号超过预警阈值。")
        self.assertIn("Mock Agent 分析完成：建议 预警（置信度 0.94）。", ai_events[-1]["event"])
        self.assertIn("策略层已执行：策略层已执行撕裂模预警", ai_events[-1]["event"])
        self.assertEqual(ai_events[-1]["ai"]["decision"], "warn")
        self.assertEqual(ai_events[-1]["ai"]["policy_action"], "trigger_tearing_warning")
        self.assertEqual(audit_log.last()["policy"]["event_id"], result.event_id)
        self.assertEqual(audit_log.last()["source"], "mock")

    def test_analyze_apply_false_via_route_proposes_only(self) -> None:
        self.use_env(FAS_AI_MODE="mock")
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)
        proposed = routes.analyze(AnalyzeRequest(run_id=run.id, apply=False))

        self.assertEqual(proposed.decision, "warn")
        self.assertTrue(proposed.policy.allowed)
        self.assertEqual(proposed.policy.status, "proposed")
        self.assertEqual(proposed.policy.action, "trigger_tearing_warning")
        self.assertEqual(proposed.policy.event_id, proposed.event_id)
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)
        self.assertEqual(demo.read_demo()["risk"]["state"], "monitoring")
        last = run.events[-1]
        self.assertIn("本次仅生成建议，未执行处置", last["event"])
        self.assertEqual(last["ai"]["policy_status"], "proposed")
        self.assertEqual(last["ai"]["policy_event_id"], proposed.event_id)
        self.assertEqual(routes.read_status()["last_run"]["audit_id"], proposed.audit_id)

        applied = routes.analyze(AnalyzeRequest(run_id=run.id))
        self.assertEqual(applied.decision, "warn")
        self.assertEqual(applied.policy.status, "applied")
        self.assertEqual(run.tearing_mode.id, applied.event_id)
        self.assertEqual(demo.read_demo()["risk"]["event_id"], applied.event_id)

    def test_analyze_rejects_bad_run_id_and_unknown_device(self) -> None:
        self.use_env(FAS_AI_MODE="mock")
        run = self.start_demo(scenario="manual")
        with self.assertRaises(HTTPException) as mismatch:
            routes.analyze(AnalyzeRequest(run_id="missing-run"))
        self.assertEqual(mismatch.exception.status_code, 409)
        self.assertIn("已结束或已被替换", mismatch.exception.detail)
        with self.assertRaises(HTTPException) as unknown:
            routes.analyze(AnalyzeRequest(device_id="ghost-device"))
        self.assertEqual(unknown.exception.status_code, 404)
        self.assertIn("未知装置：ghost-device", unknown.exception.detail)
        # Rejected requests do not log audit entries, touch the run or leak the lock.
        self.assertIsNone(audit_log.last())
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)
        self.assertFalse(orchestrator.is_busy())
        self.assertFalse(self.audit_path.exists())

    def test_analyze_busy_returns_409_and_status_reports_busy(self) -> None:
        self.use_env(FAS_AI_MODE="mock")
        run = self.start_demo(scenario="manual")
        acquired = orchestrator._RUN_LOCK.acquire(blocking=False)
        self.assertTrue(acquired)
        try:
            self.assertTrue(orchestrator.is_busy())
            self.assertTrue(routes.read_status()["busy"])
            with self.assertRaises(HTTPException) as busy:
                routes.analyze(AnalyzeRequest(run_id=run.id))
            self.assertEqual(busy.exception.status_code, 409)
            self.assertIn("已有 Agent 分析正在进行", busy.exception.detail)
            with self.assertRaises(AnalysisBusy):
                run_analysis(target_device_id="tokamak-01", run_id=run.id)
        finally:
            orchestrator._RUN_LOCK.release()
        self.assertFalse(orchestrator.is_busy())
        self.assertFalse(routes.read_status()["busy"])
        self.assertIsNone(audit_log.last())
        result = routes.analyze(AnalyzeRequest(run_id=run.id))
        self.assertEqual(result.decision, "observe")
        self.assertEqual(audit_log.last()["audit_id"], result.audit_id)
        self.assertFalse(routes.read_status()["busy"])

    def test_standby_analyze_via_routes_returns_observe(self) -> None:
        self.use_env(FAS_AI_MODE="mock")
        self.assertIsNone(demo.run)
        result = routes.analyze()
        self.assertEqual(result.source, "mock")
        self.assertEqual(result.decision, "observe")
        self.assertIsNone(result.run_id)
        self.assertEqual(result.target_device_id, "tokamak-01")
        self.assertEqual(result.policy.status, "skipped")
        self.assertTrue(result.policy.allowed)
        status = routes.read_status()
        self.assertIsNone(status["active_run_id"])
        self.assertIsNone(status["last_run"]["run_id"])
        self.assertEqual(status["last_run"]["audit_id"], result.audit_id)
        self.assertEqual(audit_log.last()["audit_id"], result.audit_id)

    def test_takeover_blocks_then_release_restores_policy(self) -> None:
        self.use_env(FAS_AI_MODE="mock")
        run = self.start_demo(scenario="auto_tearing_mode", demand_mw=6.0, signal=0.4)

        with self.assertRaises(HTTPException) as bad_run:
            routes.set_takeover(TakeoverRequest(run_id="missing-run"))
        self.assertEqual(bad_run.exception.status_code, 409)
        self.assertFalse(run.ai_takeover)

        activated = routes.set_takeover(TakeoverRequest(run_id=run.id, active=True))
        self.assertEqual(activated["run_id"], run.id)
        self.assertTrue(activated["takeover"])
        self.assertIn("人工接管", activated["message"])
        self.assertTrue(run.ai_takeover)
        self.assertTrue(run.ai_auto_disabled)
        self.assertFalse(run.ai_auto_defer)
        self.assertEqual(run.events[-1]["actor"], "系统")
        self.assertIn("人工接管", run.events[-1]["event"])
        self.assertIsNone(run.tearing_mode)
        status = routes.read_status()
        self.assertTrue(status["takeover"])
        self.assertFalse(status["auto_managed"])
        self.assertEqual(status["active_run_id"], run.id)
        self.assertFalse(status["busy"])

        blocked = routes.analyze(AnalyzeRequest(run_id=run.id))
        self.assertTrue(blocked.takeover)
        self.assertEqual(blocked.decision, "warn")
        self.assertEqual(blocked.source, "mock")
        self.assertFalse(blocked.policy.allowed)
        self.assertEqual(blocked.policy.status, "denied")
        self.assertEqual(blocked.policy.action, "trigger_tearing_warning")
        self.assertIn("当前处于人工接管", blocked.policy.message)
        self.assertEqual(blocked.policy.event_id, blocked.event_id)
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)
        self.assertEqual(demo.read_demo()["risk"]["state"], "monitoring")
        system_event = run.events[-1]
        self.assertEqual(system_event["actor"], "系统管理 Agent")
        self.assertIn("策略层未执行：当前处于人工接管", system_event["event"])
        self.assertEqual(system_event["ai"]["decision"], "warn")
        self.assertEqual(system_event["ai"]["source"], "mock")
        self.assertEqual(system_event["ai"]["policy_status"], "denied")
        self.assertEqual(system_event["ai"]["policy_action"], "trigger_tearing_warning")
        self.assertEqual(system_event["ai"]["policy_event_id"], blocked.event_id)
        self.assertEqual(audit_log.last()["policy"]["status"], "denied")

        released = routes.set_takeover(TakeoverRequest(run_id=run.id, active=False))
        self.assertEqual(released["run_id"], run.id)
        self.assertFalse(released["takeover"])
        self.assertIn("解除人工接管", released["message"])
        self.assertFalse(run.ai_takeover)
        self.assertFalse(run.ai_auto_disabled)
        # Mock mode does not arm the live supervisor lease.
        self.assertFalse(run.ai_auto_defer)
        self.assertEqual(run.events[-1]["actor"], "系统")
        self.assertIn("解除人工接管", run.events[-1]["event"])
        status = routes.read_status()
        self.assertFalse(status["takeover"])
        self.assertFalse(status["auto_managed"])

        applied = routes.analyze(AnalyzeRequest(run_id=run.id))
        self.assertFalse(applied.takeover)
        self.assertEqual(applied.decision, "warn")
        self.assertEqual(applied.policy.status, "applied")
        self.assertEqual(applied.policy.event_id, applied.event_id)
        self.assertEqual(run.tearing_mode.id, applied.event_id)
        self.assertEqual(run.tearing_mode.severity, "warning")
        risk = demo.read_demo()["risk"]
        self.assertEqual(risk["state"], "warning")
        self.assertEqual(risk["event_id"], applied.event_id)
        self.assertEqual(demo.read_supply()["risk"]["event_id"], applied.event_id)
        self.assertIn("策略层已执行", run.events[-1]["event"])
        self.assertEqual(run.events[-1]["ai"]["policy_status"], "applied")
        self.assertEqual(audit_log.last()["policy"]["status"], "applied")

    def test_takeover_release_arms_auto_defer_in_live_mode(self) -> None:
        self.use_env(FAS_AI_MODE="live", FAS_AI_API_KEY=DUMMY_KEY)
        run = self.start_demo(scenario="auto_tearing_mode", signal=0.4)

        routes.set_takeover(TakeoverRequest(run_id=run.id, active=True))
        self.assertTrue(run.ai_takeover)
        self.assertTrue(run.ai_auto_disabled)
        self.assertFalse(run.ai_auto_defer)
        status = routes.read_status()
        self.assertTrue(status["takeover"])
        self.assertFalse(status["auto_managed"])

        before = monotonic()
        response = routes.set_takeover(TakeoverRequest(run_id=run.id, active=False))
        after = monotonic()
        self.assertFalse(response["takeover"])
        self.assertFalse(run.ai_takeover)
        self.assertFalse(run.ai_auto_disabled)
        self.assertTrue(run.ai_auto_defer)
        # Lease = max(timeout 20 + interval 2 + 10, interval * 4) = 32 s.
        self.assertGreaterEqual(run.ai_auto_deadline, before + 32.0)
        self.assertLessEqual(run.ai_auto_deadline, after + 32.0)
        status = routes.read_status()
        self.assertFalse(status["takeover"])
        self.assertTrue(status["auto_managed"])
        self.assertTrue(status["live"])
        self.assertFalse(status["fallback"])
        self.assertNotIn(DUMMY_KEY, json.dumps(status, ensure_ascii=False, default=str))

    def test_takeover_requires_an_active_run(self) -> None:
        self.use_env(FAS_AI_MODE="mock")
        with self.assertRaises(HTTPException) as caught:
            routes.set_takeover(TakeoverRequest(run_id="missing-run"))
        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("已结束或已被替换", caught.exception.detail)

    def test_ai_router_is_mounted_in_main_app(self) -> None:
        from backend.main import app

        methods_by_path: dict[str, set[str]] = {}

        def collect(route_objects) -> None:
            for route in route_objects:
                path = getattr(route, "path", None)
                if path is not None:
                    methods_by_path.setdefault(path, set()).update(
                        getattr(route, "methods", None) or set()
                    )
                    continue
                # Newer FastAPI versions wrap included routers in an object
                # without a ``path``; unwrap the original router routes.
                original = getattr(route, "original_router", None)
                if original is None:
                    continue
                context = getattr(route, "include_context", None)
                prefix = getattr(context, "prefix", "") or ""
                for inner in getattr(original, "routes", []):
                    inner_path = getattr(inner, "path", None)
                    if inner_path is None:
                        continue
                    if prefix and not inner_path.startswith(prefix):
                        inner_path = f"{prefix.rstrip('/')}/{inner_path.lstrip('/')}"
                    methods_by_path.setdefault(inner_path, set()).update(
                        getattr(inner, "methods", None) or set()
                    )

        collect(app.routes)
        expected = {
            "/api/ai/status": {"GET"},
            "/api/ai/analyze": {"POST"},
            "/api/ai/runs": {"GET"},
            "/api/ai/runs/{audit_id}": {"GET"},
            "/api/ai/takeover": {"POST"},
        }
        for path, methods in expected.items():
            with self.subTest(path=path):
                self.assertIn(path, methods_by_path)
                self.assertTrue(methods.issubset(methods_by_path[path]), methods_by_path[path])


# ---------------------------------------------------------------------------
# Automatic supervisor (runtime.supervisor_tick)
# ---------------------------------------------------------------------------


class SupervisorTickTest(AITestCase):
    """The live supervisor only claims and triggers the automatic demo."""

    def live_config(self, **overrides) -> AIConfig:
        values = {
            "requested_mode": "live",
            "mode": "live",
            "api_key": DUMMY_KEY,
            "model": "deepseek-flash",
            "timeout_seconds": 20.0,
            "auto_enabled": True,
            "auto_interval_seconds": 2.0,
            "policy_guard": True,
        }
        values.update(overrides)
        return AIConfig(**values)

    def fresh(self) -> None:
        if demo.run is not None and demo.run.active:
            try:
                demo.stop_demo(demo.run.id)
            except HTTPException:
                pass
        demo.run = None
        digital_twin.clear_external_faults()
        digital_twin.reset_device_states()
        runtime.reset_supervisor()

    def auto_run(self, signal: float = 0.5, advance: float = 11.0):
        run = self.start_demo(scenario="auto_tearing_mode", signal=signal, advance=advance)
        run.ai_auto_defer = False
        run.ai_auto_disabled = False
        return run

    def test_mock_mode_never_triggers_and_clears_defer(self) -> None:
        run = self.auto_run(signal=0.5)
        run.ai_auto_defer = True
        run.ai_auto_deadline = monotonic() + 60
        with patch.object(runtime, "get_config", return_value=AIConfig()), \
                patch.object(runtime, "run_analysis") as analysis:
            self.assertIsNone(runtime.supervisor_tick(monotonic()))
        analysis.assert_not_called()
        self.assertFalse(run.ai_auto_defer)
        self.assertIsNone(runtime._last_run_id)
        self.assertEqual(runtime._last_auto_at, 0.0)

    def test_live_auto_disabled_never_triggers(self) -> None:
        run = self.auto_run(signal=0.5)
        run.ai_auto_defer = True
        run.ai_auto_deadline = monotonic() + 60
        config = self.live_config(auto_enabled=False)
        with patch.object(runtime, "get_config", return_value=config), \
                patch.object(runtime, "run_analysis") as analysis:
            self.assertIsNone(runtime.supervisor_tick(monotonic()))
        analysis.assert_not_called()
        self.assertFalse(run.ai_auto_defer)

    def test_manual_scenario_never_triggers(self) -> None:
        run = self.start_demo(scenario="manual")
        run.ai_auto_defer = True
        with patch.object(runtime, "get_config", return_value=self.live_config()), \
                patch.object(runtime, "run_analysis") as analysis:
            self.assertIsNone(runtime.supervisor_tick(monotonic()))
        analysis.assert_not_called()
        self.assertFalse(run.ai_auto_defer)

    def test_non_flat_top_never_triggers(self) -> None:
        run = self.auto_run(signal=0.5, advance=0.0)
        self.assertFalse(digital_twin.current_state(digital_twin.device_metadata("tokamak-01")).pulse is None)
        run.ai_auto_defer = True
        with patch.object(runtime, "get_config", return_value=self.live_config()), \
                patch.object(runtime, "run_analysis") as analysis:
            self.assertIsNone(runtime.supervisor_tick(monotonic()))
        analysis.assert_not_called()
        self.assertFalse(run.ai_auto_defer)

    def test_signal_below_warning_threshold_claims_lease_but_does_not_analyze(self) -> None:
        run = self.auto_run(signal=0.2)
        base = monotonic()
        with patch.object(runtime, "get_config", return_value=self.live_config()), \
                patch.object(runtime, "run_analysis") as analysis:
            self.assertIsNone(runtime.supervisor_tick(base))
        analysis.assert_not_called()
        self.assertTrue(run.ai_auto_defer)
        self.assertEqual(run.ai_auto_deadline, base + 32.0)
        self.assertEqual(runtime._last_run_id, run.id)
        self.assertEqual(runtime._last_auto_at, 0.0)
        self.assertIsNone(runtime._last_error)

    def test_signal_just_below_warning_threshold_does_not_analyze(self) -> None:
        # The live supervisor triggers at demo.MOCK_WARNING_THRESHOLD (0.35).
        run = self.auto_run(signal=demo.MOCK_WARNING_THRESHOLD - 0.001)
        base = monotonic()
        with patch.object(runtime, "get_config", return_value=self.live_config()), \
                patch.object(runtime, "run_analysis") as analysis:
            self.assertIsNone(runtime.supervisor_tick(base))
        analysis.assert_not_called()
        self.assertTrue(run.ai_auto_defer)
        self.assertEqual(runtime._last_auto_at, 0.0)

    def test_lease_is_refreshed_on_each_claim_tick(self) -> None:
        run = self.auto_run(signal=0.2)
        base = monotonic()
        with patch.object(runtime, "get_config", return_value=self.live_config()), \
                patch.object(runtime, "run_analysis") as analysis:
            self.assertIsNone(runtime.supervisor_tick(base))
            self.assertEqual(run.ai_auto_deadline, base + 32.0)
            self.assertIsNone(runtime.supervisor_tick(base + 1.0))
        analysis.assert_not_called()
        self.assertEqual(run.ai_auto_deadline, base + 33.0)
        self.assertTrue(run.ai_auto_defer)
        self.assertEqual(runtime._last_auto_at, 0.0)

    def test_signal_at_warning_threshold_triggers_auto_analysis_with_kwargs(self) -> None:
        run = self.auto_run(signal=demo.MOCK_WARNING_THRESHOLD)
        base = monotonic()
        sentinel = object()
        with patch.object(runtime, "get_config", return_value=self.live_config()), \
                patch.object(runtime, "run_analysis", return_value=sentinel) as analysis:
            result = runtime.supervisor_tick(base)
        self.assertIs(result, sentinel)
        analysis.assert_called_once_with(
            target_device_id="tokamak-01", run_id=run.id, apply=True, trigger="auto",
        )
        self.assertTrue(run.ai_auto_defer)
        self.assertEqual(run.ai_auto_deadline, base + 32.0)
        self.assertEqual(runtime._last_auto_at, base)
        self.assertEqual(runtime._last_run_id, run.id)
        self.assertIsNone(runtime._last_error)
        self.assertFalse(run.ai_auto_disabled)

    def test_interval_suppresses_repeats_and_new_run_resets_interval(self) -> None:
        run = self.auto_run(signal=0.5)
        base = monotonic()
        sentinel = object()
        with patch.object(runtime, "get_config", return_value=self.live_config()), \
                patch.object(runtime, "run_analysis", return_value=sentinel) as analysis:
            self.assertIs(runtime.supervisor_tick(base), sentinel)
            self.assertEqual(analysis.call_count, 1)
            self.assertIsNone(runtime.supervisor_tick(base + 1.0))
            self.assertEqual(analysis.call_count, 1)
            self.assertIs(runtime.supervisor_tick(base + 2.1), sentinel)
            self.assertEqual(analysis.call_count, 2)
            self.assertEqual(
                [call.kwargs["run_id"] for call in analysis.call_args_list], [run.id, run.id],
            )
            # A replacement run resets the interval and triggers immediately.
            run.id = "replacement-run-id"
            self.assertIs(runtime.supervisor_tick(base + 2.2), sentinel)
        self.assertEqual(analysis.call_count, 3)
        self.assertEqual(analysis.call_args.kwargs["run_id"], "replacement-run-id")
        self.assertEqual(runtime._last_run_id, "replacement-run-id")
        self.assertEqual(runtime._last_auto_at, base + 2.2)
        self.assertEqual(run.ai_auto_deadline, base + 2.2 + 32.0)

    def test_takeover_disabled_fault_or_protection_suppress(self) -> None:
        cases = ("takeover", "auto_disabled", "fault", "protection")
        for case in cases:
            with self.subTest(case=case):
                self.fresh()
                run = self.auto_run(signal=0.5)
                base = monotonic()
                run.ai_auto_defer = True
                run.ai_auto_deadline = base + 60
                if case == "takeover":
                    run.ai_takeover = True
                elif case == "auto_disabled":
                    run.ai_auto_disabled = True
                elif case == "fault":
                    run.fault_at = base
                else:
                    run.tearing_mode = demo.TearingModeEvent(
                        "tokamak-01", "agent", severity="protection",
                    )
                with patch.object(runtime, "get_config", return_value=self.live_config()), \
                        patch.object(runtime, "run_analysis") as analysis:
                    self.assertIsNone(runtime.supervisor_tick(base))
                analysis.assert_not_called()
                self.assertFalse(run.ai_auto_defer)
                self.assertEqual(runtime._last_auto_at, 0.0)

    def test_busy_analysis_is_swallowed_and_lease_kept(self) -> None:
        run = self.auto_run(signal=0.5)
        base = monotonic()
        run.ai_auto_defer = True
        run.ai_auto_deadline = base + 60
        with patch.object(runtime, "get_config", return_value=self.live_config()), \
                patch.object(
                    runtime, "run_analysis",
                    side_effect=AnalysisBusy("已有 Agent 分析正在进行，请稍后再试。"),
                ) as analysis:
            self.assertIsNone(runtime.supervisor_tick(base))
        self.assertEqual(analysis.call_count, 1)
        self.assertFalse(run.ai_auto_disabled)
        self.assertTrue(run.ai_auto_defer)
        # The supervisor refreshes its own lease before calling run_analysis.
        self.assertEqual(run.ai_auto_deadline, base + 32.0)
        self.assertEqual(runtime._last_auto_at, base)
        self.assertIsNone(runtime._last_error)

    def test_unexpected_error_disables_auto_and_records_type(self) -> None:
        run = self.auto_run(signal=0.5)
        base = monotonic()
        run.ai_auto_defer = True
        run.ai_auto_deadline = base + 60
        with patch.object(runtime, "get_config", return_value=self.live_config()), \
                patch.object(runtime, "run_analysis", side_effect=RuntimeError("boom")) as analysis:
            self.assertIsNone(runtime.supervisor_tick(base))
            self.assertTrue(run.ai_auto_disabled)
            self.assertFalse(run.ai_auto_defer)
            self.assertEqual(runtime._last_error, "RuntimeError")
            self.assertEqual(runtime._last_auto_at, base)
            # Once disabled, later ticks do not call the model again.
            self.assertIsNone(runtime.supervisor_tick(base + 5.0))
        self.assertEqual(analysis.call_count, 1)

    def test_custom_lease_uses_timeout_and_interval(self) -> None:
        run = self.auto_run(signal=0.5)
        base = monotonic()
        config = self.live_config(timeout_seconds=5.0, auto_interval_seconds=4.0)
        # lease = max(5 + 4 + 10, 4 * 4) = 19
        with patch.object(runtime, "get_config", return_value=config), \
                patch.object(runtime, "run_analysis", return_value=object()) as analysis:
            runtime.supervisor_tick(base)
        analysis.assert_called_once()
        self.assertEqual(run.ai_auto_deadline, base + 19.0)

    def test_reset_supervisor_clears_globals(self) -> None:
        run = self.auto_run(signal=0.5)
        base = monotonic()
        with patch.object(runtime, "get_config", return_value=self.live_config()), \
                patch.object(runtime, "run_analysis", return_value=object()):
            runtime.supervisor_tick(base)
        self.assertEqual(runtime._last_auto_at, base)
        self.assertEqual(runtime._last_run_id, run.id)
        runtime.reset_supervisor()
        self.assertEqual(runtime._last_auto_at, 0.0)
        self.assertIsNone(runtime._last_run_id)
        self.assertIsNone(runtime._last_error)


# ---------------------------------------------------------------------------
# Demo integration: AI defer postpones the deterministic Mock thresholds
# ---------------------------------------------------------------------------


class AutoDeferIntegrationTest(AITestCase):
    """demo.frame_at() must not race the live supervisor for warn/protect."""

    def test_ai_defer_postpones_mock_warning_until_deadline(self) -> None:
        run = self.start_demo(
            scenario="auto_tearing_mode", demand_mw=6.0, advance=13.0, signal=0.0,
        )
        base = monotonic()
        run.ai_auto_defer = True
        run.ai_auto_deadline = base + 0.5

        deferred = demo.frame_at(run, base)
        self.assertAlmostEqual(run.mock_signal, 0.5, delta=0.02)
        self.assertTrue(run.ai_auto_defer)
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)
        self.assertEqual(deferred["risk"]["state"], "monitoring")

        after_deadline = demo.frame_at(run, base + 1.0)
        self.assertFalse(run.ai_auto_defer)
        self.assertIsNotNone(run.tearing_mode)
        assert run.tearing_mode is not None
        self.assertEqual(run.tearing_mode.severity, "warning")
        self.assertEqual(run.tearing_mode.source, "agent")
        self.assertEqual(after_deadline["risk"]["state"], "warning")
        self.assertEqual(after_deadline["risk"]["source"], "agent")
        self.assertEqual(after_deadline["risk"]["event_id"], run.tearing_mode.id)
        self.assertIsNone(run.fault_at)

    def test_ai_defer_postpones_mock_protection_until_deadline(self) -> None:
        run = self.start_demo(
            scenario="auto_tearing_mode", demand_mw=6.0, advance=15.5, signal=0.0,
        )
        base = monotonic()
        run.ai_auto_defer = True
        run.ai_auto_deadline = base + 1.0

        deferred = demo.frame_at(run, base)
        self.assertGreater(run.mock_signal, 0.9)
        self.assertTrue(run.ai_auto_defer)
        self.assertIsNone(run.tearing_mode)
        self.assertIsNone(run.fault_at)
        self.assertEqual(deferred["risk"]["state"], "monitoring")
        self.assertIsNotNone(run.mock_threshold_since)

        after_deadline = demo.frame_at(run, base + 1.5)
        self.assertFalse(run.ai_auto_defer)
        self.assertIsNotNone(run.tearing_mode)
        assert run.tearing_mode is not None
        self.assertEqual(run.tearing_mode.severity, "protection")
        self.assertEqual(run.tearing_mode.source, "agent")
        self.assertIsNotNone(run.fault_at)
        self.assertAlmostEqual(run.fault_at, base + 1.5, delta=0.01)
        self.assertEqual(after_deadline["risk"]["state"], "protection")
        self.assertEqual(after_deadline["risk"]["event_id"], run.tearing_mode.id)
        # The warning created on the same frame shares the protection event ID.
        warning_events = [
            event for event in run.events
            if event.get("event_id") == run.tearing_mode.id and event.get("severity") == "warning"
        ]
        protect_events = [
            event for event in run.events
            if event.get("event_id") == run.tearing_mode.id and event.get("severity") == "protection"
        ]
        self.assertTrue(warning_events)
        self.assertTrue(protect_events)
        self.assertEqual(protect_events[-1]["actor"], "等离子体 Agent")

    def test_without_ai_defer_mock_still_warns_and_protects_on_schedule(self) -> None:
        run = self.start_demo(
            scenario="auto_tearing_mode", demand_mw=6.0, advance=13.0, signal=0.0,
        )
        base = monotonic()
        warning = demo.frame_at(run, base)
        self.assertEqual(warning["risk"]["state"], "warning")
        # Signal crosses 0.70 at ~14.2 demo seconds; the 1 s dwell then elapses.
        dwell_start = demo.frame_at(run, base + 1.5)
        self.assertEqual(dwell_start["risk"]["state"], "warning")
        self.assertIsNotNone(run.mock_threshold_since)
        protection = demo.frame_at(run, base + 3.0)
        self.assertEqual(protection["risk"]["state"], "protection")
        self.assertEqual(protection["risk"]["event_id"], warning["risk"]["event_id"])


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------


class AuditLogTest(unittest.TestCase):
    """Append-only JSONL audit trail with bounded in-memory history."""

    def setUp(self) -> None:
        self.path = artifact_path("audit-unit", ".jsonl")
        self.addCleanup(unlink_quietly, self.path)
        self.log = AuditLog(path=self.path, limit=3)

    def test_append_recent_last_and_reload_from_disk(self) -> None:
        for index in range(4):
            self.log.append(make_run_result(f"audit-{index}", f"evt-{index}"))
        self.assertEqual(len(self.log._entries), 3)
        self.assertEqual(
            [entry["audit_id"] for entry in self.log.recent(10)],
            ["audit-3", "audit-2", "audit-1"],
        )
        self.assertEqual(self.log.last()["audit_id"], "audit-3")
        self.assertEqual(self.log.recent(1)[0]["audit_id"], "audit-3")
        self.assertEqual(self.log.recent(0)[0]["audit_id"], "audit-3")
        lines = self.path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 4, "文件按追加写入，不截断历史")
        self.assertEqual([json.loads(line)["audit_id"] for line in lines], [
            "audit-0", "audit-1", "audit-2", "audit-3",
        ])
        self.assertEqual(json.loads(lines[0])["event_id"], "evt-0")

        reloaded = AuditLog(path=self.path, limit=3)
        self.assertEqual(
            [entry["audit_id"] for entry in reloaded.recent(10)],
            ["audit-3", "audit-2", "audit-1"],
        )
        self.assertEqual(reloaded.last()["audit_id"], "audit-3")
        # Entries survive a restart and keep the full finding/policy shape.
        self.assertEqual(reloaded.last()["policy"]["action"], "none")
        self.assertEqual(reloaded.last()["findings"], [])

    def test_corrupt_lines_are_skipped(self) -> None:
        lines = [
            json.dumps({"audit_id": "a"}),
            "not-json",
            json.dumps({"audit_id": "b"}),
            "[1, 2, 3]",
            json.dumps({"audit_id": "c"}),
        ]
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        log = AuditLog(path=self.path, limit=10)
        self.assertEqual([entry["audit_id"] for entry in log.recent(10)], ["c", "b", "a"])
        self.assertEqual(log.last()["audit_id"], "c")
        self.assertEqual(len(log.recent(2)), 2)

    def test_reset_clears_memory_and_switches_path(self) -> None:
        self.log.append(make_run_result("audit-before"))
        other = artifact_path("audit-other", ".jsonl")
        self.addCleanup(unlink_quietly, other)
        self.log.reset(path=other)
        self.assertEqual(self.log.path, other)
        self.assertEqual(self.log.recent(10), [])
        self.assertIsNone(self.log.last())
        self.log.append(make_run_result("audit-after"))
        self.assertEqual([entry["audit_id"] for entry in self.log.recent(10)], ["audit-after"])
        self.assertEqual(len(self.path.read_text(encoding="utf-8").splitlines()), 1)
        self.assertEqual(len(other.read_text(encoding="utf-8").splitlines()), 1)
        self.assertEqual(json.loads(other.read_text(encoding="utf-8").splitlines()[0])["audit_id"], "audit-after")

    def test_unwritable_audit_file_does_not_break_append(self) -> None:
        blocker = artifact_path("audit-blocker", ".txt")
        blocker.write_text("not a directory", encoding="utf-8")
        self.addCleanup(unlink_quietly, blocker)
        log = AuditLog(path=blocker / "audit.jsonl", limit=5)
        log.append(make_run_result("audit-memory-only"))
        self.assertEqual(log.last()["audit_id"], "audit-memory-only")
        self.assertEqual([entry["audit_id"] for entry in log.recent(5)], ["audit-memory-only"])

    def test_default_path_comes_from_environment(self) -> None:
        path = artifact_path("audit-env", ".jsonl")
        self.addCleanup(unlink_quietly, path)
        with clean_ai_environ(FAS_AI_AUDIT_FILE=str(path)):
            log = AuditLog()
            log.append(make_run_result("audit-env"))
            self.assertEqual(log.path, path)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8").splitlines()[0])["audit_id"], "audit-env")


if __name__ == "__main__":
    unittest.main()
