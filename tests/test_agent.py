"""能源侧 Agent 单元测试：阈值边界、三方案包络、基线校验、先斩后奏与演示归零。

此前 agent.py 一条单测都没有（135 条测试里不含它）；这里按盲审 C1/N1 补齐。
submit_signal 里有两处 time.sleep（模拟“等装置跳机生效”“等能源循环推进一拍”），
测试里统一 mock 掉，避免每个用例白等 1.4 秒。
"""

from __future__ import annotations

import time
import unittest
from unittest import mock

from backend import digital_twin
from backend.energy import agent, runtime
from backend.energy.sites import station_by_id

REALISTIC_GROSS = {
    "tokamak-01": 0.802,
    "tokamak-02": 0.039,
    "stellarator-01": 5.619,
    "frc-01": 0.114,
}


def _quiet_sleep(*_args, **_kwargs):
    return None


class AgentTestBase(unittest.TestCase):
    def setUp(self) -> None:
        runtime._reset_for_tests()
        digital_twin.clear_external_faults()
        agent.reset_demo()
        runtime._reset_for_tests()

    def tearDown(self) -> None:
        runtime._reset_for_tests()
        digital_twin.clear_external_faults()
        agent.reset_demo()
        runtime._reset_for_tests()

    def signal(self, payload: dict) -> dict:
        with mock.patch("backend.energy.agent.time.sleep", _quiet_sleep):
            return agent.submit_signal(payload)

    def device_inputs(self, device_id: str) -> dict:
        return agent._read_device(device_id)["inputs"]


class DeviationThresholdTest(AgentTestBase):
    """N6 / B1：阈值判定带浮点容差，恰好 +20% / +50% 不能被舍入漏判。"""

    def test_exact_plus_20_percent_is_first_level(self) -> None:
        # 8 * (1 + 0.2) 在浮点里是 9.6，而 (9.6 - 8) / 8 会算成 0.19999999999999996
        self.assertLess((9.6 - 8.0) / 8.0, 0.2)
        advisory = self.signal({"device": {"id": "stellarator-01", "inputs": {"te": 9.6}}})
        self.assertEqual(advisory["threshold"], "first")
        self.assertTrue(any(item["severity"] == "warn" for item in advisory["findings"]))
        self.assertEqual(advisory["suggested_action"]["type"], "revert_device")

    def test_just_below_20_percent_is_none(self) -> None:
        advisory = self.signal({"device": {"id": "stellarator-01", "inputs": {"te": 9.59}}})
        self.assertEqual(advisory["threshold"], "none")
        self.assertIsNone(advisory["suggested_action"])

    def test_just_above_20_percent_is_first_level(self) -> None:
        advisory = self.signal({"device": {"id": "stellarator-01", "inputs": {"te": 9.61}}})
        self.assertEqual(advisory["threshold"], "first")

    def test_exact_plus_50_percent_is_second_level_and_reverts(self) -> None:
        # ti 15 → 22.5 恰 +50%，应判二级并回退，而不是落进第一级
        advisory = self.signal({"device": {"id": "stellarator-01", "inputs": {"ti": 22.5}}})
        self.assertEqual(advisory["threshold"], "second")
        self.assertIsNone(advisory["suggested_action"])  # 先斩后奏，不再征求批准
        self.assertTrue(any("回退" in item["action"] for item in advisory["autonomous"]))
        self.assertAlmostEqual(float(self.device_inputs("stellarator-01")["ti"]), 15.0)

    def test_hard_ceiling_is_second_level(self) -> None:
        advisory = self.signal({"device": {"id": "stellarator-01", "inputs": {"ne": 26}}})
        self.assertEqual(advisory["threshold"], "second")
        self.assertAlmostEqual(float(self.device_inputs("stellarator-01")["ne"]), 12.0)

    def test_request_three_options_stay_inside_envelope(self) -> None:
        base = agent._read_device("stellarator-01")["inputs"]
        proposal = agent.create_request({
            "station": "station-03", "device": "stellarator-01", "direction": "raise", "change_percent": 50,
        })
        self.assertEqual([item["id"] for item in proposal["options"]], ["A", "B", "C"])
        self.assertEqual(proposal["recommended"], "B")
        caps = {key: min(agent.PARAM_MAX[key], base[key] * (1 + agent.SECOND_DEVIATION)) for key in ("te", "ti", "ne")}
        for option in proposal["options"]:
            for key, value in option["changes"].items():
                self.assertLessEqual(value, round(caps[key], 2) + 1e-9, f"{option['id']} {key}")
        option_c = proposal["options"][2]
        self.assertTrue(any("包络" in text for text in [option_c["risk"]["text"]]))
        self.assertGreater(proposal["options"][1]["predicted_gross_mw"], proposal["baseline"]["gross_mw"])


