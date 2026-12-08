import {el, percentage, table} from './dom.js';
import {routes} from './results.js';

function svg(tag, attributes) {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  Object.entries(attributes).forEach(([key, value]) => node.setAttribute(key, value));
  return node;
}

export function spectrumView(sample) {
  const chart = svg('svg', {viewBox: '0 0 600 150', class: 'spectrum', role: 'img', 'aria-label': '样本反射光谱'});
  const low = Math.min(...sample.values);
  const span = Math.max(...sample.values) - low;
  const first = sample.bands[0];
  const last = sample.bands.at(-1);
  for (const height of [25, 55, 85, 115]) chart.append(svg('line', {x1: 32, x2: 568, y1: height, y2: height, stroke: '#cbd8ca'}));
  const points = sample.values.map((value, index) => `${32 + 536 * (sample.bands[index] - first) / (last - first)},${span ? 115 - 90 * (value - low) / span : 70}`);
  chart.append(svg('polyline', {points: points.join(' '), fill: 'none', stroke: '#235641', 'stroke-width': 2.5}));
  for (const [band, x, anchor] of [[first, 32, 'start'], [last, 568, 'end']]) {
    const label = svg('text', {x, y: 137, 'text-anchor': anchor, fill: '#52675f', 'font-size': 12});
    label.textContent = `${band} nm`;
    chart.append(label);
  }
  const frag = document.createDocumentFragment();
  frag.append(el('h3', `${sample.id} · ${routes[sample.route]}`), chart,
    el('p', `真值 ${sample.truth ?? '待回报'} · 预测集合 ${sample.labels.join('、') || '∅'} · 校准阈值 ${sample.calibration?.threshold?.toFixed(5) ?? '证据不足'}`, 'subtle'),
    table(['材质', '模型分数'], Object.entries(sample.probabilities).sort((a, b) => b[1] - a[1]).map(([label, score]) => [label, percentage(score)])));
  return frag;
}
