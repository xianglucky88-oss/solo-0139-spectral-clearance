import {el, percentage, table} from './dom.js';

export const routes = {automatic: '自动判定', ambiguous: '多标签复核', empty: '空集合复核', no_support: '校准不足'};
const headings = ['工位', '真值/试料', '覆盖率', '复核率', '自动准确率'];
const reasons = {trial_support: '试批样本不足', calibration_support: '缺少有效工位校准', coverage: '覆盖率低于下限',
  review_load: '复核率超过上限', automatic_accuracy: '自动判定准确率未达标或缺少样本'};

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

function specimenCards(summary) {
  const uncovered = summary.eligible - summary.covered;
  const box = el('div', null, 'cards');
  for (const [name, value] of [['有真值且具备校准支撑', String(summary.eligible)],
    ['未覆盖标本', String(uncovered)], ['覆盖率', percentage(summary.coverage)],
    ['标本 / 已见真值', `${summary.samples} / ${summary.observed}`]]) {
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
      return [open, sample.instrument, sample.labels.join('、') || '∅', routes[sample.route], sample.truth ?? '待回报'];
    });
    frag.append(el('h3', '样本判定'), table(['试料', '工位', '预测集合', '去向', '真值'], items));
  }
  return frag;
}

export function specimenView(report, title, inspect) {
  const frag = document.createDocumentFragment();
  frag.append(el('h3', title), specimenCards(report.overall),
    el('h3', '分工位证据（按独立标本计数）'),
    table(['工位', '有真值/标本', '覆盖率', '复核率', '自动准确率'], groupRows(report)));
  if (report.specimens?.length) {
    const items = report.specimens.map(specimen => {
      const open = el('button', specimen.specimen);
      open.type = 'button';
      open.addEventListener('click', () => inspect(specimen));
      return [open, specimen.instrument, specimen.scan_count, specimen.labels.join('、') || '∅',
        routes[specimen.route], specimen.truth ?? '待回报'];
    });
    frag.append(el('h3', '标本处置（同一工位每件标本一项）'),
      table(['标本', '工位', '有效扫描', '候选材质', '去向', '真值'], items));
  }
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
  const title = gate.passed ? '达到放行条件' : '放行受阻';
  frag.append(gate.metrics.granularity === 'specimen'
    ? specimenView(gate.metrics, title) : reportView(gate.metrics, title));
  if (gate.reasons.length) {
    const list = el('ul', null, 'gate-reasons');
    gate.reasons.forEach(reason => list.append(el('li', `${reason.instrument} · ${reasons[reason.check]}`, 'blocked')));
    frag.prepend(list);
  }
  return frag;
}
