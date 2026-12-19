import unittest
from time import monotonic

from backend import demo, digital_twin
from backend.energy import runtime
from backend.energy.events import InjectedEvent
from backend.energy.routes import build_network_payload

REALISTIC_GROSS = {
    "tokamak-01": 0.802,
    "tokamak-02": 0.039,
    "stellarator-01": 5.619,
    "frc-01": 0.114,
}


class IntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        runtime._reset_for_tests()
        demo.run = None
        digital_twin.clear_external_faults()

    def tearDown(self) -> None:
        runtime._reset_for_tests()
        demo.run = None
        digital_twin.clear_external_faults()

    # —— E：未挂接站点的装置不再被静默丢弃 ——
    def test_unassigned_device_is_reported(self) -> None:
        digital_twin.DEVICES["tokamak-03"] = {
            "name": "托卡马克 03", "type": "tokamak", "type_label": "托卡马克",
            "model": "mast", "description": "测试装置", "defaults": {"fuel": "dt", "te": 8.0, "ti": 15.0, "ne": 12.0},
        }
        try:
            payload = build_network_payload(
                6, {"tokamak-01": 0.5, "tokamak-03": 1.25}, phases={"tokamak-03": "flat_top"}
            )
        finally:
            digital_twin.DEVICES.pop("tokamak-03", None)
        self.assertEqual([item["id"] for item in payload["unassigned_devices"]], ["tokamak-03"])
        self.assertEqual(payload["unassigned_devices"][0]["gross_mw"], 1.25)
        self.assertEqual(payload["unassigned_devices"][0]["phase"], "flat_top")

    # —— A：能源事件与告警写入演示时间线 + 本地事件日志 ——
    def test_injection_mirrors_to_active_demo_run(self) -> None:
        session = demo.DemoRun("run-test", monotonic(), 1.0, "preset", monotonic())
        demo.run = session
        runtime.upsert(InjectedEvent("e1", "device_trip", "station-03", "stellarator-01", monotonic(), 20.0, 0.8))
        self.assertTrue(any(e["actor"] == "能源子 Agent" and "装置跳机" in e["event"] for e in session.events))
        self.assertEqual(session.events[-1]["device_id"], "stellarator-01")
        self.assertEqual(session.events[-1]["snapshot"]["gross_electric_mwe"], 0.0)
        texts = [item["text"] for item in runtime.recent_events(10)]
        self.assertTrue(any("装置跳机" in text for text in texts))

    def test_level_change_is_logged_and_mirrored(self) -> None:
        session = demo.DemoRun("run-test-2", monotonic(), 1.0, "preset", monotonic())
        demo.run = session
        for index in range(4):
            runtime.step(index * 0.5, REALISTIC_GROSS)
        runtime.upsert(InjectedEvent("e2", "device_trip", "station-03", "stellarator-01", 2.0, 20.0, 0.8))
        for index in range(4, 7):
            runtime.step(index * 0.5, REALISTIC_GROSS)
        texts = [item["text"] for item in runtime.recent_events(20)]
        self.assertTrue(any("站级告警" in text for text in texts))
        self.assertTrue(any(e["actor"] == "能源子 Agent" and "站级告警" in e["event"] for e in session.events))

    def test_no_mirror_without_active_demo(self) -> None:
        runtime.upsert(InjectedEvent("e3", "load_surge", "station-03", None, monotonic(), 20.0, 0.4))
        self.assertEqual(demo.run, None)
        self.assertTrue(runtime.recent_events(10))

    # —— B：能源侧“装置跳机”同步到装置状态 ——
    def test_external_fault_zeroes_device_output(self) -> None:
        device = digital_twin.device_metadata("stellarator-01")
        state = digital_twin.current_state(device)
        now = monotonic()
        before = digital_twin.snapshot(device, state, now)["outputs"]["gross_electric_mwe"]
        self.assertGreater(before, 0.0)
        digital_twin.set_external_fault("stellarator-01", "energy:device_trip", now + 30.0, "station-03")
        frame = digital_twin.telemetry_device(device, state, now, digital_twin.utc_timestamp())
        self.assertEqual(frame["outputs"]["gross_electric_mwe"], 0.0)
        self.assertEqual(frame["phase"], "protected")
        self.assertTrue(frame["demo"]["fault"])
        self.assertEqual(frame["energy_fault"]["station_id"], "station-03")
        digital_twin.clear_external_faults()
        restored = digital_twin.snapshot(device, state, now)["outputs"]["gross_electric_mwe"]
        self.assertAlmostEqual(restored, before, places=6)

    def test_external_fault_expires_by_time(self) -> None:
        device = digital_twin.device_metadata("stellarator-01")
        state = digital_twin.current_state(device)
        now = monotonic()
        digital_twin.set_external_fault("stellarator-01", "energy:device_trip", now + 1.0, "station-03")
        frame = digital_twin.telemetry_device(device, state, now + 2.0, digital_twin.utc_timestamp())
        self.assertGreater(frame["outputs"]["gross_electric_mwe"], 0.0)
        self.assertNotIn("energy_fault", frame)

    # —— C：演示会话与能源侧互相可见 ——
    def test_snapshot_reports_demo_session(self) -> None:
        runtime.step(0.0, {})
        self.assertFalse(runtime.snapshot()["demo"]["active"])
        session = demo.DemoRun("run-live", monotonic(), 1.0, "preset", monotonic())
        demo.run = session
        info = runtime.snapshot()["demo"]
        self.assertTrue(info["active"])
        self.assertEqual(info["run_id"], "run-live")

    def test_clear_events_removes_injections(self) -> None:
        runtime.upsert(InjectedEvent("e4", "load_surge", "station-03", None, monotonic(), 200.0, 0.4))
        self.assertEqual(len(runtime.active_events(monotonic())), 1)
        self.assertEqual(runtime.clear_events(), 1)
        self.assertEqual(len(runtime.active_events(monotonic())), 0)

    # —— D：首页净出力直接汇总数字孪生实时净出力，不依赖六站能源 runtime ——
    def test_demo_net_sums_digital_twin_net_outputs(self) -> None:
        digital_twin.reset_device_states()
        runtime.step(0.0, {"stellarator-01": 100.0})  # 旧能源站数据不应影响首页口径
        frame = demo.start_demo()
        try:
            self.assertEqual(frame["grid"]["net_basis"], "digital_twin_net")
            self.assertEqual(frame["grid"]["virtual_grid_point"]["name"], "虚拟并网点")
            self.assertEqual(frame["grid"]["city"], demo.CITY_NAME)
            expected = round(sum(device["net_mwe"] for device in frame["devices"]), 3)
            self.assertAlmostEqual(frame["grid"]["generation_mw"], expected, places=3)
            self.assertEqual(len(frame["devices"]), len(digital_twin.DEVICES))
            for device in frame["devices"]:
                self.assertIn("net_mwe", device)
                self.assertIn("aux_mwe", device)
            supply = demo.read_supply()
            self.assertTrue(supply["active"])
            self.assertEqual(supply["virtual_grid_point"]["name"], "虚拟并网点")
            self.assertEqual(supply["city"]["name"], demo.CITY_NAME)
            self.assertEqual(len(supply["devices"]), len(digital_twin.DEVICES))
        finally:
            demo.stop_demo(frame["run_id"])

    def test_preset_demand_uses_estimated_net_output(self) -> None:
        digital_twin.reset_device_states()
        devices = demo.attached_devices()
        expected = round(
            sum(demo.estimated_device_net_mw(device, state) for device, state in devices) * 0.95,
            3,
        )
        self.assertAlmostEqual(demo.preset_demand(devices), expected, places=3)

    def test_supply_endpoint_standby_has_single_city_and_vpp(self) -> None:
        demo.run = None
        supply = demo.read_supply()
        self.assertFalse(supply["active"])
        self.assertEqual(supply["virtual_grid_point"]["name"], "虚拟并网点")
        self.assertEqual(supply["city"]["name"], demo.CITY_NAME)
        self.assertIsNone(supply["city"]["demand_mw"])
        self.assertEqual(len(supply["devices"]), len(digital_twin.DEVICES))


if __name__ == "__main__":
    unittest.main()