import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from fastapi import HTTPException
from pydantic import ValidationError

from backend import demo, device_agents, digital_twin
from backend.tokamak_pulse import TokamakPulse


class DemoFlowTest(unittest.TestCase):
    def setUp(self) -> None:
        digital_twin.reset_device_states()
        demo.run = None
        digital_twin.clear_external_faults()

    def tearDown(self) -> None:
        if demo.run is not None and demo.run.active:
            try:
                demo.stop_demo(demo.run.id)
            except HTTPException:
                pass
        demo.run = None
        digital_twin.clear_external_faults()
        digital_twin.reset_device_states()

    def advance_tokamak(self, device_id: str = "tokamak-01", seconds: float = 11.0) -> None:
        device = digital_twin.device_metadata(device_id)
        state = digital_twin.current_state(device)
        self.assertIsNotNone(state.pulse)
        state.pulse.started -= seconds

    def test_demand_requires_bounded_finite_number(self) -> None:
        with self.assertRaises(ValidationError):
            demo.DemandSettings(demand_mw=1e9)
        with self.assertRaises(ValidationError):
            demo.DemandSettings(demand_mw=-1)
        with self.assertRaises(ValidationError):
            demo.DemandSettings(demand_mw=float("nan"))
        self.assertEqual(demo.DemandSettings(demand_mw=1000).demand_mw, 1000)
        self.assertIsNone(demo.DemandSettings().demand_mw)

    def test_tearing_mode_requires_flat_top_tokamak(self) -> None:
        frame = demo.start_demo()
        run = demo.run
        with self.assertRaises(HTTPException) as ramp_up:
            demo.inject_tearing_mode(run.id, "tokamak-01")
        self.assertEqual(ramp_up.exception.status_code, 409)
        self.advance_tokamak()
        with self.assertRaises(HTTPException) as wrong_type:
            demo.inject_tearing_mode(run.id, "stellarator-01")
        self.assertEqual(wrong_type.exception.status_code, 409)
        self.assertIsNone(run.fault_at)
        self.assertEqual(frame["risk"]["state"], "monitoring")

    def test_tearing_mode_once_and_event_sequence(self) -> None:
        demo.start_demo()
        run = demo.run
        self.advance_tokamak()
        before = demo.frame_at(run, monotonic())
        self.assertEqual(before["risk"]["state"], "monitoring")
        frame = demo.inject_tearing_mode(run.id, "tokamak-01")
        self.assertEqual(frame["risk"]["state"], "protection")
        self.assertEqual(frame["risk"]["device_id"], "tokamak-01")
        self.assertIn("托卡马克 01", frame["risk"]["summary"])
        self.assertIsNotNone(frame["risk"]["fault_time_seconds"])
        actors = [event["actor"] for event in frame["events"][-3:]]
        self.assertEqual(actors, ["磁体子 Agent", "安全子 Agent", "等离子体 Agent"])
        self.assertTrue(any("发现撕裂模异常信号" in event["event"] for event in frame["events"]))
        self.assertTrue(any("保护降功率" in event["event"] for event in frame["events"]))
        with self.assertRaises(HTTPException) as duplicate:
            demo.inject_tearing_mode(run.id, "tokamak-01")
        self.assertEqual(duplicate.exception.status_code, 409)
        self.advance_tokamak(seconds=3.2)
        after = demo.frame_at(run, monotonic())
        self.assertTrue(run.fault_output_logged)
        self.assertTrue(any(
            event["actor"] == "电力子 Agent" and "毛电功率已降到零" in event["event"]
            for event in after["events"]
        ))
        self.assertLess(after["grid"]["generation_mw"], before["grid"]["generation_mw"])

    def test_manual_warning_keeps_power_and_allows_later_protection(self) -> None:
        demo.start_demo()
        run = demo.run
        now = run.started + 11
        before = demo.frame_at(run, now)
        with patch.object(demo, "monotonic", return_value=now):
            warning = demo.inject_tearing_mode(run.id, severity="warning")
        self.assertEqual(warning["risk"]["state"], "warning")
        self.assertEqual(warning["grid"]["generation_mw"], before["grid"]["generation_mw"])
        self.assertIsNone(run.fault_at)
        with patch.object(device_agents, "monotonic", return_value=now):
            agent = device_agents.read_device_agent("tokamak-01")
        self.assertEqual(agent["plasma"]["status"], "warning")
        self.assertEqual(demo.read_supply()["risk"], warning["risk"])
        cleared = demo.frame_at(run, now + demo.WARNING_SECONDS)
        self.assertEqual(cleared["risk"]["state"], "monitoring")
        self.assertEqual(cleared["events"][-1]["event_id"], warning["risk"]["event_id"])
        with patch.object(demo, "monotonic", return_value=now + demo.WARNING_SECONDS):
            protected = demo.inject_tearing_mode(run.id)
        self.assertEqual(protected["risk"]["state"], "protection")
        self.assertEqual(protected["risk"]["source"], "operator")

    def test_mock_scenario_warns_and_protects_after_sustained_threshold(self) -> None:
        demo.start_demo(demo.DemoStartSettings(demand_mw=6, scenario="auto_tearing_mode"))
        run = demo.run
        warning = demo.frame_at(run, run.started + 13)
        self.assertEqual(warning["risk"]["state"], "warning")
        self.assertEqual(warning["risk"]["source"], "agent")
        with patch.object(demo, "monotonic", return_value=run.started + 13):
            with self.assertRaises(HTTPException) as injection:
                demo.inject_tearing_mode(run.id)
        self.assertEqual(injection.exception.status_code, 409)
        self.assertEqual(demo.frame_at(run, run.started + 14.5)["risk"]["state"], "warning")
        self.assertEqual(demo.frame_at(run, run.started + 15)["risk"]["state"], "warning")
        protected = demo.frame_at(run, run.started + 15.5)
        self.assertEqual(protected["risk"]["state"], "protection")
        self.assertEqual(protected["risk"]["event_id"], warning["risk"]["event_id"])
        after = demo.frame_at(run, run.started + 18.5)
        self.assertLess(after["grid"]["generation_mw"], warning["grid"]["generation_mw"])
        self.assertGreater(after["grid"]["generation_deficit_mw"], warning["grid"]["generation_deficit_mw"])
        self.assertEqual(after["grid"]["shortfall_mw"], 0)
        self.assertGreater(after["grid"]["storage"]["discharge_mw"], 0)
        device_event = next(event for event in reversed(after["events"]) if event["device_id"] == demo.FAULT_DEVICE)
        self.assertEqual(device_event["source"], "agent")
        self.assertEqual(device_event["snapshot"]["net_electric_mwe"], 0)

    def test_storage_dispatch_depletes_warns_and_recovers_on_demo_clock(self) -> None:
        with patch.object(demo, "monotonic", return_value=100):
            start = demo.start_demo(demo.DemoStartSettings(demand_mw=6))
        run = demo.run
        first = start["grid"]["storage"]
        self.assertGreater(first["discharge_mw"], 0)
        self.assertEqual(demo.read_storage()["energy_mwh"], first["energy_mwh"])
        self.assertEqual(demo.read_supply()["storage"], first)

        def sample(seconds, generation):
            return demo.frame_at(run, run.started + seconds, readings=[{"net_mwe": generation, "gross_mwe": generation}])

        low = sample(17, 5.0)
        self.assertEqual(low["grid"]["storage"]["status"], "low")
        self.assertEqual(low["grid"]["shortfall_mw"], 0)
        self.assertTrue(any("库存不足" in event["event"] for event in low["events"]))
        empty = sample(23, 5.0)
        self.assertEqual(empty["grid"]["storage"]["status"], "empty")
        self.assertEqual(empty["grid"]["shortfall_mw"], 1)
        self.assertEqual(sample(23, 5.0)["events"], empty["events"])

        charging = sample(24, 6.5)["grid"]["storage"]
        self.assertEqual(charging["fusion_charge_mw"], 0.5)
        self.assertGreater(charging["recovery_mw"], 0)
        recovered = sample(32, 6.0)
        self.assertEqual(recovered["grid"]["storage"]["status"], "normal")
        self.assertEqual(recovered["grid"]["storage"]["fusion_charge_mw"], 0)
        self.assertGreater(recovered["grid"]["storage"]["recovery_mw"], 0)
        self.assertTrue(any("解除低库存告警" in event["event"] for event in recovered["events"]))
        full = sample(300, 6.5)["grid"]["storage"]
        self.assertEqual(full["energy_mwh"], full["capacity_mwh"])
        self.assertEqual(full["fusion_charge_mw"], 0)
        self.assertEqual(full["recovery_mw"], 0)

    def test_set_demand_manual_stays_fixed_then_preset_updates(self) -> None:
        demo.start_demo()
        run = demo.run
        self.assertEqual(run.demand_mode, "preset")
        manual = demo.set_demand(run.id, demo.DemandSettings(demand_mw=6.5))
        self.assertEqual(manual["grid"]["demand_mw"], 6.5)
        self.assertEqual(manual["grid"]["demand_mode"], "manual")
        later = demo.frame_at(run, monotonic())
        self.assertEqual(later["grid"]["demand_mw"], 6.5)
        preset = demo.set_demand(run.id, demo.DemandSettings())
        expected = round(sum(device["net_mwe"] for device in preset["devices"]) * 0.95, 3)
        self.assertEqual(preset["grid"]["demand_mode"], "preset")
        self.assertAlmostEqual(preset["grid"]["demand_mw"], expected, places=3)

    def test_stop_clears_latest_risk_to_standby(self) -> None:
        demo.start_demo()
        run = demo.run
        self.advance_tokamak()
        demo.inject_tearing_mode(run.id, "tokamak-01")
        self.assertEqual(run.latest["risk"]["state"], "protection")
        summary = demo.stop_demo(run.id)
        self.assertFalse(run.active)
        self.assertFalse(summary["active"])
        risk = run.latest["risk"]
        self.assertEqual(risk["state"], "standby")
        self.assertEqual(risk["summary"], "演示未启动")
        for field in ("device_id", "device_name", "event", "fault_time_seconds"):
            self.assertIsNone(risk[field], field)
        supply = demo.read_supply()
        self.assertFalse(supply["active"])
        self.assertEqual(supply["risk"]["state"], "standby")
        self.assertIsNone(supply["city"]["demand_mw"])

    def test_bad_run_id_and_independent_pulse_conflict(self) -> None:
        demo.start_demo()
        run = demo.run
        with self.assertRaises(HTTPException) as bad_run:
            demo.inject_tearing_mode("missing-run", "tokamak-01")
        self.assertEqual(bad_run.exception.status_code, 409)
        with self.assertRaises(HTTPException) as bad_demand:
            demo.set_demand("missing-run", demo.DemandSettings())
        self.assertEqual(bad_demand.exception.status_code, 409)
        demo.stop_demo(run.id)

        state = digital_twin.current_state(digital_twin.device_metadata("tokamak-01"))
        state.pulse = TokamakPulse.start(monotonic(), state.inputs)
        with self.assertRaises(HTTPException) as conflict:
            demo.start_demo()
        self.assertEqual(conflict.exception.status_code, 409)
        self.assertIn("独立运行脉冲", conflict.exception.detail)
        state.pulse = None

    def test_custom_device_joins_preset_and_sampling(self) -> None:
        metadata = {
            "name": "测试仿星器", "type": "stellarator", "type_label": "仿星器",
            "model": "w7x", "description": "测试装置",
            "defaults": {"fuel": "dt", "te": 8.0, "ti": 15.0, "ne": 12.0},
        }
        before = demo.preset_demand(demo.attached_devices())
        digital_twin.DEVICES["stellarator-test"] = metadata
        try:
            custom = digital_twin.device_metadata("stellarator-test")
            with digital_twin.state_lock:
                state = digital_twin.current_state(custom)
                single = demo.estimated_device_net_mw(custom, state)
            frame = demo.start_demo()
            self.assertIn("stellarator-test", [device["id"] for device in frame["devices"]])
            self.assertEqual(len(frame["devices"]), len(digital_twin.DEVICES))
            self.assertAlmostEqual(frame["grid"]["demand_mw"], before + single * 0.95, places=3)
        finally:
            digital_twin.states.pop("stellarator-test", None)
            digital_twin.DEVICES.pop("stellarator-test", None)

    def test_new_device_added_during_demo_joins_next_sample(self) -> None:
        start = demo.start_demo(demo.DemandSettings(demand_mw=9))
        with (
            TemporaryDirectory() as directory,
            patch.object(digital_twin, "REGISTRY_FILE", Path(directory) / "devices.json"),
            patch.object(digital_twin, "registrations", digital_twin.registrations.copy()),
            patch.object(digital_twin, "issued_device_ids", digital_twin.issued_device_ids.copy()),
        ):
            added = digital_twin.create_device(digital_twin.DeviceCreate(type="frc"))
            device_id = added["device"]["id"]
            try:
                frame = demo.frame_at(demo.run, demo.run.started)
                supply = demo.read_supply()
                self.assertIn(device_id, digital_twin.load_registrations())
                joined = next(row for row in supply["devices"] if row["id"] == device_id)
                agent = device_agents.read_device_agent(device_id)
                electrical = next(child for child in agent["plasma"]["children"] if child["role"] == "electrical")
                self.assertEqual(electrical["parameters"]["net_electric_mwe"], joined["net_mwe"])
                self.assertEqual(frame["grid"]["generation_mw"], supply["virtual_grid_point"]["supply_mw"])
                self.assertAlmostEqual(frame["grid"]["generation_mw"], start["grid"]["generation_mw"] + joined["net_mwe"], places=2)
                self.assertEqual(digital_twin.delete_device(device_id).status_code, 204)
                self.assertNotIn(device_id, digital_twin.load_registrations())
                self.assertNotIn(device_id, digital_twin.states)
                demo.frame_at(demo.run, demo.run.started)
                self.assertEqual(demo.read_supply()["virtual_grid_point"]["supply_mw"], start["grid"]["generation_mw"])
                self.assertEqual(demo.read_supply()["city"]["demand_mw"], 9)
                self.assertNotIn(device_id, [row["device"]["id"] for row in device_agents.list_device_agents()["devices"]])
            finally:
                digital_twin.DEVICES.pop(device_id, None)
                digital_twin.states.pop(device_id, None)


if __name__ == "__main__":
    unittest.main()
