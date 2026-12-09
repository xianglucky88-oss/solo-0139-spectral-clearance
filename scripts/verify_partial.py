"""Bounded production verification for registered-mask partial-spectrum adjudication.

Run:  python3 -B -m scripts.verify_partial all

The script drives the real HTTP stack on a temporary SQLite store and checks:
  * sealed partial models carry per-material regularized joint Gaussians,
    wavelengths and per-band noise scales;
  * served class probabilities equal an independent marginal-Gaussian
    posterior (Gauss-Jordan reference) to absolute error <= 1e-9, and
    placeholder values at missing positions are irrelevant;
  * per-station registered mask combinations and independent same-mask
    calibration thresholds drive disposition (unregistered / missing
    calibration / unsupported -> manual review);
  * one specimen maps to exactly one spectrum;
  * sealing survives process restart and specimen queries return the model,
    candidates and disposition reason;
  * the original full-spectrum workflow still runs.
"""
import argparse
import json
import math
import platform
import tempfile
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from spectragate.server import make_server

POLICY = dict(min_coverage=.8, max_review_rate=.55, min_automatic_accuracy=.8, min_rows=12)
TOL = 1e-9


@contextmanager
def serve(database):
    with make_server('127.0.0.1', 0, database) as server:
        thread = Thread(target=server.serve_forever, args=(.04,), daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            thread.join()


def call(base, path, payload=None, expect=200):
    body = None if payload is None else json.dumps(payload).encode()
    request = Request(f'{base}{path}', data=body, headers={'Content-Type': 'application/json'})
    try:
        response = urlopen(request, timeout=10)
    except HTTPError as error:
        response = error
    with response:
        data = response.read()
        assert response.status == expect, (path, response.status, data[:800])
        return json.loads(data) if response.headers.get_content_type() == 'application/json' else data


# ---------------------------------------------------------------------------
# Independent reference: marginal Gaussian posterior via Gauss-Jordan inverse.
# ---------------------------------------------------------------------------

def reference_logpdf(values, mean, covariance):
    m = len(values)
    matrix = [list(covariance[i]) + [1.0 if i == j else 0.0 for j in range(m)]
              for i in range(m)]
    log_det = 0.0
    for col in range(m):
        pivot = max(range(col, m), key=lambda row: abs(matrix[row][col]))
        assert abs(matrix[pivot][col]) > 1e-14, 'reference covariance singular'
        if pivot != col:
            matrix[col], matrix[pivot] = matrix[pivot], matrix[col]
        pivot_value = matrix[col][col]
        log_det += math.log(abs(pivot_value))
        for j in range(col, 2 * m):
            matrix[col][j] /= pivot_value
        for row in range(m):
            if row == col:
                continue
            factor = matrix[row][col]
            if factor:
                for j in range(col, 2 * m):
                    matrix[row][j] -= factor * matrix[col][j]
    inverse = [row[m:] for row in matrix]
    delta = [values[i] - mean[i] for i in range(m)]
    quadratic = sum(delta[i] * sum(inverse[i][j] * delta[j] for j in range(m)) for i in range(m))
    return -0.5 * (m * math.log(2.0 * math.pi) + log_det + quadratic)


def reference_posterior(model, observed_indices, values):
    log_weights = {}
    for profile in model['profiles']:
        mean = [profile['mean'][i] for i in observed_indices]
        covariance = [[profile['covariance'][i][j] for j in observed_indices]
                      for i in observed_indices]
        log_weights[profile['label']] = math.log(model['priors'][profile['label']]) + \
            reference_logpdf(values, mean, covariance)
    maximum = max(log_weights.values())
    weights = {label: math.exp(score - maximum) for label, score in log_weights.items()}
    total = sum(weights.values())
    return {label: weight / total for label, weight in weights.items()}


def assert_probabilities_match(actual, expected, label):
    assert set(actual) == set(expected), (label, set(actual), set(expected))
    worst = max(abs(actual[key] - expected[key]) for key in expected)
    assert worst <= TOL, (label, worst, actual, expected)
    return worst


def run_scenario(base, database):
    result = {}
    bundle = call(base, '/api/example')
    study = call(base, '/api/studies', bundle)
    prefix = f"/api/studies/{study['id']}/"
    bands = bundle['bands']
    trial = [row for row in bundle['samples'] if row['split'] == 'trial']

    # 1. Sealable joint-Gaussian partial model --------------------------------
    pm = call(base, prefix + 'partial-fit', {'shrinkage': .35})
    assert pm['id'].startswith('pmodel-')
    assert call(base, prefix + 'partial-fit', {'shrinkage': .35}) == pm
    study_view = call(base, prefix[:-1])
    assert any(item['id'] == pm['id'] and item['bands'] == len(bands)
               and item['shrinkage'] == .35 for item in study_view['partial_models'])
    assert study_view['mask_registry']['entries'] == []
    assert pm['bands'] == pm['wavelengths'] == bands
    assert len(pm['noise_scales']) == len(bands) and all(v > 0 for v in pm['noise_scales'])
    assert abs(sum(pm['priors'].values()) - 1) < 1e-12
    labels = [profile['label'] for profile in pm['profiles']]
    assert labels == sorted({row['label'] for row in bundle['samples'] if row['split'] == 'train'})
    for profile in pm['profiles']:
        cov = profile['covariance']
        assert len(profile['mean']) == len(cov) == len(bands)
        assert all(len(row) == len(bands) for row in cov)
        assert all(cov[i][i] > 0 for i in range(len(bands)))
        assert max(abs(cov[i][j] - cov[j][i]) for i in range(len(bands))
                   for j in range(len(bands))) < 1e-12
    verified = call(base, prefix + 'partial-verify', {'model_id': pm['id']})
    assert verified['matches'] and verified['max_cov_diff'] < 1e-12, verified
    result['partial_fit'] = {'id': pm['id'], 'classes': len(labels), 'bands': len(bands),
                             'noise': [round(v, 5) for v in pm['noise_scales']],
                             'refit_max_cov_diff': verified['max_cov_diff']}

    # 2. Numerical posterior consistency across masks and rows ----------------
    numeric_cases = [
        ([], trial[0]),
        ([0], next(row for row in trial if row['instrument'] == '棱镜台')),
        ([1, 4], next(row for row in trial if row['instrument'] == '棱镜台' and row['label'] == '硅质')),
        ([0, 3], next(row for row in trial if row['instrument'] == '折镜台' and row['label'] == '树脂')),
        ([2, 5], next(row for row in trial if row['instrument'] == '折镜台')),
        ([0, 1, 2, 3, 4], next(row for row in trial if row['instrument'] == '棱镜台' and row['label'] == '合金')),
    ]
    worst_overall = 0.0
    for index, (mask_indices, row) in enumerate(numeric_cases):
        observed = [i for i in range(len(bands)) if i not in set(mask_indices)]
        observed_values = [row['values'][i] for i in observed]
        payload_values = list(row['values'])
        for missing in mask_indices:
            payload_values[missing] = None if index % 2 else 0.0  # placeholder!
        case = call(base, prefix + 'partial-cases', {
            'specimen': f'numeric-{index:02d}', 'instrument': row['instrument'],
            'model_id': pm['id'], 'mask': mask_indices, 'values': payload_values})
        reference = reference_posterior(pm, observed, observed_values)
        worst = assert_probabilities_match(case['probabilities'], reference,
                                           f'numeric-{index} mask={mask_indices}')
        worst_overall = max(worst_overall, worst)
        for candidate in case['candidates']:
            assert abs(candidate['probability'] - case['probabilities'][candidate['label']]) < 1e-15
        # Alias endpoint must agree too.
        alias = call(base, prefix + 'partial/inspect', {
            'specimen': f'alias-{index:02d}', 'instrument': row['instrument'],
            'model_id': pm['id'], 'occluded': mask_indices,
            'observed_bands': [bands[i] for i in observed],
            'observed_values': observed_values})
        assert_probabilities_match(alias['probabilities'], reference, f'alias-{index}')
    result['probability_max_abs_error'] = worst_overall
    assert worst_overall <= TOL

    # Direct placeholder invariance (different garbage at missing slots).
    from spectragate.partial_math import posterior_probabilities as server_posterior
    from spectragate.partial_mask import parse_observation
    body_a = {'values': [0.64, 0.0, 0.70, 0.49, 0.0, 0.28], 'mask': [1, 4]}
    body_b = {'values': [0.64, 1e6, 0.70, 0.49, -1e6, 0.28], 'mask': [1, 4]}
    mask_a, idx_a, val_a = parse_observation(body_a, bands)
    mask_b, idx_b, val_b = parse_observation(body_b, bands)
    pa, _ = server_posterior(pm, idx_a, val_a)
    pb, _ = server_posterior(pm, idx_b, val_b)
    assert mask_a['key'] == mask_b['key'] == 'mask-c9a950947c453853'
    assert max(abs(pa[k] - pb[k]) for k in pa) == 0.0

    # 3. Register approved occlusion combinations per station -------------------
    registry = call(base, prefix + 'mask-registry', {'entries': [
        {'instrument': '棱镜台', 'masks': [[1, 4], [0, 3]]},
        {'instrument': '折镜台', 'mask': [2, 5]}]})
    assert registry['id'].startswith('maskreg-')
    repeat_registry = call(base, prefix + 'mask-registry', {'entries': [
        {'instrument': '棱镜台', 'masks': [[1, 4], [0, 3]]},
        {'instrument': '折镜台', 'mask': [2, 5]}]})
    assert repeat_registry == registry
    assert call(base, prefix + 'mask-registry') == registry
    assert call(base, prefix + 'masks')['entries'] == registry['entries']
    result['mask_registry'] = {e['instrument']: [m['key'] for m in e['masks']]
                               for e in registry['entries']}

    # 4. Independent same-mask calibration per combination ---------------------
    cal_14 = call(base, prefix + 'partial-calibrate',
                  {'model_id': pm['id'], 'instrument': '棱镜台', 'mask': [1, 4], 'alpha': .12})
    assert cal_14['rule']['samples'] == 57 and cal_14['rule']['rank'] == 52
    assert cal_14['rule']['supported'] and cal_14['rule']['threshold'] is not None
    cal_03 = call(base, prefix + 'partial-calibrate',
                  {'model_id': pm['id'], 'instrument': '棱镜台', 'mask': [0, 3], 'alpha': .12})
    assert cal_03['rule']['rank'] == 52 and cal_03['rule']['threshold'] is not None
    cal_25 = call(base, prefix + 'partial-calibrate',
                  {'model_id': pm['id'], 'instrument': '折镜台', 'mask': [2, 5], 'alpha': .12})
    assert cal_25['rule']['samples'] == 57
    cal_thin = call(base, prefix + 'partial-calibrate',
                     {'model_id': pm['id'], 'instrument': '棱镜台', 'mask': [1, 4], 'alpha': .01})
    assert cal_thin['rule']['supported'] is False and cal_thin['rule']['threshold'] is None
    assert cal_thin['rule']['rank'] == 58
    all_cal = call(base, prefix + 'partial-calibrate-all', {'model_id': pm['id'], 'alpha': .12})
    assert all_cal['count'] == 3
    # Wavelength-spelled registration/calibration canonicalizes identically.
    cal_wl = call(base, prefix + 'partial-calibrate',
                  {'model_id': pm['id'], 'instrument': '折镜台',
                   'mask': [bands[2], bands[5]], 'alpha': .12})
    assert cal_wl['mask_key'] == cal_25['mask_key']
    assert cal_wl['id'] == cal_25['id']  # same canonical document -> same content id
    result['partial_calibrations'] = {c['id']: {'station': c['instrument'], 'mask': c['mask_key'],
                                                'rule': c['rule']}
                                      for c in (cal_14, cal_03, cal_25, cal_thin)}

    # 5. Disposition paths ----------------------------------------------------
    happy_row = next(row for row in trial
                     if row['instrument'] == '棱镜台' and row['label'] == '硅质')
    happy_values = list(happy_row['values'])
    happy_values[1] = None
    happy_values[4] = 0.0  # placeholder at the other occluded position, must be ignored
    happy = call(base, prefix + 'partial-cases', {
        'specimen': 'happy-001', 'instrument': '棱镜台', 'model_id': pm['id'],
        'calibration_id': cal_14['id'], 'mask': [1, 4], 'values': happy_values})
    assert happy['registered'] is True
    assert happy['reason'] in ('automatic', 'ambiguous_set', 'empty_set')
    assert happy['route'] == {'automatic': 'automatic', 'ambiguous_set': 'ambiguous',
                              'empty_set': 'empty'}[happy['reason']]
    if happy['reason'] == 'automatic':
        assert happy['labels'] == [happy['automatic_label']]
    ref_happy = reference_posterior(
        pm, [i for i in range(len(bands)) if i not in (1, 4)],
        [happy_row['values'][i] for i in range(len(bands)) if i not in (1, 4)])
    assert_probabilities_match(happy['probabilities'], ref_happy, 'happy')
    result['happy_disposition'] = {'route': happy['route'], 'reason': happy['reason'],
                                   'labels': happy['labels'], 'probabilities': happy['probabilities']}

    # Auto lookup of the unique calibration for mask [0,3].
    auto_row = next(row for row in trial if row['instrument'] == '棱镜台')
    auto = call(base, prefix + 'partial-cases', {
        'specimen': 'auto-001', 'instrument': '棱镜台', 'model_id': pm['id'],
        'mask': [0, 3], 'values': auto_row['values']})
    assert auto['calibration_id'] == cal_03['id']
    assert auto['reason'] in ('automatic', 'ambiguous_set', 'empty_set')

    # Registered combo without calibration -> manual review.
    call(base, prefix + 'mask-registry', {'instrument': '棱镜台', 'mask': [2]})
    missing_cal = call(base, prefix + 'partial-cases', {
        'specimen': 'missing-cal-001', 'instrument': '棱镜台', 'model_id': pm['id'],
        'mask': [2], 'values': next(row for row in trial if row['instrument'] == '棱镜台')['values']})
    assert missing_cal['reason'] == 'calibration_missing'
    assert missing_cal['disposition'] == 'manual_review' and missing_cal['route'] == 'no_support'
    assert len(missing_cal['candidates']) == len(labels)

    # Unregistered combination -> manual review but candidates are still given.
    unreg = call(base, prefix + 'partial-cases', {
        'specimen': 'unregistered-001', 'instrument': '折镜台', 'model_id': pm['id'],
        'mask': [0, 1], 'values': next(row for row in trial if row['instrument'] == '折镜台')['values']})
    assert unreg['reason'] == 'mask_unregistered'
    assert unreg['disposition'] == 'manual_review'
    assert [c['label'] for c in unreg['candidates']] == sorted(
        unreg['probabilities'], key=lambda k: -unreg['probabilities'][k])
    unknown_station = call(base, prefix + 'partial-cases', {
        'specimen': 'station-x-001', 'instrument': '未知工位', 'model_id': pm['id'],
        'mask': [0], 'values': bundle['samples'][0]['values']})
    assert unknown_station['reason'] == 'mask_unregistered'

    # Unsupported (thin) calibration -> manual review.
    thin_case = call(base, prefix + 'partial-cases', {
        'specimen': 'thin-case-001', 'instrument': '棱镜台', 'model_id': pm['id'],
        'calibration_id': cal_thin['id'], 'mask': [1, 4],
        'values': happy_row['values']})
    assert thin_case['reason'] == 'calibration_unsupported'
    assert thin_case['route'] == 'no_support'

    # The original /inspect entry now bridges masked sample inspection by sample_id.
    bridge_row = next(row for row in trial
                      if row['instrument'] == '棱镜台' and row['label'] == '硅质'
                      and row['id'] != happy_row['id'])
    bridged = call(base, prefix + 'inspect', {
        'sample_id': bridge_row['id'], 'model_id': pm['id'],
        'calibration_id': cal_14['id'], 'mask': [1, 4]})
    assert bridged['specimen'] == bridge_row['specimen']
    assert bridged['mask']['indices'] == [1, 4]
    bridge_ref = reference_posterior(
        pm, [i for i in range(len(bands)) if i not in (1, 4)],
        [bridge_row['values'][i] for i in range(len(bands)) if i not in (1, 4)])
    assert_probabilities_match(bridged['probabilities'], bridge_ref, 'inspect-bridge')
    assert bridged['reason'] in ('automatic', 'ambiguous_set', 'empty_set')

    # One specimen -> one spectrum.
    call(base, prefix + 'partial-cases', {
        'specimen': 'happy-001', 'instrument': '棱镜台', 'model_id': pm['id'],
        'calibration_id': cal_14['id'], 'mask': [1, 4], 'values': happy_values}, expect=409)
    call(base, prefix + 'specimens/does-not-exist', expect=404)

    # Specimen query before sealing already returns model + candidates + reason.
    queried = call(base, prefix + 'specimens/happy-001')
    assert queried['specimen'] == 'happy-001'
    assert queried['model_id'] == pm['id']
    assert queried['model']['profiles'] == pm['profiles']
    assert queried['candidates'] == happy['candidates']
    assert queried['reason'] == happy['reason'] and queried['disposition'] == happy['disposition']
    post_query = call(base, prefix + 'partial-query', {'specimen': 'happy-001'})
    assert post_query == queried
    listing = call(base, prefix + 'partial-cases')
    assert {item['specimen'] for item in listing['cases']} >= {
        'happy-001', 'auto-001', 'missing-cal-001', 'unregistered-001', 'thin-case-001'}

    # Batch partial evaluation and gate shape.
    report = call(base, prefix + 'partial-evaluate',
                  {'model_id': pm['id'], 'calibration_ids': [cal_14['id'], cal_03['id'], cal_25['id']]})
    assert len(report['instruments']) == 3
    assert sum(group['samples'] for group in report['instruments'].values()) == 108
    gate = call(base, prefix + 'partial-gate', {
        'model_id': pm['id'], 'calibration_ids': [cal_14['id'], cal_03['id'], cal_25['id']],
        'policy': POLICY})
    assert set(gate) >= {'passed', 'policy', 'reasons', 'metrics'}
    result['partial_gate_passed'] = gate['passed']
    if not gate['passed']:
        blocked = call(base, prefix + 'partial-releases', {
            'model_id': pm['id'], 'calibration_ids': [cal_14['id'], cal_03['id'], cal_25['id']],
            'policy': POLICY}, expect=409)
        assert blocked['qualification']['reasons']

    # 6. Seal the partial adjudication package ------------------------------
    sealed = call(base, prefix + 'partial-releases', {
        'model_id': pm['id'],
        'calibration_ids': [cal_14['id'], cal_03['id'], cal_25['id']],
        'note': '遮蔽波段判定验收封存'})
    assert sealed['id'].startswith('prelease-')
    assert call(base, prefix + 'partial-releases', {
        'model_id': pm['id'],
        'calibration_ids': [cal_14['id'], cal_03['id'], cal_25['id']],
        'note': '遮蔽波段判定验收封存'}) == sealed
    assert sealed['model']['profiles'] == pm['profiles']
    assert len(sealed['calibrations']) == 3
    assert sealed['registry']['entries'] == registry['entries'] or \
        {e['instrument'] for e in sealed['registry']['entries']} == {'棱镜台', '折镜台'}
    receipt = call(base, f'/api/partial-releases/{sealed["id"]}')
    assert receipt == sealed
    unified = call(base, f'/api/releases/{sealed["id"]}')
    assert unified['id'] == sealed['id'] and unified['kind'] == 'partial_release'

    # 7. Original full-spectrum flow still works ------------------------------
    full_fit = call(base, prefix + 'fit', {'shrinkage': .35})
    full_cal = call(base, prefix + 'calibrate', {'model_id': full_fit['id'], 'alpha': .12})
    full_report = call(base, prefix + 'evaluate', {'calibration_id': full_cal['id']})
    assert full_report['overall']['samples'] == 72
    detail = call(base, prefix + 'inspect',
                  {'calibration_id': full_cal['id'], 'sample_id': full_report['samples'][0]['id']})
    assert len(detail['bands']) == 6 and abs(sum(detail['probabilities'].values()) - 1) < 1e-12
    full_gate = call(base, prefix + 'gate', {'calibration_id': full_cal['id'], 'policy': POLICY})
    assert full_gate['passed'], full_gate['reasons']
    full_release = call(base, prefix + 'releases',
                        {'calibration_id': full_cal['id'], 'policy': POLICY})
    assert call(base, f'/api/releases/{full_release["id"]}')['id'] == full_release['id']
    result['legacy_flow'] = {'evaluate_samples': full_report['overall']['samples'],
                             'gate_passed': full_gate['passed'], 'release': full_release['id']}

    # Re-fetch the specimen view after sealing so the persisted release pointer is stable.
    final_query = call(base, prefix + 'specimens/happy-001')
    assert final_query['release_id'] == sealed['id']

    # Stash restart assertions for the second server lifetime.
    result['_restart'] = {'sealed_id': sealed['id'], 'happy_specimen': 'happy-001',
                          'happy_reason': happy['reason'], 'happy_route': happy['route'],
                          'query': final_query, 'receipt': receipt, 'worst_error': worst_overall}
    return result


def run_restart(base, stash):
    study_id = stash['query']['study_id']
    prefix = f'/api/studies/{study_id}/'
    recovered_query = call(base, f"{prefix}specimens/{stash['happy_specimen']}")
    assert recovered_query == stash['query'], 'specimen query changed across restart'
    receipt = call(base, f"/api/partial-releases/{stash['sealed_id']}")
    assert receipt == stash['receipt'], 'partial receipt changed across restart'
    # The sealed model remains re-auditable from the persisted complete train partition.
    reverify = call(base, prefix + 'partial-verify', {'model_id': stash['query']['model_id']})
    assert reverify['matches'] and reverify['max_cov_diff'] < 1e-12, reverify
    # Re-check the numeric contract against the restart-recovered model.
    model = recovered_query['model']
    ref = reference_posterior(model, recovered_query['observed_indices'],
                               recovered_query['observed_values'])
    worst = assert_probabilities_match(recovered_query['probabilities'], ref, 'restart-query')
    assert worst <= TOL
    return {'specimen_query_restart': 'identical', 'receipt_restart': 'identical',
            'model_reverify_max_cov_diff': reverify['max_cov_diff'],
            'restart_probability_max_abs_error': worst}


def main():
    parser = argparse.ArgumentParser(description='验证遮蔽波段部分光谱判定工作流')
    parser.add_argument('workflow', choices=['all'], default='all', nargs='?')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='spectragate-partial-') as directory:
        database = Path(directory) / 'store.sqlite3'
        with serve(database) as base:
            result = run_scenario(base, database)
            stash = result.pop('_restart')
        with serve(database) as base:
            result['restart'] = run_restart(base, stash)
    print(json.dumps({'python': platform.python_version(), 'system': platform.system(),
                      'verified': result}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
