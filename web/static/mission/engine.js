(function (root, factory) {
  'use strict';
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.FAS = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  // All capacities, risk scores and trajectories below are fictional demo values.
  // This adapter makes no network requests and is not a fusion physics model.
  var SCENARIOS = Object.freeze([
    Object.freeze({ id: 'peak', name: '晚高峰增供', description: '城市需求升至 1,400 MW，比较增发与储能支援方案。', task: '未来两小时城市用电需求上升至 1400 MW，请提高供能能力，同时保证装置安全。', demandMW: 1400, durationHours: 2 }),
    Object.freeze({ id: 'instability', name: '装置异常响应', description: '二号电站已受限，需要重新安排供能与储能支援。', task: '二号聚变电站出现演示异常，请降低其负荷，并维持未来两小时 1400 MW 的城市供能。', demandMW: 1400, durationHours: 2 }),
    Object.freeze({ id: 'shortage', name: '供能缺口处置', description: '1,800 MW 需求超出当前两小时可持续供能能力。', task: '城市需要连续两小时 1800 MW 供能，请评估可行性，并明确报告无法满足的缺口。', demandMW: 1800, durationHours: 2 })
  ]);
  var STORAGE = Object.freeze({ availableMWh: 480, maxPowerMW: 300 });
  var TERMINAL = ['approved', 'rejected', 'taken_over'];
  var sequence = 0;
  var round = function (v) { return Math.round(v * 100) / 100; };
  var copy = function (v) { return JSON.parse(JSON.stringify(v)); };
  var finite = function (v) { return typeof v === 'number' && Number.isFinite(v); };
  var now = function () { return new Date().toISOString(); };

  function ensure(condition, message) {
    if (!condition) throw new Error(message);
  }
  function snapshot(m) {
    var s = copy(m);
    delete s.events;
    return s;
  }
  function emit(m, title, detail, type) {
    m.events.push({ id: m.id + '-event-' + (m.events.length + 1), time: now(), title: title, detail: detail, type: type || 'info', snapshot: snapshot(m) });
    return m;
  }
  function stationLimits(m) {
    return [
      { id: 'helios', name: '曦光一号', capacityMW: 600 },
      { id: 'aurora', name: '极光二号', capacityMW: m.faultActive ? 200 : 520 },
      { id: 'nova', name: '新星三号', capacityMW: 400 }
    ];
  }
  function allocate(m, target) {
    var stations = stationLimits(m);
    var capacity = stations.reduce(function (sum, s) { return sum + s.capacityMW; }, 0);
    var generation = Math.max(0, Math.min(target, capacity));
    var remaining = generation;
    return stations.map(function (s, i) {
      var power = i === stations.length - 1 ? round(remaining) : round(generation * s.capacityMW / capacity);
      remaining -= power;
      return { id: s.id, name: s.name, powerMW: power, capacityMW: s.capacityMW };
    });
  }
  function assess(m, plan) {
    var limits = stationLimits(m);
    var outputs = Array.isArray(plan.stationOutputs) ? plan.stationOutputs : [];
    var shapeOK = outputs.length === limits.length && outputs.every(function (s, i) {
      return s.id === limits[i].id && finite(s.powerMW) && s.powerMW >= 0;
    });
    var powerOK = shapeOK && outputs.every(function (s, i) { return s.powerMW <= limits[i].capacityMW + 0.001; });
    var generation = shapeOK ? outputs.reduce(function (sum, s) { return sum + s.powerMW; }, 0) : 0;
    var storageValid = finite(plan.storageMW) && plan.storageMW >= 0;
    var storage = storageValid ? plan.storageMW : 0;
    var supply = round(generation + storage);
    var used = round(storage * m.durationHours);
    var load = shapeOK ? Math.max.apply(null, outputs.map(function (s, i) { return s.powerMW / limits[i].capacityMW; })) : 2;
    var risk = Math.min(100, Math.round(12 + load * 37 + (m.faultActive ? 12 : 0) + storage / STORAGE.maxPowerMW * 6));
    var checks = [
      { name: '供需平衡', passed: shapeOK && supply + 0.01 >= m.demandMW, detail: '供给 ' + supply + ' MW / 需求 ' + m.demandMW + ' MW' },
      { name: '电站功率边界', passed: powerOK, detail: m.faultActive ? '二号站上限降至 200 MW；一号 600 MW，三号 400 MW' : '一号 600 MW，二号 520 MW，三号 400 MW' },
      { name: '储能输出功率', passed: storageValid && storage <= STORAGE.maxPowerMW + 0.001, detail: '输出 ' + storage + ' MW / 上限 ' + STORAGE.maxPowerMW + ' MW' },
      { name: '储能持续时长', passed: storageValid && used <= STORAGE.availableMWh + 0.001, detail: m.durationHours + ' 小时使用 ' + used + ' MWh / 可用 ' + STORAGE.availableMWh + ' MWh' },
      { name: '演示风险边界', passed: risk <= 70, detail: '风险指数 ' + risk + ' / 100，演示阈值 70' }
    ];
    return { passed: checks.every(function (c) { return c.passed; }), supplyMW: supply, demandMW: m.demandMW, marginMW: round(supply - m.demandMW), risk: risk, storageUsedMWh: used, storageAvailableMWh: STORAGE.availableMWh, checks: checks };
  }
  function makePlan(m, id, name, description, generationTarget, storageTarget) {
    var plan = { id: id, name: name, description: description, stationOutputs: allocate(m, generationTarget), storageMW: round(storageTarget) };
    var result = assess(m, plan);
    plan.supplyMW = result.supplyMW;
    plan.risk = result.risk;
    plan.feasible = result.passed;
    plan.reason = result.passed ? '满足本次演示的供需、功率、储能和风险约束。' : result.checks.filter(function (c) { return !c.passed; }).map(function (c) { return c.name + '未通过：' + c.detail; }).join('；');
    return plan;
  }
  function makePlans(m) {
    var total = stationLimits(m).reduce(function (sum, s) { return sum + s.capacityMW; }, 0);
    var sustainableStorage = Math.min(STORAGE.maxPowerMW, STORAGE.availableMWh / m.durationHours, m.demandMW);
    var balancedGeneration = Math.min(m.demandMW, total * 0.8);
    return [
      makePlan(m, 'balanced', '均衡协同', '电站按约 80% 容量运行，由储能补足差额。', balancedGeneration, Math.min(sustainableStorage, Math.max(0, m.demandMW - balancedGeneration))),
      makePlan(m, 'generation', '电站增发', '优先由电站承担需求，保留储能备用。', m.demandMW, 0),
      makePlan(m, 'storage', '储能支援', '在两小时能量预算内提高储能输出，降低电站供能压力。', Math.max(0, m.demandMW - sustainableStorage), sustainableStorage)
    ];
  }
  function fingerprint(plan) {
    return JSON.stringify({ id: plan.id, storageMW: plan.storageMW, stationOutputs: plan.stationOutputs });
  }
  function selected(m) {
    return m.plans.find(function (p) { return p.id === m.selectedPlanId; });
  }
  function editable(m) {
    ensure(m && Array.isArray(m.events), '任务数据无效。');
    ensure(m.phase !== 'analyzing', '请等待 Agent 分析完成。');
    ensure(TERMINAL.indexOf(m.phase) === -1, '本次任务已结束，请创建新任务，或触发异常后重新评估。');
  }
  function agent(m, id, status, summary) {
    var item = m.agents.find(function (a) { return a.id === id; });
    item.status = status;
    if (summary) item.summary = summary;
  }
  function createMission(scenarioId, taskText) {
    var scenario = SCENARIOS.find(function (s) { return s.id === scenarioId; });
    ensure(scenario, '未知演示场景。');
    var text = taskText == null ? scenario.task : String(taskText).trim();
    ensure(text.length > 0 && text.length <= 2000, '请输入 1 至 2000 字的任务描述。');
    var m = {
      id: 'FAS-' + Date.now().toString(36).toUpperCase() + '-' + (++sequence),
      scenarioId: scenario.id, taskText: text, phase: 'analyzing', step: 0, revision: 1,
      demandMW: scenario.demandMW, durationHours: scenario.durationHours,
      mode: 'preset-demo',
      agents: [
        { id: 'network', name: '网络 Agent', layer: '网络层', status: 'running', summary: '接收任务并读取所选演示场景。' },
        { id: 'station', name: '电站 Agent', layer: '电站层', status: 'waiting', summary: '等待核对三座电站的可用容量。' },
        { id: 'plasma', name: '等离子体 Agent', layer: '子系统层', status: 'waiting', summary: '等待读取预设装置状态。' },
        { id: 'magnet', name: '磁体 Agent', layer: '子系统层', status: 'waiting', summary: '等待读取预设磁体状态。' },
        { id: 'thermal', name: '热管理 Agent', layer: '子系统层', status: 'waiting', summary: '等待读取预设热管理状态。' },
        { id: 'conversion', name: '能源转换 Agent', layer: '子系统层', status: 'waiting', summary: '等待核对预设转换能力。' },
        { id: 'safety', name: '安全 Agent', layer: '安全校验', status: 'waiting', summary: '等待确定性约束校验。' },
        { id: 'planner', name: '方案协调 Agent', layer: '任务协调', status: 'waiting', summary: '等待汇总候选方案。' }
      ],
      plans: [], selectedPlanId: null, simulation: null, decision: null,
      faultActive: scenario.id === 'instability', events: []
    };
    return emit(m, '任务已接收', '按“' + scenario.name + '”预设场景运行：需求 ' + m.demandMW + ' MW，持续 ' + m.durationHours + ' 小时。输入文本记录为任务说明，不由大模型解析。');
  }
  function advance(input) {
    ensure(input && input.phase === 'analyzing', '当前任务不在分析阶段。');
    var m = copy(input);
    m.step += 1;
    if (m.step === 1) {
      agent(m, 'network', 'completed', '拆分为电站容量核对、子系统诊断、储能预算和安全校验。');
      agent(m, 'station', 'running', '读取三座虚拟电站的容量限制。');
      return emit(m, '网络层完成任务分配', '城市需求 ' + m.demandMW + ' MW；评估窗口 ' + m.durationHours + ' 小时。');
    }
    if (m.step === 2) {
      agent(m, 'station', m.faultActive ? 'warning' : 'completed', m.faultActive ? '二号站功率上限受限至 200 MW；其余两站合计 1000 MW。' : '三座电站合计容量 1520 MW。');
      ['plasma', 'magnet', 'thermal', 'conversion'].forEach(function (id) { agent(m, id, 'running'); });
      return emit(m, '电站层返回能力边界', m.faultActive ? '异常场景已启用二号站降额边界。' : '三座虚拟电站处于预设正常状态。', m.faultActive ? 'warning' : 'info');
    }
    if (m.step === 3) {
      agent(m, 'plasma', m.faultActive ? 'warning' : 'completed', m.faultActive ? '演示异常：二号站稳定性下降，要求降额运行。' : '预设状态稳定。');
      agent(m, 'magnet', 'completed', '预设磁体状态正常，遵守电站功率边界。');
      agent(m, 'thermal', m.faultActive ? 'warning' : 'completed', m.faultActive ? '保持二号站降额，避免继续使用原负荷方案。' : '预设散热能力满足正常场景。');
      agent(m, 'conversion', 'completed', '读取演示供能容量；不执行真实装置计算。');
      agent(m, 'safety', 'running', '检查供需、容量、储能持续时间和演示风险阈值。');
      return emit(m, '子系统诊断已汇总', m.faultActive ? '异常约束已传递至安全检查与方案生成。' : '各子系统返回正常预设结果。', m.faultActive ? 'warning' : 'info');
    }
    if (m.step === 4) {
      var sustainable = stationLimits(m).reduce(function (sum, s) { return sum + s.capacityMW; }, 0) + Math.min(STORAGE.maxPowerMW, STORAGE.availableMWh / m.durationHours);
      agent(m, 'safety', sustainable < m.demandMW ? 'warning' : 'completed', '储能可用 480 MWh，两小时持续输出上限 240 MW；总持续供能上限 ' + sustainable + ' MW。');
      agent(m, 'planner', 'running', '比较均衡协同、电站增发和储能支援三类候选。');
      return emit(m, '安全边界已确定', '供能上限 ' + sustainable + ' MW；需求 ' + m.demandMW + ' MW。风险指数仅用于演示。', sustainable < m.demandMW ? 'warning' : 'info');
    }
    ensure(m.step === 5, '分析步骤无效。');
    m.plans = makePlans(m);
    m.phase = 'awaiting_plan';
    var count = m.plans.filter(function (p) { return p.feasible; }).length;
    agent(m, 'planner', count ? 'completed' : 'warning', '已生成 3 个候选方案，其中 ' + count + ' 个满足演示约束。');
    return emit(m, '候选方案已生成', count ? '请选择方案进行简化仿真。仿真通过后仍需人工批准。' : '当前需求无法全部满足，所有候选均有缺口。请驳回任务或人工接管。', count ? 'success' : 'warning');
  }
  function selectPlan(input, planId) {
    editable(input);
    ensure(input.plans.some(function (p) { return p.id === planId; }), '未找到该候选方案。');
    var m = copy(input);
    m.selectedPlanId = planId;
    m.simulation = null;
    m.decision = null;
    m.phase = 'awaiting_simulation';
    return emit(m, '已选择“' + selected(m).name + '”', '选择变更后需重新仿真，历史仿真不会用于审批。');
  }
  function simulate(input) {
    editable(input);
    ensure(input.selectedPlanId, '请先选择一个方案。');
    var m = copy(input);
    var plan = selected(m);
    ensure(plan, '所选方案不存在。');
    var result = assess(m, plan);
    result.revision = m.revision;
    result.planId = plan.id;
    result.planFingerprint = fingerprint(plan);
    result.series = [0, 0.5, 1, 1.5, 2].map(function (fraction) {
      return { time: fraction / 2 * m.durationHours, demandMW: m.demandMW, supplyMW: result.supplyMW, risk: result.risk };
    });
    m.simulation = result;
    m.phase = result.passed ? 'awaiting_approval' : 'blocked';
    agent(m, 'safety', result.passed ? 'completed' : 'warning', '状态 v' + m.revision + (result.passed ? ' 的全部演示约束检查通过；当前方案可提交人工审批。' : ' 的演示约束检查未通过；当前方案禁止批准。'));
    agent(m, 'planner', result.passed ? 'completed' : 'warning', result.passed ? '“' + plan.name + '”已通过当前版本仿真，等待人工审批。' : '“' + plan.name + '”检查未通过，请换选方案、驳回任务或人工接管。');
    return emit(m, result.passed ? '简化仿真通过' : '简化仿真未通过', result.passed ? '全部演示约束通过，等待人类审批；当前未执行任何方案。' : result.checks.filter(function (c) { return !c.passed; }).map(function (c) { return c.name + '：' + c.detail; }).join('；'), result.passed ? 'success' : 'warning');
  }
  function decide(input, action, note) {
    editable(input);
    ensure(['approve', 'reject', 'takeover'].indexOf(action) !== -1, '未知审批操作。');
    if (action === 'approve') {
      var plan = selected(input);
      ensure(input.phase === 'awaiting_approval' && input.simulation && input.simulation.passed, '方案必须先通过仿真才能批准。');
      ensure(plan && plan.feasible && input.simulation.revision === input.revision && input.simulation.planId === plan.id && input.simulation.planFingerprint === fingerprint(plan), '方案或状态已变化，请重新选择方案并仿真。');
      ensure(assess(input, plan).passed, '当前方案不满足安全约束，不能批准。');
    }
    var m = copy(input);
    m.decision = { action: action, note: String(note || '').trim().slice(0, 2000), time: now() };
    m.phase = { approve: 'approved', reject: 'rejected', takeover: 'taken_over' }[action];
    var titles = { approve: '人工已批准演示方案', reject: '人工已驳回任务', takeover: '人工已接管任务' };
    var detail = { approve: '记录审批结果，仅更新演示状态，不向真实设备发出指令。', reject: '任务结束，未执行候选方案。可创建新任务调整需求。', takeover: '自动流程停止，后续处置交由人类。演示未连接真实控制系统。' }[action];
    agent(m, 'planner', 'completed', titles[action] + '。' + detail);
    return emit(m, titles[action], detail + (m.decision.note ? ' 审批说明：' + m.decision.note : ''), action === 'approve' ? 'success' : 'warning');
  }
  function injectFault(input) {
    ensure(input && input.phase !== 'analyzing' && input.plans.length > 0, '请先完成 Agent 分析，再触发异常。');
    ensure(!input.faultActive, '当前任务已处于异常场景。');
    var m = copy(input);
    m.faultActive = true;
    m.revision += 1;
    m.selectedPlanId = null;
    m.simulation = null;
    m.decision = null;
    m.plans = makePlans(m);
    m.phase = 'awaiting_plan';
    agent(m, 'station', 'warning', '二号站功率上限由 520 MW 降至 200 MW。');
    agent(m, 'plasma', 'warning', '已触发预设稳定性异常，要求二号站降额。');
    agent(m, 'thermal', 'warning', '原负荷方案需重新评估。');
    agent(m, 'safety', 'warning', '状态版本更新，原仿真和审批均已失效。');
    agent(m, 'planner', 'completed', '已按新边界重新生成候选方案，请重新选择并仿真。');
    return emit(m, '异常触发，旧审批失效', '二号站容量降至 200 MW；状态版本更新为 v' + m.revision + '。原选择、仿真和审批全部清空，必须重新验证。', 'warning');
  }

  return Object.freeze({ SCENARIOS: SCENARIOS, STORAGE: STORAGE, createMission: createMission, advance: advance, selectPlan: selectPlan, simulate: simulate, decide: decide, injectFault: injectFault });
});