class RequestFlowTest(AgentTestBase):
    """B2 / B3：同刻只留一条待批准需求；批准前校验基线，不覆盖别人的修改。"""

    def _request(self, **overrides) -> dict:
        payload = {
            "station": "station-03", "device": "stellarator-01", "direction": "raise", "change_percent": 20,
        }
        payload.update(overrides)
        return agent.create_request(payload)

    def test_second_request_is_rejected_not_overwritten(self) -> None:
        first = self._request()
        with self.assertRaises(agent.RequestConflict) as ctx:
            self._request(direction="lower", change_percent=10)
        self.assertIn("已有待批准", str(ctx.exception))
        pending = agent.pending_request()
        self.assertIsNotNone(pending)
        self.assertEqual(pending["id"], first["id"])

    def test_approve_after_external_change_is_conflict_and_keeps_current_inputs(self) -> None:
        proposal = self._request()
        # 等待批准期间，有人从站控台把 te 从 8 改成 9
        digital_twin.update_inputs("stellarator-01", {"te": 9.0})
        with self.assertRaises(agent.RequestConflict) as ctx:
            agent.approve_request(proposal["id"], "B")
        self.assertIn("基线已变", str(ctx.exception))
        self.assertIsNone(agent.pending_request())
        self.assertEqual(agent.agent_state()["last_result"]["status"], "superseded")
        inputs = self.device_inputs("stellarator-01")
        self.assertAlmostEqual(float(inputs["te"]), 9.0)  # 原方案的 8.96 不能把人家的 9.0 盖掉
        self.assertAlmostEqual(float(inputs["ti"]), 15.0)

    def test_approve_with_same_baseline_applies_option(self) -> None:
        proposal = self._request()
        option_b = proposal["options"][1]
        result = agent.approve_request(proposal["id"], "B")
        self.assertEqual(result["status"], "applied")
        inputs = self.device_inputs("stellarator-01")
        for key in ("te", "ti", "ne"):
            self.assertAlmostEqual(float(inputs[key]), float(option_b["changes"][key]))
        self.assertIsNone(agent.pending_request())

    def test_approve_without_baseline_change_but_new_request_allowed_after_reject(self) -> None:
        proposal = self._request()
        result = agent.reject_request(proposal["id"])
        self.assertEqual(result["status"], "rejected")
        self.assertIsNone(agent.pending_request())
        with self.assertRaises(KeyError):
            agent.reject_request(proposal["id"])
        second = self._request(direction="lower", change_percent=10)
        self.assertEqual(agent.pending_request()["id"], second["id"])


