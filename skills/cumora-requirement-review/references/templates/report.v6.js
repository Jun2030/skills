const REPORT_V6 = {
  requirementKey: DATA.meta.requirementKey,
  execution: DATA.execution,
  utData: DATA.utData,
  tcData: DATA.tcData
};
const V6_COMPARE_TIPS = {
  baseline: '较基线是指这批需求对比首次跑完的覆盖率。',
  previous: '较上次是指这批需求对比上次跑完的覆盖率。'
};
const V6_COVERAGE_SCOPE_TIP = '仅统计本次需求新增或修改的可执行代码行与分支。';
const V6_STATE_META = {
  COMPLETED: {label: '已完成', tone: 'done', summaryTone: 'done'},
  SKIPPED_BY_USER: {label: '用户选择未执行', tone: 'skipped', summaryTone: 'skipped'},
  PARTIAL: {label: '部分完成', tone: 'partial', summaryTone: 'partial'},
  FAILED: {label: '执行失败', tone: 'failed', summaryTone: 'failed'},
  BLOCKED: {label: '执行阻断', tone: 'blocked', summaryTone: 'blocked'}
};
const V6_TC_STATUS = {
  passed: {label: '通过', tone: 'pass', key: 'passed'},
  failed: {label: '失败', tone: 'fail', key: 'failed'},
  blocked: {label: '阻塞', tone: 'blocked', key: 'blocked'},
  not_run: {label: '未执行', tone: 'unexecuted', key: 'notRun'},
  other: {label: '待确认', tone: 'other', key: 'other'}
};
const tcExplorerStateV6 = {
  status: 'all',
  query: '',
  requirement: 'ALL',
  priority: 'ALL'
};

