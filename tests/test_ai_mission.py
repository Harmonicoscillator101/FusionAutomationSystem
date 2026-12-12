"""API contracts for the local AI Mission approval bridge.

Run from the repository root with the development dependencies installed:
    python -m unittest discover -s tests -p test_ai_mission.py -v

All mutable model state and the device registry are isolated. The client does
not start the background demo clock; pulse phase changes are controlled in the
tests instead of relying on sleeps.
"""

from copy import deepcopy
from html.parser import HTMLParser
import os
from pathlib import Path
import tempfile
from time import monotonic
import unittest
from unittest.mock import patch


_registry_directory = tempfile.TemporaryDirectory(prefix="fas-approval-tests-")
_previous_registry = os.environ.get("FAS_DEVICE_REGISTRY")
os.environ["FAS_DEVICE_REGISTRY"] = str(Path(_registry_directory.name) / "devices.json")

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import ai_mission, demo, digital_twin
from backend.main import app
from backend.plasma import PlasmaInputs, calculate_outputs, equilibrium_volumes


def tearDownModule():
    if _previous_registry is None:
        os.environ.pop("FAS_DEVICE_REGISTRY", None)
    else:
        os.environ["FAS_DEVICE_REGISTRY"] = _previous_registry
    _registry_directory.cleanup()


