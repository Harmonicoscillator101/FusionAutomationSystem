'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const FAS = require('../web/static/mission/engine.js');

function analyze(s = FAS.createSystem(), overrides = {}) {
  s = FAS.startMission(s, { taskText: '提高供能并评估风险', demandMW: s.demandMW + 100, durationHours: 2, ...overrides });
  while (s.mission.phase === 'analyzing') s = FAS.advance(s);
  return s;
}
function ready(s = FAS.createSystem(), id = 'storage') {
  return FAS.simulate(FAS.selectPlan(analyze(s), id));
}
const powers = s => s.stations.map(x => x.powerMW);
const total = s => s.stations.reduce((sum, x) => sum + x.powerMW, 0) + s.storage.powerMW;

test('supports 3, 5 through 10 stations with classified device types and balanced initial supply', () => {
  for (const count of [3, 5, 6, 7, 8, 9, 10]) {
    const s = FAS.createSystem(count);
    assert.equal(s.stations.length, count);
    assert.equal(s.monitoring, true);
    assert.ok(Math.abs(total(s) - s.demandMW) < 0.01);
    assert.deepEqual([...new Set(s.stations.map(x => x.type))], ['tokamak', 'stellarator', 'frc']);
    assert.equal(s.mission, null);
  }
  for (const bad of [0, 4, 11, 5.2, '6', null]) assert.throws(() => FAS.createSystem(bad));
});

test('analysis and simulation do not execute; human approval changes output and consumes only its energy budget', () => {
  const initial = FAS.createSystem(5), s = ready(initial), used = s.mission.simulation.storageUsedMWh;
  assert.deepEqual(powers(s), powers(initial));
  assert.equal(s.storage.availableMWh, initial.storage.availableMWh);
  assert.equal(s.mission.phase, 'awaiting_approval');
  const done = FAS.decide(s, 'approve', '已核对');
  assert.equal(done.mission.phase, 'executed');
  assert.equal(done.mission.execution.kind, 'approved');
  assert.notDeepEqual(powers(done), powers(initial));
  assert.equal(done.storage.availableMWh, initial.storage.availableMWh - used);
  assert.ok(Math.abs(total(done) - done.demandMW) < 0.01);
  assert.equal(done.mission.execution.before.supplyMW, initial.demandMW);
  assert.equal(done.mission.execution.after.supplyMW, done.demandMW);
  assert.throws(() => FAS.decide(done, 'approve'));
  for (const action of ['reject', 'takeover']) {
    const rejected = FAS.decide(s, action);
    assert.deepEqual(powers(rejected), powers(initial));
    assert.deepEqual(rejected.storage, initial.storage);
  }
});

test('warning telemetry proactively creates evaluated mission without user initiation or output changes', () => {
  const initial = FAS.createSystem(10);
  const s = FAS.ingestTelemetry(initial, { eventId: 'warn-1', stationId: 'station-3', metrics: { instability: 60 } });
  assert.equal(initial.mission, null);
  assert.equal(s.mission.source, 'telemetry');
  assert.equal(s.mission.phase, 'awaiting_plan');
  assert.equal(s.mission.plans.length, 3);
  assert.equal(s.alerts[0].level, 'warning');
  assert.equal(s.stations[2].status, 'warning');
  assert.deepEqual(powers(s), powers(initial));
  for (const p of s.mission.plans) assert.equal(p.stationOutputs[2].capacityMW, 260);
  const feasible = s.mission.plans.filter(p => p.feasible);
  const recommended = s.mission.plans.find(p => p.id === s.mission.recommendedPlanId);
  assert.ok(recommended.recommended);
  assert.equal(recommended.risk, Math.min(...feasible.map(p => p.risk)));
});

