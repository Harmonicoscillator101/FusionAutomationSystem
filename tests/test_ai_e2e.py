"""Real DeepSeek end-to-end acceptance tests for the FAS system management Agent.

These tests use the project's live configuration (``.env`` or environment
variables) and really call the DeepSeek API through the full Coordinator +
sub-agent + tool + policy path.  They are skipped automatically when live mode
is not configured.  No API key is ever printed or asserted into failure text;
only the safe status fields are shown.

Run alone (skips automatically without live config)::

    .venv/Scripts/python.exe -m unittest tests.test_ai_e2e -v

The offline suite lives in ``tests/test_ai.py``.
"""

from __future__ import annotations

import atexit
import json
import unittest
import uuid
from pathlib import Path
from time import monotonic

from fastapi import HTTPException

from backend import demo, device_agents, digital_twin
from backend.ai import runtime
from backend.ai.audit import audit_log
from backend.ai.config import get_config
from backend.ai.orchestrator import run_analysis
from backend.ai.routes import list_runs, read_run, read_status
from backend.ai.tools import TOOL_NAMES


LIVE_CONFIG = get_config()
EXPECTED_ROLES = ["plasma", "magnet", "thermal", "electrical", "safety"]
READ_ONLY_TOOLS = {
    "read_device_telemetry", "read_all_telemetry", "read_device_agent", "read_city_supply",
}
DECISION_LABELS = {"observe": "观察", "warn": "预警", "protect": "保护"}
RISK_STATES = {"warn": "warning", "protect": "protection"}


def _select_artifact_dir() -> Path:
    """Prefer the ignored tests/__pycache__; under the DSH sandbox fall back
    to a directory beside the project (the workspace root is writable)."""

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


def artifact_path(stem: str, suffix: str = ".jsonl") -> Path:
    return ARTIFACT_DIR / f"fas-ai-{stem}-{uuid.uuid4().hex}{suffix}"


def unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def live_skip_reason() -> str | None:
    """Return why a live call is impossible, or ``None`` when configured."""

    config = get_config()
    if config.live and config.configured:
        return None
    if not config.live:
        return "未配置 live DeepSeek（FAS_AI_MODE!=live 或配置无效），跳过真实调用"
    return "未配置 live DeepSeek（缺少 API key 或模型），跳过真实调用"


