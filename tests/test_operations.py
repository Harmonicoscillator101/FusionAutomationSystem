import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import demo, digital_twin
from backend.ai.config import AIConfig
from backend.ai.runtime import analyze_review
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
