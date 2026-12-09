import {el, percentage, table} from './dom.js';

export const routes = {automatic: '自动判定', ambiguous: '多标签复核', empty: '空集合复核', no_support: '校准不足',
  unit_pending: '单位待确认'};
const unitNames = {decimal: '小数', percent: '百分数'};
const headings = ['工位', '真值/试料', '覆盖率', '复核率', '自动准确率'];
const reasons = {trial_support: '试批样本不足', calibration_support: '缺少有效工位校准', coverage: '覆盖率低于下限',
  review_load: '复核率超过上限', automatic_accuracy: '自动判定准确率未达标或缺少样本', unit_pending: '存在单位待确认光谱，确认前不能自动放行'};

function cards(summary) {
  const box = el('div', null, 'cards');
  for (const [name, value] of [['试料 / 已见真值', `${summary.samples} / ${summary.observed}`],
    ['覆盖率', percentage(summary.coverage)], ['人工复核率', percentage(summary.review_rate)],
    ['自动判定准确率', percentage(summary.automatic_accuracy)]]) {
    const card = el('div');
    card.append(el('span', name), el('strong', value));
    box.append(card);
  }
  return box;
}

function groupRows(report) {
  return Object.entries(report.instruments).map(([name, stats]) => [name, `${stats.observed}/${stats.samples}`,
    percentage(stats.coverage), percentage(stats.review_rate), percentage(stats.automatic_accuracy)]);
}

export function reportView(report, title, inspect) {
  const frag = document.createDocumentFragment();
  frag.append(el('h3', title), cards(report.overall), el('h3', '分工位证据'), table(headings, groupRows(report)));
  if (report.samples?.length) {
    const items = report.samples.map(sample => {
      const open = el('button', sample.id);
      open.type = 'button';
      open.addEventListener('click', () => inspect(sample));
      const unit = sample.unit_status === 'pending' ? '待确认' : unitNames[sample.unit] ?? sample.unit;
      return [open, sample.instrument, unit, sample.labels.join('、') || '∅', routes[sample.route], sample.truth ?? '待回报'];
    });
    frag.append(el('h3', '样本判定'), table(['试料', '工位', '读数单位', '预测集合', '去向', '真值'], items));
  }
  return frag;
}

export function judgeView(report) {
  const frag = document.createDocumentFragment();
  frag.append(el('h3', `封存回执判定 · 封存单位${unitNames[report.sealed_unit] ?? report.sealed_unit}`));
  const rows = report.samples.map(sample => [
    sample.id, sample.instrument,
    sample.unit_status === 'pending' ? '待确认' : unitNames[sample.unit] ?? sample.unit,
    (sample.raw_values ?? []).slice(0, 3).join('、'),
    sample.labels.join('、') || '∅', routes[sample.route],
    Object.entries(sample.probabilities ?? {}).sort((a, b) => b[1] - a[1])
      .map(([label, score]) => `${label} ${percentage(score)}`).join('、') || '—',
  ]);
  frag.append(table(['光谱', '工位', '读数单位', '原始读数（前 3 波段）', '预测集合', '去向', '材质概率'], rows));
  return frag;
}

export function comparisonView(report) {
  const frag = document.createDocumentFragment();
  frag.append(el('h3', `${report.pairs} 个同批配对样本`), table(headings, [
    ...groupRows(report.left).map(([name, ...stats]) => [`当前 · ${name}`, ...stats]),
    ...groupRows(report.right).map(([name, ...stats]) => [`对照 · ${name}`, ...stats]),
  ]), el('h3', '分流迁移'), table(['当前', '对照', '样本数'],
    report.transitions.map(item => [routes[item.before], routes[item.after], item.count])));
  if (report.changes.length) frag.append(el('h3', '判定发生变化的样本'), table(['试料', '工位', '当前', '对照', '真值'],
    report.changes.map(item => [item.id, item.instrument, item.before.join('、') || '∅', item.after.join('、') || '∅', item.truth])));
  return frag;
}

export function gateView(gate, receipt) {
  const frag = document.createDocumentFragment();
  if (receipt) {
    frag.append(el('p', receipt.id, 'receipt-id'));
    const download = el('a', '下载放行回执');
    download.href = `/api/releases/${receipt.id}`;
    download.download = `${receipt.id}.json`;
    frag.append(download);
  }
  frag.append(reportView(gate.metrics, gate.passed ? '达到放行条件' : '放行受阻'));
  if (gate.reasons.length) {
    const list = el('ul', null, 'gate-reasons');
    gate.reasons.forEach(reason => list.append(el('li', `${reason.instrument} · ${reasons[reason.check]}`, 'blocked')));
    frag.prepend(list);
  }
  return frag;
}