test('critical device telemetry executes isolation before reporting; acknowledgement never restores or dispatches', () => {
  const initial = FAS.createSystem();
  const s = FAS.ingestTelemetry(initial, { eventId: 'critical-1', stationId: 'station-2', metrics: { instability: 85, wallDamage: 65 } });
  assert.equal(s.stations[1].powerMW, 0);
  assert.equal(s.stations[1].status, 'isolated');
  assert.equal(s.mission.phase, 'emergency_action');
  assert.equal(s.mission.execution.kind, 'emergency');
  const action = s.events.findIndex(e => e.title === '预授权紧急处置已执行');
  const report = s.events.findIndex(e => e.id === 'telemetry:critical-1');
  assert.ok(action < report);
  assert.equal(s.events[action].snapshot.stations[1].powerMW, 0);
  assert.throws(() => FAS.startMission(s, { taskText: '绕过', demandMW: 1000, durationHours: 2 }));
  const acknowledged = FAS.acknowledgeEmergency(s, '已知悉');
  assert.deepEqual(powers(acknowledged), powers(s));
  assert.deepEqual(acknowledged.storage, s.storage);
  assert.equal(acknowledged.stations[1].status, 'isolated');
  assert.ok(acknowledged.alerts.filter(a => a.level === 'critical').every(a => a.acknowledged));
  assert.throws(() => FAS.configureThresholds(acknowledged, { critical: 99 }));
  const subsequent = analyze(acknowledged, { demandMW: 1200 });
  assert.deepEqual(powers(subsequent), powers(acknowledged));
  assert.ok(subsequent.mission.plans.every(p => p.stationOutputs[1].powerMW === 0));
  const dispatched = FAS.decide(FAS.simulate(FAS.selectPlan(subsequent, 'generation')), 'approve');
  assert.equal(dispatched.stations[1].powerMW, 0);
  assert.equal(dispatched.stations[1].status, 'isolated');
  assert.ok(Math.abs(total(dispatched) - 1200) < 0.01);
});

test('normal and warning telemetry cannot silently clear an unacknowledged emergency or isolation', () => {
  let s = FAS.ingestTelemetry(FAS.createSystem(), { eventId: 'danger', stationId: 'station-1', metrics: { wallDamage: 95 } });
  const emergencyId = s.mission.id;
  s = FAS.ingestTelemetry(s, { eventId: 'normal-after', stationId: 'station-1', metrics: { wallDamage: 10 } });
  assert.equal(s.mission.id, emergencyId);
  assert.equal(s.mission.phase, 'emergency_action');
  assert.equal(s.stations[0].status, 'isolated');
  assert.equal(s.stations[0].powerMW, 0);
  s = FAS.ingestTelemetry(s, { eventId: 'warn-after', stationId: 'station-3', metrics: { instability: 65 } });
  assert.equal(s.mission.id, emergencyId);
  assert.ok(s.alerts.some(a => a.level === 'critical' && !a.acknowledged));
});

test('grid alert thresholds use demand before arrival and critical demand preserves honest supply deficit', () => {
  const initial = FAS.createSystem();
  // 1976 * 1.1 is 2173.6000000000004 in binary floating point.
  const warn = FAS.ingestTelemetry(initial, { eventId: 'grid-warning', gridDemandMW: Number((initial.demandMW * 1.1).toFixed(2)) });
  assert.equal(warn.alerts[0].level, 'warning');
  assert.equal(warn.mission.phase, 'awaiting_plan');
  assert.deepEqual(powers(warn), powers(initial));
  const criticalDemand = initial.demandMW * 1.3;
  const critical = FAS.ingestTelemetry(initial, { eventId: 'grid-critical', gridDemandMW: criticalDemand });
  assert.equal(critical.alerts[0].level, 'critical');
  assert.equal(critical.demandMW, criticalDemand);
  assert.deepEqual(powers(critical), powers(initial));
  assert.ok(critical.mission.execution.after.supplyMW < critical.mission.execution.after.demandMW);
  assert.match(critical.mission.execution.summary, /缺口/);
});

test('mixed telemetry uses the highest severity, records both conditions and only isolates the affected device', () => {
  const initial = FAS.createSystem();
  const s = FAS.ingestTelemetry(initial, { eventId: 'mixed', stationId: 'station-4', metrics: { wallDamage: 90, instability: 65 }, gridDemandMW: initial.demandMW * 1.15 });
  assert.equal(s.mission.phase, 'emergency_action');
  assert.equal(s.alerts.length, 3);
  assert.equal(s.stations.filter(x => x.status === 'isolated').length, 1);
  assert.equal(s.stations[3].powerMW, 0);
});

test('normal telemetry without a mission updates data but creates no task or output dispatch', () => {
  const initial = FAS.createSystem();
  const s = FAS.ingestTelemetry(initial, { eventId: 'normal', stationId: 'station-2', metrics: { instability: 25 } });
  assert.equal(s.mission, null);
  assert.deepEqual(powers(s), powers(initial));
  assert.equal(s.revision, initial.revision + 1);
});

