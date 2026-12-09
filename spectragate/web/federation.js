/* 多工位联邦试验控制台：登记工位、创建/运行试验、集中对照、封存与下载。 */
(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const state = { stations: [], trial: null, receipt: null, control: null, controlStudy: null };

  function log(message, detail) {
    const line = typeof message === 'string' ? message : JSON.stringify(message, null, 2);
    $('log').textContent += `\n[${new Date().toLocaleTimeString()}] ${line}` +
      (detail !== undefined ? `\n${JSON.stringify(detail, null, 2)}` : '');
  }

  async function api(path, body, method) {
    const options = { method: method || (body === undefined ? 'GET' : 'POST'),
      headers: {} };
    if (body !== undefined) {
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    const response = await fetch(`/api/${path}`, options);
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      const error = new Error(data?.error || `请求失败（${response.status}）`);
      error.status = response.status;
      error.data = data;
      throw error;
    }
    return data;
  }

  const STATUS_TEXT = {
    incomplete: '未完成：尚有登记工位数据未交齐',
    gate_passed: '已完成：门禁通过，可封存',
    blocked: '已完成但门禁未通过',
    sealed: '已封存：放行回执已生成',
  };

  function renderStations() {
    const tbody = $('station-rows');
    if (!state.stations.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="blank">尚未登记工位</td></tr>';
    } else {
      tbody.innerHTML = state.stations.map((s) => `
        <tr><td>${escapeHtml(s.name)}<br><code>${escapeHtml(s.station_id)}</code></td>
        <td>${escapeHtml(s.base_url || '（进程内）')}</td>
        <td>${s.counts.train}</td><td>${s.counts.calibration}</td><td>${s.counts.trial}</td>
        <td><code>${escapeHtml(String(s.manifest_digest).slice(0, 16))}</code></td></tr>`).join('');
    }
    const pick = $('station-pick');
    if (!state.stations.length) {
      pick.innerHTML = '<legend>参与工位（至少一个）</legend><p class="blank">先登记工位</p>';
      return;
    }
    pick.innerHTML = '<legend>参与工位（至少一个）</legend>' + state.stations.map((s) => `
      <label class="pick-item"><input type="checkbox" name="station" value="${escapeHtml(s.station_id)}" checked>
        ${escapeHtml(s.name)} <code>${escapeHtml(s.station_id)}</code>
        <span class="hint">训练 ${s.counts.train} / 校准 ${s.counts.calibration} / 试批 ${s.counts.trial}</span></label>`).join('');
  }

  function selectedStations() {
    return Array.from(document.querySelectorAll('input[name="station"]:checked')).map((el) => el.value);
  }

  function policyFromForm() {
    return {
      min_coverage: $('min-coverage').valueAsNumber,
      max_review_rate: $('max-review').valueAsNumber,
      min_automatic_accuracy: $('min-accuracy').valueAsNumber,
      min_rows: $('min-rows').valueAsNumber,
    };
  }

  function renderTrial() {
    const trial = state.trial;
    if (!trial) return;
    $('trial-status').textContent = `${trial.id} · ${STATUS_TEXT[trial.status] || trial.status}`;
    const pre = $('trial-detail');
    pre.hidden = false;
    const summary = {
      id: trial.id, status: trial.status, config: trial.config,
      completeness: trial.completeness, missing: trial.missing,
      gate_passed: trial.gate?.passed, gate_reasons: trial.gate?.reasons,
      overall: trial.report?.overall, calibration_groups: trial.calibration?.groups,
      seal_id: trial.seal_id,
    };
    pre.textContent = JSON.stringify(summary, null, 2);
    $('run-btn').disabled = false;
    $('compare-btn').disabled = !trial.report;
    $('seal-btn').disabled = trial.status !== 'gate_passed' && trial.status !== 'sealed';
    if (trial.status === 'sealed' && trial.seal_id) {
      $('seal-status').textContent = `试验已封存：${trial.seal_id}`;
      $('seal-btn').disabled = false;
    }
  }

  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, (ch) => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
  }

  async function refreshStations() {
    const data = await api('federation/stations');
    state.stations = data.stations;
    renderStations();
  }

  $('register-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const payload = { base_url: $('station-url').value.trim() };
    if ($('station-id').value.trim()) payload.station_id = $('station-id').value.trim();
    if ($('station-name').value.trim()) payload.name = $('station-name').value.trim();
    try {
      const record = await api('federation/stations', payload);
      log(`工位已登记：${record.station_id}（清单 ${record.manifest.length} 条，原始值不外传）`);
      $('station-url').value = '';
      await refreshStations();
    } catch (error) {
      log(`登记失败：${error.message}`);
    }
  });

  $('trial-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const stationIds = selectedStations();
    if (!stationIds.length) { log('请至少选择一个参与工位'); return; }
    const payload = {
      name: $('trial-name').value.trim() || '多工位材料同场试验',
      station_ids: stationIds,
      shrinkage: $('shrinkage').valueAsNumber,
      alpha: $('alpha').valueAsNumber,
      policy: policyFromForm(),
    };
    try {
      state.trial = await api('federation/trials', payload);
      state.receipt = null;
      renderTrial();
      log(`试验已创建：${state.trial.id}，当前状态 ${state.trial.status}（登记贡献未交齐前为 incomplete）`);
    } catch (error) {
      log(`创建试验失败：${error.message}`, error.data);
    }
  });

  $('run-btn').addEventListener('click', async () => {
    if (!state.trial) return;
    $('run-btn').disabled = true;
    try {
      state.trial = await api(`federation/trials/${state.trial.id}/run`, {});
      renderTrial();
      if (state.trial.status === 'incomplete') {
        log('试验未完成，缺失明细见下方', state.trial.completeness.missing);
      } else {
        log(`联邦试验完成：${state.trial.report.samples.length} 条试批样本，状态 ${state.trial.status}`);
      }
    } catch (error) {
      $('run-btn').disabled = false;
      if (error.status === 409 && error.data?.trial) {
        state.trial = error.data.trial;
        renderTrial();
        log(`运行被拒绝：${error.message}`, error.data.trial.completeness.missing);
      } else {
        log(`运行失败：${error.message}`);
      }
    }
  });

  async function runCentralControl(config) {
    if (!state.controlStudy) {
      const bundle = await api('example');
      const study = await api('studies', bundle);
      state.controlStudy = study.id;
      state.controlBundle = bundle;
    }
    const prefix = `studies/${state.controlStudy}`;
    const fit = await api(`${prefix}/fit`, { shrinkage: config.shrinkage });
    const cal = await api(`${prefix}/calibrate`, { model_id: fit.id, alpha: config.alpha });
    return api(`${prefix}/evaluate`, { calibration_id: cal.id });
  }

  $('compare-btn').addEventListener('click', async () => {
    if (!state.trial?.report) return;
    $('compare-btn').disabled = true;
    try {
      const config = state.trial.config;
      const control = await runCentralControl(config);
      state.control = control;
      const controlById = new Map(control.samples.map((s) => [s.id, s]));
      let maxError = 0;
      const mismatches = [];
      for (const fed of state.trial.report.samples) {
        const ctrl = controlById.get(fed.id);
        for (const [label, probability] of Object.entries(fed.probabilities)) {
          maxError = Math.max(maxError, Math.abs(probability - ctrl.probabilities[label]));
        }
        const fedRoute = [fed.route, fed.labels.join('|'), fed.automatic_label || ''];
        const ctrlRoute = [ctrl.route, ctrl.labels.join('|'), ctrl.automatic_label || ''];
        if (fedRoute[0] !== ctrlRoute[0] || fedRoute[1] !== ctrlRoute[1] || fedRoute[2] !== ctrlRoute[2]) {
          mismatches.push({ id: fed.id, fed: fedRoute, control: ctrlRoute });
        }
      }
      const within = maxError <= 1e-8;
      log(`集中对照（同一数据包与配置）：${control.samples.length} 条样本，材质概率最大绝对误差 ${maxError.toExponential(3)}` +
        `（限 1e-8，${within ? '通过' : '超差'}）；复核去向不一致 ${mismatches.length} 条；` +
        `联邦门禁 passed=${state.trial.gate?.passed}，试验状态=${state.trial.status}`);
      $('trial-status').textContent += ` ｜ 对照最大误差 ${maxError.toExponential(3)}，去向差异 ${mismatches.length}`;
      if (mismatches.length) log('去向差异明细', mismatches.slice(0, 10));
    } catch (error) {
      log(`对照失败：${error.message}`);
    } finally {
      $('compare-btn').disabled = false;
    }
  });

  $('seal-btn').addEventListener('click', async () => {
    if (!state.trial) return;
    $('seal-btn').disabled = true;
    try {
      state.receipt = await api(`federation/trials/${state.trial.id}/seal`, {});
      state.trial = await api(`federation/trials/${state.trial.id}`);
      renderTrial();
      $('seal-status').textContent = `封存成功：${state.receipt.id}（重复请求得到同一标识）`;
      $('seal-detail').hidden = false;
      $('seal-detail').textContent = JSON.stringify({
        id: state.receipt.id, study_id: state.receipt.study_id,
        model_id: state.receipt.model_id, calibration_id: state.receipt.calibration_id,
        passed: state.receipt.qualification.passed, policy: state.receipt.qualification.policy,
        stations: state.receipt.federation?.stations?.map((s) => s.station_id),
      }, null, 2);
      $('download-btn').disabled = false;
      log(`封存件已生成：${state.receipt.id}，可经 GET /api/releases/{id} 跨重启取回`);
    } catch (error) {
      $('seal-btn').disabled = false;
      if (error.status === 409 && error.data?.trial) {
        state.trial = error.data.trial;
        renderTrial();
        log(`封存被拒绝：${error.message}`, error.data.trial?.completeness?.missing || error.data.qualification?.reasons);
      } else {
        log(`封存失败：${error.message}`);
      }
    }
  });

  $('download-btn').addEventListener('click', () => {
    if (!state.receipt) return;
    const blob = new Blob([JSON.stringify(state.receipt, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = `${state.receipt.id}.json`;
    anchor.click();
    URL.revokeObjectURL(url);
    log('封存件 JSON 已下载，可复制到工位本地用于离线判定。');
  });

  refreshStations().catch((error) => log(`读取工位列表失败：${error.message}`));
})();