function scenarioV6(){
  return REPORT_V6.execution || {
    ut: {requested: false, requestSource: 'unknown', status: 'SKIPPED_BY_USER'},
    tc: {requested: false, requestSource: 'unknown', status: 'SKIPPED_BY_USER'}
  };
}
function resolvedComparisonV6(){
  const history = REPORT_V6.utData?.comparison || null;
  if (!history) return {baseline: null, previous: null};
  const currentScope = REPORT_V6.utData?.scopeKey;
  const matchScope = item => item && (!item.scopeKey || item.scopeKey === currentScope) ? item : null;
  return {
    baseline: matchScope(history.baseline),
    previous: matchScope(history.previous)
  };
}
function hasRateV6(value){
  return typeof value === 'number' && Number.isFinite(value);
}
function roundRate1V6(value){
  const num = Number(value);
  if (!Number.isFinite(num)) return null;
  const text = String(Math.abs(num));
  if (text.includes('e')) return Math.round(num * 10) / 10;
  const [whole, fraction = ''] = text.split('.');
  const digits = (fraction + '00').slice(0, 2);
  let scaled = Number(whole) * 10 + Number(digits[0]);
  if (Number(digits[1]) >= 5) scaled += 1;
  const rounded = scaled / 10;
  return num < 0 ? -rounded : rounded;
}
function pctTextV6(value){
  const rounded = roundRate1V6(value);
  return rounded === null ? '—' : `${rounded.toFixed(1)}%`;
}
function rateFromCountsV6(covered, total){
  const numerator = Number(covered);
  const denominator = Number(total);
  if (!Number.isFinite(numerator) || !Number.isFinite(denominator) || denominator <= 0) return null;
  return numerator / denominator * 100;
}
function deltaValueV6(current, base){
  if (!hasRateV6(current) || !hasRateV6(base)) return null;
  return roundRate1V6(Number(current) - Number(base));
}
function deltaTextV6(current, base){
  const value = deltaValueV6(current, base);
  if (value === null) return '';
  return `${value > 0 ? '+' : ''}${value.toFixed(1)}%`;
}
function deltaClassV6(current, base){
  const value = deltaValueV6(current, base);
  if (value === null) return 'flat';
  return value > 0 ? '' : value < 0 ? 'down' : 'flat';
}
function comparisonTipV6(kind){
  const base = V6_COMPARE_TIPS[kind];
  const ref = resolvedComparisonV6()[kind];
  const parts = [ref?.run, ref?.finishedAt].filter(Boolean);
  if (!parts.length) return base;
  return `${base}\n${kind === 'baseline' ? '首次记录' : '上次记录'}：${parts.join(' · ')}`;
}
function deltaBadgeV6(current, base, kind){
  if (!hasRateV6(current) || !hasRateV6(base)) return '';
  const label = kind === 'baseline' ? '较基线' : '较上次';
  return `<span class="v6-delta-badge ${deltaClassV6(current, base)}">${label} ${deltaTextV6(current, base)}${helpIcon(comparisonTipV6(kind))}</span>`;
}
function deltaInlineV6(current, base, kind){
  if (!hasRateV6(current) || !hasRateV6(base)) return '';
  const label = kind === 'baseline' ? '较基线' : '较上次';
  return `<span class="v6-delta-inline ${deltaClassV6(current, base)}">${label} ${deltaTextV6(current, base)}</span>`;
}
function comparisonHistoryMetaV6(metricKey){
  const state = resolvedComparisonV6();
  const items = [];
  if (hasRateV6(state.baseline?.main?.[metricKey])) items.push(`首次跑完 ${pctTextV6(state.baseline.main[metricKey])}`);
  if (hasRateV6(state.previous?.main?.[metricKey])) items.push(`上次跑完 ${pctTextV6(state.previous.main[metricKey])}`);
  return items.length ? `<div class="v6-core-metric-history"><span>${items.join(' · ')}</span></div>` : '';
}
function stateMetaV6(extension){
  const status = extension?.status || (extension?.requested ? 'FAILED' : 'SKIPPED_BY_USER');
  if (
    status === 'SKIPPED_BY_USER'
    && extension?.requestSource === 'config:enabledByDefault=false'
  ) {
    return {label: '配置默认未执行', tone: 'skipped', summaryTone: 'skipped'};
  }
  return V6_STATE_META[status] || {label: '状态待确认', tone: 'failed', summaryTone: 'failed'};
}
function extensionIsCompletedV6(extension){
  return Boolean(extension?.requested && extension.status === 'COMPLETED');
}
function extensionIsSkippedV6(extension){
  return !extension?.requested || extension?.status === 'SKIPPED_BY_USER';
}
function statusPillV6(statusOrTone, label){
  const toneMap = {done: 'done', skipped: 'skipped', partial: 'partial', failed: 'failed', blocked: 'blocked'};
  const tone = toneMap[statusOrTone] || statusOrTone || 'skipped';
  return `<span class="v6-pill ${tone}">${esc(label)}</span>`;
}
function caseMetaV6(status){
  return V6_TC_STATUS[status] || V6_TC_STATUS.other;
}
function tcSummaryV6(tc){
  const summary = {
    total: Array.isArray(tc?.cases) ? tc.cases.length : 0,
    passed: 0,
    failed: 0,
    blocked: 0,
    notRun: 0,
    other: 0,
    byPriority: {}
  };
  ['P0', 'P1', 'P2', 'P3'].forEach(key => {
    summary.byPriority[key] = {total: 0, passed: 0, failed: 0, blocked: 0, notRun: 0, other: 0};
  });
  const cases = Array.isArray(tc?.cases) ? tc.cases : [];
  cases.forEach(item => {
    const meta = caseMetaV6(item.status);
    summary[meta.key] += 1;
    const priority = summary.byPriority[item.priority];
    if (!priority) return;
    priority.total += 1;
    priority[meta.key] += 1;
  });
  summary.rate = summary.total > 0 ? summary.passed / summary.total * 100 : null;
  summary.executed = summary.passed + summary.failed;
  summary.executedRate = summary.executed > 0 ? summary.passed / summary.executed * 100 : null;
  return summary;
}
function utAggregateViewV6(){
  const data = REPORT_V6.utData || {};
  const aggregate = data.aggregate || {};
  const modules = Array.isArray(data.modules) ? data.modules : [];
  const hasModules = modules.length > 0;
  const testsTotal = hasModules ? modules.reduce((sum, module) => sum + Number(module?.tests?.total || 0), 0) : Number(aggregate.testsTotal || 0);
  const testsFailed = hasModules ? modules.reduce((sum, module) => sum + Number(module?.tests?.failed || 0), 0) : Number(aggregate.testsFailed || 0);
  return {
    ...aggregate,
    lineRate: rateFromCountsV6(aggregate.lineCovered, aggregate.lineTotal),
    branchRate: rateFromCountsV6(aggregate.branchCovered, aggregate.branchTotal),
    testsTotal,
    testsFailed,
    testsPassed: Math.max(0, testsTotal - testsFailed)
  };
}
function executionComboV6(scenario){
  const parts = ['审查'];
  if (scenario.ut.requested) parts.push('UT');
  if (scenario.tc.requested) parts.push('TC');
  return parts.join(' / ');
}
function sectionDurationSuffixV6(seconds){
  if (typeof seconds !== 'number' || !Number.isFinite(seconds)) return '';
  return `耗时：${chineseDurationText(seconds)}`;
}
function applySectionDurationsV6(){
  const timings = DATA.timings && typeof DATA.timings === 'object' ? DATA.timings : {};
  [
    ['issues', timings.issuesSeconds],
    ['ut', timings.utSeconds],
    ['tc', timings.tcSeconds]
  ].forEach(([sectionId, seconds]) => {
    const note = document.querySelector(`#${sectionId} .section-heading p`);
    const suffix = sectionDurationSuffixV6(seconds);
    if (!note || !suffix) return;
    if (!note.textContent.includes(suffix)) note.textContent = `${note.textContent}${suffix}`;
  });
}
function enhanceHeaderV6(scenario){
  const generatedTag = `V6 · ${executionComboV6(scenario)}`;
  DATA.meta.reportTag = DATA.meta.reportTag || generatedTag;
  renderHeader();
  const ledger = document.getElementById('metaLedger');
  ledger.classList.add('v6-meta-cols');
  const scopeItem = ledger.querySelector('.scope-meta-item') || ledger.querySelector('.meta-item');
  if (scopeItem) scopeItem.classList.add('scope-meta-item');
  const item = document.createElement('div');
  item.className = 'meta-item execution-combo';
  item.innerHTML = `<span>执行组合</span><b>${esc(executionComboV6(scenario))}</b>`;
  ledger.appendChild(item);
}
function enhanceSummaryV6(scenario){
  const cells = document.querySelectorAll('#summaryBand .summary-cell');
  if (cells.length < 5) return;
  const utCell = cells[3];
  const tcCell = cells[4];
  const renderCell = (cell, label, extension, kind) => {
    const meta = stateMetaV6(extension);
    const tone = meta.summaryTone;
    const completed = extensionIsCompletedV6(extension);
    const skipped = extensionIsSkippedV6(extension);
    cell.className = `summary-cell execution-cell ${completed ? '' : tone === 'failed' ? 'execution-failed' : 'execution-skipped'}`;
    if (completed && kind === 'ut' && REPORT_V6.utData) {
      const aggregate = utAggregateViewV6();
      const modules = REPORT_V6.utData.modules || [];
      if (hasRateV6(aggregate.lineRate)) {
        const branchText = hasRateV6(aggregate.branchRate) ? `变更分支 ${pctTextV6(aggregate.branchRate)} · ` : '变更分支无可统计代码 · ';
        cell.innerHTML = `<div class="summary-label-row"><span class="summary-label">${label}</span><span class="v6-exec-pill ${tone}">${esc(meta.label)}</span></div>
          <div class="summary-value">${pctTextV6(aggregate.lineRate)}<small> · 变更行</small></div>
          <span class="summary-note">${branchText}${modules.length} 个模块执行完成</span>`;
      } else {
        cell.innerHTML = `<div class="summary-label-row"><span class="summary-label">${label}</span><span class="v6-exec-pill ${tone}">${esc(meta.label)}</span></div>
          <div class="summary-value v6-skipped-value">—<small>无可统计代码</small></div>
          <span class="summary-note">本次需求变更中未识别到可统计代码行</span>`;
      }
      return;
    }
    if (completed && kind === 'tc' && REPORT_V6.tcData) {
      const summary = tcSummaryV6(REPORT_V6.tcData);
      if (hasRateV6(summary.rate)) {
        const extra = [
          summary.blocked ? `${summary.blocked} 阻塞` : '',
          summary.notRun ? `${summary.notRun} 未执行` : '',
          summary.other ? `${summary.other} 待确认` : ''
        ].filter(Boolean);
        cell.innerHTML = `<div class="summary-label-row"><span class="summary-label">${label}</span><span class="v6-exec-pill ${tone}">${esc(meta.label)}</span></div>
          <div class="summary-value">${pctTextV6(summary.rate)}<small> · 通过率</small></div>
          <span class="summary-note">${summary.passed} 通过 · ${summary.failed} 失败 · ${summary.blocked} 阻塞 · ${summary.notRun} 未执行 · 已执行通过率 ${summary.executedRate === null ? '-' : pctTextV6(summary.executedRate)}</span>`;
      } else {
        cell.innerHTML = `<div class="summary-label-row"><span class="summary-label">${label}</span><span class="v6-exec-pill ${tone}">${esc(meta.label)}</span></div>
          <div class="summary-value v6-skipped-value">—<small>无可执行用例</small></div>
          <span class="summary-note">阶段四文档未提供可执行用例</span>`;
      }
      return;
    }
    const flag = kind === 'ut' ? '--no-ut' : '--no-tc';
    const scopeText = kind === 'ut' ? '覆盖率数据与图表' : '执行数据与图表';
    const configSkipped = extension?.requestSource === 'config:enabledByDefault=false';
    const commandSkipped = extension?.requestSource?.startsWith('command:');
    const commandFlag = commandSkipped
      ? extension.requestSource.slice('command:'.length)
      : flag;
    const configKey = `${kind === 'ut' ? 'execution.ut' : 'execution.tc'}.enabledByDefault=false`;
    const note = skipped
      ? (configSkipped
        ? `配置默认未执行（${configKey}），不生成${scopeText}`
        : commandSkipped
        ? `已通过 ${commandFlag} 跳过，不生成${scopeText}`
        : `本次未请求执行，不生成${scopeText}`)
      : (extension?.message || (extension?.status === 'PARTIAL' && extension?.progress ? `已完成 ${extension.progress.completed}/${extension.progress.total}，未形成完整指标` : '本次已请求执行，但执行未正常完成'));
    const valueText = skipped ? '未生成' : '未形成指标';
    cell.innerHTML = `<div class="summary-label-row"><span class="summary-label">${label}</span><span class="v6-exec-pill ${tone}">${esc(meta.label)}</span></div>
      <div class="summary-value v6-skipped-value">—<small>${esc(valueText)}</small></div>
      <span class="summary-note">${esc(note)}</span>`;
  };
  renderCell(utCell, 'UT覆盖率', scenario.ut, 'ut');
  renderCell(tcCell, 'TC通过率', scenario.tc, 'tc');
}
function renderExecutionChartsV6(scenario){
  const host = document.getElementById('executionCharts');
  const utPanel = document.getElementById('utChartPanel');
  const tcPanel = document.getElementById('tcChartPanel');
  const tcSummary = tcSummaryV6(REPORT_V6.tcData);
  const showUt = extensionIsCompletedV6(scenario.ut) && Boolean(REPORT_V6.utData);
  const showTc = extensionIsCompletedV6(scenario.tc) && Boolean(REPORT_V6.tcData) && tcSummary.total > 0;
  utPanel.hidden = !showUt;
  tcPanel.hidden = !showTc;
  const count = Number(showUt) + Number(showTc);
  host.hidden = count === 0;
  host.classList.toggle('single', count === 1);
  if (showUt) renderUTChartV6();
  if (showTc) renderTCChartV6();
}
function renderUTChartV6(){
  const host = document.getElementById('utChartBody');
  if (!host) return;
  const aggregate = utAggregateViewV6();
  const comparison = resolvedComparisonV6();
  const metrics = [
    {
      key: 'lineRate',
      label: '变更行覆盖率',
      current: aggregate.lineRate,
      covered: aggregate.lineCovered,
      total: aggregate.lineTotal,
      unit: '变更行',
      baseline: comparison.baseline?.main?.lineRate,
      previous: comparison.previous?.main?.lineRate,
      cls: ''
    },
    {
      key: 'branchRate',
      label: '变更分支覆盖率',
      current: aggregate.branchRate,
      covered: aggregate.branchCovered,
      total: aggregate.branchTotal,
      unit: '变更分支',
      baseline: comparison.baseline?.main?.branchRate,
      previous: comparison.previous?.main?.branchRate,
      cls: 'branch'
    }
  ];
  host.innerHTML = metrics.map(item => {
    const current = item.current;
    const tipLines = [hasRateV6(current) ? `${item.label} ${pctTextV6(current)}` : `${item.label}：无可统计${item.unit}`];
    if (hasRateV6(current) && hasRateV6(item.baseline)) tipLines.push(`首次跑完 ${pctTextV6(item.baseline)} · 较基线 ${deltaTextV6(current, item.baseline)}`);
    if (hasRateV6(current) && hasRateV6(item.previous)) tipLines.push(`上次跑完 ${pctTextV6(item.previous)} · 较上次 ${deltaTextV6(current, item.previous)}`);
    tipLines.push(`${Number(item.covered || 0)} / ${Number(item.total || 0)} ${item.unit}被覆盖`);
    const tip = tipLines.join('\n');
    const markers = [
      hasRateV6(current) && hasRateV6(item.baseline) ? `<span class="v6-cov-marker baseline" style="left:${Math.min(100, Math.max(0, item.baseline))}%"></span>` : '',
      hasRateV6(current) && hasRateV6(item.previous) ? `<span class="v6-cov-marker previous" style="left:${Math.min(100, Math.max(0, item.previous))}%"></span>` : ''
    ].join('');
    return `<div class="v6-cov-row ${item.cls}" tabindex="0" data-tip="${esc(tip)}" aria-label="${esc(tip)}">
      <div class="v6-cov-label"><b>${esc(item.label)}</b><span>核心指标 · 需求变更 ${helpIcon(V6_COVERAGE_SCOPE_TIP)}</span></div>
      <div class="v6-cov-track-wrap">
        <div class="v6-cov-track"><i class="v6-cov-fill" style="width:${hasRateV6(current) ? current : 0}%"></i>${markers}</div>
        <div class="v6-cov-caption">${hasRateV6(current) ? `${item.covered} / ${item.total} ${esc(item.unit)}被覆盖` : `无可统计${esc(item.unit)}`}</div>
      </div>
      <div class="v6-cov-value">${hasRateV6(current) ? pctTextV6(current) : '—'}</div>
    </div>`;
  }).join('');
  const legend = document.getElementById('utChartLegend');
  if (legend) {
    const items = ['<span class="v6-chart-legend-item"><i></i>当前</span>'];
    if (hasRateV6(comparison.baseline?.main?.lineRate)) items.push('<span class="v6-chart-legend-item baseline"><i></i>首次跑完</span>');
    if (hasRateV6(comparison.previous?.main?.lineRate)) items.push('<span class="v6-chart-legend-item previous"><i></i>上次跑完</span>');
    legend.innerHTML = items.join('');
  }
  const note = document.getElementById('utChartNote');
  if (note) note.textContent = `${(REPORT_V6.utData.modules || []).length} 个模块 · 需求变更口径`;
}
function renderTCChartV6(){
  const host = document.getElementById('tcChartBody');
  if (!host) return;
  const summary = tcSummaryV6(REPORT_V6.tcData);
  if (!hasRateV6(summary.rate)) {
    host.innerHTML = '';
    return;
  }
  const rate = summary.rate;
  const radius = 48;
  const circumference = 2 * Math.PI * radius;
  const colors = {P0: '#963848', P1: '#b85c36', P2: '#9a7626', P3: '#607d78'};
  const statusOrder = ['passed', 'failed', 'blocked', 'notRun'];
  let offsetLength = 0;
  const segments = statusOrder.map(key => {
    const count = summary[key] || 0;
    if (!count) return '';
    const meta = key === 'notRun' ? V6_TC_STATUS.not_run : V6_TC_STATUS[key];
    const length = circumference * count / summary.total;
    const priorityText = ['P0', 'P1', 'P2', 'P3'].map(req => `${req} ${summary.byPriority[req][key]}`).join(' · ');
    const tip = `${meta.label} · ${count} 条\n占全部用例 ${pctTextV6(count / summary.total * 100)}\n${priorityText}`;
    const segment = `<circle class="v6-donut-seg ${meta.tone}" cx="62" cy="62" r="${radius}" tabindex="0" data-tip="${esc(tip)}" aria-label="${esc(tip)}" stroke-dasharray="${length.toFixed(2)} ${(circumference - length).toFixed(2)}" stroke-dashoffset="${(-offsetLength).toFixed(2)}"></circle>`;
    offsetLength += length;
    return segment;
  }).join('');
  const visibleStatuses = ['passed', 'failed', 'blocked', 'notRun'].filter((key, index) =>
    index < 2 || (summary[key] || 0) > 0
  );
  host.innerHTML = `
    <div class="v6-donut-wrap">
      <svg class="v6-donut" viewBox="0 0 124 124" aria-label="TC 通过率 ${pctTextV6(rate)}">
        <circle class="v6-donut-track" cx="62" cy="62" r="${radius}"></circle>
        ${segments}
      </svg>
      <div class="v6-donut-center"><b>${pctTextV6(rate)}</b><span>TC通过率</span></div>
    </div>
    <div class="v6-tc-breakdown">
      <div class="v6-tc-status-row">
        ${visibleStatuses.map(key => {
          const meta = key === 'notRun' ? V6_TC_STATUS.not_run : V6_TC_STATUS[key];
          const count = summary[key] || 0;
          const priorityText = ['P0', 'P1', 'P2', 'P3'].map(req => `${req} ${summary.byPriority[req][key]}`).join(' · ');
          const tip = `${meta.label} · ${count} 条\n占全部用例 ${summary.total ? pctTextV6(count / summary.total * 100) : '0.0%'}\n${priorityText}`;
          return `<div class="v6-tc-status ${meta.tone === 'unexecuted' ? 'unexecuted' : meta.tone}" tabindex="0" data-tip="${esc(tip)}" aria-label="${esc(tip)}"><span>${esc(meta.label)}</span><b>${count}</b></div>`;
        }).join('')}
      </div>
      <div class="v6-priority-grid">
        ${['P0','P1','P2','P3'].map(key => {
          const item = summary.byPriority[key];
          const parts = [`${item.passed} 通过`, `${item.failed} 失败`];
          if (item.blocked) parts.push(`${item.blocked} 阻塞`);
          if (item.notRun) parts.push(`${item.notRun} 未执行`);
          if (item.other) parts.push(`${item.other} 待确认`);
          const tip = `${key} · ${item.total} 条\n${parts.join(' · ')}`;
          const problemParts = [
            item.failed ? `${item.failed} 失败` : '',
            item.blocked ? `${item.blocked} 阻塞` : '',
            item.notRun ? `${item.notRun} 未执行` : '',
            item.other ? `${item.other} 待确认` : ''
          ].filter(Boolean);
          return `<div class="v6-priority-item" tabindex="0" data-tip="${esc(tip)}" aria-label="${esc(tip)}">
            <span class="pri-label"><i style="background:${colors[key]}"></i>${key}</span>
            <b>${item.passed}/${item.total}</b>
            <small>${item.total === 0 ? '暂无用例' : problemParts.length ? problemParts.join(' · ') : '全部通过'}</small>
          </div>`;
        }).join('')}
      </div>
    </div>`;
  const legend = document.getElementById('tcChartLegend');
  if (legend) {
    legend.innerHTML = ['passed', 'failed', 'blocked', 'notRun'].filter((key, index) =>
      index < 2 || (summary[key] || 0) > 0
    ).map(key => {
      const meta = key === 'notRun' ? V6_TC_STATUS.not_run : V6_TC_STATUS[key];
      const cls = key === 'passed' ? '' : ` ${meta.tone}`;
      return `<span class="v6-chart-legend-item${cls}"><i></i>${esc(meta.label)}</span>`;
    }).join('');
  }
  const note = document.getElementById('tcChartNote');
  if (note) {
    const execText = summary.executedRate === null ? '-' : pctTextV6(summary.executedRate);
    note.textContent = `TC通过率 ${pctTextV6(summary.rate)}（${summary.passed}/${summary.total}）· 已执行通过率 ${execText}（${summary.passed}/${summary.executed}）· 通过 ${summary.passed} · 失败 ${summary.failed} · 阻塞 ${summary.blocked} · 未执行 ${summary.notRun}`;
  }
}
function renderExtensionStatePanelV6(kind, extension){
  const isUt = kind === 'ut';
  const skipped = extensionIsSkippedV6(extension);
  const meta = stateMetaV6(extension);
  const configSkipped = extension?.requestSource === 'config:enabledByDefault=false';
  const flag = configSkipped
    ? `${isUt ? 'execution.ut' : 'execution.tc'}.enabledByDefault=false`
    : extension?.requestSource?.startsWith('command:')
    ? extension.requestSource.slice('command:'.length)
    : (isUt ? '--no-ut' : '--no-tc');
  const rawState = [
    `requested=${Boolean(extension?.requested)}`,
    `source=${extension?.requestSource || 'unknown'}`,
    `status=${extension?.status || 'unknown'}`,
    skipped ? (configSkipped ? 'reason=config_opt_out' : 'reason=user_opt_out') : ''
  ].filter(Boolean).join(' · ');
  const title = skipped
    ? (isUt ? '未执行 UT 覆盖率' : '未执行 TC 真实执行')
    : (isUt ? 'UT 覆盖率未完成' : 'TC 真实执行未完成');
  const progressText = extension?.progress
    ? `已完成 ${Number(extension.progress.completed || 0)} / ${Number(extension.progress.total || 0)}`
    : '';
  const fallbackMessage = extension?.status === 'BLOCKED'
    ? '执行前置未满足，未进入执行。'
    : extension?.status === 'PARTIAL'
      ? (progressText ? `${progressText}，本次执行未完整结束。` : '本次执行仅完成部分步骤，未形成完整指标。')
      : '本次已请求执行，但执行过程异常结束；不展示未经验证的指标。';
  const message = skipped
    ? (configSkipped
      ? (isUt
        ? '本次运行配置将 execution.ut.enabledByDefault 设为 false，未请求执行。不生成空图表，也不把覆盖率写成 0%。'
        : '本次运行配置将 execution.tc.enabledByDefault 设为 false，未请求执行。不启动浏览器链路，也不生成执行数据与图表。')
      : (isUt
        ? `本次触发通过 ${flag} 显式关闭 UT 扩展，状态为“用户选择未执行”。不生成空图表，也不把覆盖率写成 0%。`
        : `本次触发通过 ${flag} 显式关闭 TC 扩展，状态为“用户选择未执行”。不启动浏览器链路，也不生成执行数据与图表。`))
    : (extension?.message || fallbackMessage);
  const facts = skipped
    ? (configSkipped
      ? [`请求来源：配置 ${flag}`, isUt ? '覆盖率指标：不生成' : '浏览器执行：不启动']
      : (isUt
        ? ['关闭参数：' + flag, '覆盖率指标：不生成']
        : ['关闭参数：' + flag, '浏览器执行：不启动']))
    : [
      `触发方式：${extension?.requestSource?.startsWith('command:') ? `命令参数 ${flag}` : '默认执行'}`,
      '执行结果：未形成完整指标',
      progressText,
      extension?.evidence?.summary ? `已保留证据：${extension.evidence.summary}` : '',
      extension?.evidence?.evidencePath ? `证据目录：${extension.evidence.evidencePath}` : ''
    ].filter(Boolean);
  const rules = skipped
    ? (isUt
      ? ['不扫描仓库覆盖率工具，不编译或执行单元测试', '不采集变更行覆盖率、变更分支覆盖率与执行记录', '四角色审查与已请求的 TC 真实执行继续运行']
      : ['不执行阶段四“执行准入”校验与计划编译', '不发现 API 能力、不创建测试数据、不启动 ego-browser', '阶段四文档仍在审查范围内；若 UT 已请求，覆盖率继续执行'])
    : ['保留已产生的执行记录、日志与错误摘要', '不为未完整执行的结果生成覆盖率或通过率结论', '其他已请求扩展与四角色审查继续运行'];
  return `
    <div class="v6-skip-panel ${skipped ? '' : 'v6-error-panel'}">
      <div class="v6-skip-main">
        <div class="v6-skip-icon">${skipped ? '∅' : '!'}</div>
        <div>
          <div class="v6-skip-title-row"><h3>${title}</h3>${statusPillV6(meta.tone, meta.label)}</div>
          <p>${esc(message)}</p>
          <div class="v6-skip-facts" title="${esc(rawState)}">
            ${facts.map(item => `<span class="v6-request-fact">${esc(item)}</span>`).join('')}
          </div>
        </div>
      </div>
      <div class="v6-skip-rules">
        <h4>${skipped ? '本次不执行的步骤' : '本次执行保留与限制'}</h4>
        <ul>${rules.map(item => `<li>${esc(item)}</li>`).join('')}</ul>
      </div>
    </div>`;
}

