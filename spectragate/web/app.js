import {byId as $, options} from './dom.js';
import {request} from './http.js';
import {comparisonView, gateView, judgeView, reportView} from './results.js';
import {spectrumView} from './spectrum.js';

let study;
let busy = false;
const picked = () => $('calibrations').value;
const value = id => $(id).valueAsNumber;
const endpoint = action => `studies/${study.id}/${action}`;

function renderStudy(next, modelId, calibrationId) {
  const changed = study?.id !== next.id;
  study = next;
  $('studies').value = next.id;
  $('study-title').textContent = next.name;
  $('study-info').textContent = `训练 ${next.splits.train} · 校准 ${next.splits.calibration} · 试批 ${next.splits.trial} · ${next.bands.length} 波段`;
  $('tick-bounds').textContent = `采样起点 ${next.earliest_trial} · 全部真值到达 ${next.final_truth}`;
  renderUnitSummary(next);
  if (changed) $('tick').value = next.earliest_trial;
  options($('models'), next.models.map(item => ({id: item.id, label: `收缩量 ${item.shrinkage} · ${item.id.slice(6, 14)}`})), '选择模型', modelId);
  const choices = next.calibrations.map(item => ({id: item.id, label: `失覆盖率 ${item.alpha} · ${item.id.slice(4, 12)}`}));
  options($('calibrations'), choices, '选择校准', calibrationId);
  options($('compare-choice'), choices, '选择对照');
  options($('releases'), next.releases.map(item => ({id: item.id, label: item.id.slice(8, 20)})), '打开已封存回执');
  if (changed) clearEvidence('选择候选模型与校准，开始试批评估。');
}

function renderUnitSummary(next) {
  const counts = next.unit_summary?.counts;
  const pending = next.unit_summary?.pending_samples ?? [];
  const unitLabel = {decimal: '小数', percent: '百分数', pending: '待确认'};
  $('unit-summary').textContent = counts
    ? `读数单位：小数 ${counts.decimal} 条 · 百分数 ${counts.percent} 条 · 待确认 ${counts.pending} 条`
      + (pending.length ? `（${pending.slice(0, 6).join('、')}${pending.length > 6 ? ' 等' : ''}）` : '')
    : '';
  $('pending-sample').value = pending[0] ?? '';
}

function clearEvidence(message) {
  const paragraph = document.createElement('p');
  paragraph.textContent = message;
  paragraph.className = 'subtle';
  show(paragraph);
}

function show(content) {
  $('result').replaceChildren(content);
  $('sample').hidden = true;
}

function refreshActions() {
  const hasPair = Boolean(study && picked());
  $('fit').querySelector('button').disabled = busy || !study;
  $('calibrate').querySelector('button').disabled = busy || !$('models').value;
  ['evaluate', 'gate', 'seal'].forEach(id => { $(id).disabled = busy || !hasPair; });
  $('compare').disabled = busy || !hasPair || !$('compare-choice').value || picked() === $('compare-choice').value;
  $('replay').querySelector('button').disabled = busy || !hasPair;
  for (const id of ['example', 'file', 'studies', 'models', 'calibrations', 'compare-choice', 'releases']) $(id).disabled = busy;
}

async function act(message, action) {
  if (busy) return;
  const status = $('status');
  status.className = '';
  status.value = '处理中…';
  busy = true;
  refreshActions();
  try {
    await action();
    status.value = message;
  } catch (error) {
    status.className = 'error';
    status.value = error.message;
    if (error.qualification) show(gateView(error.qualification));
  } finally {
    busy = false;
    refreshActions();
  }
}

async function updateList(chosen) {
  const studies = await request('studies');
  options($('studies'), studies.map(item => ({id: item.id, label: item.name})), '选择试批', chosen);
}

async function importBundle(bundle, raw = false) {
  const study = await request('studies', bundle, raw);
  await updateList(study.id);
  renderStudy(study);
}

function submit(id, message, action) {
  $(id).addEventListener('submit', event => {
    event.preventDefault();
    act(message, () => action(event));
  });
}

function showSample(sample) {
  $('sample').replaceChildren(spectrumView(sample));
  $('sample').hidden = false;
  $('sample').scrollIntoView({block: 'nearest'});
}

