import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import demo, digital_twin
from backend.ai.config import AIConfig
from backend.ai.runtime import analyze_review, prepare_reviews
from backend.ai.schemas import ModelResponse
from backend.main import app


class DeviceOperationsTest(unittest.TestCase):
    def setUp(self):
        digital_twin.reset_device_states()
        demo.run = None
        self.client = TestClient(app)
        self.now = 1000.0
        clock = patch.object(demo, "monotonic", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        response = self.client.post("/api/demo/start", json={"scenario": "device_monitoring"})
        self.assertEqual(response.status_code, 200)
        self.run_url = "/api/demo/" + response.json()["run_id"]
        self.frc = digital_twin.states["frc-01"]

    def tearDown(self):
        self.client.post(self.run_url + "/stop")
        demo.run = None
        digital_twin.reset_device_states()

    def advance(self, seconds):
        self.now += seconds
        demo.tick()

    def inject(self, severity):
        return self.client.post(self.run_url + "/devices/frc-01/instabilities", json={
            "risk_id": "translation_tilt", "severity": severity,
        })

    def test_frc_phase_sequence_and_light_warning(self):
        for elapsed, phase in ((0, "frc_formation"), (4, "frc_compression"), (6, "frc_sustain"),
                               (10, "frc_decay"), (7, "complete")):
            self.advance(elapsed)
            reading = next(device for device in demo.run.latest["devices"] if device["id"] == "frc-01")
            self.assertEqual(reading["phase"], phase)
            if phase == "frc_formation":
                self.assertEqual(self.inject("warning").status_code, 409)
            if phase == "frc_compression":
                result = self.inject("warning")
                self.assertEqual(result.status_code, 200)
                self.assertFalse(self.frc.held)
                self.assertIsNone(self.frc.frc_pulse.stopped_ms)
                self.assertEqual(self.inject("protection").status_code, 409)

    def test_severe_tilt_protects_before_review_and_preserves_event_id(self):
        self.advance(10)
        self.client.post(self.run_url + "/demand", json={"demand_mw": 8})
        response = self.inject("protection")
        self.assertEqual(response.status_code, 200)
        review = response.json()
        self.assertTrue(self.frc.held)
        self.assertTrue(review["evidence"]["local_protection"])
        self.assertGreater(review["evidence"]["grid"]["storage_discharge_mw"], 0)
        self.assertEqual(self.frc.frc_pulse.stopped_ms, 100)
        self.advance(1)
        self.advance(2)
        events = [event for event in demo.run.events if event.get("event_id") == review["event_id"]]
        outputs = [event["snapshot"]["net_electric_mwe"] for event in events if event["snapshot"]]
        self.assertGreater(outputs[0], 0)
        self.assertEqual(outputs[-1], 0)
        self.assertTrue(any(event["actor"] == "安全子 Agent" for event in events))
        for _ in range(2):
            analyze_review(AIConfig())
        decision_url = self.run_url + "/reviews/" + review["event_id"]
        self.assertEqual(self.client.post(decision_url, json={"action": "pause_next"}).status_code, 200)
        self.assertEqual(self.client.post(decision_url, json={"action": "resume"}).status_code, 409)
        requested = self.client.post(self.run_url + "/devices/frc-01/analysis").json()
        analyze_review(AIConfig())
        decision_url = self.run_url + "/reviews/" + requested["event_id"]
        self.assertEqual(self.client.post(decision_url, json={"action": "resume"}).status_code, 200)
        self.advance(9)
        self.assertFalse(self.frc.held)
        self.assertIsNone(self.frc.frc_pulse.stopped_ms)

    def test_demand_review_uses_model_recommendation_and_requires_decision(self):
        initial = demo.run.demand_mw
        self.client.post(self.run_url + "/demand", json={"demand_mw": 20})
        review = next(iter(demo.run.reviews.values()))
        self.assertEqual(review["status"], "analyzing")
        with patch("backend.ai.runtime.build_provider") as provider:
            provider.return_value.respond.return_value = ModelResponse(
                event_id=review["event_id"], decision="warn", reason="供电缺口过大。",
                recommendation="restore_demand",
            )
            analyze_review(AIConfig(mode="live", requested_mode="live", api_key="test-key"))
        self.assertEqual(review["source"], "model")
        self.assertEqual(demo.run.demand_mw, 20)
        response = self.client.post(self.run_url + "/reviews/" + review["event_id"], json={"action": "restore_demand"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(demo.run.demand_mw, initial)

    def test_expired_pulse_review_cannot_pause_next_cycle(self):
        self.advance(5)
        review = self.inject("warning").json()
        analyze_review(AIConfig())
        self.advance(31)
        response = self.client.post(self.run_url + "/reviews/" + review["event_id"], json={"action": "pause_next"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(demo.run.reviews[review["event_id"]]["status"], "expired")
        self.assertGreater(self.frc.demo_cycle, 1)
        self.assertFalse(self.frc.held)

    def test_natural_density_crossing_uses_dwell_and_blocks_unsafe_resume(self):
        device_id = "stellarator-01"
        device_path = "/api/digital-twin/devices/" + device_id
        self.client.patch(device_path + "/inputs", json={"ne": 22})
        self.advance(0)
        self.advance(0.5)
        self.assertFalse(digital_twin.states[device_id].held)
        self.assertEqual(demo.run.reviews, {})
        self.advance(0.5)
        review = next(iter(demo.run.reviews.values()))
        self.assertEqual(review["evidence"]["signal"]["source"], "derived")
        self.assertEqual(review["evidence"]["signal"]["duration_seconds"], 1)
        self.assertTrue(digital_twin.states[device_id].held)
        self.assertTrue(any(event.get("operation", {}).get("stage") == "dispatch" for event in demo.run.events))
        analyze_review(AIConfig())
        review_path = self.run_url + "/reviews/" + review["event_id"]
        self.assertEqual(self.client.post(review_path, json={"action": "resume"}).status_code, 409)
        self.client.patch(device_path + "/inputs", json={"ne": 11})
        self.advance(0.5)
        reading = next(item for item in demo.run.latest["devices"] if item["id"] == device_id)
        self.assertEqual(reading["risk_summary"]["signal_state"], "normal")
        self.assertEqual(reading["risk_summary"]["state"], "protection")
        self.assertTrue(reading["risk_summary"]["protection_locked"])
        self.assertEqual(demo.run.latest["risk"]["device_id"], device_id)
        self.assertTrue(demo.run.latest["risk"]["protection_locked"])
        self.assertEqual(demo.run.latest["risk"]["state"], "protection")
        self.assertEqual(self.client.post(review_path, json={"action": "resume"}).status_code, 200)
        self.assertFalse(digital_twin.states[device_id].held)
        self.assertFalse(demo.run.latest["risk"].get("protection_locked", False))

    def test_injected_warning_does_not_mask_measured_protection(self):
        device_id = "stellarator-01"
        first = self.client.post(self.run_url + "/devices/" + device_id + "/instabilities", json={
            "risk_id": "density_limit", "severity": "warning",
        }).json()
        self.client.patch("/api/digital-twin/devices/" + device_id + "/inputs", json={"ne": 17})
        self.advance(0)
        reading = next(item for item in demo.run.latest["devices"] if item["id"] == device_id)
        density = next(item for item in reading["risks"] if item["risk_id"] == "density_limit")
        self.assertEqual(density["injected_signal"]["value"], 0.87)
        self.assertGreater(density["value"], 1)
        self.assertFalse(reading["fault"])
        self.advance(1.5)
        review = demo.run.reviews[first["event_id"]]
        self.assertEqual(review["evidence"]["signal"]["source"], "derived")
        self.assertEqual(review["version"], 2)
        self.assertTrue(digital_twin.states[device_id].held)

    def test_frc_protection_upgrade_preserves_replay_and_rejects_stale_approval(self):
        self.client.patch("/api/digital-twin/devices/frc-01/inputs", json={"ne": 21})
        for elapsed in (35, 8, 1):
            self.advance(elapsed)
        first = next(review for review in demo.run.reviews.values() if review["device_id"] == "frc-01")
        self.assertEqual(first["evidence"]["severity"], "warning")
        config = AIConfig(mode="live", requested_mode="live", api_key="test-key")

        def respond(**_):
            self.now += 1
            response = self.client.post(self.run_url + "/reviews/" + first["event_id"],
                                        json={"action": "pause_next", "version": 1})
            self.assertEqual(response.status_code, 409)
            self.assertIn("方案已升级", response.json()["detail"])
            return ModelResponse(event_id=first["event_id"], decision="warn", reason="旧方案", recommendation="pause_next")

        with patch("backend.ai.runtime.build_provider") as provider:
            provider.return_value.respond.side_effect = respond
            analyze_review(config)
        upgraded = demo.run.reviews[first["event_id"]]
        self.assertEqual(upgraded["version"], 2)
        self.assertEqual(upgraded["evidence"]["severity"], "protection")
        self.assertNotIn("model_reason", upgraded)
        self.advance(3)
        events = [event["operation"]["stage"] for event in demo.run.events
                  if event.get("event_id") == first["event_id"] and event.get("operation")]
        self.assertEqual([stage for stage in events if stage != "analysis"],
                         ["detected", "sample", "escalated", "protected", "dispatch", "complete"])
        self.assertIn("pulse_result", upgraded)
        prepare_reviews(AIConfig())
        response = self.client.post(self.run_url + "/reviews/" + first["event_id"],
                                    json={"action": "pause_next", "version": 2})
        self.assertEqual(response.status_code, 200)

    def test_default_tokamak_does_not_raise_repeated_reviews(self):
        for elapsed in (11, 1.5, 54, 11, 1.5):
            self.advance(elapsed)
        reading = next(item for item in demo.run.latest["devices"] if item["id"] == "tokamak-02")
        self.assertEqual(reading["cycle"], 2)
        self.assertFalse(any(review["device_id"] == "tokamak-02" for review in demo.run.reviews.values()))

    def test_rejected_steady_warning_can_be_cleared_through_review(self):
        device_path = self.run_url + "/devices/stellarator-01"
        payload = {"risk_id": "vacuum_abnormal", "severity": "warning"}
        first = self.client.post(device_path + "/instabilities", json=payload).json()
        analyze_review(AIConfig())
        rejected = self.client.post(self.run_url + "/reviews/" + first["event_id"], json={"action": "reject"})
        self.assertEqual(rejected.status_code, 200)
        next_review = self.client.post(device_path + "/analysis").json()
        analyze_review(AIConfig())
        cleared = self.client.post(self.run_url + "/reviews/" + next_review["event_id"], json={"action": "clear_warning"})
        self.assertEqual(cleared.status_code, 200)
        repeated = self.client.post(device_path + "/instabilities", json=payload)
        self.assertEqual(repeated.status_code, 200)
        self.assertNotEqual(repeated.json()["event_id"], first["event_id"])

    def test_rule_approval_does_not_wait_for_model(self):
        self.advance(5)
        first = self.inject("warning").json()["event_id"]
        config = AIConfig(mode="live", requested_mode="live", api_key="test-key")

        def respond(**_):
            self.assertEqual(demo.run.reviews[first]["model_status"], "running")
            self.client.post(self.run_url + "/demand", json={"demand_mw": 20})
            prepare_reviews(config)
            demand_review = next(review for review in demo.run.reviews.values() if review["kind"] == "demand")
            self.assertEqual(demand_review["status"], "pending")
            response = self.client.post(self.run_url + "/reviews/" + demand_review["event_id"],
                                        json={"action": "restore_demand"})
            self.assertEqual(response.status_code, 200)
            return ModelResponse(event_id=first, decision="warn", reason="继续监测。", recommendation="continue")

        with patch("backend.ai.runtime.build_provider") as provider:
            provider.return_value.respond.side_effect = respond
            analyze_review(config)
        self.assertEqual(demo.run.reviews[first]["model_status"], "complete")
