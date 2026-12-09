import {el, table} from './dom.js';

const ROUTE_TEXT = {
  automatic: '自动判定',
  ambiguous: '多标签集合 · 人工复核',
  empty: '空集合 · 人工复核',
  no_support: '缺少有效校准 · 人工复核',
};

const REASON_TEXT = {
  automatic: '单元素预测集合，自动判定',
  ambiguous_set: '多元素预测集合，转人工复核',
  empty_set: '预测集合为空，转人工复核',
  mask_unregistered: '遮蔽组合未在该工位登记，转人工复核',
  calibration_missing: '该工位与遮蔽组合缺少独立校准，转人工复核',
  calibration_unsupported: '校准有限样本阈值无效，转人工复核',
};

function probability(value) {
  if (value == null) return '—';
  return Math.abs(value) < 1e-4 && value !== 0 ? value.toExponential(2) : value.toFixed(4);
}

export function partialView(result) {
  const frag = document.createDocumentFragment();
  const route = result.route ?? result.case?.route;
  frag.append(el('h3', `标本 ${result.specimen} · ${ROUTE_TEXT[route] ?? route ?? '判定'}`));
  const reason = result.reason ?? result.case?.reason;
  const text = result.reason_text ?? result.case?.reason_text ?? REASON_TEXT[reason] ?? reason;
  frag.append(el('p', text, result.disposition === 'automatic' ? 'subtle' : 'blocked'));

  const mask = result.mask ?? result.case?.mask;
  if (mask) {
    const wavelengths = (mask.wavelengths || []).map(w => `${w}nm`).join('、') || '—';
    const observed = result.observed_indices?.length ?? result.case?.observed_indices?.length ?? 0;
    frag.append(el('p',
      `遮蔽位置 #${(mask.indices || []).join('、') || '∅'}（${wavelengths}）；实测 ${observed} 个波段，缺测占位值不参与推断。`,
      'subtle'));
  }

  const candidates = result.candidates ?? result.case?.candidates ?? [];
  if (candidates.length) {
    frag.append(table(['材质候选', '类后验概率', '失配分数 1−p'],
      candidates.map(item => [item.label, probability(item.probability),
        item.mismatch == null ? '—' : item.mismatch.toFixed(6)])));
  }

  const rule = result.calibration ?? result.case?.calibration;
  if (rule && rule.threshold != null) {
    frag.append(el('p',
      `同遮蔽独立校准阈值 ${rule.threshold.toFixed(6)}（有限样本秩 ${rule.rank}/${rule.samples}）；预测集合：${(result.labels ?? result.case?.labels ?? []).join('、') || '∅'}`,
      'subtle'));
  } else if (rule) {
    frag.append(el('p', `同遮蔽校准样本 ${rule.samples}，秩 ${rule.rank} 超出支持范围，阈值为空。`, 'blocked'));
  } else {
    frag.append(el('p', '没有可用的同遮蔽校准阈值，未形成自动预测集合。', 'subtle'));
  }

  if (result.release_id) frag.append(el('p', `对应封存回执 ${result.release_id}`, 'receipt-id'));
  return frag;
}

export function registryView(registry) {
  const frag = document.createDocumentFragment();
  frag.append(el('h3', '已登记遮蔽组合'));
  const entries = registry?.entries ?? [];
  if (!entries.length) {
    frag.append(el('p', '尚未登记任何工位的遮蔽组合；未登记组合的提交将转人工复核。', 'subtle'));
    return frag;
  }
  frag.append(table(['工位', '遮蔽波段序号', '波长', '组合标识'],
    entries.flatMap(entry => entry.masks.map(mask => [
      entry.instrument, mask.indices.join('、') || '∅',
      (mask.wavelengths || []).join('、'), mask.key]))));
  return frag;
}

export function calibrationView(cal) {
  const frag = document.createDocumentFragment();
  frag.append(el('h3', `${cal.instrument} · 遮蔽 #${cal.mask.indices.join('、') || '∅'} 校准完成`));
  const rule = cal.rule;
  frag.append(el('p',
    `校准分区 ${cal.partition} · 样本 ${rule.samples} · 秩 ${rule.rank} · ` +
    (rule.supported ? `有效阈值 ${rule.threshold.toFixed(6)}` : '阈值为空（样本不足以支持目标失覆盖率）'),
    rule.supported ? 'subtle' : 'blocked'));
  frag.append(el('p', `校准标识 ${cal.id}`, 'receipt-id'));
  return frag;
}

export function partialSealView(receipt) {
  const frag = document.createDocumentFragment();
  frag.append(el('h3', '部分光谱判定已封存'));
  frag.append(el('p', receipt.id, 'receipt-id'));
  const link = document.createElement('a');
  link.href = `/api/partial-releases/${receipt.id}`;
  link.textContent = '打开部分封存回执 JSON';
  link.download = `${receipt.id}.json`;
  frag.append(link);
  frag.append(el('p',
    `模型 ${receipt.model_id} · 独立校准 ${receipt.calibrations.length} 组 · 标本判定 ${receipt.cases.length} 条 · 登记簿工位 ${receipt.registry.entries.length} 个`,
    'subtle'));
  if (receipt.qualification) {
    frag.append(el('p', receipt.qualification.passed ? '封存时分工位×组合门禁通过。' : '封存时门禁未通过。',
      receipt.qualification.passed ? 'subtle' : 'blocked'));
  }
  return frag;
}