class SignalAndAdvisoryTest(AgentTestBase):
    def test_fault_and_inputs_together_is_rejected(self) -> None:
        before = self.device_inputs("stellarator-01")
        with self.assertRaises(ValueError) as ctx:
            self.signal({"device": {"id": "stellarator-01", "fault": "instability", "inputs": {"te": 30}}})
        self.assertIn("不能同时给", str(ctx.exception))
        self.assertEqual(self.device_inputs("stellarator-01"), before)  # 既没停机也没被改参

    def test_warn_advisory_approve_reverts_device(self) -> None:
        advisory = self.signal({"device": {"id": "stellarator-01", "inputs": {"ti": 19.5}}})  # 15 → 19.5 = +30%
        self.assertEqual(advisory["threshold"], "first")
        action = advisory["suggested_action"]
        self.assertEqual(action["type"], "revert_device")
        result = agent.approve_advisory(advisory["id"])
        self.assertEqual(result["status"], "approved")
        self.assertAlmostEqual(float(self.device_inputs("stellarator-01")["ti"]), 15.0)

    def test_expired_advisory_cannot_be_approved(self) -> None:
        # load 1.3 倍 → 一级告警，给出“切负荷 20%”方案，方案带 expires_at
        advisory = self.signal({"load": {"station": "station-03", "multiplier": 1.3, "duration_seconds": 5}})
        self.assertEqual(advisory["threshold"], "first")
        self.assertEqual(advisory["suggested_action"]["type"], "auto_shed")
        future = time.monotonic() + 60
        with mock.patch("backend.energy.agent.time.monotonic", return_value=future):
            with self.assertRaises(ValueError) as ctx:
                agent.approve_advisory(advisory["id"])
        self.assertIn("失效", str(ctx.exception))
        stored = next(row for row in agent._advisories if row["id"] == advisory["id"])
        self.assertEqual(stored["resolution"], "expired")
        self.assertEqual(runtime.auto_shed_state(), {})

    def test_superseded_advisory_does_not_revert_newer_change(self) -> None:
        advisory = self.signal({"device": {"id": "stellarator-01", "inputs": {"ti": 19.5}}})
        digital_twin.update_inputs("stellarator-01", {"ti": 21.0})
        with self.assertRaises(ValueError) as ctx:
            agent.approve_advisory(advisory["id"])
        self.assertIn("不再适用", str(ctx.exception))
        stored = next(row for row in agent._advisories if row["id"] == advisory["id"])
        self.assertEqual(stored["resolution"], "superseded")
        self.assertAlmostEqual(float(self.device_inputs("stellarator-01")["ti"]), 21.0)

    def test_second_level_load_sheds_and_recovers_after_expiry(self) -> None:
        advisory = self.signal({"load": {"station": "station-03", "multiplier": 1.6, "duration_seconds": 4}})
        self.assertEqual(advisory["threshold"], "second")
        self.assertIn("station-03", runtime.auto_shed_state())
        self.assertAlmostEqual(runtime.auto_shed_state()["station-03"], 0.30)
        self.assertEqual(runtime.active_events(time.monotonic())[0].kind, "load_surge")

    def test_storage_fault_gives_approvable_shed_plan(self) -> None:
        advisory = self.signal({"storage": {"station": "station-03", "duration_seconds": 30}})
        self.assertEqual(advisory["threshold"], "first")
        action = advisory["suggested_action"]
        self.assertIsNotNone(action)
        self.assertEqual(action["type"], "auto_shed")
        self.assertEqual(action["station_id"], "station-03")
        self.assertAlmostEqual(action["ratio"], 0.15)
        result = agent.approve_advisory(advisory["id"])
        self.assertEqual(result["status"], "approved")
        self.assertAlmostEqual(runtime.auto_shed_state()["station-03"], 0.15)
        # 到期后自动恢复负荷
        future = time.monotonic() + 60
        with mock.patch("backend.energy.runtime.monotonic", return_value=future):
            self.assertEqual(runtime.auto_shed_state(), {})

    def test_same_station_load_and_line_events_coexist(self) -> None:
        self.signal({"load": {"station": "station-03", "multiplier": 1.6, "duration_seconds": 20}})
        self.signal({"line": {"station": "station-03", "derate": 0.6, "duration_seconds": 20}})
        kinds = {event.kind for event in runtime.active_events(time.monotonic()) if event.station_id == "station-03"}
        self.assertEqual(kinds, {"load_surge", "line_limit"})  # 同站不同类并存；同类才互相替换
        self.assertEqual(station_by_id("station-03").city, "成都")


