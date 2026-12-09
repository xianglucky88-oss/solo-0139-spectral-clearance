/* 双原料定量试批工作台前端：载入/导入定量包，渲染参考谱、偏差限额与逐片判定。 */
'use strict';

const $ = (id) => document.getElementById(id);

async function postJson(path, body) {
  const response = await fetch(`/api/${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.error || `请求失败（HTTP ${response.status}）`);
  }
  return data;
}

async function getJson(path) {
  const response = await fetch(`/api/${path}`);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `请求失败（HTTP ${response.status}）`);
  return data;
}

function fmt(value, digits = 6) {
  if (value === null || value === undefined) return '—';
  if (typeof value !== 'number' || !Number.isFinite(value)) return String(value);
  return String(Number(value.toFixed(digits)));
}

function fmtInterval(lo, hi) {
  if (lo === null || lo === undefined || hi === null || hi === undefined) return '—';
  return `${fmt(lo)} ~ ${fmt(hi)}`;
}

const VERDICT_TEXT = { compliant: '达标', exceeded: '超限', review: '待复核', no_solution: '无解' };
const STATUS_TONE = {
  feasible: 'ok',
  calibration_incomplete: 'review',
  reference_unidentified: 'bad',
  no_solution_specimen: 'bad',
  batch_incompatible: 'bad',
};

function showError(message) {
  const box = $('error-box');
  if (!message) { box.hidden = true; box.textContent = ''; return; }
  box.hidden = false;
  box.textContent = message;
}

function drawRefChart(report) {
  const svg = $('ref-chart');
  const bands = report.bands;
  const fit = report.reference_fit;
  const limited = fit.references.limited;
  const other = fit.references.other;
  const all = [...limited, ...other];
  const yMin = Math.min(...all);
  const yMax = Math.max(...all);
  const padY = (yMax - yMin) * 0.12 || 0.05;
  const lo = yMin - padY, hi = yMax + padY;
  const W = 720, H = 260, m = { l: 52, r: 18, t: 16, b: 42 };
  const plotW = W - m.l - m.r, plotH = H - m.t - m.b;
  const x = (i) => m.l + (bands.length === 1 ? plotW / 2 : i * plotW / (bands.length - 1));
  const y = (v) => m.t + (hi - v) * plotH / (hi - lo || 1);
  const NS = 'http://www.w3.org/2000/svg';
  svg.replaceChildren();

  const grid = document.createElementNS(NS, 'g');
  for (let t = 0; t <= 4; t += 1) {
    const value = lo + (hi - lo) * t / 4;
    const yy = y(value);
    const line = document.createElementNS(NS, 'line');
    line.setAttribute('x1', m.l); line.setAttribute('x2', W - m.r);
    line.setAttribute('y1', yy); line.setAttribute('y2', yy);
    line.setAttribute('stroke', '#dfe7dc');
    grid.appendChild(line);
    const label = document.createElementNS(NS, 'text');
    label.setAttribute('x', m.l - 8); label.setAttribute('y', yy + 4);
    label.setAttribute('text-anchor', 'end'); label.setAttribute('font-size', '11');
    label.setAttribute('fill', '#52675f');
    label.textContent = fmt(value, 3);
    grid.appendChild(label);
  }
  svg.appendChild(grid);

  const tickStep = Math.ceil(bands.length / 10);
  bands.forEach((band, i) => {
    if (i % tickStep !== 0 && i !== bands.length - 1) return;
    const label = document.createElementNS(NS, 'text');
    label.setAttribute('x', x(i)); label.setAttribute('y', H - 16);
    label.setAttribute('text-anchor', 'middle'); label.setAttribute('font-size', '11');
    label.setAttribute('fill', '#52675f');
    label.textContent = band;
    svg.appendChild(label);
  });
  const xTitle = document.createElementNS(NS, 'text');
  xTitle.setAttribute('x', W / 2); xTitle.setAttribute('y', H - 2);
  xTitle.setAttribute('text-anchor', 'middle'); xTitle.setAttribute('font-size', '11');
  xTitle.setAttribute('fill', '#52675f');
  xTitle.textContent = '波长 nm';
  svg.appendChild(xTitle);

  function polyline(values, color, name) {
    const points = values.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
    const poly = document.createElementNS(NS, 'polyline');
    poly.setAttribute('points', points);
    poly.setAttribute('fill', 'none');
    poly.setAttribute('stroke', color);
    poly.setAttribute('stroke-width', '2.4');
    poly.setAttribute('stroke-linejoin', 'round');
    poly.setAttribute('stroke-linecap', 'round');
    const title = document.createElementNS(NS, 'title');
    title.textContent = `${name}: ` + values.map((v, i) => `${bands[i]}nm=${fmt(v, 6)}`).join('; ');
    poly.appendChild(title);
    svg.appendChild(poly);
    values.forEach((v, i) => {
      const dot = document.createElementNS(NS, 'circle');
      dot.setAttribute('cx', x(i)); dot.setAttribute('cy', y(v)); dot.setAttribute('r', '2.6');
      dot.setAttribute('fill', color);
      const dotTitle = document.createElementNS(NS, 'title');
      dotTitle.textContent = `${name} ${bands[i]}nm = ${v}`;
      dot.appendChild(dotTitle);
      svg.appendChild(dot);
    });
  }
  polyline(limited, '#a24f32', report.materials.limited + '（限用）');
  polyline(other, '#235641', report.materials.other + '（其他）');

  const legend = document.createElementNS(NS, 'g');
  [['#a24f32', `${report.materials.limited} 参考谱`], ['#235641', `${report.materials.other} 参考谱`]].forEach(([color, text], i) => {
    const lx = m.l + 12 + i * 210;
    const swatch = document.createElementNS(NS, 'line');
    swatch.setAttribute('x1', lx); swatch.setAttribute('x2', lx + 22);
    swatch.setAttribute('y1', 10); swatch.setAttribute('y2', 10);
    swatch.setAttribute('stroke', color); swatch.setAttribute('stroke-width', '3');
    legend.appendChild(swatch);
    const label = document.createElementNS(NS, 'text');
    label.setAttribute('x', lx + 28); label.setAttribute('y', 14);
    label.setAttribute('font-size', '12'); label.setAttribute('fill', '#202d28');
    label.textContent = text;
    legend.appendChild(label);
  });
  svg.appendChild(legend);
}

function renderCalibration(report) {
  const wrap = $('cal-table');
  const instruments = report.calibration.limits || {};
  const bands = report.bands;
  if (!Object.keys(instruments).length) {
    wrap.innerHTML = '<p class="subtle" style="padding:.8rem">数据包未提供独立校准片，所有生产仪器均缺校准。</p>';
    return;
  }
  const head = ['<tr><th>仪器 / 校准片数</th>' + bands.map((b) => `<th>${b}</th>`).join('') + '</tr>'].join('');
  const rows = Object.entries(instruments).map(([name, info]) => {
    const cells = info.limits.map((d) => `<td class="num" title="最大绝对偏差 ${d}">${fmt(d, 5)}</td>`).join('');
    return `<tr><td>${name} <span class="subtle">×${info.records}</span></td>${cells}</tr>`;
  }).join('');
  wrap.innerHTML = `<table><thead>${head}</thead><tbody>${rows}</tbody></table>`;
}

function renderSpecimens(report) {
  const body = $('specimen-rows');
  body.innerHTML = report.specimens.map((s) => {
    const cal = s.calibration_complete
      ? '<span class="cal-yes">有校准</span>'
      : '<span class="cal-no">缺校准</span>';
    const spectral = s.spectral_min_fraction === null
      ? (s.verdict === 'no_solution' ? '<span class="verdict no_solution">无解</span>' : '—（缺校准或参考不可识别）')
      : fmtInterval(s.spectral_min_fraction, s.spectral_max_fraction);
    const batch = s.batch_min_fraction === null ? '—' : fmtInterval(s.batch_min_fraction, s.batch_max_fraction);
    const reasons = (s.reasons || []).length
      ? `<div class="reason-tags">${s.reasons.map((r) => `<code>${r}</code>`).join('')}</div>`
      : '<span class="subtle">—</span>';
    const scope = s.endpoint_scope === 'batch_conditioned' ? '批约束投影' : (s.endpoint_scope === 'spectral_only' ? '仅光谱' : '');
    return `<tr>
      <td><strong>${s.id}</strong></td>
      <td>${s.instrument}</td>
      <td class="num">${fmt(s.mass, 4)}</td>
      <td class="num">${s.limit === null ? '未设' : fmt(s.limit, 4)}</td>
      <td>${cal}</td>
      <td class="num">${spectral}</td>
      <td class="num">${batch}${scope ? `<div class="subtle" style="font-size:.72rem">${scope}</div>` : ''}</td>
      <td><span class="verdict ${s.verdict}">${s.verdict_zh || VERDICT_TEXT[s.verdict]}</span></td>
      <td>${reasons}</td>
    </tr>`;
  }).join('');
}

function renderBatch(report) {
  const ba = report.batch_analysis;
  const tone = STATUS_TONE[ba.status] || 'review';
  const banner = $('batch-banner');
  banner.hidden = false;
  banner.dataset.tone = tone;
  banner.innerHTML = `<span class="status-pill">${ba.status_zh}</span><p>${ba.message}</p>`;

  const counts = ba.counts;
  const cards = $('summary');
  cards.hidden = false;
  cards.innerHTML = [
    ['生产试片', ba.specimen_count],
    ['达标', counts.compliant],
    ['超限', counts.exceeded],
    ['待复核', counts.review],
    ['无解', counts.no_solution],
  ].map(([label, value]) => `<div><strong>${value}</strong><span>${label}</span></div>`).join('');

  const req = report.requisition;
  const reqText = req
    ? (req.mode === 'ratio'
        ? `比例 ${fmt(req.min_ratio, 4)} ~ ${fmt(req.max_ratio, 4)}`
        : `限用料质量 ${fmt(req.min_mass, 4)} ~ ${fmt(req.max_mass, 4)}`)
    : '未设领料范围（按 [0,1] 物理区间）';
  const agg = ba.aggregate_interval ? fmtInterval(ba.aggregate_interval[0], ba.aggregate_interval[1]) : '—';
  const slab = ba.slab && ba.slab.overlap_interval ? fmtInterval(ba.slab.overlap_interval[0], ba.slab.overlap_interval[1]) : '无交集';
  const cert = report.certification;
  const facts = [
    ['整批联合可行', ba.joint_feasible ? '是' : '否'],
    ['各片光谱可达聚合占比', agg],
    ['领料范围（归一到占比）', reqText],
    ['约束重叠区间', slab],
    ['可出具整批达标凭证', cert.certifiable ? '是' : '否'],
    ['阻断原因', cert.block_reasons.length ? cert.block_reasons.join('；') : '无'],
  ];
  $('batch-detail').innerHTML = facts.map(([k, v]) =>
    `<div class="fact"><span>${k}</span><strong>${v}</strong></div>`).join('')
    + `<div class="rule-note">判定规则：上界 ≤ 单片限额记<b>达标</b>；下界 &gt; 限额记<b>超限</b>；其余<b>待复核</b>。`
      + '整批无解或参考谱不可识别时，不出具任何单片达标结论；缺校准仪器的试片一律不得判达标。</div>';
}

function renderReport(report) {
  showError('');
  $('pkg-name').textContent = `${report.name}（${report.bands.length} 波段 · ${report.specimens.length} 片生产片）`;
  const fit = report.reference_fit;
  const badge = $('fit-badge');
  if (fit.identifiable) {
    badge.textContent = '参考谱已识别';
    badge.classList.remove('bad');
    $('identifiability').hidden = true;
  } else {
    badge.textContent = '参考谱不可识别';
    badge.classList.add('bad');
    const notice = $('identifiability');
    notice.hidden = false;
    notice.textContent = `${fit.reason}。当前交付的是达到最小总平方残差的规范解（两份参考均取训练均值谱），不得据此出具占比达标结论。`;
  }
  $('ref-meta').innerHTML =
    `<span>训练片 ${fit.training_rows} 条</span>`
    + `<span>比例均值 ${fmt(fit.mean_ratio, 4)} · 不同比例 ${fit.distinct_ratios} 种</span>`
    + `<span>总平方残差 SSE = ${fit.total_squared_residual.toExponential(3)}</span>`
    + `<span>端点/参考谱合同精度 ≤ 1e−8</span>`;
  drawRefChart(report);
  renderCalibration(report);
  renderSpecimens(report);
  renderBatch(report);
}

async function runPackage(pkg, sourceLabel) {
  $('run-status').textContent = `正在求解${sourceLabel}…`;
  try {
    const report = await postJson('quantitative/evaluate', pkg);
    renderReport(report);
    $('run-status').textContent = `求解完成：${report.batch_analysis.status_zh}`;
  } catch (error) {
    $('run-status').textContent = '求解失败';
    showError(error.message);
  }
}

$('load-example').addEventListener('click', async () => {
  $('run-status').textContent = '正在载入演示包…';
  try {
    const demo = await getJson('quantitative/example');
    await runPackage(demo, '演示双原料批');
  } catch (error) {
    showError(error.message);
  }
});

$('file').addEventListener('change', async (event) => {
  const file = event.target.files && event.target.files[0];
  if (!file) return;
  try {
    const text = await file.text();
    const pkg = JSON.parse(text);
    await runPackage(pkg, `导入包 ${file.name}`);
  } catch (error) {
    showError(`无法读取 JSON 数据包：${error.message}`);
  }
});

// 打开页面即载入内置确定性演示，便于直接核对。
window.addEventListener('DOMContentLoaded', () => {
  $('load-example').click();
});
