(function (root, factory) {
  'use strict';
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.FAS = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  // Fictional, deterministic demonstration only. Device types are labels,
  // not claims about real fusion performance or diagnostic observables.
  var DEVICE_TYPES = Object.freeze([
    Object.freeze({ id: 'tokamak', label: '托卡马克', description: '磁约束装置分类；本演示不建立该型号的真实物理模型。', metricsNote: '使用通用 0–100 示例指标，预留独立 profile 对接。' }),
    Object.freeze({ id: 'stellarator', label: '仿星器', description: '磁约束装置分类；本演示不建立该型号的真实物理模型。', metricsNote: '使用通用 0–100 示例指标，预留独立 profile 对接。' }),
    Object.freeze({ id: 'frc', label: '场反位形', description: '装置分类；本演示不建立该型号的真实物理模型。', metricsNote: '使用通用 0–100 示例指标，预留独立 profile 对接。' })
  ]);
  var FINAL_PHASES = ['executed', 'rejected', 'taken_over'];
  var serial = 0;
  var copy = function (x) { return JSON.parse(JSON.stringify(x)); };
  var round = function (v) { return Math.round(v * 100) / 100; };
  var finite = function (v) { return typeof v === 'number' && Number.isFinite(v); };
  var now = function () { return new Date().toISOString(); };
  function ensure(ok, message) { if (!ok) throw new Error(message); }
  function plain(x) { return x !== null && typeof x === 'object' && !Array.isArray(x); }
  function keysOnly(x, allowed, name) {
    ensure(plain(x), name + '必须为对象。');
    ensure(Object.keys(x).every(function (k) { return allowed.indexOf(k) !== -1; }), name + '包含未知字段。');
  }
  function event(state, title, detail, type, id) {
    var snapshot = copy(state);
    delete snapshot.events;
    state.events.push({ id: id || 'event-' + Date.now().toString(36) + '-' + (++serial), time: now(), title: title, detail: detail, type: type || 'info', snapshot: snapshot });
    return state;
  }
  function capacity(station, thresholds) {
    if (station.status === 'isolated') return 0;
    return round(station.capacityMW * (Math.max(station.metrics.instability, station.metrics.wallDamage) >= thresholds.warning ? 0.65 : 1));
  }
  function totalCapacity(state) {
    return round(state.stations.reduce(function (sum, s) { return sum + capacity(s, state.thresholds); }, 0));
  }
  function statusFor(station, thresholds) {
    return station.status === 'isolated' ? 'isolated' : Math.max(station.metrics.instability, station.metrics.wallDamage) >= thresholds.warning ? 'warning' : 'online';
  }
  function pendingEmergency(state) {
    return state.alerts.some(function (a) { return a.level === 'critical' && !a.acknowledged; });
  }
  function criticalLock(state) {
    return state.stations.some(function (s) { return s.status === 'isolated'; }) || state.alerts.some(function (a) { return a.level === 'critical'; });
  }
  function makeMission(state, source, text, demand, duration) {
    return { id: 'FAS2-' + Date.now().toString(36).toUpperCase() + '-' + (++serial), source: source, taskText: text, phase: 'analyzing', step: 0, revision: state.revision, demandMW: demand, durationHours: duration, plans: [], selectedPlanId: null, simulation: null, decision: null, recommendedPlanId: null, recommendationReason: '', execution: null };
  }
  function outputs(state, target) {
    var cap = totalCapacity(state);
    var actual = Math.min(Math.max(0, target), cap);
    var left = actual;
    var active = state.stations.filter(function (s) { return capacity(s, state.thresholds) > 0; });
    var lastId = active.length ? active[active.length - 1].id : null;
    return state.stations.map(function (s) {
      var limit = capacity(s, state.thresholds);
      var power = cap === 0 || limit === 0 ? 0 : s.id === lastId ? round(left) : round(actual * limit / cap);
      left -= power;
      return { id: s.id, name: s.name, powerMW: power, capacityMW: limit };
    });
  }
  function evaluate(state, plan) {
    var m = state.mission;
    var validOutputs = Array.isArray(plan.stationOutputs) && plan.stationOutputs.length === state.stations.length && plan.stationOutputs.every(function (s, i) { return s.id === state.stations[i].id && finite(s.powerMW) && s.powerMW >= 0; });
    var withinCapacity = validOutputs && plan.stationOutputs.every(function (s, i) { return s.powerMW <= capacity(state.stations[i], state.thresholds) + 0.011; });
    var generation = validOutputs ? plan.stationOutputs.reduce(function (sum, s) { return sum + s.powerMW; }, 0) : 0;
    var storageOK = finite(plan.storageMW) && plan.storageMW >= 0;
    var storage = storageOK ? plan.storageMW : 0;
    var supply = round(generation + storage);
    var used = round(storage * m.durationHours);
    var load = validOutputs ? Math.max.apply(null, plan.stationOutputs.map(function (s, i) { var c = capacity(state.stations[i], state.thresholds); return c > 0 ? s.powerMW / c : s.powerMW > 0 ? 2 : 0; })) : 2;
    var metric = Math.max.apply(null, [0].concat(state.stations.filter(function (s) { return s.status !== 'isolated'; }).map(function (s) { return Math.max(s.metrics.instability, s.metrics.wallDamage); })));
    var risk = Math.min(100, Math.round(Math.max(metric, 12 + load * 38) + storage / state.storage.maxPowerMW * 4));
    var checks = [
      { name: '供需平衡', passed: validOutputs && supply + 0.01 >= m.demandMW, detail: '供给 ' + supply + ' MW / 任务需求 ' + m.demandMW + ' MW' },
      { name: '电站有效容量', passed: withinCapacity, detail: '正常站按额定演示容量，预警站按 65%，隔离站为 0 MW。' },
      { name: '储能功率边界', passed: storageOK && storage <= state.storage.maxPowerMW + 0.001, detail: '输出 ' + storage + ' MW / 上限 ' + state.storage.maxPowerMW + ' MW' },
      { name: '储能能量预算', passed: storageOK && used <= state.storage.availableMWh + 0.001, detail: m.durationHours + ' 小时需 ' + used + ' MWh / 可用 ' + state.storage.availableMWh + ' MWh' },
      { name: '演示风险边界', passed: risk < state.thresholds.critical, detail: '风险指数 ' + risk + ' / 100，需低于演示危险阈值 ' + state.thresholds.critical },
      { name: '紧急事件知悉', passed: !pendingEmergency(state), detail: pendingEmergency(state) ? '仍有未知悉的紧急告警，禁止批准普通方案。' : '无未处理的紧急知悉事项；已隔离设备仍保持隔离。' }
    ];
    return { passed: checks.every(function (c) { return c.passed; }), supplyMW: supply, demandMW: m.demandMW, marginMW: round(supply - m.demandMW), risk: risk, storageUsedMWh: used, storageAvailableMWh: state.storage.availableMWh, checks: checks };
  }
  function plan(state, id, name, description, generation, storage) {
    var p = { id: id, name: name, description: description, stationOutputs: outputs(state, generation), storageMW: round(storage), recommended: false };
    var result = evaluate(state, p);
    p.supplyMW = result.supplyMW;
    p.risk = result.risk;
    p.feasible = result.passed;
    p.reason = result.passed ? '满足当前供需、有效容量、储能和演示风险约束。' : result.checks.filter(function (c) { return !c.passed; }).map(function (c) { return c.name + '未通过：' + c.detail; }).join('；');
    return p;
  }
  function preparePlans(state) {
    var m = state.mission, cap = totalCapacity(state);
    var storageMax = Math.max(0, Math.min(state.storage.maxPowerMW, state.storage.availableMWh / m.durationHours, m.demandMW));
    // Floor at 0.01 MW so rounding cannot exceed the remaining energy budget.
    storageMax = Math.floor((storageMax + 1e-10) * 100) / 100;
    var balanced = Math.min(m.demandMW, cap * 0.75);
    m.plans = [
      plan(state, 'balanced', '均衡协同', '按有效容量均衡分配，储能补充供能差额。', balanced, Math.min(storageMax, Math.max(0, m.demandMW - balanced))),
      plan(state, 'generation', '电站增发', '优先使用可用电站容量，保留储能预算。', m.demandMW, 0),
      plan(state, 'storage', '储能支援', '在本次时段预算内使用储能，减少电站出力。', Math.max(0, m.demandMW - storageMax), storageMax)
    ];
    var feasible = m.plans.filter(function (p) { return p.feasible; }).slice().sort(function (a, b) { return a.risk - b.risk || a.storageMW - b.storageMW; });
    m.recommendedPlanId = feasible.length ? feasible[0].id : null;
    m.recommendationReason = feasible.length ? '推荐“' + feasible[0].name + '”：通过全部当前演示约束，候选可行方案中风险指数最低（' + feasible[0].risk + '）；风险相同时优先保留储能。仍须仿真和人工批准。' : '当前没有通过全部约束的候选方案。请查看缺口，调整任务或人工接管；系统不会伪称需求已满足。';
    m.plans.forEach(function (p) { p.recommended = p.id === m.recommendedPlanId; });
    m.phase = 'awaiting_plan';
    m.step = 4;
  }
  function selected(state) { return state.mission.plans.find(function (p) { return p.id === state.mission.selectedPlanId; }); }
  function editable(state) {
    ensure(state && state.mission, '请先创建任务或等待遥测触发任务。');
    ensure(!pendingEmergency(state), '请先知悉紧急告警；知悉不会解除设备隔离。');
    ensure(state.mission.phase !== 'analyzing', '请等待分析完成。');
    ensure(FINAL_PHASES.indexOf(state.mission.phase) === -1 && state.mission.phase !== 'emergency_action', '当前任务已结束或处于紧急处置记录，请创建新任务。');
  }
  function fingerprint(state, p) {
    return JSON.stringify({ plan: { id: p.id, stationOutputs: p.stationOutputs, storageMW: p.storageMW }, demandMW: state.mission.demandMW, durationHours: state.mission.durationHours, availableMWh: state.storage.availableMWh, stations: state.stations.map(function (s) { return { id: s.id, status: s.status, metrics: s.metrics, capacityMW: s.capacityMW }; }), thresholds: state.thresholds });
  }
  function executionState(state) {
    return { demandMW: state.demandMW, supplyMW: round(state.stations.reduce(function (sum, s) { return sum + s.powerMW; }, 0) + state.storage.powerMW), storagePowerMW: state.storage.powerMW, storageMWh: state.storage.availableMWh, stationOutputs: state.stations.map(function (s) { return { id: s.id, name: s.name, powerMW: s.powerMW, capacityMW: s.capacityMW }; }) };
  }
  function execution(kind, before, state, summary) {
    var after = executionState(state);
    return { kind: kind, before: before, after: after, changes: state.stations.map(function (s, i) { return { stationId: s.id, name: s.name, beforeMW: before.stationOutputs[i].powerMW, afterMW: s.powerMW }; }).filter(function (s) { return s.beforeMW !== s.afterMW; }), summary: summary, time: now() };
  }
  function invalidate(state) {
    var m = state.mission;
    if (!m) return;
    m.revision = state.revision;
    m.simulation = null;
    m.decision = null;
    m.selectedPlanId = null;
    if (m.phase === 'emergency_action' || FINAL_PHASES.indexOf(m.phase) !== -1) return;
    if (m.phase === 'analyzing') { m.step = 0; m.plans = []; m.recommendedPlanId = null; m.recommendationReason = ''; return; }
    preparePlans(state);
  }

  function createSystem(count) {
    if (count === undefined) count = 6;
    ensure(Number.isInteger(count) && (count === 3 || count >= 5 && count <= 10), '电站数量须为 3 或 5 至 10 的整数。');
    var stations = Array.from({ length: count }, function (_, i) {
      var type = DEVICE_TYPES[i % DEVICE_TYPES.length], cap = [600, 520, 400][i % 3];
      return { id: 'station-' + (i + 1), name: '聚变电站 ' + String(i + 1).padStart(2, '0'), type: type.id, typeLabel: type.label, capacityMW: cap, powerMW: round(cap * 0.65), status: 'online', metrics: { instability: 18 + i % 3 * 3, wallDamage: 8 + i % 4 * 2 } };
    });
    var state = { revision: 1, stations: stations, demandMW: round(stations.reduce(function (sum, s) { return sum + s.powerMW; }, 0)), storage: { powerMW: 0, availableMWh: count * 160, maxPowerMW: count * 80 }, thresholds: { warning: 60, critical: 85, demandWarningRatio: 1.1, demandCriticalRatio: 1.3 }, monitoring: true, mission: null, alerts: [], events: [] };
    return event(state, '网络监测已启动', count + ' 座虚拟电站持续接收示例遥测；装置类型仅分类，指标与容量均为演示值。', 'success');
  }
  function startMission(input, options) {
    keysOnly(options, ['taskText', 'demandMW', 'durationHours'], '任务参数');
    ensure(typeof options.taskText === 'string' && options.taskText.trim().length > 0 && options.taskText.length <= 2000, '任务说明须为 1 至 2000 字。');
    ensure(finite(options.demandMW) && options.demandMW > 0 && options.demandMW <= 100000, '需求功率须大于 0 且不超过 100000 MW。');
    ensure(finite(options.durationHours) && options.durationHours > 0 && options.durationHours <= 24, '评估时长须大于 0 且不超过 24 小时。');
    ensure(!pendingEmergency(input), '请先知悉紧急告警；设备隔离仍需通过重置网络解除。');
    var s = copy(input);
    s.mission = makeMission(s, 'human', options.taskText.trim(), options.demandMW, options.durationHours);
    return event(s, '人工任务已接收', '需求 ' + options.demandMW + ' MW，时长 ' + options.durationHours + ' 小时；现有出力保持不变，批准后才执行。');
  }
  function advance(input) {
    ensure(input.mission && input.mission.phase === 'analyzing', '当前没有待推进的分析任务。');
    ensure(!pendingEmergency(input), '紧急告警需要先知悉。');
    var s = copy(input), m = s.mission;
    m.step += 1;
    if (m.step === 1) return event(s, '网络层已拆分任务', '核对 ' + s.stations.length + ' 座电站、储能预算和城市需求。');
    if (m.step === 2) return event(s, '电站与子系统状态已汇总', '当前总有效容量 ' + totalCapacity(s) + ' MW；预警站采用示例降额规则，隔离站不参与供能。');
    if (m.step === 3) return event(s, '安全边界已计算', '储能可用 ' + s.storage.availableMWh + ' MWh；功率、持续时长和风险由确定性演示程序校验。');
    ensure(m.step === 4, '分析步骤无效。');
    preparePlans(s);
    return event(s, '候选方案与推荐已生成', m.recommendationReason, m.recommendedPlanId ? 'success' : 'warning');
  }
  function selectPlan(input, id) {
    editable(input);
    ensure(input.mission.plans.some(function (p) { return p.id === id; }), '未找到该方案。');
    var s = copy(input), m = s.mission;
    m.selectedPlanId = id; m.simulation = null; m.decision = null; m.phase = 'awaiting_simulation';
    return event(s, '方案已选择', '已选择“' + selected(s).name + '”，需对当前状态 v' + s.revision + ' 重新仿真。');
  }
  function simulate(input) {
    editable(input);
    ensure(input.mission.selectedPlanId && selected(input), '请先选择方案。');
    var s = copy(input), m = s.mission, p = selected(s), result = evaluate(s, p);
    result.revision = s.revision; result.planId = p.id; result.planFingerprint = fingerprint(s, p);
    m.simulation = result; m.phase = result.passed ? 'awaiting_approval' : 'blocked';
    return event(s, result.passed ? '当前版本仿真通过' : '当前版本仿真未通过', result.passed ? '方案尚未执行，等待人类批准。' : result.checks.filter(function (c) { return !c.passed; }).map(function (c) { return c.name + '：' + c.detail; }).join('；'), result.passed ? 'success' : 'warning');
  }
  function decide(input, action, note) {
    editable(input);
    ensure(['approve', 'reject', 'takeover'].indexOf(action) !== -1, '未知决策操作。');
    var p = selected(input);
    if (action === 'approve') {
      var m0 = input.mission, sim = m0.simulation;
      ensure(m0.phase === 'awaiting_approval' && sim && sim.passed && p && p.feasible, '方案必须先通过当前版本仿真才能批准。');
      ensure(m0.revision === input.revision && sim.revision === input.revision && sim.planId === p.id && sim.planFingerprint === fingerprint(input, p), '状态或方案已变化，旧仿真不可用于审批。');
      ensure(evaluate(input, p).passed, '当前方案不满足约束，禁止执行。');
    }
    var s = copy(input), m = s.mission;
    m.decision = { action: action, note: String(note || '').trim().slice(0, 2000), time: now() };
    if (action !== 'approve') {
      m.phase = action === 'reject' ? 'rejected' : 'taken_over';
      return event(s, action === 'reject' ? '人工已驳回任务' : '人工已接管任务', '电站出力和储能预算保持不变。' + (m.decision.note ? ' 说明：' + m.decision.note : ''), 'warning');
    }
    var before = executionState(s), chosen = selected(s), result = evaluate(s, chosen);
    s.stations.forEach(function (station, i) { station.powerMW = chosen.stationOutputs[i].powerMW; });
    s.storage.powerMW = chosen.storageMW;
    s.storage.availableMWh = round(Math.max(0, s.storage.availableMWh - result.storageUsedMWh));
    s.demandMW = m.demandMW;
    m.phase = 'executed';
    m.execution = execution('approved', before, s, '人类批准后已更新模拟出力，并扣除本次 ' + m.durationHours + ' 小时储能预算 ' + result.storageUsedMWh + ' MWh。此操作不连接真实设备。');
    return event(s, '人工批准，模拟调度已执行', m.execution.summary, 'success');
  }
  function validatePayload(input, payload) {
    keysOnly(payload, ['eventId', 'stationId', 'metrics', 'gridDemandMW'], '遥测消息');
    ensure(typeof payload.eventId === 'string' && payload.eventId.trim().length > 0 && payload.eventId.length <= 160, '遥测 eventId 须为 1 至 160 字的字符串。');
    ensure(!input.events.some(function (e) { return e.id === 'telemetry:' + payload.eventId; }), '重复遥测 eventId，消息已处理。');
    if (Object.prototype.hasOwnProperty.call(payload, 'stationId')) ensure(typeof payload.stationId === 'string' && input.stations.some(function (s) { return s.id === payload.stationId; }), '遥测 stationId 不存在。');
    var metricCount = 0;
    if (Object.prototype.hasOwnProperty.call(payload, 'metrics')) {
      keysOnly(payload.metrics, ['instability', 'wallDamage'], '遥测指标');
      metricCount = Object.keys(payload.metrics).length;
      ensure(metricCount > 0, '遥测 metrics 不能为空。');
      ensure(typeof payload.stationId === 'string', '设备指标必须提供 stationId。');
      Object.keys(payload.metrics).forEach(function (key) { ensure(finite(payload.metrics[key]) && payload.metrics[key] >= 0 && payload.metrics[key] <= 100, '设备指标须为 0 至 100 的有限数值。'); });
    }
    if (Object.prototype.hasOwnProperty.call(payload, 'gridDemandMW')) ensure(finite(payload.gridDemandMW) && payload.gridDemandMW >= 0 && payload.gridDemandMW <= 100000, '电网需求须为 0 至 100000 的有限数值。');
    ensure(metricCount > 0 || Object.prototype.hasOwnProperty.call(payload, 'gridDemandMW'), '遥测消息至少包含一项设备指标或电网需求。');
  }
  function ingestTelemetry(input, payload) {
    validatePayload(input, payload);
    var s = copy(input), before = executionState(input), notifications = [], criticalStation = false;
    s.revision += 1;
    if (payload.metrics) {
      var station = s.stations.find(function (x) { return x.id === payload.stationId; });
      // Partial telemetry updates retain other known indicators. Reassess that
      // complete state so a previously reported indicator cannot evade a newly
      // configured threshold merely by being omitted from the next packet.
      // Already isolated devices only create fresh alerts for supplied metrics;
      // a benign update must not replace an existing emergency audit record.
      var keysToCheck = station.status === 'isolated' ? Object.keys(payload.metrics) : Object.keys(station.metrics);
      Object.keys(payload.metrics).forEach(function (key) { station.metrics[key] = payload.metrics[key]; });
      keysToCheck.forEach(function (key) {
        var value = station.metrics[key];
        if (value >= s.thresholds.warning) {
          var level = value >= s.thresholds.critical ? 'critical' : 'warning';
          if (level === 'critical') criticalStation = true;
          notifications.push({ id: 'alert:' + payload.eventId + ':' + key, level: level, title: station.name + (level === 'critical' ? '危险告警' : '预警'), detail: (key === 'instability' ? '不稳定性' : '壁面损伤') + '示例指标为 ' + value + ' / 100。', stationId: station.id, metric: key, value: value, threshold: level === 'critical' ? s.thresholds.critical : s.thresholds.warning, acknowledged: false });
        }
      });
      station.status = statusFor(station, s.thresholds);
    }
    if (Object.prototype.hasOwnProperty.call(payload, 'gridDemandMW')) {
      var oldDemand = input.demandMW, demand = payload.gridDemandMW;
      var warningValue = oldDemand * s.thresholds.demandWarningRatio, criticalValue = oldDemand * s.thresholds.demandCriticalRatio;
      s.demandMW = demand;
      if (demand > oldDemand && demand + 1e-9 >= warningValue) {
        var level = demand + 1e-9 >= criticalValue ? 'critical' : 'warning';
        notifications.push({ id: 'alert:' + payload.eventId + ':gridDemandMW', level: level, title: level === 'critical' ? '电网需求危险告警' : '电网需求预警', detail: '需求由 ' + oldDemand + ' MW 增至 ' + demand + ' MW；按消息到达前需求比较。', stationId: null, metric: 'gridDemandMW', value: demand, threshold: level === 'critical' ? criticalValue : warningValue, acknowledged: false });
      }
    }
    invalidate(s);
    var hasCritical = notifications.some(function (a) { return a.level === 'critical'; });
    if (hasCritical) {
      if (criticalStation) {
        var affected = s.stations.find(function (x) { return x.id === payload.stationId; });
        affected.powerMW = 0; affected.status = 'isolated';
      }
      s.mission = makeMission(s, 'telemetry', '遥测触发预授权紧急处置；先隔离危险设备，再向人类报告。', s.demandMW, 2);
      s.mission.phase = 'emergency_action';
      var gap = round(Math.max(0, s.demandMW - executionState(s).supplyMW));
      var summary = (criticalStation ? '已立即将危险设备模拟出力置零并锁定隔离。' : '已记录电网紧急处置：保持现有安全出力，未擅自宣称已增供。') + ' 当前供能缺口 ' + gap + ' MW。需人类知悉；知悉不会恢复设备或自动执行增供方案。';
      s.mission.execution = execution('emergency', before, s, summary);
      event(s, '预授权紧急处置已执行', summary, 'critical');
      s.alerts = s.alerts.concat(notifications);
      return event(s, '紧急处置后已上报告警', notifications.map(function (a) { return a.title + '：' + a.detail; }).join(' '), 'critical', 'telemetry:' + payload.eventId);
    }
    s.alerts = s.alerts.concat(notifications);
    if (notifications.length && !pendingEmergency(s)) {
      s.mission = makeMission(s, 'telemetry', '监测预警主动触发：' + notifications.map(function (a) { return a.title; }).join('、') + '。请评估降额与供能调整。', s.demandMW, 2);
      preparePlans(s);
      return event(s, '预警已主动上报并生成方案', '无需人工启动任务；当前出力保持不变。' + s.mission.recommendationReason, 'warning', 'telemetry:' + payload.eventId);
    }
    return event(s, notifications.length ? '新增预警已记录，紧急锁定保持' : '正常遥测已更新', pendingEmergency(s) ? '既有紧急事项仍待知悉，设备隔离与紧急执行记录保持。' : '遥测版本更新为 v' + s.revision + '；旧仿真失效。未自动改变设备出力或新建调度任务。', notifications.length ? 'warning' : 'info', 'telemetry:' + payload.eventId);
  }
  function configureThresholds(input, config) {
    keysOnly(config, ['warning', 'critical', 'demandWarningRatio', 'demandCriticalRatio'], '阈值配置');
    ensure(Object.keys(config).length > 0, '阈值配置不能为空。');
    ensure(!criticalLock(input), '发生过紧急告警的网络已锁定规则；知悉不会解除锁定，请重置网络后修改。');
    var merged = Object.assign({}, input.thresholds, config);
    ensure(finite(merged.warning) && finite(merged.critical) && merged.warning >= 0 && merged.critical <= 100 && merged.warning < merged.critical, '设备阈值须满足 0 ≤ 预警 < 危险 ≤ 100。');
    ensure(finite(merged.demandWarningRatio) && finite(merged.demandCriticalRatio) && merged.demandWarningRatio > 1 && merged.demandWarningRatio < merged.demandCriticalRatio, '需求倍率须满足 1 < 预警倍率 < 危险倍率。');
    var s = copy(input); s.thresholds = merged; s.revision += 1;
    s.stations.forEach(function (station) { station.status = statusFor(station, merged); });
    invalidate(s);
    return event(s, '演示阈值已更新', '规则版本 v' + s.revision + '；旧验证与待审批已失效。新告警按后续到达的遥测消息判定。');
  }
  function acknowledgeEmergency(input, note) {
    ensure(pendingEmergency(input), '当前没有待知悉的紧急告警。');
    var s = copy(input);
    s.alerts.forEach(function (a) { if (a.level === 'critical') a.acknowledged = true; });
    return event(s, '人类已知悉紧急处置', '仅标记知悉，不执行方案，不解除设备隔离或规则锁定。' + (note ? ' 说明：' + String(note).trim().slice(0, 2000) : ''), 'warning');
  }

  function getSchema() {
    return {
      version: 'fas-mission-demo/2.0', deviceTypes: copy(DEVICE_TYPES), stationStatus: ['online', 'warning', 'isolated'],
      missionPhases: ['analyzing', 'awaiting_plan', 'awaiting_simulation', 'awaiting_approval', 'blocked', 'executed', 'rejected', 'taken_over', 'emergency_action'],
      telemetry: { eventId: 'required unique nonempty string, max 160', stationId: 'required for metrics; existing station id', metrics: { instability: 'optional finite number 0..100', wallDamage: 'optional finite number 0..100' }, gridDemandMW: 'optional finite number 0..100000' },
      rules: ['Unknown telemetry fields are rejected.', 'At least one metric or gridDemandMW is required.', 'Warning derating is fictional: 65% capacity.', 'Critical isolation and rule locks last until createSystem.', 'Threshold changes apply alert classification to subsequent telemetry.', 'Approval consumes the planned duration energy budget.', 'Task text is recorded; numeric inputs drive the deterministic demo.'],
      sampleState: createSystem(3)
    };
  }
  return Object.freeze({ DEVICE_TYPES: DEVICE_TYPES, createSystem: createSystem, startMission: startMission, advance: advance, selectPlan: selectPlan, simulate: simulate, decide: decide, ingestTelemetry: ingestTelemetry, configureThresholds: configureThresholds, acknowledgeEmergency: acknowledgeEmergency, getSchema: getSchema });
});