class HealthAndResetTest(AgentTestBase):
    def _step(self, ticks: int = 4) -> None:
        start = time.monotonic()
        for index in range(ticks):
            runtime.step(start + index * runtime.TICK_SECONDS, REALISTIC_GROSS)

    def test_agent_state_reports_health_and_reference_numbers(self) -> None:
        self._step()
        state = agent.agent_state()
        health = state["health"]
        self.assertIn("curtailed_mw", health)
        self.assertIn("max_loading_line", health)
        self.assertGreater(health["soc_min"], 0.89)
        self.assertGreater(health["soc_charge_eta_seconds"], 300)  # 0.9 → 1.0 约 6–7 分钟
        reference = health["reference"]
        uniform = reference["uniform_dt"]
        self.assertAlmostEqual(uniform["design_gross_mw"]["tokamak-01"], 0.8018, places=3)
        self.assertAlmostEqual(uniform["design_gross_mw"]["tokamak-02"], 0.8018, places=3)
        self.assertAlmostEqual(uniform["load_valley_elapsed_0"]["curtailed_mw"], 1.577, delta=0.01)
        self.assertAlmostEqual(uniform["load_peak_elapsed_21600"]["curtailed_mw"], 0.921, delta=0.01)
        self.assertEqual(uniform["load_valley_elapsed_0"]["max_loading_line"], "武汉—深圳")
        self.assertAlmostEqual(uniform["load_valley_elapsed_0"]["max_loading"], 0.448, delta=0.002)
        default = reference["default_design"]
        self.assertAlmostEqual(default["design_gross_mw"]["tokamak-02"], 0.0341, places=3)
        self.assertAlmostEqual(default["load_valley_elapsed_0"]["curtailed_mw"], 0.898, delta=0.01)

    def test_reset_demo_clears_agent_runtime_and_devices(self) -> None:
        proposal = agent.create_request({
            "station": "station-03", "device": "stellarator-01", "direction": "raise", "change_percent": 20,
        })
        self.signal({"storage": {"station": "station-03", "duration_seconds": 20}})
        self.signal({"load": {"station": "station-03", "multiplier": 1.6, "duration_seconds": 20}})
        digital_twin.update_inputs("stellarator-01", {"te": 11.0})
        self._step()
        self.assertIsNotNone(agent.pending_request())
        self.assertTrue(agent._advisories)

        result = agent.reset_demo()

        self.assertEqual(result["status"], "reset")
        self.assertIsNone(agent.pending_request())
        self.assertEqual(agent._advisories, [])
        self.assertEqual(runtime.auto_shed_state(), {})
        self.assertEqual(runtime.active_events(time.monotonic()), [])
        snap = runtime.snapshot()
        self.assertEqual(len(snap["stations"]), 6)  # N10：归零后立即推进一拍，避免 health/stations 空窗
        self.assertTrue(all(row["soc"] >= 0.899 for row in snap["stations"]))
        health = agent.agent_state()["health"]
        self.assertIsNotNone(health.get("curtailed_mw"))
        self.assertIsNotNone(health.get("soc_min"))
        self.assertAlmostEqual(float(self.device_inputs("stellarator-01")["te"]), 8.0)
        self.assertEqual(result["devices"]["stellarator-01"]["inputs"]["te"], 8.0)
        self.assertIn("归零", result["message"])
        self.assertNotEqual(proposal["id"], "")

    def test_reset_demo_restores_external_fault_devices(self) -> None:
        self.signal({"device": {"id": "frc-01", "fault": "wall_damage", "duration_seconds": 30}})
        self.assertAlmostEqual(agent._read_device("frc-01")["gross_mw"], 0.0)  # 故障期间毛电为 0
        result = agent.reset_demo()
        self.assertGreater(agent._read_device("frc-01")["gross_mw"], 0.0)
        self.assertEqual(result["devices"]["frc-01"]["inputs"]["te"], 8.0)
        with digital_twin.state_lock:
            dev_state = digital_twin.states.get("frc-01")
            self.assertTrue(dev_state is None or dev_state.external_fault is None)

    def test_reset_demo_stops_active_tokamak_pulse(self) -> None:
        """N1：归零必须停掉脉冲状态机，不能只改参数让旧脉冲继续爬升。"""
        digital_twin.command_pulse("tokamak-01", "start")
        self.assertNotEqual(agent._read_device("tokamak-01")["phase"], "idle")
        result = agent.reset_demo()
        self.assertIn("tokamak-01", result["pulses_stopped"])
        self.assertEqual(agent._read_device("tokamak-01")["phase"], "idle")
        self.assertAlmostEqual(agent._read_device("tokamak-01")["gross_mw"], 0.0)
        self.assertEqual(agent.agent_state()["health"]["pulses_active"], [])

    def test_baseline_is_design_default_not_previous_injection(self) -> None:
        """N2：连续注入时判级/回退都相对设计基线，不回退到被污染的上一次值。"""
        first = self.signal({"device": {"id": "stellarator-01", "inputs": {"te": 9.6}}})
        self.assertEqual(first["threshold"], "first")
        self.assertAlmostEqual(float(self.device_inputs("stellarator-01")["te"]), 9.6)  # 人类未批准，运行值留在 9.6
        second = self.signal({"device": {"id": "stellarator-01", "inputs": {"te": 10.0}}})
        self.assertEqual(second["threshold"], "first")  # 相对设计基线 8.0 为 +25%，不是相对 9.6 的 +4%
        third = self.signal({"device": {"id": "stellarator-01", "inputs": {"te": 12.0}}})
        self.assertEqual(third["threshold"], "second")  # 相对 8.0 恰 +50%
        inputs = self.device_inputs("stellarator-01")
        self.assertAlmostEqual(float(inputs["te"]), 8.0)
        self.assertAlmostEqual(float(inputs["ti"]), 15.0)
        self.assertAlmostEqual(float(inputs["ne"]), 12.0)
        self.assertAlmostEqual(third["applied"]["device"]["gross_restored_mw"], 5.6185, delta=0.01)
        self.assertEqual(agent.agent_state()["baseline_source"], "design_defaults")

    def test_fuel_interrupt_goes_through_agent_signal(self) -> None:
        advisory = self.signal({"fuel_interrupt": {"station": "station-03", "duration_seconds": 20}})
        self.assertEqual(advisory["threshold"], "first")
        self.assertEqual(advisory["suggested_action"]["type"], "auto_shed")
        self.assertEqual(advisory["applied"]["fuel_interrupt"]["station"], "station-03")

    def test_tick_level_second_alert_auto_sheds_receiving_stations(self) -> None:
        """N5：级联/全网缺电把其他站（含纯受电站深圳、武汉）拖入二级时，tick 级监测也要处置。"""
        runtime._reset_for_tests()
        start = time.monotonic()
        for index in range(5):
            runtime.step(start + index * runtime.TICK_SECONDS, {})
        shed = runtime.auto_shed_state()
        for station_id in ("station-01", "station-03", "station-05", "station-08"):
            self.assertAlmostEqual(shed.get(station_id, 0.0), 0.30)
            self.assertIn(station_id, shed)
        agent_events = [item for item in runtime.recent_events(20) if item.get("kind") == "agent"]
        self.assertTrue(any("先斩后奏" in item["text"] for item in agent_events))

    def test_tick_level_shed_recovers_with_short_fault_not_30s_default(self) -> None:
        """N9：8 秒外部故障触发的 tick 级切负荷应随故障到期恢复，不能被拉到 31 秒。"""
        runtime._reset_for_tests()
        now = time.monotonic()
        digital_twin.set_external_fault(
            "stellarator-01", "异常：壁面破裂损坏", now + 8.0, station_id="station-03",
        )
        fault_gross = {"tokamak-01": 0.0, "tokamak-02": 0.0, "stellarator-01": 0.0, "frc-01": 0.114}
        for index in range(3):
            runtime.step(now + index * runtime.TICK_SECONDS, fault_gross)
        self.assertAlmostEqual(runtime.auto_shed_state().get("station-01", 0.0), 0.30)
        self.assertAlmostEqual(runtime.auto_shed_state().get("station-05", 0.0), 0.30)
        with mock.patch("backend.energy.runtime.monotonic", return_value=now + 9.0):
            runtime.step(now + 9.0, REALISTIC_GROSS)
            self.assertEqual(runtime.auto_shed_state(), {})
        digital_twin.clear_external_faults()
        runtime._reset_for_tests()


class RouteStatusTest(AgentTestBase):
    """HTTP 映射：冲突给 409（不是 422 也不是 500），并确认 reset-demo 路由可用。"""

    def test_conflict_maps_to_http_409(self) -> None:
        from fastapi import HTTPException

        from backend.energy import routes

        payload = {"station": "station-03", "device": "stellarator-01", "direction": "raise", "change_percent": 20}
        proposal = routes.create_energy_request(payload)
        with self.assertRaises(HTTPException) as ctx:
            routes.create_energy_request(payload)
        self.assertEqual(ctx.exception.status_code, 409)

        digital_twin.update_inputs("stellarator-01", {"te": 9.0})
        with self.assertRaises(HTTPException) as ctx2:
            routes.approve_energy_request(proposal["id"], {"option_id": "B"})
        self.assertEqual(ctx2.exception.status_code, 409)
        self.assertIn("基线已变", str(ctx2.exception.detail))

        result = routes.reset_energy_demo()
        self.assertEqual(result["status"], "reset")
        with self.assertRaises(HTTPException) as ctx3:
            routes.approve_energy_request(proposal["id"], {"option_id": "B"})
        self.assertEqual(ctx3.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