test('bad payloads and duplicate telemetry are rejected atomically', () => {
  const s = FAS.ingestTelemetry(FAS.createSystem(), { eventId: 'seen', gridDemandMW: 1800 });
  const before = JSON.stringify(s);
  const bad = [
    null, [], {}, { eventId: 'only' }, { eventId: 'x', metrics: {} },
    { eventId: 'x', stationId: 'missing', metrics: { instability: 10 } },
    { eventId: 'x', metrics: { instability: 10 } },
    { eventId: 'x', stationId: 'station-1', metrics: { instability: '70' } },
    { eventId: 'x', stationId: 'station-1', metrics: { wallDamage: NaN } },
    { eventId: 'x', stationId: 'station-1', metrics: { instability: Infinity } },
    { eventId: 'x', stationId: 'station-1', metrics: { instability: 101 } },
    { eventId: 'x', stationId: 'station-1', metrics: { instability: -1 } },
    { eventId: 'x', stationId: 'station-1', metrics: { bogus: 10 } },
    { eventId: 'x', gridDemandMW: -1 }, { eventId: 'x', gridDemandMW: 100001 },
    { eventId: 'x', gridDemandMW: 1000, command: 'approve' },
    { eventId: 'seen', gridDemandMW: 2000 }
  ];
  for (const payload of bad) {
    assert.throws(() => FAS.ingestTelemetry(s, payload));
    assert.equal(JSON.stringify(s), before);
  }
});

test('normal telemetry and changed thresholds invalidate old simulations and approvals', () => {
  const verified = ready();
  const changed = FAS.ingestTelemetry(verified, { eventId: 'state-change', stationId: 'station-1', metrics: { instability: 20 } });
  assert.equal(changed.revision, verified.revision + 1);
  assert.equal(changed.mission.simulation, null);
  assert.equal(changed.mission.decision, null);
  assert.equal(changed.mission.phase, 'awaiting_plan');
  assert.throws(() => FAS.decide(changed, 'approve'));
  const config = FAS.configureThresholds(verified, { warning: 55, critical: 80 });
  assert.equal(config.mission.simulation, null);
  assert.throws(() => FAS.decide(config, 'approve'));
  const tampered = structuredClone(verified);
  tampered.mission.plans.find(p => p.id === tampered.mission.selectedPlanId).stationOutputs[0].powerMW += 1;
  assert.throws(() => FAS.decide(tampered, 'approve'), /已变化/);
});

test('threshold configuration validates boundaries and rejects unknown rules', () => {
  const initial = FAS.createSystem();
  for (const config of [{}, { warning: 85, critical: 85 }, { warning: -1 }, { critical: 101 }, { warning: NaN }, { demandWarningRatio: 1 }, { demandWarningRatio: 1.4, demandCriticalRatio: 1.3 }, { demandCriticalRatio: Infinity }, { bypass: true }]) assert.throws(() => FAS.configureThresholds(initial, config));
  const edge = FAS.configureThresholds(initial, { warning: 0, critical: 100, demandWarningRatio: 1.01, demandCriticalRatio: 1.02 });
  assert.equal(edge.thresholds.warning, 0);
  assert.equal(edge.thresholds.critical, 100);
  const justBelow = FAS.ingestTelemetry(initial, { eventId: 'below', stationId: 'station-1', metrics: { instability: 59.99 } });
  assert.equal(justBelow.alerts.length, 0);
  const atCritical = FAS.ingestTelemetry(initial, { eventId: 'boundary', stationId: 'station-1', metrics: { instability: 85 } });
  assert.equal(atCritical.alerts[0].level, 'critical');
});

test('partial telemetry reevaluates retained indicators against new thresholds', () => {
  let s = FAS.ingestTelemetry(FAS.createSystem(), { eventId: 'prior-value', stationId: 'station-1', metrics: { instability: 70 } });
  s = FAS.configureThresholds(s, { warning: 50, critical: 65 });
  const updated = FAS.ingestTelemetry(s, { eventId: 'partial-next', stationId: 'station-1', metrics: { wallDamage: 10 } });
  assert.equal(updated.stations[0].metrics.instability, 70);
  assert.equal(updated.stations[0].status, 'isolated');
  assert.equal(updated.stations[0].powerMW, 0);
  assert.ok(updated.alerts.some(a => a.id === 'alert:partial-next:instability' && a.level === 'critical'));
});

test('threshold changes rebuild plans for current effective capacity and the original task duration', () => {
  let s = analyze(FAS.createSystem(), { demandMW: 2200, durationHours: 24 });
  s = FAS.simulate(FAS.selectPlan(s, 'generation'));
  assert.equal(s.mission.simulation.passed, true);
  const oldPlan = structuredClone(s.mission.plans.find(p => p.id === 'generation'));
  s = FAS.configureThresholds(s, { warning: 10, critical: 90 });
  assert.equal(s.mission.durationHours, 24);
  assert.equal(s.mission.simulation, null);
  assert.ok(s.mission.plans.every(p => !p.feasible));
  assert.notDeepEqual(s.mission.plans.find(p => p.id === 'generation').stationOutputs, oldPlan.stationOutputs);
  const retested = FAS.simulate(FAS.selectPlan(s, 'generation'));
  assert.equal(retested.mission.simulation.passed, false);
  assert.throws(() => FAS.decide(retested, 'approve'));
});