const V6_UT_FAILURE_CATEGORY_LABELS = {
  MISSING_TOOL: '测试命令缺失',
  MISSING_DEPENDENCY: '测试依赖未就绪',
  COMPILE_FAILED: '编译或依赖符号失败',
  TIMED_OUT: '执行超时',
  COMMAND_FAILED: '命令异常退出',
  COVERAGE_REPORT_MISSING: '覆盖率报告未生成',
  COVERAGE_REPORT_INVALID: '覆盖率报告不完整'
};
function parseDurationSecondsV6(value){
  const match = String(value || '').trim().match(/^(?:(\d+):)?(\d{1,2}):(\d{2})$/);
  if (!match) return null;
  const hours = Number(match[1] || 0);
  const minutes = Number(match[2]);
  const seconds = Number(match[3]);
  if (minutes >= 60 || seconds >= 60) return null;
  return hours * 3600 + minutes * 60 + seconds;
}
function durationTextFromSecondsV6(total){
  const value = Math.max(0, Math.round(total));
  const pad = n => String(n).padStart(2, '0');
  if (value >= 3600) return `${pad(Math.floor(value / 3600))}:${pad(Math.floor((value % 3600) / 60))}:${pad(value % 60)}`;
  return `${pad(Math.floor(value / 60))}:${pad(value % 60)}`;
}
function renderModuleOutcomesTableV6(extension){
  const outcomes = (Array.isArray(extension?.moduleOutcomes) ? extension.moduleOutcomes : [])
    .filter(item => item && typeof item === 'object');
  if (!outcomes.length) return '';
  const completed = outcomes.filter(item => item.status === 'COMPLETED').length;
  let testsTotalSum = 0;
  let testsFailedSum = 0;
  let durationSum = 0;
  let durationOk = true;
  let hasTests = false;
  outcomes.forEach(item => {
    const tests = item.tests && typeof item.tests === 'object' ? item.tests : null;
    if (!tests) return;
    hasTests = true;
    testsTotalSum += Number(tests.total || 0);
    testsFailedSum += Number(tests.failed || 0);
    const seconds = parseDurationSecondsV6(tests.duration);
    if (seconds === null) durationOk = false;
    else durationSum += seconds;
  });
  const durationText = hasTests && durationOk ? durationTextFromSecondsV6(durationSum) : '—';
  const failureNotes = [];
  const unfinishedNotes = [];
  const rows = outcomes.map(item => {
    const status = String(item.status || '');
    const category = String(item.category || '');
    const isCompleted = status === 'COMPLETED';
    const statusLabel = isCompleted ? '已完成' : (V6_UT_FAILURE_CATEGORY_LABELS[category] || category || '失败');
    const toneClass = isCompleted ? 'pass' : 'fail';
    const sublabel = String(item.sublabel || '').trim();
    const record = String(item.record || '').trim();
    const evidencePath = String(item.evidencePath || '').trim();
    const recordMain = record || evidencePath || '';
    const recordSub = record && evidencePath ? evidencePath : '';
    const changed = item.changed && typeof item.changed === 'object' ? item.changed : null;
    const changedLineRate = changed ? rateFromCountsV6(changed.lineCovered, changed.lineTotal) : null;
    const changedBranchRate = changed ? rateFromCountsV6(changed.branchCovered, changed.branchTotal) : null;
    const changedLineCell = changed
      ? `<b>${hasRateV6(changedLineRate) ? pctTextV6(changedLineRate) : '—'}</b> <span class="v6-baseline-cell">${Number(changed.lineCovered || 0)}/${Number(changed.lineTotal || 0)}</span>`
      : '—';
    const changedBranchCell = changed
      ? `<b>${hasRateV6(changedBranchRate) ? pctTextV6(changedBranchRate) : '—'}</b> <span class="v6-baseline-cell">${Number(changed.branchCovered || 0)}/${Number(changed.branchTotal || 0)}</span>`
      : '—';
    const tests = item.tests && typeof item.tests === 'object' ? item.tests : null;
    const actual = item.actual && typeof item.actual === 'object' ? item.actual : null;
    const refActual = item.referenceActual && typeof item.referenceActual === 'object' ? item.referenceActual : null;
    const coverageSource = actual || refActual;
    const refMark = !actual && refActual ? ' *' : '';
    const lineRate = coverageSource ? rateFromCountsV6(coverageSource.lineCovered, coverageSource.lineTotal) : null;
    const branchRate = coverageSource ? rateFromCountsV6(coverageSource.branchCovered, coverageSource.branchTotal) : null;
    const lineCell = coverageSource
      ? `<b>${hasRateV6(lineRate) ? pctTextV6(lineRate) : '—'}${refMark}</b> <span class="v6-baseline-cell">${Number(coverageSource.lineCovered || 0)}/${Number(coverageSource.lineTotal || 0)}</span>`
      : '—';
    const branchCell = coverageSource
      ? `<b>${hasRateV6(branchRate) ? pctTextV6(branchRate) : '—'}${refMark}</b> <span class="v6-baseline-cell">${Number(coverageSource.branchCovered || 0)}/${Number(coverageSource.branchTotal || 0)}</span>`
      : '—';
    const testsTotal = tests ? Number(tests.total || 0) : null;
    const testsFailed = tests ? Number(tests.failed || 0) : null;
    const testsPassed = tests ? Math.max(0, testsTotal - testsFailed) : null;
    const note = String(item.failures || '').trim();
    if (note) failureNotes.push(note);
    else if (tests && testsFailed > 0) failureNotes.push(`${testsFailed} 项失败`);
    if (!isCompleted) {
      const message = String(item.message || '').replace(/\s+/g, ' ').trim();
      unfinishedNotes.push(`${item.name || '—'}（${statusLabel}）${message ? `：${message}` : ''}`);
    }
    return `<tr>
      <td><b>${esc(item.name || '—')}</b>${sublabel ? `<span class="v6-case-note">${esc(sublabel)}</span>` : ''}</td>
      <td>${recordMain ? `<span class="v6-proof-record">${esc(recordMain)}</span>` : '—'}${recordSub ? `<span class="v6-case-note">${esc(recordSub)}</span>` : ''}</td>
      <td class="v6-module-coverage-cell">${changedLineCell}</td>
      <td class="v6-module-coverage-cell">${changedBranchCell}</td>
      <td class="v6-module-coverage-cell">${lineCell}</td>
      <td class="v6-module-coverage-cell">${branchCell}</td>
      <td>${tests ? testsTotal.toLocaleString() : '—'}</td>
      <td>${tests ? `${testsPassed.toLocaleString()} / <b style="${testsFailed ? 'color:var(--p0)' : ''}">${testsFailed}</b>` : '—'}</td>
      <td>${tests ? esc(tests.duration || '—') : '—'}</td>
      <td><span class="tc-status ${toneClass}"><i></i>${esc(statusLabel)}</span></td>
    </tr>`;
  }).join('');
  const hasReferenceOnly = outcomes.some(item => !item.actual && item.referenceActual && typeof item.referenceActual === 'object');
  const failureNote = testsFailedSum > 0
    ? `<div class="v6-failure-note"><b>单测失败 ${testsFailedSum} 项</b>${failureNotes.length ? `：${esc(failureNotes.join('；'))}` : ''}。</div>`
    : '';
  const unfinishedNote = unfinishedNotes.length
    ? `<div class="v6-failure-note"><b>未完成模块 ${unfinishedNotes.length} 个</b>：${esc(unfinishedNotes.join('；'))}。</div>`
    : '';
  const referenceNote = hasReferenceOnly
    ? '<p class="v6-case-note" style="margin:8px 0 0">* 带 * 的覆盖率来自失败现场参考重跑（隔离快照临时开启 coverage.reportOnFailure=true），不计入主口径指标，不生成基线/上次对比。</p>'
    : '';
  return `<section class="v6-scope-proof" style="margin-top:14px">
    <div class="v6-scope-proof-head">
      <div><h3>执行范围与结果</h3><p>受影响模块的执行记录、单测结果、需求变更覆盖率与整模块覆盖率。本次未形成完整主口径指标，以下为已完成模块的实际结果与未完成模块的原因，不生成核心指标卡与覆盖率图表。</p></div>
      <span class="v6-pill ${completed === outcomes.length ? 'done' : 'partial'}">${completed} / ${outcomes.length} 个模块执行完成</span>
    </div>
    <div class="v6-proof-summary">
      <div class="v6-proof-stat"><span>模块数</span><b>${outcomes.length}<small>个</small></b></div>
      <div class="v6-proof-stat"><span>单测数</span><b>${testsTotalSum.toLocaleString()}<small>项</small></b></div>
      <div class="v6-proof-stat"><span>失败数</span><b>${testsFailedSum}<small>项</small></b></div>
      <div class="v6-proof-stat"><span>总耗时</span><b>${esc(durationText)}</b></div>
    </div>
    <div class="table-scroll">
      <table class="data-table v6-execution-table">
        <thead><tr><th>模块 / 仓库</th><th>执行记录</th><th>变更行 · 覆盖率</th><th>变更分支 · 覆盖率</th><th>整模块 · 行覆盖率</th><th>整模块 · 分支覆盖率</th><th>单测</th><th>通过 / 失败</th><th>耗时</th><th>状态${helpIcon('执行状态表示测试命令是否完成；单测结果看“通过 / 失败”列。')}</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
    ${failureNote}
    ${unfinishedNote}
    ${referenceNote}
  </section>`;
}
function moduleStatusMetaV6(module){
  const meta = V6_STATE_META[module.status] || {label: '状态待确认', tone: 'failed'};
  const toneClass = meta.tone === 'done' ? 'pass' : meta.tone === 'failed' ? 'fail' : meta.tone;
  return {label: meta.label, toneClass};
}
function renderUTV6(scenario){
  const root = document.getElementById('utContent');
  const data = REPORT_V6.utData;
  if (!extensionIsCompletedV6(scenario.ut) || !data){
    root.innerHTML = renderExtensionStatePanelV6('ut', scenario.ut) + renderModuleOutcomesTableV6(scenario.ut);
    return;
  }
  const agg = utAggregateViewV6();
  const modules = Array.isArray(data.modules) ? data.modules : [];
  const comparison = resolvedComparisonV6();
  const failedModules = modules.filter(module => Number(module?.tests?.failed || 0) > 0);
  const completedModules = modules.filter(module => module.status === 'COMPLETED').length;
  const moduleRows = modules.map(module => {
    const baselineModule = comparison.baseline?.modules?.[module.name];
    const previousModule = comparison.previous?.modules?.[module.name];
    const changedLineRate = rateFromCountsV6(module.changed?.lineCovered, module.changed?.lineTotal);
    const changedBranchRate = rateFromCountsV6(module.changed?.branchCovered, module.changed?.branchTotal);
    const lineRate = rateFromCountsV6(module.actual?.lineCovered, module.actual?.lineTotal);
    const branchRate = rateFromCountsV6(module.actual?.branchCovered, module.actual?.branchTotal);
    const lineDeltas = [
      deltaInlineV6(lineRate, baselineModule?.actualLineRate, 'baseline'),
      deltaInlineV6(lineRate, previousModule?.actualLineRate, 'previous')
    ].filter(Boolean);
    const branchDeltas = [
      deltaInlineV6(branchRate, baselineModule?.actualBranchRate, 'baseline'),
      deltaInlineV6(branchRate, previousModule?.actualBranchRate, 'previous')
    ].filter(Boolean);
    const testsTotal = Number(module.tests?.total || 0);
    const testsFailed = Number(module.tests?.failed || 0);
    const testsPassed = Math.max(0, testsTotal - testsFailed);
    const moduleStatus = moduleStatusMetaV6(module);
    return `<tr>
      <td><b>${esc(module.name)}</b><span class="v6-case-note">${esc(module.sublabel)}</span></td>
      <td><span class="v6-proof-record">${esc(module.record)}</span><span class="v6-case-note">${esc(module.evidencePath)}</span></td>
      <td class="v6-module-coverage-cell"><b>${hasRateV6(changedLineRate) ? pctTextV6(changedLineRate) : '—'}</b> <span class="v6-baseline-cell">${Number(module.changed?.lineCovered || 0)}/${Number(module.changed?.lineTotal || 0)}</span></td>
      <td class="v6-module-coverage-cell"><b>${hasRateV6(changedBranchRate) ? pctTextV6(changedBranchRate) : '—'}</b> <span class="v6-baseline-cell">${Number(module.changed?.branchCovered || 0)}/${Number(module.changed?.branchTotal || 0)}</span></td>
      <td class="v6-module-coverage-cell"><b>${hasRateV6(lineRate) ? pctTextV6(lineRate) : '—'}</b> <span class="v6-baseline-cell">${Number(module.actual?.lineCovered || 0)}/${Number(module.actual?.lineTotal || 0)}</span>${lineDeltas.length ? `<br>${lineDeltas.join(' · ')}` : ''}</td>
      <td class="v6-module-coverage-cell"><b>${hasRateV6(branchRate) ? pctTextV6(branchRate) : '—'}</b> <span class="v6-baseline-cell">${Number(module.actual?.branchCovered || 0)}/${Number(module.actual?.branchTotal || 0)}</span>${branchDeltas.length ? `<br>${branchDeltas.join(' · ')}` : ''}</td>
      <td>${testsTotal.toLocaleString()}</td>
      <td>${testsPassed.toLocaleString()} / <b style="${testsFailed ? 'color:var(--p0)' : ''}">${testsFailed}</b></td>
      <td>${esc(module.tests?.duration || '—')}</td>
      <td><span class="tc-status ${moduleStatus.toneClass}"><i></i>${esc(moduleStatus.label)}</span></td>
    </tr>`;
  }).join('');
  const coreCard = (params) => {
    const current = params.rate;
    const available = hasRateV6(current);
    return `<article class="v6-core-metric-card ${params.branch ? 'branch' : ''}">
      <div class="v6-core-metric-top">
        <div class="v6-core-metric-label">${params.label}<small>核心指标 · 需求变更 ${helpIcon(V6_COVERAGE_SCOPE_TIP)}</small></div>
        ${statusPillV6(available ? 'done' : 'skipped', available ? '已采集' : `无可统计${params.unit}`)}
      </div>
      <div class="v6-core-metric-value-row">
        <div class="v6-core-metric-value">${available ? pctTextV6(current) : '—'}</div>
        ${available ? deltaBadgeV6(current, params.baseline, 'baseline') : ''}
        ${available ? deltaBadgeV6(current, params.previous, 'previous') : ''}
      </div>
      ${available ? comparisonHistoryMetaV6(params.metricKey) : ''}
      <div class="v6-core-metric-track"><i style="width:${available ? current : 0}%"></i></div>
      <div class="v6-core-metric-fraction">${available ? `${params.covered} / ${params.total} ${params.unit}被覆盖` : `无可统计${params.unit}`}</div>
    </article>`;
  };
  root.innerHTML = `
    <div class="v6-core-coverage-grid">
      ${coreCard({
        label: '变更行覆盖率',
        metricKey: 'lineRate',
        rate: agg.lineRate,
        baseline: comparison.baseline?.main?.lineRate,
        previous: comparison.previous?.main?.lineRate,
        covered: Number(agg.lineCovered || 0),
        total: Number(agg.lineTotal || 0),
        unit: '变更行',
        branch: false
      })}
      ${coreCard({
        label: '变更分支覆盖率',
        metricKey: 'branchRate',
        rate: agg.branchRate,
        baseline: comparison.baseline?.main?.branchRate,
        previous: comparison.previous?.main?.branchRate,
        covered: Number(agg.branchCovered || 0),
        total: Number(agg.branchTotal || 0),
        unit: '变更分支',
        branch: true
      })}
    </div>
    <section class="v6-scope-proof">
      <div class="v6-scope-proof-head">
        <div><h3>执行范围与结果</h3><p>受影响模块的执行记录、单测结果、需求变更覆盖率与整模块覆盖率。</p></div>
        <span class="v6-pill ${completedModules === modules.length ? 'done' : 'partial'}">${completedModules} / ${modules.length} 个模块执行完成</span>
      </div>
      <div class="v6-proof-summary">
        <div class="v6-proof-stat"><span>模块数</span><b>${modules.length}<small>个</small></b></div>
        <div class="v6-proof-stat"><span>单测数</span><b>${agg.testsTotal.toLocaleString()}<small>项</small></b></div>
        <div class="v6-proof-stat"><span>失败数</span><b>${agg.testsFailed}<small>项</small></b></div>
        <div class="v6-proof-stat"><span>总耗时</span><b>${esc(agg.duration || '—')}</b></div>
      </div>
      <div class="table-scroll">
        <table class="data-table v6-execution-table">
          <thead><tr><th>模块 / 仓库</th><th>执行记录</th><th>变更行 · 覆盖率</th><th>变更分支 · 覆盖率</th><th>整模块 · 行覆盖率</th><th>整模块 · 分支覆盖率</th><th>单测</th><th>通过 / 失败</th><th>耗时</th><th>状态${helpIcon('执行状态表示测试命令是否完成；单测结果看“通过 / 失败”列。')}</th></tr></thead>
          <tbody>${moduleRows}</tbody>
        </table>
      </div>
      ${failedModules.length ? `<div class="v6-failure-note"><b>单测失败 ${agg.testsFailed} 项</b>：${failedModules.map(module => esc(module.failures)).filter(Boolean).join('；')}。</div>` : ''}
    </section>`;
}
function renderPipelineV6(){
  const d = REPORT_V6.tcData;
  const summary = tcSummaryV6(d);
  const created = Number(d.createdObjects || 0);
  const retained = Number(d.retainedObjects ?? created);
  const removed = Math.max(0, created - retained);
  const executed = summary.passed + summary.failed;
  const extraFailures = [
    summary.blocked ? `${summary.blocked} 阻塞` : '',
    summary.notRun ? `${summary.notRun} 未执行` : '',
    summary.other ? `${summary.other} 待确认` : ''
  ].filter(Boolean);
  return `<div class="v6-pipeline">
    <div class="v6-pipeline-step"><div class="v6-step-no">01 · 规范校验</div><h4>${d.stage4Docs} 份阶段四文档通过</h4><p>9 列 · TC-NNN · 版本日志 · ${summary.total} 条用例</p></div>
    <div class="v6-pipeline-step"><div class="v6-step-no">02 · 编译执行计划</div><h4>${summary.total} 条全部用例</h4><p>阶段四文档用例全量编译，不再按优先级筛选</p></div>
    <div class="v6-pipeline-step"><div class="v6-step-no">03 · API 造数</div><h4>${d.apiCapabilities} 个 API · ${created} 个对象</h4><p>测试业务对象仅通过 API 创建 · 保留 ${retained} · 移除 ${removed} · 直接写库 ${d.directWrites} 次</p></div>
    <div class="v6-pipeline-step"><div class="v6-step-no">04 · ego-browser</div><h4>${executed} / ${summary.total} 条已执行</h4><p>可见 TaskSpace · ${summary.passed} 通过 / ${summary.failed} 失败${extraFailures.length ? ` / ${extraFailures.join(' / ')}` : ''}</p></div>
  </div>`;
}
function caseStatusLabelV6(status){
  return caseMetaV6(status).label;
}
function canonicalTcStatusV6(status){
  return V6_TC_STATUS[status] ? status : 'other';
}
function tcCaseOwnersV6(item){
  const ownerMap = DATA.meta.requirementOwners || {};
  const owners = [...new Set(item.requirements.map(req => ownerMap[req] || '未指定'))];
  return {
    label: owners.join(' / '),
    detail: item.requirements.map(req => `${req} ${ownerMap[req] || '未指定'}`).join(' · ')
  };
}
function tcDocShortNameV6(documentPath){
  const base = String(documentPath || '').split('/').pop() || '';
  const name = base.replace(/\.md$/i, '');
  const suffix = '-阶段四-测试用例文档';
  const index = name.indexOf(suffix);
  const short = index >= 0 ? name.slice(0, index) : name;
  return short || name || base || '未标注文档';
}
function tcPriorityBadgeHtmlV6(priority){
  const value = String(priority || '').trim() || '—';
  return `<span class="sev ${esc(value)}">${esc(value)}</span>`;
}
function tcCaseMatchesV6(item){
  const state = tcExplorerStateV6;
  if (state.status !== 'all' && canonicalTcStatusV6(item.status) !== state.status) return false;
  if (state.priority !== 'ALL' && item.priority !== state.priority) return false;
  if (state.requirement === 'multi' && item.requirements.length < 2) return false;
  if (state.requirement !== 'ALL' && state.requirement !== 'multi' && !item.requirements.includes(state.requirement)) return false;
  const query = state.query.trim().toLowerCase();
  if (!query) return true;
  const owner = tcCaseOwnersV6(item);
  const haystack = [
    item.id,
    item.priority,
    item.title,
    item.note || '',
    item.data,
    item.evidence,
    item.duration,
    item.documentPath || '',
    item.documentPath ? tcDocShortNameV6(item.documentPath) : '',
    item.requirements.join(' '),
    owner.label,
    owner.detail,
    caseStatusLabelV6(item.status)
  ].join(' ').toLowerCase();
  return haystack.includes(query);
}
function renderCaseRowsV6(){
  const allCases = REPORT_V6.tcData.cases || [];
  const cases = allCases.filter(tcCaseMatchesV6);
  return cases.map((item, filteredIdx) => {
    const status = caseMetaV6(item.status);
    const defaultNote = status.key === 'passed'
      ? '实际结果与阶段四预期一致'
      : status.key === 'blocked'
        ? '执行前置未满足，未形成有效断言'
        : status.key === 'notRun'
          ? '本次未进入执行'
          : status.key === 'other'
            ? '执行状态待确认'
            : '实际结果与阶段四预期不一致';
    const resultNote = item.note || defaultNote;
    const noteClass = status.tone === 'pass' ? 'pass' : status.tone === 'other' ? 'blocked' : status.tone;
    const noteLabel = tcNoteLabelV6(item.status);
    const noteInner = item.note
      ? esc(item.note)
      : `<span class="note-lead">${esc(defaultNote)}</span>`;
    const ownerParts = [...new Set(item.requirements.map(req => (DATA.meta.requirementOwners || {})[req] || '未指定'))];
    const ownerText = ownerParts.join(' / ');
    const ownerTokens = ownerText.split(/\s*\/\s*/).filter(Boolean);
    const ownerHtml = ownerTokens.map(t => `<span class="owner-token">${esc(t)}</span>`).join('<span class="owner-sep"> / </span>');
    const docShort = tcDocShortNameV6(item.documentPath || '');
    return `<tr class="tc-row" data-tc-case-id="${esc(item.id)}" data-tc-document-path="${esc(item.documentPath || '')}" data-tc-filtered-idx="${filteredIdx}">
      <td><span class="issue-id">${esc(item.id)}</span></td>
      <td><div class="tc-doc-name" data-tc-tip-title="归属文档" data-tc-tip-text="${esc(item.documentPath || docShort)}">${esc(docShort)}</div></td>
      <td>${reqChips(item.requirements)}</td>
      <td>${tcPriorityBadgeHtmlV6(item.priority)}</td>
      <td>
        <div class="tc-case-title" data-tc-tip-title="${esc(item.id)} · 场景标题" data-tc-tip-text="${esc(item.title)}">${esc(item.title)}</div>
        <div data-tc-tip-title="${esc(noteLabel)}" data-tc-tip-text="${esc(resultNote)}"><div class="tc-result-note ${noteClass}">${noteInner}</div></div>
      </td>
      <td><div class="tc-owner-cell" data-tc-tip-title="负责人" data-tc-tip-text="${esc(ownerText)}">${ownerHtml}</div></td>
      <td><div class="tc-data-cell" data-tc-tip-title="测试数据" data-tc-tip-text="${esc(item.data)}">${esc(item.data)}</div></td>
      <td><div class="tc-status-wrap">${tcStatusBadgeHtmlV6(item.status)}${tcInlineBadgesHtmlV6(item)}</div></td>
      <td>${tcEvidenceCellHtmlV6(item)}</td>
    </tr>`;
  }).join('');
}
function tcNoteLabelV6(status){
  const key = canonicalTcStatusV6(status);
  return key === 'passed' ? '执行结果说明' : key === 'failed' ? '失败原因说明' : key === 'blocked' ? '阻塞原因说明' : '未执行说明';
}
function tcStatusBadgeHtmlV6(status){
  const meta = caseMetaV6(status);
  return `<span class="tc-status ${meta.tone}"><i></i>${esc(meta.label)}</span>`;
}
function tcInlineBadgesHtmlV6(item){
  const badges = [];
  if (item && item.dbFallbackUsed === true) badges.push(`<span class="tc-mini-tag tag-db" tabindex="0" data-tc-tip-title="数据库只读兜底" data-tc-tip-text="该用例通过只读查询数据库完成兜底断言（悬停或查看详情可见原因）">DB兜底</span>`);
  const repair = Number(item && item.repairAttempts) || 0;
  if (repair > 0) badges.push(`<span class="tc-mini-tag tag-retry" tabindex="0" data-tc-tip-title="造数修正重跑" data-tc-tip-text="该用例在首轮阻塞后由 AI 修正参数/补充上游造数并重跑了 ${repair} 次">已重跑</span>`);
  return badges.join('');
}
function tcRunInfoHtmlV6(item){
  const created = Number(item.createdObjects) || 0;
  const reused = Number(item.reusedObjects) || 0;
  const repair = Number(item.repairAttempts) || 0;
  const hasDb = item.dbFallbackUsed === true;
  const reasons = Array.isArray(item.dbFallbackReasons) ? item.dbFallbackReasons.filter(Boolean) : [];
  const chain = Array.isArray(item.blockerChain) ? item.blockerChain.filter(x => x && typeof x === 'object') : [];
  if (!created && !reused && !repair && !hasDb && !chain.length) return '';
  const reasonItems = hasDb
    ? (reasons.length ? reasons.map(r => `<li>${esc(r)}</li>`).join('') : '<li>本用例执行了数据库只读兜底查询，具体 SQL 与行数记录见本地执行证据。</li>')
    : '';
  const chainItems = chain.map(c => {
    const loc = [c.method, c.path].filter(Boolean).join(' ') || String(c.stage || '前置调用');
    const alias = c.alias ? `（${c.alias}）` : '';
    return `<li><code>${esc(loc)}</code>${esc(alias)}：${esc(String(c.error || '未满足前置'))}</li>`;
  }).join('');
  return `<div class="tc-runinfo">
    <div class="tc-runinfo-head">
      <strong>执行与造数信息</strong>
      <div class="tc-runinfo-tags">
        ${hasDb ? '<span class="tc-badge-db">数据库只读兜底</span>' : ''}
        ${repair > 0 ? `<span class="tc-badge-retry">已重跑 ${repair} 次</span>` : ''}
      </div>
    </div>
    <div class="tc-runinfo-stats">
      <span>本条新建对象 <b>${created}</b> 个</span>
      <span>复用已有对象 <b>${reused}</b> 个</span>
      <span>业务修正次数 <b>${repair}</b> / 1</span>
    </div>
    ${hasDb ? `<div class="tc-runinfo-block db-block"><div class="sub-title">数据库只读兜底原因（页面与查询 API 未能取得所需字段）</div><ul>${reasonItems}</ul></div>` : ''}
    ${chain.length ? `<div class="tc-runinfo-block chain-block"><div class="sub-title">前置断链 / 阻塞位置（AI 可据此补上游造数或修正参数）</div><ul>${chainItems}</ul></div>` : ''}
  </div>`;
}
function tcEvidenceCellHtmlV6(item){
  const shots = Array.isArray(item.screenshots) ? item.screenshots : [];
  let count = shots.length;
  if (!Array.isArray(item.screenshots)){
    const m = String(item.evidence || '').match(/(\d+)\s*张截图/);
    count = m ? Number(m[1]) : 0;
  }
  const inner = (count > 0 && shots.length > 0)
    ? `<button type="button" class="tc-shot-link" data-tc-open-shot="1"><svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><rect x="3" y="4" width="14" height="12" rx="2"/><circle cx="7.5" cy="8" r="1.3"/><path d="m4 15 4.2-4 3 2.8 2-2L17 15"/></svg>${count} 张截图</button>`
    : `<span class="tc-shot-none">无截图</span>`;
  return `<div class="tc-evidence-cell">${inner}</div>`;
}
function applyTcTableHeightV6(){
  const wrap = document.querySelector('.tc-table-scroll');
  if (!wrap) return;
  const table = wrap.querySelector('table');
  const head = table?.tHead?.getBoundingClientRect().height || 0;
  const rows = [...(table?.tBodies?.[0]?.rows || [])];
  if (rows.length <= 10){
    wrap.style.maxHeight = 'none';
    return;
  }
  const visibleBodyHeight = rows.slice(0, 10).reduce((sum, row) => sum + row.getBoundingClientRect().height, 0);
  wrap.style.maxHeight = `${Math.ceil(head + visibleBodyHeight)}px`;
}
function renderTcExplorerResultV6(){
  const explorer = document.getElementById('tcExplorer');
  if (!explorer) return;
  const allCases = REPORT_V6.tcData.cases || [];
  const cases = allCases.filter(tcCaseMatchesV6);
  const searchEl = explorer.querySelector('[data-tc-role="search"]');
  const requirementEl = explorer.querySelector('[data-tc-role="requirement"]');
  const countEl = explorer.querySelector('[data-tc-role="count"]');
  const bodyEl = explorer.querySelector('[data-tc-role="body"]');
  if (searchEl && searchEl.value !== tcExplorerStateV6.query) searchEl.value = tcExplorerStateV6.query;
  if (requirementEl) requirementEl.value = tcExplorerStateV6.requirement;
  countEl.textContent = `显示 ${cases.length} / ${allCases.length} 条`;
  explorer.querySelectorAll('[data-case-status]').forEach(btn => {
    const active = btn.dataset.caseStatus === tcExplorerStateV6.status;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-selected', active ? 'true' : 'false');
  });
  explorer.querySelectorAll('[data-case-priority]').forEach(btn => {
    const active = btn.dataset.casePriority === tcExplorerStateV6.priority;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
  if (!cases.length){
    bodyEl.innerHTML = `<div class="empty-state"><strong>没有符合当前筛选条件的用例</strong><span>请调整关键词、执行状态、需求或优先级条件。</span></div>`;
    return;
  }
  bodyEl.innerHTML = `
    <div class="table-scroll tc-table-scroll">
      <table class="data-table tc-cases-table">
        <colgroup>
          <col class="col-case">
          <col class="col-doc">
          <col class="col-req">
          <col class="col-priority">
          <col class="col-title">
          <col class="col-owner">
          <col class="col-data">
          <col class="col-status">
          <col class="col-evidence">
        </colgroup>
        <thead>
          <tr>
            <th>用例</th>
            <th>归属文档</th>
            <th>需求</th>
            <th>优先级</th>
            <th>场景与结果说明</th>
            <th><span class="th-inner">负责人${helpIcon(OWNER_TIP)}</span></th>
            <th>测试数据</th>
            <th><span class="th-inner">状态${helpIcon('用例结果状态：区分通过、失败、阻塞与未执行。')}</span></th>
            <th>证据</th>
          </tr>
        </thead>
        <tbody>${renderCaseRowsV6()}</tbody>
      </table>
    </div>`;
  requestAnimationFrame(applyTcTableHeightV6);
}
function bindTcExplorerV6(){
  const explorer = document.getElementById('tcExplorer');
  if (!explorer) return;
  explorer.querySelectorAll('[data-case-status]').forEach(btn => {
    btn.addEventListener('click', () => {
      tcExplorerStateV6.status = btn.dataset.caseStatus;
      renderTcExplorerResultV6();
    });
  });
  const searchEl = explorer.querySelector('[data-tc-role="search"]');
  const requirementEl = explorer.querySelector('[data-tc-role="requirement"]');
  if (searchEl){
    searchEl.addEventListener('input', event => {
      tcExplorerStateV6.query = event.target.value;
      renderTcExplorerResultV6();
    });
  }
  if (requirementEl){
    requirementEl.addEventListener('change', event => {
      tcExplorerStateV6.requirement = event.target.value;
      renderTcExplorerResultV6();
    });
  }
  explorer.querySelectorAll('[data-case-priority]').forEach(btn => {
    btn.addEventListener('click', () => {
      tcExplorerStateV6.priority = btn.dataset.casePriority;
      renderTcExplorerResultV6();
    });
  });
  const resetEl = explorer.querySelector('[data-tc-role="reset"]');
  if (resetEl){
    resetEl.addEventListener('click', () => {
      tcExplorerStateV6.status = 'all';
      tcExplorerStateV6.query = '';
      tcExplorerStateV6.requirement = 'ALL';
      tcExplorerStateV6.priority = 'ALL';
      renderTcExplorerResultV6();
    });
  }
}
function renderTCV6(scenario){
  const root = document.getElementById('tcContent');
  const d = REPORT_V6.tcData;
  if (!extensionIsCompletedV6(scenario.tc) || !d){
    root.innerHTML = renderExtensionStatePanelV6('tc', scenario.tc);
    return;
  }
  const summary = tcSummaryV6(d);
  if (!summary.total){
    root.innerHTML = `
      <div class="v6-skip-panel">
        <div class="v6-skip-main">
          <div class="v6-skip-icon">∅</div>
          <div>
            <div class="v6-skip-title-row"><h3>无可执行用例</h3>${statusPillV6('done', '已完成')}</div>
            <p>阶段四文档已通过规范校验，但未发现可执行用例；本次不生成 TC 通过率、图表或明细。</p>
            <div class="v6-skip-facts">
              <span class="v6-request-fact">阶段四文档：${Number(d.stage4Docs || 0)} 份</span>
              <span class="v6-request-fact">可执行用例：0 条</span>
            </div>
          </div>
        </div>
        <div class="v6-skip-rules">
          <h4>本次执行保留与限制</h4>
          <ul>
            <li>保留阶段四文档校验记录</li>
            <li>不计算通过率，也不生成空图表或 0%</li>
            <li>需补充可执行用例后重新执行 TC 扩展</li>
          </ul>
        </div>
      </div>`;
    return;
  }
  const created = Number(d.createdObjects || 0);
  const retained = Number(d.retainedObjects ?? created);
  const removed = Math.max(0, created - retained);
  const extraStatuses = [
    summary.blocked ? `${summary.blocked}<small> 阻塞</small>` : '',
    summary.notRun ? `${summary.notRun}<small> 未执行</small>` : '',
    summary.other ? `${summary.other}<small> 待确认</small>` : ''
  ].filter(Boolean);
  const executedRateText = summary.executedRate === null ? '-' : pctTextV6(summary.executedRate);
  const statusTabs = [
    {key: 'all', label: '全部', count: summary.total},
    {key: 'passed', label: '通过', count: summary.passed},
    {key: 'failed', label: '失败', count: summary.failed},
    {key: 'blocked', label: '阻塞', count: summary.blocked},
    {key: 'not_run', label: '未执行', count: summary.notRun}
  ];
  root.innerHTML = `
    ${renderPipelineV6()}
    <div class="v6-metric-grid">
      <div class="v6-metric-card"><div class="label">用例总数</div><div class="metric">${summary.total}<small>条</small></div><div class="sub">阶段四文档全部用例 · 无优先级筛选</div></div>
      <div class="v6-metric-card"><div class="label">逐项执行状态 / 已执行通过率</div><div class="metric">${summary.passed}<small>通过</small> · ${summary.failed}<small>失败</small>${extraStatuses.length ? ` · ${extraStatuses.join(' · ')}` : ''}</div><div class="sub">已执行通过率 <b>${executedRateText}</b>（${summary.passed} 通过 / ${summary.executed} 已执行，不含阻塞与未执行）· 通过率 ${pctTextV6(summary.rate)}（${summary.passed}/${summary.total}）</div></div>
      <div class="v6-metric-card"><div class="label">API 创建数据</div><div class="metric">${created}<small>个对象</small></div><div class="sub">复用已有 ${Number(d.reusedObjects) || 0} 个 · 保留 ${retained} · 直接写库 ${d.directWrites} 次</div></div>
      <div class="v6-metric-card"><div class="label">执行证据</div><div class="metric">${d.screenshots}<small>张截图</small></div><div class="sub">${d.readOnlyAssertions} 次只读断言 · 点击明细截图查看</div></div>
    </div>
    <div class="v6-tc-archive" aria-label="TC 执行档案">
      <span class="v6-tc-archive-item"><b>TaskSpace 会话</b><code>${esc(d.session || '未记录')}</code></span>
      <span class="v6-tc-archive-item"><b>测试数据前缀</b><code>${esc(d.objectPrefix || '未记录')}</code></span>
      <span class="v6-tc-archive-item"><b>证据目录</b><code title="${esc(d.evidencePath || '未记录')}">${esc(d.evidencePath || '未记录')}</code></span>
      <span class="v6-tc-archive-item"><b>造数约束</b>测试环境业务接口放开（保留账号/权限/租户硬红线）· 终结类操作仅限本条自建对象</span>
      <span class="v6-tc-archive-item"><b>兜底与重跑</b>数据库只读兜底 ${Number(d.dbFallbackCases) || (d.cases || []).filter(c => c.dbFallbackUsed).length} 条 · 经历重跑 ${Number(d.retriedCases) || (d.cases || []).filter(c => Number(c.repairAttempts) > 0).length} 条</span>
    </div>
    <div class="subhead v6-tc-list-head">
      <h3>用例执行明细</h3>
      <span>通过 ${pctTextV6(summary.rate)} · 按执行状态、需求与优先级筛选</span>
    </div>
    <article class="explorer v6-tc-explorer" id="tcExplorer">
      <div class="explorer-head">
        <div class="region-tabs" role="tablist" aria-label="按用例执行状态筛选">
          ${statusTabs.map((tab, index) => `<button type="button" class="region-tab" role="tab" data-case-status="${tab.key}" aria-selected="${index === 0}"><span>${tab.label}</span><span class="tab-count">${tab.count}</span></button>`).join('')}
        </div>
        <div class="explorer-head-right">
          <span class="result-count" data-tc-role="count"></span>
        </div>
      </div>
      <div class="explorer-controls">
        <div class="search-box">
          <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><circle cx="9" cy="9" r="5.5"></circle><path d="M13.5 13.5 17 17" stroke-linecap="round"></path></svg>
          <input class="search-input" type="search" data-tc-role="search" placeholder="搜索用例、说明、数据、负责人…" aria-label="搜索用例执行明细">
        </div>
        <select class="filter-select" data-tc-role="requirement" aria-label="按需求筛选">
          <option value="ALL">全部需求</option>
          ${DATA.meta.requirements.map(req => `<option value="${esc(req.id)}">${esc(req.id)}</option>`).join('')}
          <option value="multi">跨需求</option>
        </select>
        <div class="toggle-group" role="group" aria-label="按优先级筛选">
          <span class="toggle-label">优先级</span>
          ${['ALL','P0','P1','P2','P3'].map(value => `<button type="button" class="toggle-btn" data-case-priority="${value}" aria-pressed="${value === 'ALL'}">${value === 'ALL' ? '全部' : value}</button>`).join('')}
        </div>
        <button type="button" class="text-btn" data-tc-role="reset">重置筛选</button>
      </div>
      <div class="issues-body">
        <div data-tc-role="body"></div>
      </div>
    </article>`;
  bindTcExplorerV6();
  renderTcExplorerResultV6();
}
function renderAllV6(){
  const scenario = scenarioV6();
  enhanceHeaderV6(scenario);
  applySectionDurationsV6();
  renderOverview();
  enhanceSummaryV6(scenario);
  renderExecutionChartsV6(scenario);
  renderUTV6(scenario);
  renderTCV6(scenario);
  document.title = `${REPORT_V6.requirementKey} AI审查报告`;
}
const tcTipStateV6 = { el: null, host: null };
function ensureTcTipV6(){
  if (tcTipStateV6.el && tcTipStateV6.el.isConnected) return tcTipStateV6.el;
  const el = document.createElement('div');
  el.id = 'tcTip';
  el.className = 'tc-tip';
  el.setAttribute('role', 'tooltip');
  el.innerHTML = `<div class="tc-tip-head"><span class="tc-tip-label"></span></div><div class="tc-tip-body"></div>`;
  document.body.appendChild(el);
  tcTipStateV6.el = el;
  return el;
}
function hideTcTipV6(){
  tcTipStateV6.host = null;
  if (tcTipStateV6.el) tcTipStateV6.el.classList.remove('visible');
}
function positionTcTipV6(x, y){
  const el = ensureTcTipV6();
  el.style.left = '0px';
  el.style.top = '0px';
  const rect = el.getBoundingClientRect();
  let left = Math.max(12, Math.min(window.innerWidth - rect.width - 12, x - rect.width / 2));
  let top = y - rect.height - 14;
  if (top < 12) top = Math.min(window.innerHeight - rect.height - 12, y + 20);
  el.style.left = `${Math.round(left)}px`;
  el.style.top = `${Math.round(top)}px`;
}
function isTcCellTruncatedV6(host){
  const target = host.querySelector('.tc-case-title, .tc-result-note, .tc-data-cell, .tc-doc-name, .tc-file-path') || host;
  return (target.scrollWidth > target.clientWidth + 1)
    || (target.scrollHeight > target.clientHeight + 1)
    || (host.scrollHeight > host.clientHeight + 1);
}
function initTcTipV6(){
  ensureTcTipV6();
  document.addEventListener('mouseover', event => {
    const host = event.target.closest && event.target.closest('[data-tc-tip-text]');
    if (!host || (!host.closest('#tcContent') && !host.closest('#tcDetailDialog'))) return;
    if (tcTipStateV6.host === host) return;
    hideTcTipV6();
    if (!isTcCellTruncatedV6(host)) return;
    const el = ensureTcTipV6();
    tcTipStateV6.host = host;
    el.querySelector('.tc-tip-label').textContent = host.getAttribute('data-tc-tip-title') || '完整内容';
    el.querySelector('.tc-tip-body').textContent = host.getAttribute('data-tc-tip-text') || '';
    el.classList.add('visible');
    positionTcTipV6(event.clientX, event.clientY);
  });
  document.addEventListener('mousemove', event => {
    if (tcTipStateV6.host && tcTipStateV6.host.contains(event.target)) {
      positionTcTipV6(event.clientX, event.clientY);
    }
  });
  document.addEventListener('mouseout', event => {
    if (tcTipStateV6.host && !tcTipStateV6.host.contains(event.relatedTarget)) hideTcTipV6();
  });
  window.addEventListener('scroll', hideTcTipV6, {passive: true, capture: true});
}

const tcDialogStateV6 = { caseList: [], caseIdx: 0, shotIdx: 0 };
function tcFilteredCasesV6(){
  const allCases = (REPORT_V6.tcData && REPORT_V6.tcData.cases) || [];
  return allCases.filter(tcCaseMatchesV6);
}
function tcShotUrlV6(relPath){
  const dirPrefix = typeof TC_DATA_DIR_NAME === 'string' && TC_DATA_DIR_NAME ? `./${TC_DATA_DIR_NAME}/` : './';
  return encodeURI(dirPrefix + String(relPath || '')).replace(/%2F/gi, '/');
}
function tcDefaultNoteV6(status){
  const key = caseMetaV6(status).key;
  if (key === 'passed') return '实际结果与阶段四预期一致';
  if (key === 'blocked') return '执行前置未满足，未形成有效断言';
  if (key === 'notRun') return '本次未进入执行';
  if (key === 'other') return '执行状态待确认';
  return '实际结果与阶段四预期不一致';
}
function tcBannerClassV6(status){
  const key = caseMetaV6(status).key;
  if (key === 'failed') return 'fail';
  if (key === 'blocked' || key === 'notRun' || key === 'other') return 'blocked';
  return '';
}
function openTcDetailDialogV6(caseList, caseIdx){
  hideTcTipV6();
  const fallbackList = (REPORT_V6.tcData && REPORT_V6.tcData.cases) || [];
  tcDialogStateV6.caseList = caseList && caseList.length ? caseList : fallbackList;
  if (!tcDialogStateV6.caseList.length) return;
  tcDialogStateV6.caseIdx = Math.max(0, Math.min(Number(caseIdx) || 0, tcDialogStateV6.caseList.length - 1));
  tcDialogStateV6.shotIdx = 0;
  const dlg = ensureTcDetailDialogV6();
  renderTcDetailDialogV6();
  if (!dlg.open) {
    if (typeof dlg.showModal === 'function') dlg.showModal();
    else dlg.setAttribute('open', '');
  }
  dlg.focus({preventScroll: true});
}
function stepTcDialogCaseV6(delta, focusSelector){
  const total = tcDialogStateV6.caseList.length;
  if (!total || !delta) return;
  tcDialogStateV6.caseIdx = (tcDialogStateV6.caseIdx + delta + total) % total;
  tcDialogStateV6.shotIdx = 0;
  renderTcDetailDialogV6(focusSelector);
  const body = document.querySelector('#tcDetailDialog .tc-dlg-body');
  if (body) body.scrollTop = 0;
}
function stepTcDialogShotV6(delta, focusSelector){
  const item = tcDialogStateV6.caseList[tcDialogStateV6.caseIdx];
  const shots = item && Array.isArray(item.screenshots) ? item.screenshots.filter(Boolean) : [];
  if (shots.length <= 1 || !delta) return;
  tcDialogStateV6.shotIdx = (tcDialogStateV6.shotIdx + delta + shots.length) % shots.length;
  renderTcDetailDialogV6(focusSelector);
}
function ensureTcDetailDialogV6(){
  let dlg = document.getElementById('tcDetailDialog');
  if (dlg) return dlg;
  dlg = document.createElement('dialog');
  dlg.id = 'tcDetailDialog';
  dlg.className = 'tc-detail-dialog';
  dlg.tabIndex = -1;
  dlg.setAttribute('aria-label', '用例截图与执行详情');
  document.body.appendChild(dlg);
  dlg.addEventListener('click', event => {
    if (event.target === dlg || event.target.closest('[data-tc-dlg-close]')) {
      dlg.close();
      return;
    }
    const shotStep = event.target.closest('[data-shot-step]');
    if (shotStep) {
      const step = Number(shotStep.getAttribute('data-shot-step')) || 0;
      stepTcDialogShotV6(step, `[data-shot-step="${step}"]`);
      return;
    }
    const thumb = event.target.closest('[data-thumb-idx]');
    if (thumb) {
      const idx = Number(thumb.getAttribute('data-thumb-idx')) || 0;
      tcDialogStateV6.shotIdx = idx;
      renderTcDetailDialogV6(`[data-thumb-idx="${idx}"]`);
      return;
    }
    const caseStep = event.target.closest('[data-case-step]');
    if (caseStep) {
      const step = Number(caseStep.getAttribute('data-case-step')) || 0;
      stepTcDialogCaseV6(step, `[data-case-step="${step}"]`);
    }
  });
  document.addEventListener('keydown', event => {
    if (!dlg.open || event.defaultPrevented) return;
    if (event.key === 'Escape') return;
    if (event.altKey && event.key === 'ArrowLeft') { event.preventDefault(); stepTcDialogCaseV6(-1); return; }
    if (event.altKey && event.key === 'ArrowRight') { event.preventDefault(); stepTcDialogCaseV6(1); return; }
    if (event.key === 'ArrowLeft') { event.preventDefault(); stepTcDialogShotV6(-1); return; }
    if (event.key === 'ArrowRight') { event.preventDefault(); stepTcDialogShotV6(1); }
  });
  return dlg;
}
function renderTcDetailDialogV6(focusSelector){
  const dlg = ensureTcDetailDialogV6();
  const item = tcDialogStateV6.caseList[tcDialogStateV6.caseIdx];
  if (!item) return;
  const shots = Array.isArray(item.screenshots) ? item.screenshots.filter(Boolean) : [];
  if (tcDialogStateV6.shotIdx >= shots.length) tcDialogStateV6.shotIdx = Math.max(0, shots.length - 1);
  if (tcDialogStateV6.shotIdx < 0) tcDialogStateV6.shotIdx = 0;
  const hasShot = shots.length > 0;
  const rel = hasShot ? shots[tcDialogStateV6.shotIdx] : '';
  const url = hasShot ? tcShotUrlV6(rel) : '';
  const filename = rel ? rel.split('/').pop() : '';
  const dirLabel = typeof TC_DATA_DIR_NAME === 'string' && TC_DATA_DIR_NAME ? TC_DATA_DIR_NAME : '';
  const relDisplay = rel ? (dirLabel ? `${dirLabel}/${rel}` : rel) : '';
  const caseDirRel = rel ? rel.split('/').slice(1, -1).join('/') : '';
  const evidenceDirText = `${dirLabel ? `${dirLabel}/` : './'}TC-evidence/${caseDirRel ? `${caseDirRel}/` : ''}`;
  const totalCases = tcDialogStateV6.caseList.length;
  const prevItem = tcDialogStateV6.caseList[(tcDialogStateV6.caseIdx - 1 + totalCases) % totalCases];
  const nextItem = tcDialogStateV6.caseList[(tcDialogStateV6.caseIdx + 1) % totalCases];
  const ownersText = tcCaseOwnersV6(item).label;
  const docFull = String(item.documentPath || '').split('/').pop() || '未标注';
  const noteText = item.note || tcDefaultNoteV6(item.status);
  const reqsText = (item.requirements || []).join('、') || '—';

  dlg.innerHTML = `
    <div class="tc-dlg-head">
      <div class="tc-dlg-head-left">
        <span class="id-tag">${esc(item.id)}</span>
        ${tcStatusBadgeHtmlV6(item.status)}
        ${tcPriorityBadgeHtmlV6(item.priority)}
        ${reqChips(item.requirements || [])}
      </div>
      <div class="tc-dlg-head-right">
        <span class="tc-dlg-counter">${hasShot ? `第 ${tcDialogStateV6.shotIdx + 1} / ${shots.length} 张截图` : '无截图'}</span>
        <button type="button" class="dialog-close" data-tc-dlg-close aria-label="关闭详情">×</button>
      </div>
    </div>
    <div class="tc-dlg-body">
      <div class="tc-stage-card">
        <div class="tc-stage-toolbar">
          <div class="tc-file-meta">
            <span class="tc-file-name">${hasShot ? esc(filename) : '暂无执行截图'}</span>
            ${hasShot ? `<span class="tc-file-path" data-tc-tip-title="相对路径" data-tc-tip-text="${esc(relDisplay)}">相对路径：${esc(relDisplay)}</span>` : ''}
          </div>
          <div class="tc-shot-nav-btns">
            ${hasShot ? `<a class="tc-open-raw" href="${esc(url)}" target="_blank" rel="noopener">新窗口查看原图 ↗</a>` : ''}
            <button type="button" class="tc-nav-btn" data-shot-step="-1" ${shots.length <= 1 ? 'disabled' : ''}>← 上一张</button>
            <button type="button" class="tc-nav-btn" data-shot-step="1" ${shots.length <= 1 ? 'disabled' : ''}>下一张 →</button>
          </div>
        </div>
        <div class="tc-stage-canvas">
          ${hasShot ? `<img id="tcMainImg" src="${esc(url)}" alt="${esc(item.id)} 截图 ${tcDialogStateV6.shotIdx + 1}">` : `<div class="tc-stage-empty">该用例本次未产生截图</div>`}
          <div class="tc-img-fallback" id="tcImgFallback">
            <strong>未找到相对路径下的截图文件</strong><br>
            尝试加载的相对路径：<code>${esc(url)}</code><br>
            请保持 HTML 与 <code>&lt;...&gt;-data/</code> 目录处于同一父目录下。
          </div>
        </div>
        ${shots.length > 1 ? `<div class="tc-thumbs">
          <span class="tc-thumbs-label">本用例截图 (${shots.length})</span>
          ${shots.map((s, i) => `<button type="button" class="tc-thumb${i === tcDialogStateV6.shotIdx ? ' active' : ''}" data-thumb-idx="${i}" aria-label="第 ${i + 1} 张：${esc(s.split('/').pop())}"><img src="${esc(tcShotUrlV6(s))}" alt="缩略图 ${i + 1}"><span class="tc-thumb-idx">${i + 1}</span></button>`).join('')}
        </div>` : ''}
      </div>

      <div class="tc-info-section">
        <div class="tc-info-title-row">
          <h2 class="tc-info-h2">${esc(item.title)}</h2>
          <span class="tc-keyboard-hint">← / → 切图 · Alt + ← / → 切用例 · Esc 关闭</span>
        </div>
        <div class="tc-meta-band">
          <div class="tc-meta-cell"><span class="lbl">执行状态 / 耗时</span><span class="val tc-meta-val-row">${tcStatusBadgeHtmlV6(item.status)}<span class="tc-meta-dur">${esc(item.duration || '—')}</span></span></div>
          <div class="tc-meta-cell"><span class="lbl">所属需求</span><b class="val">${esc(reqsText)}</b></div>
          <div class="tc-meta-cell"><span class="lbl">负责人</span><b class="val">${esc(ownersText)}</b></div>
          <div class="tc-meta-cell"><span class="lbl">归属阶段四文档</span><b class="val">${esc(docFull)}</b></div>
        </div>
        <div class="tc-note-banner ${tcBannerClassV6(item.status)}">
          <i></i>
          <strong>${esc(tcNoteLabelV6(item.status))}：</strong>
          <div class="tc-note-text">${esc(noteText)}</div>
        </div>
        ${tcRunInfoHtmlV6(item)}
        <div class="tc-desc-grid">
          <div class="tc-desc-card">
            <div class="lbl"><svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M4 5h12M4 10h12M4 15h8"/></svg>测试数据说明</div>
            <p>${esc(item.data || '—')}</p>
          </div>
          <div class="tc-desc-card">
            <div class="lbl"><svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="3" y="4" width="14" height="12" rx="2"/><path d="M7 8h6M7 12h4"/></svg>截图与相对路径</div>
            <p>共 ${shots.length} 张截图（图片文件按执行步骤号命名）\n相对目录：${esc(evidenceDirText)}</p>
          </div>
        </div>
      </div>
    </div>
    <div class="tc-dlg-foot">
      <div class="tc-case-pager">
        <button type="button" class="tc-nav-btn" data-case-step="-1">← 上一条：${esc(prevItem.id)}</button>
      </div>
      <div class="tc-pager-mid">第 <strong>${tcDialogStateV6.caseIdx + 1}</strong> / ${totalCases} 条用例（按当前列表筛选顺序切换）</div>
      <div class="tc-case-pager">
        <button type="button" class="tc-nav-btn" data-case-step="1">下一条：${esc(nextItem.id)} →</button>
      </div>
    </div>`;
  const mainImg = dlg.querySelector('#tcMainImg');
  if (mainImg){
    const showFallback = () => {
      mainImg.style.display = 'none';
      const fb = dlg.querySelector('#tcImgFallback');
      if (fb) fb.style.display = 'block';
    };
    mainImg.addEventListener('error', showFallback);
    if (mainImg.complete && mainImg.naturalWidth === 0) showFallback();
  }
  const target = (focusSelector && dlg.querySelector(focusSelector)) || dlg;
  target.focus({preventScroll: true});
}
function initTcDetailOpenV6(){
  const content = document.getElementById('tcContent');
  if (!content) return;
  content.addEventListener('click', event => {
    const row = event.target.closest('tr.tc-row');
    if (!row || !content.contains(row)) return;
    if (!event.target.closest('[data-tc-open-shot]') && event.target.closest('a, button')) return;
    openTcDetailDialogV6(tcFilteredCasesV6(), Number(row.dataset.tcFilteredIdx) || 0);
  });
}
initTcTipV6();
initTcDetailOpenV6();
renderAllV6();