@unittest.skipUnless(
    LIVE_CONFIG.live and LIVE_CONFIG.configured,
    "未配置 live DeepSeek（FAS_AI_MODE!=live 或缺少 FAS_AI_API_KEY），跳过真实调用",
)
class RealDeepSeekE2ETest(unittest.TestCase):
    """Full-stack acceptance against the real DeepSeek model."""

    def setUp(self) -> None:
        if demo.run is not None and demo.run.active:
            try:
                demo.stop_demo(demo.run.id)
            except HTTPException:
                pass
        demo.run = None
        digital_twin.clear_external_faults()
        digital_twin.reset_device_states()
        runtime.reset_supervisor()
        self.config = get_config()
        reason = live_skip_reason()
        if reason is not None:
            self.skipTest(reason)
        self.audit_path = artifact_path("e2e-audit", ".jsonl")
        audit_log.reset(path=self.audit_path)
        self.addCleanup(self._cleanup)

    def _cleanup(self) -> None:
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

    # -- helpers ------------------------------------------------------------

    def _safe(self, text: str) -> None:
        """Guard against accidental key leakage in test output/failure text."""

        key = self.config.api_key
        if key:
            self.assertNotIn(key, text)

    def _assert_result_contract(self, result, run) -> None:
        self.assertIn(result.source, {"model", "fallback"})
        if result.source == "model":
            self.assertFalse(result.fallback)
            self.assertIsNone(result.fallback_reason)
        else:
            self.assertTrue(result.fallback)
            self.assertTrue(result.fallback_reason)
        self.assertEqual(result.mode, "live")
        self.assertEqual(result.requested_mode, "live")
        self.assertEqual(result.provider, "deepseek")
        self.assertEqual(result.model, self.config.model)
        self.assertEqual(result.trigger, "auto")
        self.assertEqual(result.run_id, run.id)
        self.assertEqual(result.target_device_id, "tokamak-01")
        self.assertRegex(result.event_id, r"^[0-9a-f]{32}$")
        self.assertRegex(result.audit_id, r"^[0-9a-f]{32}$")
        self.assertGreaterEqual(result.confidence, 0.0)
        self.assertLessEqual(result.confidence, 1.0)
        self.assertTrue(result.reason)
        self.assertIn(result.handoff, {"plasma", "magnet", "thermal", "electrical", "safety", "human"})
        self.assertFalse(result.takeover)
        self.assertEqual([finding.role for finding in result.findings], EXPECTED_ROLES)
        for finding in result.findings:
            self.assertEqual(finding.event_id, result.event_id)
            self.assertEqual(finding.device_id, "tokamak-01")
            self.assertTrue(finding.evidence)
            self.assertTrue(finding.recommendation)
        for record in result.tool_calls:
            if record.name in TOOL_NAMES:
                continue
            # Live models occasionally invent a malformed tool name (for
            # example "read_device_telemetry(tokamak-01)"); the whitelist must
            # reject it without breaking the analysis cycle.
            self.assertFalse(record.ok, f"未知工具不应执行成功：{record.name}")
            self.assertIn("白名单", record.summary)
        self.assertGreaterEqual(result.elapsed_ms, 0)
        self._safe(json.dumps(result.model_dump(mode="json"), ensure_ascii=False))

    def _system_events(self, result, trigger: str = "auto") -> list[dict]:
        events = device_agents.list_device_agents()["events"]
        return [
            event for event in events
            if event.get("actor") == "系统管理 Agent"
            and event.get("ai", {}).get("audit_id") == result.audit_id
            and event.get("ai", {}).get("trigger") == trigger
        ]

    def _assert_event_metadata(self, result, event: dict, *, trigger: str) -> None:
        ai = event["ai"]
        self.assertEqual(ai["event_id"], result.event_id)
        self.assertEqual(ai["audit_id"], result.audit_id)
        self.assertEqual(ai["trigger"], trigger)
        self.assertEqual(ai["mode"], "live")
        self.assertEqual(ai["requested_mode"], "live")
        self.assertEqual(ai["provider"], "deepseek")
        self.assertEqual(ai["model"], self.config.model)
        self.assertEqual(ai["source"], result.source)
        self.assertEqual(ai["fallback"], result.fallback)
        self.assertEqual(ai["fallback_reason"], result.fallback_reason)
        self.assertEqual(ai["decision"], result.decision)
        self.assertEqual(ai["confidence"], result.confidence)
        self.assertEqual(ai["reason"], result.reason)
        self.assertEqual(ai["handoff"], result.handoff)
        self.assertEqual(ai["target_device_id"], "tokamak-01")
        self.assertEqual(ai["tool_calls"], [record.name for record in result.tool_calls])
        self.assertEqual(ai["policy_action"], result.policy.action)
        self.assertEqual(ai["policy_status"], result.policy.status)
        self.assertEqual(ai["policy_event_id"], result.policy.event_id)
        self._safe(json.dumps(event, ensure_ascii=False, default=str))

    def _start_manual_flat_top(self):
        demo.start_demo(demo.DemoStartSettings(scenario="manual"))
        run = demo.run
        assert run is not None
        state = digital_twin.current_state(digital_twin.device_metadata("tokamak-01"))
        assert state.pulse is not None
        shift = 11.0
        run.started -= shift
        state.pulse.started -= shift
        # Extend the flat-top window so a slow real model call cannot outlive it.
        state.pulse.shutdown_at += 120.0
        return run

    def _start_auto_flat_top(self):
        demo.start_demo(demo.DemoStartSettings(demand_mw=6.0, scenario="auto_tearing_mode"))
        run = demo.run
        assert run is not None
        state = digital_twin.current_state(digital_twin.device_metadata("tokamak-01"))
        assert state.pulse is not None
        shift = 13.3
        run.started -= shift
        state.pulse.started -= shift
        state.pulse.shutdown_at += 120.0
        run.ai_auto_defer = True
        run.ai_auto_deadline = monotonic() + 300.0
        run.mock_signal = 0.55
        run.mock_threshold_since = None
        return run

    # -- manual scenario ----------------------------------------------------

    def test_manual_demo_real_deepseek_analysis(self) -> None:
        """Manual flat-top demo: real model analysis, tools, policy and events."""

        run = self._start_manual_flat_top()
        result = run_analysis(target_device_id="tokamak-01", run_id=run.id, apply=True)
        label = DECISION_LABELS[result.decision]
        print(
            "\n[real DeepSeek e2e/manual] "
            f"source={result.source} fallback={result.fallback} decision={result.decision} "
            f"confidence={result.confidence:.2f} findings={len(result.findings)} "
            f"tools={[record.name for record in result.tool_calls]} "
            f"policy={result.policy.status}/{result.policy.action} elapsed_ms={result.elapsed_ms}"
        )

        # Source, structure and agent identity.  The exact decision may vary.
        self.assertEqual(
            result.source, "model",
            f"真实模型调用失败并回退：{result.fallback_reason}",
        )
        self.assertFalse(result.fallback)
        self.assertIsNone(result.fallback_reason)
        self.assertEqual(result.mode, "live")
        self.assertEqual(result.requested_mode, "live")
        self.assertEqual(result.provider, "deepseek")
        self.assertEqual(result.model, self.config.model)
        self.assertEqual(result.trigger, "manual")
        self.assertEqual(result.run_id, run.id)
        self.assertEqual(result.target_device_id, "tokamak-01")
        self.assertRegex(result.event_id, r"^[0-9a-f]{32}$")
        self.assertRegex(result.audit_id, r"^[0-9a-f]{32}$")
        self.assertIn(result.decision, {"observe", "warn", "protect"})
        self.assertGreaterEqual(result.confidence, 0.0)
        self.assertLessEqual(result.confidence, 1.0)
        self.assertTrue(result.reason)
        self.assertIn(result.handoff, {"plasma", "magnet", "thermal", "electrical", "safety", "human"})
        self.assertFalse(result.takeover)

        # Five sub-agent findings in the fixed role order.
        self.assertEqual(len(result.findings), 5)
        self.assertEqual([finding.role for finding in result.findings], EXPECTED_ROLES)
        for finding in result.findings:
            self.assertEqual(finding.event_id, result.event_id)
            self.assertEqual(finding.device_id, "tokamak-01")
            self.assertIn(finding.severity, {"observe", "warn", "protect"})
            self.assertGreaterEqual(finding.confidence, 0.0)
            self.assertLessEqual(finding.confidence, 1.0)
            self.assertTrue(finding.evidence)
            self.assertTrue(finding.recommendation)

        # At least one read-only tool call, all calls whitelisted.
        self.assertGreaterEqual(len(result.tool_calls), 1, "Coordinator 应至少调用一个只读工具")
        names = [record.name for record in result.tool_calls]
        read_only_ok = [
            record for record in result.tool_calls
            if record.name in READ_ONLY_TOOLS and record.ok
        ]
        self.assertTrue(read_only_ok, f"未发现成功的只读工具调用：{names}")
        for record in result.tool_calls:
            if record.name not in TOOL_NAMES:
                # A malformed model tool name is rejected, never executed.
                self.assertFalse(record.ok, f"未知工具不应执行成功：{record.name}")
                self.assertIn("白名单", record.summary)
            self.assertTrue(record.summary)

        # Deterministic policy is the only writer; flat-top tokamak must pass.
        self.assertTrue(result.policy.allowed, result.policy.message)
        self.assertEqual(result.policy.device_id, "tokamak-01")
        if result.decision == "observe":
            self.assertEqual(result.policy.status, "skipped")
            self.assertEqual(result.policy.action, "none")
            self.assertEqual(result.policy.event_id, result.event_id)
            self.assertIsNone(run.tearing_mode)
            self.assertIsNone(run.fault_at)
        else:
            self.assertEqual(result.policy.status, "applied")
            expected_action = {
                "warn": "trigger_tearing_warning",
                "protect": "trigger_tearing_protection",
            }[result.decision]
            self.assertEqual(result.policy.action, expected_action)
            self.assertEqual(result.policy.event_id, result.event_id)
            self.assertEqual(result.policy.severity, result.decision)
            self.assertIsNotNone(result.policy.incident)
            self.assertIsNotNone(run.tearing_mode)
            assert run.tearing_mode is not None
            self.assertEqual(run.tearing_mode.id, result.event_id)
            self.assertEqual(run.tearing_mode.source, "agent")
            self.assertEqual(run.tearing_mode.severity, RISK_STATES[result.decision])

        # Same event ID / decision through the read models and unified events.
        agents = device_agents.list_device_agents()
        self.assertEqual(agents["run_id"], run.id)
        self.assertFalse(agents["ai_takeover"])
        events = agents["events"]
        ai_events = [event for event in events if event.get("ai")]
        self.assertTrue(ai_events)
        system_events = self._system_events(result, trigger="manual")
        self.assertEqual(len(system_events), 1)
        system_event = system_events[0]
        self._assert_event_metadata(result, system_event, trigger="manual")
        self.assertIn(
            f"deepseek/{self.config.model} 系统管理 Agent 分析完成：建议 {label}"
            f"（置信度 {result.confidence:.2f}）。",
            system_event["event"],
        )
        self.assertIn(result.reason, system_event["event"])
        if result.decision == "observe":
            self.assertNotIn("策略层已执行", system_event["event"])
            risk = demo.read_demo()["risk"]
            self.assertEqual(risk["state"], "monitoring")
            self.assertEqual(demo.read_supply()["risk"]["state"], "monitoring")
        else:
            self.assertIn("策略层已执行", system_event["event"])
            self.assertEqual(system_event["event_id"], result.event_id)
            self.assertEqual(system_event["source"], "agent")
            self.assertEqual(system_event["severity"], RISK_STATES[result.decision])
            risk = demo.read_demo()["risk"]
            self.assertEqual(risk["state"], RISK_STATES[result.decision])
            self.assertEqual(risk["event_id"], result.event_id)
            self.assertEqual(risk["source"], "agent")
            self.assertEqual(demo.read_supply()["risk"]["event_id"], result.event_id)
            same_event = [
                event for event in events
                if event.get("event_id") == result.event_id and event.get("ai")
            ]
            self.assertTrue(same_event)
            self.assertTrue(all(event["ai"]["event_id"] == result.event_id for event in same_event))

        # The audit trail records the same run and can be read through the routes.
        last = audit_log.last()
        assert last is not None
        self.assertEqual(last["audit_id"], result.audit_id)
        self.assertEqual(last["event_id"], result.event_id)
        self.assertEqual(last["source"], "model")
        self.assertFalse(last["fallback"])
        self.assertEqual(last["decision"], result.decision)
        self.assertEqual(len(last["findings"]), 5)
        self.assertEqual(last["policy"]["status"], result.policy.status)
        self.assertEqual(
            [record["name"] for record in last["tool_calls"]], names,
        )
        self.assertEqual(read_status()["last_run"]["audit_id"], result.audit_id)
        self.assertEqual(list_runs(1)["runs"][0]["audit_id"], result.audit_id)
        self.assertEqual(read_run(result.audit_id)["event_id"], result.event_id)
        self.assertEqual(len(self.audit_path.read_text(encoding="utf-8").splitlines()), 1)
        self._safe(json.dumps(result.model_dump(mode="json"), ensure_ascii=False))
        self._safe(json.dumps(events, ensure_ascii=False, default=str))
        self._safe(self.audit_path.read_text(encoding="utf-8"))

    # -- automatic scenario -------------------------------------------------

    def test_auto_demo_real_deepseek_warn_then_protect(self) -> None:
        """Automatic scenario: real Agent manages warn -> protect in order.

        The model may under- or over-react; the deterministic safety net then
        clamps or falls back to the Mock decision.  The final outcome must still
        be a warning followed by protection on the same event ID.
        """

        run = self._start_auto_flat_top()

        # Stage 1: signal 0.55 (>= 0.35 warning threshold, < 0.70 protection).
        warn_result = run_analysis(
            target_device_id="tokamak-01", run_id=run.id, apply=True, trigger="auto",
        )
        print(
            "\n[real DeepSeek e2e/auto-warn] "
            f"source={warn_result.source} fallback={warn_result.fallback} "
            f"decision={warn_result.decision} confidence={warn_result.confidence:.2f} "
            f"tools={[record.name for record in warn_result.tool_calls]} "
            f"policy={warn_result.policy.status}/{warn_result.policy.action} "
            f"elapsed_ms={warn_result.elapsed_ms}"
        )
        self._assert_result_contract(warn_result, run)
        # Required at 0.55 is warn: model -> warn, over-reaction clamps to warn,
        # under-reaction/low confidence falls back to Mock warn.
        self.assertEqual(warn_result.decision, "warn")
        self.assertTrue(warn_result.policy.allowed)
        self.assertEqual(warn_result.policy.status, "applied")
        self.assertEqual(warn_result.policy.action, "trigger_tearing_warning")
        self.assertEqual(warn_result.policy.event_id, warn_result.event_id)
        self.assertIsNotNone(run.tearing_mode)
        assert run.tearing_mode is not None
        warn_event_id = run.tearing_mode.id
        self.assertEqual(warn_event_id, warn_result.event_id)
        self.assertEqual(run.tearing_mode.severity, "warning")
        self.assertEqual(run.tearing_mode.source, "agent")
        self.assertIsNone(run.fault_at)
        risk = demo.read_demo()["risk"]
        self.assertEqual(risk["state"], "warning")
        self.assertEqual(risk["event_id"], warn_event_id)
        self.assertEqual(demo.read_supply()["risk"]["event_id"], warn_event_id)
        warn_system = self._system_events(warn_result, trigger="auto")
        self.assertEqual(len(warn_system), 1)
        self._assert_event_metadata(warn_result, warn_system[0], trigger="auto")
        self.assertEqual(warn_system[0]["event_id"], warn_event_id)
        if warn_result.fallback:
            self.assertIn("模型不可用，已使用确定性回退", warn_system[0]["event"])
        else:
            self.assertIn(
                f"系统管理 Agent 分析完成：建议 预警（置信度 {warn_result.confidence:.2f}）。",
                warn_system[0]["event"],
            )
        self.assertIn("策略层已执行：策略层已执行撕裂模预警", warn_system[0]["event"])
        self._safe(json.dumps(warn_system[0], ensure_ascii=False, default=str))

        # Stage 2: advance the pulse into the protection dwell window and keep
        # the supervisor lease alive; signal 1.0 with >= 1 s above 0.70.
        advance = 2.2
        state = digital_twin.current_state(digital_twin.device_metadata("tokamak-01"))
        assert state.pulse is not None
        run.started -= advance
        state.pulse.started -= advance
        run.mock_signal = 1.0
        run.mock_threshold_since = monotonic() - 1.5
        run.ai_auto_defer = True
        run.ai_auto_deadline = monotonic() + 300.0

        protect_result = run_analysis(
            target_device_id="tokamak-01", run_id=run.id, apply=True, trigger="auto",
        )
        print(
            "\n[real DeepSeek e2e/auto-protect] "
            f"source={protect_result.source} fallback={protect_result.fallback} "
            f"decision={protect_result.decision} confidence={protect_result.confidence:.2f} "
            f"tools={[record.name for record in protect_result.tool_calls]} "
            f"policy={protect_result.policy.status}/{protect_result.policy.action} "
            f"elapsed_ms={protect_result.elapsed_ms}"
        )
        self._assert_result_contract(protect_result, run)
        # Required at 1.0 with >= 1 s dwell is protect; under-reaction falls back
        # to Mock protect, so the protection action is deterministic.
        self.assertEqual(protect_result.decision, "protect")
        self.assertTrue(protect_result.policy.allowed)
        self.assertEqual(protect_result.policy.status, "applied")
        self.assertEqual(protect_result.policy.action, "trigger_tearing_protection")
        self.assertEqual(protect_result.policy.event_id, warn_event_id)
        self.assertEqual(protect_result.policy.severity, "protect")
        self.assertIsNotNone(run.fault_at)
        self.assertIsNotNone(run.tearing_mode)
        assert run.tearing_mode is not None
        self.assertEqual(run.tearing_mode.id, warn_event_id)
        self.assertEqual(run.tearing_mode.severity, "protection")
        self.assertEqual(run.tearing_mode.source, "agent")
        protect_system = self._system_events(protect_result, trigger="auto")
        self.assertEqual(len(protect_system), 1)
        self._assert_event_metadata(protect_result, protect_system[0], trigger="auto")
        self.assertEqual(protect_system[0]["event_id"], warn_event_id)
        if protect_result.fallback:
            self.assertIn("模型不可用，已使用确定性回退", protect_system[0]["event"])
        else:
            self.assertIn(
                f"系统管理 Agent 分析完成：建议 保护（置信度 {protect_result.confidence:.2f}）。",
                protect_system[0]["event"],
            )
        self.assertIn("策略层已执行：策略层已执行保护降功率", protect_system[0]["event"])
        self._safe(json.dumps(protect_system[0], ensure_ascii=False, default=str))

        # Protection locks the pulse, drops net output and increases the city gap.
        after = demo.frame_at(run, monotonic() + 3.5, observe_mock=False)
        self.assertEqual(after["risk"]["state"], "protection")
        self.assertEqual(after["risk"]["event_id"], warn_event_id)
        self.assertEqual(after["risk"]["source"], "agent")
        self.assertIsNotNone(after["risk"]["fault_time_seconds"])
        self.assertGreater(after["grid"]["generation_deficit_mw"], 0.0)
        self.assertLessEqual(after["grid"]["shortfall_mw"], after["grid"]["generation_deficit_mw"])
        self.assertEqual(demo.read_demo()["risk"]["event_id"], warn_event_id)
        self.assertEqual(demo.read_supply()["risk"]["state"], "protection")
        self.assertEqual(demo.read_supply()["risk"]["event_id"], warn_event_id)
        # Automatic management stops after protection (or after a fallback).
        self.assertTrue(run.ai_auto_disabled)
        self.assertFalse(run.ai_auto_defer)

        # Unified timeline: warning then protection on the same event ID, each
        # carrying the AI metadata of its own live analysis cycle.
        agents = device_agents.list_device_agents()
        self.assertTrue(agents["protection_used"])
        self.assertFalse(agents["ai_takeover"])
        events = agents["events"]
        same_event = [event for event in events if event.get("event_id") == warn_event_id]
        self.assertTrue(same_event)
        ai_for_event = [event for event in same_event if event.get("ai")]
        decisions = [event["ai"]["decision"] for event in ai_for_event]
        self.assertIn("warn", decisions)
        self.assertIn("protect", decisions)
        # The warning cycle used the warning event ID; the protection cycle
        # minted a new observation event ID but the policy reused the warning
        # event ID for the incident upgrade.
        self.assertEqual(
            {event["ai"]["event_id"] for event in ai_for_event},
            {warn_result.event_id, protect_result.event_id},
        )
        self.assertTrue(
            all(event["ai"]["policy_event_id"] == warn_event_id for event in ai_for_event)
        )
        self.assertIn(warn_result.audit_id, [event["ai"]["audit_id"] for event in ai_for_event])
        self.assertIn(protect_result.audit_id, [event["ai"]["audit_id"] for event in ai_for_event])
        for event in ai_for_event:
            self.assertEqual(event["ai"]["trigger"], "auto")
            self.assertEqual(event["ai"]["mode"], "live")
            self.assertIn(event["ai"]["source"], {"model", "fallback"})
            self.assertEqual(event["ai"]["target_device_id"], "tokamak-01")
        self._safe(json.dumps(events, ensure_ascii=False, default=str))

        # Both cycles are persisted to the isolated audit log.
        runs = list_runs(10)["runs"]
        self.assertEqual([entry["audit_id"] for entry in runs], [
            protect_result.audit_id, warn_result.audit_id,
        ])
        self.assertEqual([entry["trigger"] for entry in runs], ["auto", "auto"])
        # list_runs() returns newest first: protect, then the earlier warn.
        self.assertEqual([entry["decision"] for entry in runs], ["protect", "warn"])
        self.assertEqual(runs[0]["policy"]["event_id"], warn_event_id)
        self.assertGreaterEqual(
            len(self.audit_path.read_text(encoding="utf-8").splitlines()), 2,
        )
        self._safe(self.audit_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