class Links(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.hrefs = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.hrefs.append(dict(attrs).get("href"))


class MissionApprovalTests(unittest.TestCase):
    def setUp(self):
        with digital_twin.state_lock:
            digital_twin.states.clear()
            ai_mission.tasks.clear()
            demo.run = None
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        with digital_twin.state_lock:
            digital_twin.states.clear()
            ai_mission.tasks.clear()
            demo.run = None

    def state(self, device_id="frc-01"):
        response = self.client.get(f"/api/digital-twin/devices/{device_id}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def create_task(self, **overrides):
        payload = {
            "scope": "device",
            "action": "set_inputs",
            "device_id": "frc-01",
            "task_text": "比较目标工况，批准后再执行。",
            "target_inputs": {"ti": 25.0, "ne": 16.0},
        }
        payload.update(overrides)
        payload = {key: value for key, value in payload.items() if value is not None}
        response = self.client.post("/api/ai-mission/tasks", json=payload)
        self.assertIn(response.status_code, (200, 201), response.text)
        return response.json()

    def target_plan(self, task, **expected):
        if not expected:
            expected = {"ti": 25.0, "ne": 16.0}
        candidates = [
            plan for plan in task["plans"]
            if plan.get("inputs") and all(plan["inputs"].get(key) == value for key, value in expected.items())
        ]
        self.assertTrue(candidates, f"No matching target plan in {task['plans']!r}")
        return candidates[0]

    def decide(self, task, plan=None, action="approve", note="已核对演示参数"):
        payload = {"action": action, "note": note}
        if plan:
            payload["plan_id"] = plan["id"]
        return self.client.post(f"/api/ai-mission/tasks/{task['id']}/decision", json=payload)

    def saved_task(self, task):
        response = self.client.get(f"/api/ai-mission/tasks/{task['id']}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_preview_uses_model_outputs_without_changing_inputs_or_revision(self):
        before = self.state()
        task = self.create_task()
        after = self.state()
        self.assertEqual(after["inputs"], before["inputs"])
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual(task["baseline"]["revision"], before["revision"])
        self.assertGreaterEqual(len(task["plans"]), 2)
        self.assertIn(task["recommended_plan_id"], {plan["id"] for plan in task["plans"]})
        for plan in task["plans"]:
            with self.subTest(plan=plan["id"]):
                expected = calculate_outputs(
                    PlasmaInputs.model_validate(plan["inputs"]), equilibrium_volumes("solovev")
                )
                self.assertAlmostEqual(plan["preview"]["gross_electric_mwe"], expected["gross_electric_mwe"], places=12)
                self.assertTrue(plan["risk_notes"], "Each preview must carry its model and execution limitations.")
        self.assertNotEqual(self.target_plan(task)["preview"]["gross_electric_mwe"], before["outputs"]["gross_electric_mwe"])

    def test_preview_does_not_advance_live_pulse_accumulators(self):
        response = self.client.post("/api/digital-twin/devices/tokamak-01/pulse/start")
        self.assertEqual(response.status_code, 200, response.text)
        with digital_twin.state_lock:
            pulse = digital_twin.states["tokamak-01"].pulse
            pulse.started = monotonic() - 12.0
            history_before = deepcopy(pulse.sampled_power)
            energy_before = pulse.sampled_energy_mwh
            revision_before = digital_twin.states["tokamak-01"].revision
        self.create_task(device_id="tokamak-01")
        with digital_twin.state_lock:
            self.assertEqual(pulse.sampled_power, history_before)
            self.assertEqual(pulse.sampled_energy_mwh, energy_before)
            self.assertEqual(digital_twin.states["tokamak-01"].revision, revision_before)

    def test_approval_executes_selected_parameters_once_and_returns_actual_snapshots(self):
        before = self.state()
        task = self.create_task()
        plan = self.target_plan(task)
        response = self.decide(task, plan)
        self.assertEqual(response.status_code, 200, response.text)
        executed = response.json()
        self.assertEqual(executed["status"], "executed")
        after = self.state()
        self.assertEqual(after["inputs"], plan["inputs"])
        self.assertEqual(after["revision"], before["revision"] + 1)
        self.assertEqual(executed["execution"]["before"]["inputs"], before["inputs"])
        self.assertEqual(executed["execution"]["after"]["outputs"], after["outputs"])
        self.assertTrue(executed["execution"]["endpoint"].endswith("/frc-01/inputs"))
        self.assertEqual(executed["execution"]["method"], "PATCH")
        repeated = self.decide(task, plan)
        self.assertEqual(repeated.status_code, 200, repeated.text)
        self.assertEqual(repeated.json()["execution"], executed["execution"])
        self.assertEqual(self.state()["revision"], after["revision"])

    def test_conflicting_decision_cannot_replace_an_executed_approval(self):
        task = self.create_task()
        plan = self.target_plan(task)
        self.assertEqual(self.decide(task, plan).status_code, 200)
        before = self.state()
        other = next(candidate for candidate in task["plans"] if candidate["id"] != plan["id"])
        self.assertEqual(self.decide(task, other).status_code, 409)
        self.assertEqual(self.decide(task, action="reject").status_code, 409)
        self.assertEqual(self.state()["inputs"], before["inputs"])
        self.assertEqual(self.state()["revision"], before["revision"])

    def test_rejection_keeps_device_unchanged_and_is_recorded(self):
        before = self.state()
        task = self.create_task()
        rejected = self.decide(task, action="reject", note="暂缓调参")
        self.assertEqual(rejected.status_code, 200, rejected.text)
        self.assertEqual(rejected.json()["status"], "rejected")
        self.assertEqual(self.saved_task(task)["status"], "rejected")
        self.assertEqual(self.state()["inputs"], before["inputs"])
        self.assertEqual(self.state()["revision"], before["revision"])
        self.assertEqual(self.decide(task, self.target_plan(task)).status_code, 409)

    def test_reject_is_for_the_whole_task_and_never_accepts_a_plan_id(self):
        task = self.create_task()
        for plan in (self.target_plan(task), {"id": "unknown"}):
            with self.subTest(plan_id=plan["id"]):
                response = self.decide(task, plan, action="reject")
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(self.saved_task(task), task)
        self.assertEqual(self.decide(task, action="reject").status_code, 200)

    def test_disabled_fuel_change_does_not_block_an_available_hold_plan(self):
        started = self.client.post("/api/digital-twin/devices/tokamak-01/pulse/start")
        self.assertEqual(started.status_code, 200, started.text)
        task = self.create_task(device_id="tokamak-01", target_inputs={"fuel": "dhe3"})
        self.assertEqual(task["status"], "awaiting_approval")
        target = self.target_plan(task, fuel="dhe3")
        self.assertFalse(target["executable"])
        hold = next(plan for plan in task["plans"] if plan["inputs"] == task["baseline"]["inputs"])
        self.assertTrue(hold["executable"])
        for _ in range(2):
            response = self.decide(task, target)
            self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(self.saved_task(task), task)
        approved = self.decide(task, hold)
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertTrue(approved.json()["execution"]["noop"])
        after = self.state("tokamak-01")
        self.assertEqual(after["revision"], task["baseline"]["revision"])
        self.assertEqual(after["inputs"], task["baseline"]["inputs"])

    def test_generation_checks_the_revision_read_when_the_form_was_opened(self):
        original = self.state()
        changed = self.client.patch("/api/digital-twin/devices/frc-01/inputs", json={"ti": 30.0})
        self.assertEqual(changed.status_code, 200, changed.text)
        current = self.state()
        response = self.client.post("/api/ai-mission/tasks", json={
            "scope": "device", "action": "set_inputs", "device_id": "frc-01",
            "task_text": "复核调参前读取的版本", "target_inputs": {"ti": 25.0},
            "expected_revision": original["revision"],
        })
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.client.get("/api/ai-mission/tasks").json()["tasks"], [])
        task = self.create_task(expected_revision=current["revision"])
        self.assertEqual(task["baseline"]["revision"], current["revision"])
        self.assertEqual(task["baseline"]["inputs"], current["inputs"])
        self.assertEqual(self.state(), current)

    def test_changed_revision_invalidates_old_plan_without_overwriting_new_settings(self):
        task = self.create_task()
        changed = self.client.patch("/api/digital-twin/devices/frc-01/inputs", json={"ti": 30.0})
        self.assertEqual(changed.status_code, 200, changed.text)
        before = self.state()
        response = self.decide(task, self.target_plan(task))
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.saved_task(task)["status"], "stale")
        self.assertEqual(self.state()["inputs"], before["inputs"])
        self.assertEqual(self.state()["revision"], before["revision"])

    def test_phase_change_without_revision_change_invalidates_old_plan(self):
        self.assertEqual(self.client.post("/api/digital-twin/devices/tokamak-01/pulse/start").status_code, 200)
        with digital_twin.state_lock:
            state = digital_twin.states["tokamak-01"]
            state.pulse.started = monotonic() - 4.0
        task = self.create_task(device_id="tokamak-01")
        self.assertEqual(task["baseline"]["phase"], "ramp_up")
        with digital_twin.state_lock:
            state.pulse.started = monotonic() - 12.0
            revision = state.revision
            inputs = state.inputs.model_dump()
        response = self.decide(task, self.target_plan(task))
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.saved_task(task)["status"], "stale")
        self.assertEqual(state.revision, revision)
        self.assertEqual(state.inputs.model_dump(), inputs)

    def test_run_identity_change_invalidates_old_plan(self):
        task = self.create_task()
        with digital_twin.state_lock:
            state = digital_twin.states["frc-01"]
            state.demo_run_id = "another-local-demo"
            revision = state.revision
            inputs = state.inputs.model_dump()
        response = self.decide(task, self.target_plan(task))
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.saved_task(task)["status"], "stale")
        self.assertEqual(state.revision, revision)
        self.assertEqual(state.inputs.model_dump(), inputs)

    def test_expired_task_cannot_execute(self):
        task = self.create_task()
        before = self.state()
        with digital_twin.state_lock:
            ai_mission.tasks[task["id"]]["_created_monotonic"] -= ai_mission.TASK_TTL_SECONDS + 1
        response = self.decide(task, self.target_plan(task))
        self.assertEqual(response.status_code, 409, response.text)
        record = self.saved_task(task)
        self.assertEqual(record["status"], "stale")
        self.assertIsNone(record["execution"])
        self.assertFalse(any(event["kind"] == "executed" for event in record["events"]))
        self.assertEqual(self.state()["inputs"], before["inputs"])
        self.assertEqual(self.state()["revision"], before["revision"])

    def test_execution_error_marks_failed_and_repeated_approval_does_not_retry(self):
        cases = (
            ("http", HTTPException(503, "测试执行接口不可用"), 503),
            ("unexpected", RuntimeError("test command failed before mutation"), 500),
        )
        for label, error, expected_status in cases:
            with self.subTest(error_type=label):
                task = self.create_task()
                plan = self.target_plan(task)
                before = self.state()
                with patch.object(digital_twin, "update_inputs", side_effect=error) as command:
                    response = self.decide(task, plan)
                    self.assertEqual(response.status_code, expected_status, response.text)
                    record = self.saved_task(task)
                    self.assertEqual(record["status"], "failed")
                    self.assertIsNone(record["execution"])
                    self.assertTrue(any(event["kind"] == "failed" for event in record["events"]))
                    self.assertFalse(any(event["kind"] == "executed" for event in record["events"]))
                    repeated = self.decide(task, plan)
                    self.assertEqual(repeated.status_code, 409, repeated.text)
                    command.assert_called_once_with("frc-01", plan["inputs"])
                self.assertEqual(self.state()["inputs"], before["inputs"])
                self.assertEqual(self.state()["revision"], before["revision"])

    def test_protected_device_has_no_executable_plan_and_cannot_be_unlocked(self):
        self.state("tokamak-01")
        with digital_twin.state_lock:
            state = digital_twin.states["tokamak-01"]
            state.demo_run_id = "protected-demo"
            state.demo_fault = True
            inputs = state.inputs.model_dump()
            revision = state.revision
        task = self.create_task(device_id="tokamak-01")
        self.assertTrue(task["plans"])
        self.assertTrue(all(not plan["executable"] for plan in task["plans"]))
        response = self.decide(task, self.target_plan(task))
        self.assertEqual(response.status_code, 409, response.text)
        self.assertTrue(state.demo_fault)
        self.assertEqual(state.revision, revision)
        self.assertEqual(state.inputs.model_dump(), inputs)

    def test_grid_draft_cannot_execute_or_change_the_demo_load(self):
        started = self.client.post("/api/demo/start", json={"demand_mw": 6.2})
        self.assertEqual(started.status_code, 200, started.text)
        with digital_twin.state_lock:
            before = {key: (value.revision, value.inputs.model_dump()) for key, value in digital_twin.states.items()}
            load = demo.run.demand_mw
        response = self.client.post("/api/ai-mission/tasks", json={
            "scope": "grid", "action": "dispatch", "task_text": "评估全网调度",
            "target_net_mw": 8.0,
        })
        self.assertIn(response.status_code, (200, 201), response.text)
        task = response.json()
        self.assertTrue(task["plans"])
        self.assertTrue(all(not plan["executable"] for plan in task["plans"]))
        self.assertEqual(task["status"], "blocked")
        denied = self.decide(task, task["plans"][0])
        self.assertEqual(denied.status_code, 409, denied.text)
        self.assertEqual(self.saved_task(task), task)
        rejected = self.decide(task, action="reject")
        self.assertEqual(rejected.status_code, 200, rejected.text)
        self.assertEqual(rejected.json()["status"], "rejected")
        self.assertIsNone(rejected.json()["execution"])
        self.assertEqual(demo.run.demand_mw, load)
        with digital_twin.state_lock:
            after = {key: (value.revision, value.inputs.model_dump()) for key, value in digital_twin.states.items()}
        self.assertEqual(after, before)

    def test_grid_draft_uses_selected_network_and_live_generation(self):
        changed = self.client.patch("/api/digital-twin/devices/frc-01/inputs", json={"ti": 28.0})
        self.assertEqual(changed.status_code, 200, changed.text)
        for options, count, target in (({}, 5, 0.0), ({"stations": 7}, 7, 8.0), ({"stations": 10}, 10, 150.0)):
            with self.subTest(stations=count):
                snapshot = self.client.get("/api/network", params={"stations": count})
                self.assertEqual(snapshot.status_code, 200, snapshot.text)
                network = snapshot.json()["network"]
                self.assertEqual(len(network["stations"]), count)
                task = self.create_task(
                    scope="grid", action="dispatch", device_id=None, target_inputs=None,
                    target_net_mw=target, **options,
                )
                baseline = task["baseline"]
                self.assertEqual(baseline["network"], network)
                self.assertEqual(baseline["target_net_mw"], target)
                self.assertAlmostEqual(baseline["delta_net_mw"], target - network["totals"]["net_mw"])
                self.assertEqual(task["status"], "blocked")

    def test_grid_rejects_invalid_station_counts_and_device_revision(self):
        payload = {
            "scope": "grid", "action": "dispatch", "task_text": "检查电网参数",
            "target_net_mw": 8.0,
        }
        invalid = [{"stations": count} for count in (4, 11, 5.5, "8", True)]
        invalid.append({"expected_revision": 0})
        for options in invalid:
            with self.subTest(options=options):
                response = self.client.post("/api/ai-mission/tasks", json={**payload, **options})
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.client.get("/api/ai-mission/tasks").json()["tasks"], [])

    def test_grid_scenarios_compare_the_same_station_snapshot(self):
        task = self.create_task(scope="grid", action="dispatch", device_id=None, target_inputs=None,
                                target_net_mw=8.0, stations=10)
        network = task["baseline"]["network"]
        stations = network["stations"]
        net = network["totals"]["net_mw"]
        plans = {plan["id"]: plan["preview"] for plan in task["plans"]}
        self.assertEqual(plans["distributed"]["net_mw"], net)
        self.assertAlmostEqual(plans["steady"]["net_mw"], sum(row["net_mw"] for row in stations
                               if any(item["id"] in ("frc-01", "stellarator-01") for item in row["devices"])))
        self.assertAlmostEqual(plans["reserve"]["net_mw"], net - max(row["net_mw"] for row in stations))
        for preview in plans.values():
            self.assertAlmostEqual(preview["net_mw"] + preview["delta_net_mw"], 8.0)

    def test_unchanged_target_records_a_hold_without_sending_a_command(self):
        baseline = self.state()
        task = self.create_task(target_inputs=baseline["inputs"])
        self.assertEqual([plan["id"] for plan in task["plans"]], ["hold"])
        with patch.object(digital_twin, "update_inputs") as command:
            response = self.decide(task, task["plans"][0])
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()["execution"]["noop"])
            command.assert_not_called()
        self.assertEqual(self.state(), baseline)

    def test_unchanged_poll_skips_snapshots_but_an_older_task_decision_updates_the_list(self):
        first = self.create_task()
        self.create_task()
        url = "/api/ai-mission/tasks"
        tag = self.client.get(url).headers["etag"]
        headers = {"If-None-Match": tag}
        unchanged = self.client.get(url, headers=headers)
        self.assertEqual(unchanged.status_code, 304)
        self.assertEqual(unchanged.content, b"")
        self.assertEqual(self.decide(first, action="reject").status_code, 200)
        updated = self.client.get(url, headers=headers)
        self.assertEqual(updated.status_code, 200)
        self.assertNotEqual(updated.headers["etag"], tag)
        self.assertEqual(updated.json()["tasks"][-1]["status"], "rejected")

    def test_out_of_range_or_unknown_input_is_rejected_atomically(self):
        before = self.state()
        base = {
            "scope": "device", "action": "set_inputs", "device_id": "frc-01",
            "task_text": "参数边界检查", "target_inputs": {"ti": 25.0},
        }
        invalid = [
            {**base, "target_inputs": {"ti": 1000.0}},
            {**base, "target_inputs": {"ne": -1.0}},
            {**base, "target_inputs": {"fuel": "unknown"}},
            {**base, "target_inputs": {"unknown": 1.0}},
            {**base, "unexpected": "ignore approval"},
        ]
        for payload in invalid:
            with self.subTest(payload=payload):
                response = self.client.post("/api/ai-mission/tasks", json=payload)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(self.state()["inputs"], before["inputs"])
                self.assertEqual(self.state()["revision"], before["revision"])

    def test_pulse_start_and_stop_use_existing_device_lifecycle(self):
        task = self.create_task(device_id="tokamak-01", action="start_pulse", target_inputs=None)
        plan = next(plan for plan in task["plans"] if plan["executable"])
        started = self.decide(task, plan)
        self.assertEqual(started.status_code, 200, started.text)
        self.assertEqual(started.json()["execution"]["after"]["phase"], "ramp_up")
        started_at = digital_twin.states["tokamak-01"].pulse.started
        self.assertEqual(self.decide(task, plan).status_code, 200)
        self.assertEqual(digital_twin.states["tokamak-01"].pulse.started, started_at)
        duplicate = self.create_task(device_id="tokamak-01", action="start_pulse", target_inputs=None)
        self.assertTrue(all(not candidate["executable"] for candidate in duplicate["plans"]))
        self.assertEqual(self.decide(duplicate, duplicate["plans"][0]).status_code, 409)
        stopping = self.create_task(device_id="tokamak-01", action="stop_pulse", target_inputs=None)
        stop_plan = next(candidate for candidate in stopping["plans"] if candidate["executable"])
        stopped = self.decide(stopping, stop_plan)
        self.assertEqual(stopped.status_code, 200, stopped.text)
        self.assertEqual(stopped.json()["execution"]["after"]["phase"], "ramp_down")

    def test_system_owned_pulse_cannot_be_started_by_an_ai_task(self):
        self.assertEqual(self.client.post("/api/demo/start", json={}).status_code, 200)
        task = self.create_task(device_id="tokamak-01", action="start_pulse", target_inputs=None)
        self.assertTrue(all(not candidate["executable"] for candidate in task["plans"]))
        state = digital_twin.states["tokamak-01"]
        revision = state.revision
        started_at = state.pulse.started
        self.assertEqual(self.decide(task, task["plans"][0]).status_code, 409)
        self.assertEqual(state.revision, revision)
        self.assertEqual(state.pulse.started, started_at)

    def test_task_details_and_execution_history_survive_further_model_edits(self):
        task = self.create_task()
        executed = self.decide(task, self.target_plan(task))
        self.assertEqual(executed.status_code, 200, executed.text)
        record = executed.json()
        self.assertGreaterEqual(len(record["events"]), 2)
        self.assertTrue(all({"id", "at", "kind", "title", "detail", "snapshot"}.issubset(event) for event in record["events"]))
        self.assertEqual(self.client.patch("/api/digital-twin/devices/frc-01/inputs", json={"ti": 30.0}).status_code, 200)
        restored = self.saved_task(task)
        self.assertEqual(restored["baseline"], record["baseline"])
        self.assertEqual(restored["execution"], record["execution"])
        listed = self.client.get("/api/ai-mission/tasks")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertIn(task["id"], {item["id"] for item in listed.json()["tasks"]})

    def test_legacy_governance_route_points_to_unified_ai_approval(self):
        response = self.client.get("/governance", follow_redirects=False)
        self.assertIn(response.status_code, (302, 303, 307, 308))
        self.assertEqual(response.headers["location"], "/mission?view=approval")
        self.assertNotIn("/governance", Links(self.client.get("/").text).hrefs)
        page = self.client.get("/mission?view=approval")
        self.assertEqual(page.status_code, 200)
        self.assertIn('id="view-approval"', page.text)


if __name__ == "__main__":
    unittest.main()