function policy() {
  return {min_coverage: value('min-coverage'), max_review_rate: value('max-review'),
    min_automatic_accuracy: value('min-accuracy'), min_rows: value('min-rows')};
}

$('example').onclick = () => act('已载入演示试批', async () => importBundle(await request('example')));
$('file').onchange = event => {
  const file = event.target.files[0];
  if (!file) return;
  event.target.value = '';
  act('导入完成', async () => {
    if (file.size > 8 * 1024 * 1024) throw new Error('光谱包最大 8 MiB');
    await importBundle(await file.text(), true);
  });
};
$('studies').onchange = () => {
  if ($('studies').value) act('已打开试批', async () => renderStudy(await request(`studies/${$('studies').value}`)));
  else if (study) $('studies').value = study.id;
};
$('models').onchange = refreshActions;
$('calibrations').onchange = () => { clearEvidence('校准已切换，重新运行评估以查看证据。'); refreshActions(); };
$('compare-choice').onchange = refreshActions;
submit('fit', '训练完成', async () => {
  const model = await request(endpoint('fit'), {shrinkage: value('shrinkage')});
  renderStudy(await request(`studies/${study.id}`), model.id);
});
submit('calibrate', '校准完成', async () => {
  const cal = await request(endpoint('calibrate'), {model_id: $('models').value, alpha: value('alpha')});
  renderStudy(await request(`studies/${study.id}`), cal.model_id, cal.id);
  const supported = Object.values(cal.groups).filter(item => item.supported).length;
  clearEvidence(`有效校准工位 ${supported} / ${Object.keys(cal.groups).length}。运行试批评估查看判定。`);
});
$('evaluate').onclick = () => act('评估完成', async () => {
  const calibration_id = picked();
  const output = await request(endpoint('evaluate'), {calibration_id});
  show(reportView(output, '完整试批', sample => act('已打开样本', async () => {
    showSample(await request(endpoint('inspect'), {calibration_id, sample_id: sample.id}));
  })));
});
$('compare').onclick = () => act('配对对比完成', async () => {
  show(comparisonView(await request(endpoint('compare'), {left: picked(), right: $('compare-choice').value})));
});
submit('replay', '回放完成', async () => {
  const report = await request(endpoint('replay'), {calibration_id: picked(), tick: value('tick')});
  show(reportView(report, `截点 ${report.tick} · ${report.pending_truth} 件真值待回报`, showSampleFromReplay));
});
function showSampleFromReplay(sample) {
  const panel = $('sample');
  const label = document.createElement('p');
  label.textContent = `${sample.id} · 截点内真值 ${sample.truth ?? '待回报'}`;
  panel.replaceChildren(label);
  panel.hidden = false;
  panel.scrollIntoView({block: 'nearest'});
}
submit('qualify', '放行条件已核对', async event => {
  const operation = event.submitter?.id === 'seal' ? 'releases' : 'gate';
  const result = await request(endpoint(operation), {calibration_id: picked(), policy: policy()});
  if (operation === 'releases') {
    renderStudy(await request(`studies/${study.id}`));
    $('releases').value = result.id;
    show(gateView(result.qualification, result));
  } else show(gateView(result));
});
$('releases').onchange = () => {
  const identifier = $('releases').value;
  if (identifier) act('已打开回执', async () => {
    const result = await request(`releases/${identifier}`);
    show(gateView(result.qualification, result));
  });
};
submit('unit-confirm', '读数单位已确认', async () => {
  const sample_id = $('pending-sample').value.trim();
  const unit = $('pending-unit').value;
  await request(endpoint('units'), {sample_id, unit});
  renderStudy(await request(`studies/${study.id}`));
});
submit('judge', '离线判定完成', async () => {
  const release_id = $('judge-release').value.trim();
  const sealed_unit = $('judge-unit').value;
  let samples;
  try {
    samples = JSON.parse($('judge-sample').value);
  } catch (error) {
    throw new Error('待判定光谱必须是合法 JSON 数组');
  }
  const result = await request(`releases/${release_id}/judge`, {sealed_unit, samples});
  show(judgeView(result));
});
act('请选择或导入试批', () => updateList());
