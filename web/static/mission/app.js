(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const num = value => Number(value).toLocaleString('zh-CN', {maximumFractionDigits: 2});
  const phaseNames = {analyzing:'Agent 分析中',awaiting_plan:'等待选择方案',awaiting_simulation:'等待仿真',awaiting_approval:'等待人工审批',blocked:'检查未通过',approved:'人工已批准',rejected:'任务已驳回',taken_over:'人类已接管'};
  const statusNames = {waiting:'待处理',running:'处理中',completed:'已完成',warning:'需关注'};
  const icons = {network:'网',station:'站',plasma:'等',magnet:'磁',thermal:'热',conversion:'能',safety:'安',planner:'策'};
  const terminals = ['approved','rejected','taken_over'];
  const defaults = FAS.createMission('peak');
  let mission = null;
  let pendingScenario = 'peak';
  let currentView = 'mission';
  let runToken = 0;
  let replayIndex = 0;
  let replayTimer = null;
  let toastTimer = null;
  const scenario = () => FAS.SCENARIOS.find(s => s.id === pendingScenario);
  const selected = () => mission?.plans.find(p => p.id === mission.selectedPlanId);
  const busy = () => mission?.phase === 'analyzing';
  const ended = () => mission && terminals.includes(mission.phase);
  const clock = value => new Date(value).toLocaleTimeString('zh-CN', {hour12:false});

  function toast(message) {
    clearTimeout(toastTimer);
    $('toast').textContent = message;
    $('toast').hidden = false;
    toastTimer = setTimeout(() => { $('toast').hidden = true; }, 4300);
  }
  function act(fn, message) {
    try { mission = fn(); render(); if (message) toast(message); }
    catch (err) { toast(err.message || '操作未完成，请重试。'); }
  }
  function stopReplay() {
    if (replayTimer) clearInterval(replayTimer);
    replayTimer = null;
    $('replay-play').textContent = '自动播放';
  }
  function setView(view) {
    stopReplay(); currentView = view;
    document.querySelectorAll('.view').forEach(el => { el.hidden = el.id !== 'view-' + view; });
    document.querySelectorAll('.nav-item').forEach(el => {
      const active = el.dataset.view === view;
      el.classList.toggle('active',active);
      if (active) el.setAttribute('aria-current','page'); else el.removeAttribute('aria-current');
    });
    $('breadcrumb-view').textContent = {mission:'AI Mission',replay:'Decision Replay',guide:'Demo Guide'}[view];
    if (view === 'replay') { replayIndex = Math.max(0,(mission?.events.length || 1)-1); renderReplay(); }
    window.scrollTo({top:0,behavior:'instant'});
  }
  function renderScenarios() {
    $('scenario-options').innerHTML = FAS.SCENARIOS.map(s => `<button class="scenario-chip" data-scenario="${esc(s.id)}" aria-pressed="${s.id===pendingScenario}" title="${esc(s.description)}" ${busy()?'disabled':''}>${esc(s.name)}</button>`).join('');
  }
  function renderMetrics() {
    const s = selected(), demand = mission?.demandMW ?? scenario().demandMW, cap = mission?.faultActive ? 1200 : (pendingScenario==='instability' && !mission ? 1200 : 1520);
    const approval = !mission ? '等待任务' : ({approved:'已批准',rejected:'已驳回',taken_over:'已接管',awaiting_approval:'待审批',blocked:'禁止批准'}[mission.phase] || '尚未提交');
    const items = [
      ['电站可用容量','CAPACITY',num(cap), 'MW',mission?.faultActive?'二号电站降额运行':'三座虚拟电站合计'],
      ['城市任务需求','DEMAND',num(demand),'MW',`${mission?.durationHours ?? scenario().durationHours} 小时评估窗口`],
      ['演示风险指数','RISK',s?num(mission?.simulation?.risk??s.risk):'—',s?'/ 100':'',s?'预设风险模型 · 阈值 70':'选择方案后展示'],
      ['人工审批状态','GOVERNANCE',approval,'',mission?`当前状态版本 v${mission.revision}`:'人类保留最终决策权']
    ];
    $('metrics').innerHTML = items.map((r,i) => `<article class="metric"><div class="metric-label">${r[0]}<span>${r[1]}</span></div><div class="metric-value ${i===3?'text-value':''} ${i===0||approval==='已批准'&&i===3?'metric-accent':''}">${esc(r[2])}<small>${r[3]}</small></div><div class="metric-note">${esc(r[4])}</div></article>`).join('');
  }
  function renderNetwork() {
    const s = selected(), fault = mission?.faultActive || (!mission && pendingScenario==='instability');
    const limits = [600,fault?200:520,400], names = ['曦光一号','极光二号','新星三号'];
    const values = s ? s.stationOutputs.map(x => num(x.powerMW)) : limits.map(x => num(x));
    const demand = mission?.demandMW ?? scenario().demandMW;
    $('network-graphic').innerHTML = `<svg class="network-svg" viewBox="0 0 500 270" role="img" aria-label="三座虚拟电站和储能设施向城市供能的示意图"><defs><pattern id="dots" width="20" height="20" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r=".7" fill="#78955c" opacity=".24"/></pattern></defs><rect width="500" height="270" fill="url(#dots)"/><path class="wire" d="M145 55H210V135H270 M145 135H270 M145 215H210V135"/><path d="M358 208V174" stroke="#91c4b6" stroke-width="1.4" stroke-dasharray="5 4"/>${names.map((name,i)=>`<g transform="translate(10 ${27+i*80})"><rect class="node-bg" width="135" height="56" rx="6" ${i===1&&fault?'style="stroke:#d2a46e"':''}/><circle cx="17" cy="18" r="3" fill="${i===1&&fault?'#efba78':'#c5ed83'}"/><text x="29" y="22" class="node-name">${name}</text><text x="17" y="43" class="node-value">${values[i]} MW ${s?'出力':'上限'}</text></g>`).join('')}<circle class="orbit" cx="358" cy="117" r="73"/><circle class="orbit" cx="358" cy="117" r="60" stroke-dasharray="2 7"/><circle cx="358" cy="117" r="49" fill="#273720" stroke="#7f9b59"/><path d="M338 100V85H348V100M352 100V76H365V100M369 100V88H379V100" fill="none" stroke="#a7c781" stroke-width="2"/><text x="358" y="123" text-anchor="middle" class="city-name">城市负荷</text><text x="358" y="145" text-anchor="middle" class="city-value">${num(demand)} MW</text><g transform="translate(291 208)"><rect width="135" height="43" rx="6" fill="#1d2c28" stroke="#456b5f"/><text x="67" y="18" text-anchor="middle" class="node-name">储能设施</text><text x="67" y="35" text-anchor="middle" style="font-size:11px;fill:#a4cebd">${s?num(s.storageMW)+' MW 支援':'480 MWh 可用'}</text></g></svg>`;
    $('side-station2').textContent = fault ? '受限' : '在线';
  }
  function renderAgents() {
    const list = mission?.agents || defaults.agents.map(a=>({...a,status:'waiting',summary:'等待任务下发。'}));
    $('agent-grid').innerHTML = list.map(a => `<article class="agent-card ${esc(a.status)}"><div class="agent-top"><span class="agent-symbol" aria-hidden="true">${icons[a.id]||'协'}</span><div><div class="agent-name">${esc(a.name)}</div><div class="agent-layer">${esc(a.layer)}</div></div><span class="agent-status">${statusNames[a.status]||esc(a.status)}</span></div><p class="agent-summary">${esc(a.summary)}</p></article>`).join('');
    $('phase-badge').textContent = mission ? phaseNames[mission.phase] : '等待输入';
    const stages = [
      {name:'Agent 分析',done:mission?.step===5,current:busy(),label:''},
      {name:'方案选择',done:!!mission?.selectedPlanId,current:mission?.phase==='awaiting_plan',label:ended()&&!mission.selectedPlanId?'未选择':''},
      {name:'仿真验证',done:!!mission?.simulation?.passed,current:mission?.phase==='awaiting_simulation',label:mission?.simulation&&!mission.simulation.passed?'未通过':ended()&&!mission.simulation?'未验证':''},
      {name:'人工审批',done:!!mission?.decision,current:mission?.phase==='awaiting_approval',label:mission?.decision?{approve:'已批准',reject:'已驳回',takeover:'已接管'}[mission.decision.action]:''},
      {name:'决策记录',done:!!mission?.decision,current:false,label:mission?.decision?'已记录':''}
    ];
    $('phase-track').innerHTML = stages.map(s=>`<div class="phase-step ${s.done?'done':s.current?'current':''}">${s.name}<span>${s.label||(s.done?'✓':s.current?'进行中':'')}</span></div>`).join('');
  }
  function renderPlans() {
    $('fault-btn').disabled = !mission || busy() || mission.faultActive || !mission.plans.length;
    $('fault-btn').textContent = mission?.faultActive ? '异常已触发' : '触发装置异常';
    $('fault-banner').hidden = !mission?.faultActive;
    $('fault-banner').textContent = mission?.revision>1 ? `二号电站容量已降至 200 MW，状态更新为 v${mission.revision}。原方案选择、仿真和审批已失效，请选择替代方案并重新验证。` : '当前为装置异常场景：二号电站上限 200 MW。请比较新边界下的供能能力。';
    if (!mission?.plans.length) { $('plans-container').innerHTML = '<div class="empty-compact">Agent 完成评估后，候选方案将在这里出现。</div>'; return; }
    $('plans-container').innerHTML = `<div class="plan-grid">${mission.plans.map(p=>`<article class="plan-card ${mission.selectedPlanId===p.id?'selected':''}"><div class="plan-heading"><h3>${esc(p.name)}</h3><span class="plan-tag ${p.feasible?'':'bad'}">${p.feasible?'可行':'有约束缺口'}</span></div><p class="plan-desc">${esc(p.description)}</p><div class="plan-power">${num(p.supplyMW)}<small>MW 供能</small></div><div class="plan-stats"><div>储能支援<b>${num(p.storageMW)} MW</b></div><div>演示风险<b>${num(p.risk)} / 100</b></div>${p.stationOutputs.map(s=>`<div>${esc(s.name)}<b>${num(s.powerMW)} MW</b></div>`).join('')}</div><div class="risk-meter" aria-hidden="true"><span style="width:${Math.min(100,Math.max(0,p.risk))}%;${p.feasible?'':'background:var(--orange)'}"></span></div><p class="plan-reason">${esc(p.reason)}</p><button class="button ${mission.selectedPlanId===p.id?'button-primary':'button-quiet'}" data-plan="${esc(p.id)}" aria-pressed="${mission.selectedPlanId===p.id}" ${ended()?'disabled':''}>${mission.selectedPlanId===p.id?'已选中':p.feasible?'选择方案':'查看未通过原因'}</button></article>`).join('')}</div>`;
  }
  function chart(sim) {
    const data = sim.series, max = Math.max(...data.flatMap(p=>[p.demandMW,p.supplyMW]))*1.18;
    const min = Math.min(...data.flatMap(p=>[p.demandMW,p.supplyMW]))*.7;
    const y = v => 145 - (v-min)/(max-min)*115;
    const x = i => 45+i/(data.length-1)*475;
    const path = key => data.map((p,i)=>`${i?'L':'M'}${x(i).toFixed(1)},${y(p[key]).toFixed(1)}`).join(' ');
    return `<div class="chart-wrap"><div class="chart-title">两小时稳态演示样本<span>━ 供给　┄ 需求</span></div><svg viewBox="0 0 550 175" role="img" aria-label="模拟供给 ${num(sim.supplyMW)} MW，需求 ${num(sim.demandMW)} MW，持续两小时"><g fill="none" stroke="#2e4433">${[0,.5,1].map(f=>`<path d="M45 ${30+115*f}H520"/>`).join('')}</g><g fill="#91a393" font-size="11" font-family="inherit">${[0,.5,1].map(f=>`<text x="2" y="${34+115*f}">${Math.round(max-(max-min)*f)}</text>`).join('')}${data.map((p,i)=>`<text x="${x(i)}" y="166" text-anchor="middle">${p.time}h</text>`).join('')}</g><path d="${path('supplyMW')}" fill="none" stroke="#c5ed83" stroke-width="4"/><path d="${path('demandMW')}" fill="none" stroke="#d4c3a7" stroke-width="2" stroke-dasharray="7 6"/>${data.map((p,i)=>`<circle cx="${x(i)}" cy="${y(p.supplyMW)}" r="3.5" fill="#c5ed83"/>`).join('')}</svg></div>`;
  }
  function renderSimulation() {
    $('simulate-btn').disabled = !selected() || busy() || ended();
    $('simulate-btn').textContent = mission?.simulation ? '重新仿真' : '运行仿真';
    const s=mission?.simulation;
    if (!s) { $('simulation-content').innerHTML = `<div class="empty-compact">${selected()?'已选择“'+esc(selected().name)+'”。点击运行仿真，检查方案约束。':'先选择一个候选方案，再查看当前版本的仿真结果。'}</div>`; return; }
    $('simulation-content').innerHTML = `<div class="sim-summary ${s.passed?'':'failed'}"><span class="sim-icon" aria-hidden="true">${s.passed?'✓':'!'}</span><div><strong>${s.passed?'全部演示检查通过':'方案未通过验证'}</strong><p>状态 v${s.revision} · ${esc(selected()?.name)} · ${s.passed?'当前版本检查通过':'请调整选择、驳回或人工接管'}</p></div></div><div class="simulation-stats"><div>供需余量<strong>${s.marginMW>=0?'+':''}${num(s.marginMW)} MW</strong></div><div>储能消耗<strong>${num(s.storageUsedMWh)} / ${num(s.storageAvailableMWh)} MWh</strong></div><div>演示风险<strong>${num(s.risk)} / 100</strong></div></div>${chart(s)}<div class="check-list">${s.checks.map(c=>`<div class="check-item ${c.passed?'':'failed'}"><span class="check-icon" aria-hidden="true">${c.passed?'✓':'!'}</span><div><strong>${esc(c.name)} · ${c.passed?'通过':'未通过'}</strong><p>${esc(c.detail)}</p></div></div>`).join('')}</div>`;
  }
  function renderApproval() {
    const editable=mission&&!busy()&&!ended();
    $('approve-btn').disabled = !editable || mission.phase!=='awaiting_approval' || !mission.simulation?.passed;
    $('reject-btn').disabled = !editable;
    $('takeover-btn').disabled = !editable;
    $('decision-note').disabled = !editable;
    let msg='方案通过当前版本的仿真后，才能批准。';
    if (mission?.phase==='awaiting_approval') msg='当前方案已通过演示检查。请审阅结果并作出最终决策。';
    if (mission?.phase==='blocked') msg='当前方案存在约束缺口，批准操作已被阻止。可以换选方案、驳回任务或人工接管。';
    if (ended()) msg={approved:'方案已由人类批准，仅记录为模拟结果。',rejected:'任务已驳回。候选方案未执行，可创建新任务调整需求。',taken_over:'人类已接管，自动流程停止。'}[mission.phase]+(mission.decision?.note?` 备注：${mission.decision.note}`:'');
    $('approval-status').textContent=msg;
  }
  function renderEvents() {
    const events = mission?.events||[];
    $('event-count').textContent=String(events.length).padStart(2,'0')+' EVENTS';
    $('event-list').innerHTML = events.length ? events.slice().reverse().map(e=>`<div class="event-item ${esc(e.type)}"><div class="event-time">${esc(clock(e.time))}</div><div class="event-title">${esc(e.title)}</div><p class="event-detail">${esc(e.detail)}</p></div>`).join('') : '<div class="empty-state"><span class="empty-symbol" aria-hidden="true">◷</span><p>任务开始后，这里将记录每一个关键事件。</p></div>';
  }
  function render() {
    renderScenarios(); renderMetrics(); renderNetwork(); renderAgents(); renderPlans(); renderSimulation(); renderApproval(); renderEvents();
    $('run-btn').disabled = busy(); $('task-input').disabled=busy();
    $('run-btn').innerHTML = busy()?'Agent 正在协作…':`<span aria-hidden="true">▶</span> ${mission?'开始新任务':'启动 Agent 协作'}`;
    $('run-status').textContent=mission?phaseNames[mission.phase]:'等待任务';
    $('export-btn').disabled=!mission;
    if (currentView==='replay') renderReplay();
  }
  async function runMission() {
    if (busy()) return;
    const text=$('task-input').value.trim();
    if (!text) { toast('请先输入任务描述。'); $('task-input').focus(); return; }
    if (mission && !window.confirm('开始新任务会替换当前记录。需要保留时，请先取消并导出任务记录。继续吗？')) return;
    stopReplay(); $('decision-note').value='';
    const token=++runToken;
    act(()=>FAS.createMission(pendingScenario,text));
    while (mission?.phase==='analyzing' && token===runToken) {
      await new Promise(resolve=>setTimeout(resolve,780));
      if (token!==runToken) return;
      act(()=>FAS.advance(mission));
    }
    if (token===runToken) toast('候选方案已生成，请选择并运行仿真。');
  }
  function renderReplay() {
    const events=mission?.events||[];
    $('replay-empty').hidden=!!events.length; $('replay-body').hidden=!events.length;
    if (!events.length) return;
    replayIndex=Math.min(Math.max(replayIndex,0),events.length-1);
    const e=events[replayIndex], s=e.snapshot;
    $('replay-range').max=events.length-1; $('replay-range').value=replayIndex;
    $('replay-position').textContent=`${replayIndex+1} / ${events.length}`;
    $('replay-prev').disabled=replayIndex===0; $('replay-next').disabled=replayIndex===events.length-1;
    $('replay-title').textContent=e.title; $('replay-detail').textContent=e.detail;
    const p=s.plans.find(x=>x.id===s.selectedPlanId);
    $('replay-state').innerHTML=`<div class="snapshot-metrics"><div class="snapshot-cell"><small>当时状态</small><strong>${esc(phaseNames[s.phase])}</strong></div><div class="snapshot-cell"><small>状态版本</small><strong>v${s.revision}</strong></div><div class="snapshot-cell"><small>方案选择</small><strong>${esc(p?.name||'尚未选择')}</strong></div><div class="snapshot-cell"><small>仿真结果</small><strong>${s.simulation?(s.simulation.passed?'通过':'未通过'):'尚未验证'}</strong></div></div><div class="snapshot-agents">${s.agents.map(a=>`<div class="snapshot-agent"><strong>${esc(a.name)}</strong><span>${esc(statusNames[a.status])}</span><p>${esc(a.summary)}</p></div>`).join('')}</div><p class="footnote">事件发生于 ${esc(clock(e.time))} · 历史只读快照</p>`;
    $('replay-list').innerHTML=events.map((ev,i)=>`<button class="replay-event" data-event="${i}" aria-current="${i===replayIndex}"><small>${String(i+1).padStart(2,'0')} · ${esc(clock(ev.time))}</small>${esc(ev.title)}</button>`).join('');
  }
  document.addEventListener('click', e=>{
    const target=e.target.closest('button'); if (!target || target.disabled) return;
    if (target.dataset.view) setView(target.dataset.view);
    if (target.dataset.scenario) {
      pendingScenario=target.dataset.scenario; $('task-input').value=scenario().task;
      $('char-count').textContent=$('task-input').value.length+'/600';
      renderScenarios(); if (!mission) { renderMetrics(); renderNetwork(); }
      if (mission) toast('新场景已填入输入区；点击“开始新任务”后生效。');
    }
    if (target.dataset.plan) act(()=>FAS.selectPlan(mission,target.dataset.plan),'方案已选择，请运行仿真。');
    if (target.dataset.event!==undefined) { stopReplay(); replayIndex=Number(target.dataset.event); renderReplay(); }
  });
  $('task-input').addEventListener('input',()=>{$('char-count').textContent=$('task-input').value.length+'/600';});
  $('task-input').addEventListener('keydown',e=>{if(e.ctrlKey&&e.key==='Enter'){e.preventDefault();runMission();}});
  $('run-btn').addEventListener('click',runMission);
  $('reset-btn').addEventListener('click',()=>{
    if(mission&&!window.confirm('重置将清除当前任务记录。需要保留时，请先取消并导出记录。继续吗？')) return;
    ++runToken; stopReplay(); mission=null; replayIndex=0; $('decision-note').value=''; $('task-input').value=scenario().task;
    $('char-count').textContent=$('task-input').value.length+'/600';render();toast('已重置，可重新开始。');
  });
  $('simulate-btn').addEventListener('click',()=>act(()=>FAS.simulate(mission),'仿真结果已更新。'));
  $('fault-btn').addEventListener('click',()=>act(()=>{const next=FAS.injectFault(mission);$('decision-note').value='';return next;},'已注入异常：旧仿真和审批已失效。'));
  ['approve','reject','takeover'].forEach(action=>$(action+'-btn').addEventListener('click',()=>act(()=>FAS.decide(mission,action,$('decision-note').value),'人工决策已记录。')));
  $('export-btn').addEventListener('click',()=>{
    if(!mission) return;
    const data={schemaVersion:'fas-mission-demo/1.0',exportedAt:new Date().toISOString(),notice:'预设演示数据，非真实聚变物理或设备控制记录。',mission};
    const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json;charset=utf-8'}));
    const link=document.createElement('a');link.href=url;link.download=mission.id+'.json';document.body.appendChild(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),3000);toast('任务记录已导出为 JSON 文件。');
  });
  $('replay-prev').addEventListener('click',()=>{stopReplay();--replayIndex;renderReplay();});
  $('replay-next').addEventListener('click',()=>{stopReplay();++replayIndex;renderReplay();});
  $('replay-range').addEventListener('input',e=>{stopReplay();replayIndex=Number(e.target.value);renderReplay();});
  $('replay-play').addEventListener('click',()=>{
    if(replayTimer){stopReplay();return;}
    if(replayIndex>=(mission?.events.length||0)-1)replayIndex=0;
    $('replay-play').textContent='暂停回放';renderReplay();
    replayTimer=setInterval(()=>{if(replayIndex>=mission.events.length-1){stopReplay();return;}++replayIndex;renderReplay();},1100);
  });
  $('task-input').value=scenario().task;$('char-count').textContent=$('task-input').value.length+'/600';render();
})();