test('successive critical packets preserve every isolation across acknowledgement and later updates', () => {
  let s = FAS.ingestTelemetry(FAS.createSystem(), { eventId: 'first-isolation', stationId: 'station-1', metrics: { instability: 90 } });
  s = FAS.ingestTelemetry(s, { eventId: 'second-isolation', stationId: 'station-4', metrics: { wallDamage: 92 } });
  s = FAS.acknowledgeEmergency(s, '已知悉两站');
  s = FAS.ingestTelemetry(s, { eventId: 'benign-after', stationId: 'station-1', metrics: { wallDamage: 8 } });
  s = FAS.ingestTelemetry(s, { eventId: 'new-warning', stationId: 'station-3', metrics: { instability: 68 } });
  assert.deepEqual(s.stations.filter(x => x.status === 'isolated').map(x => x.id), ['station-1', 'station-4']);
  assert.equal(s.stations[0].powerMW, 0);
  assert.equal(s.stations[3].powerMW, 0);
  assert.equal(s.mission.source, 'telemetry');
  assert.equal(s.mission.phase, 'awaiting_plan');
  assert.ok(s.mission.plans.every(p => p.stationOutputs[0].powerMW === 0 && p.stationOutputs[3].powerMW === 0));
});

test('storage plans never exceed finite energy and cannot satisfy impossible demand', () => {
  for (const count of [5, 10]) {
    const initial = FAS.createSystem(count);
    for (const duration of [0.5, 2, 7, 24]) {
      const s = analyze(initial, { durationHours: duration, demandMW: 90000 });
      assert.ok(s.mission.plans.every(p => !p.feasible));
      assert.equal(s.mission.recommendedPlanId, null);
      for (const p of s.mission.plans) {
        assert.ok(p.storageMW * duration <= s.storage.availableMWh + 0.001);
        assert.ok(p.storageMW <= s.storage.maxPowerMW);
        const tested = FAS.simulate(FAS.selectPlan(s, p.id));
        assert.equal(tested.mission.phase, 'blocked');
        assert.throws(() => FAS.decide(tested, 'approve'));
      }
    }
  }
  const executed = FAS.decide(ready(), 'approve');
  assert.equal(executed.storage.availableMWh, 0);
  const next = analyze(executed, { demandMW: 1500 });
  assert.ok(next.mission.plans.every(p => p.storageMW === 0));
});

test('all transitions preserve input state and snapshot histories contain no event recursion', () => {
  let s = FAS.createSystem();
  const operations = [
    x => FAS.startMission(x, { taskText: '<img src=x onerror=alert(1)>', demandMW: 2100, durationHours: 2 }),
    x => FAS.advance(x), x => FAS.advance(x), x => FAS.advance(x), x => FAS.advance(x),
    x => FAS.selectPlan(x, 'balanced'), x => FAS.simulate(x), x => FAS.decide(x, 'approve', '<script>test</script>'),
    x => FAS.ingestTelemetry(x, { eventId: 'critical-final', stationId: 'station-2', metrics: { instability: 90 } }),
    x => FAS.acknowledgeEmergency(x, '已知悉')
  ];
  for (const operation of operations) {
    const before = JSON.stringify(s), next = operation(s);
    assert.equal(JSON.stringify(s), before);
    assert.notEqual(next, s);
    s = next;
  }
  assert.ok(s.events.every(e => !Object.hasOwn(e.snapshot, 'events')));
  assert.equal(new Set(s.events.map(e => e.id)).size, s.events.length);
  const live = structuredClone(s); delete live.events;
  assert.deepEqual(s.events.at(-1).snapshot, live);
  assert.equal(s.events[0].snapshot.mission, null);
  assert.equal(s.events[0].snapshot.stations[1].status, 'online');
  assert.equal(s.stations[1].status, 'isolated');
  assert.doesNotThrow(() => JSON.stringify(s));
});

test('schema exposes exact statuses, telemetry bounds and sample state without external dependencies', () => {
  const schema = FAS.getSchema();
  assert.equal(schema.version, 'fas-mission-demo/2.0');
  assert.ok(schema.missionPhases.includes('emergency_action'));
  assert.ok(schema.stationStatus.includes('isolated'));
  assert.equal(schema.sampleState.stations.length, 3);
  assert.equal(FAS.DEVICE_TYPES.length, 3);
});
