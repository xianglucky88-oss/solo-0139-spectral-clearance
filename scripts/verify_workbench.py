"""Exercise the browser's production HTTP operations with a local temporary store."""
import argparse
import json
import platform
import tempfile
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from spectragate.server import make_server

POLICY = dict(min_coverage=.8, max_review_rate=.55, min_automatic_accuracy=.8, min_rows=12)
CHECKS = ('import', 'fit', 'calibrate', 'evaluate', 'inspect', 'compare', 'replay', 'gate', 'seal', 'receipt')
UNIT_CHECKS = ('mixed_units', 'unit_pending', 'release_judge')
PROB_TOLERANCE = 1e-8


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
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        response = error
    with response:
        data = response.read()
        assert response.status == expect, (path, response.status, data[:500])
        return json.loads(data) if response.headers.get_content_type() == 'application/json' else data


def run(base, selected):
    def active(name):
        return selected in ('all', name)

    result = {}
    assert '谱阈放行'.encode() in call(base, '/')
    bundle = call(base, '/api/example')
    study = call(base, '/api/studies', bundle)
    prefix = f"/api/studies/{study['id']}/"
    if active('import'):
        assert study['splits'] == {'calibration': 114, 'train': 108, 'trial': 72}
        assert call(base, '/api/studies', bundle)['id'] == study['id']
        damaged = {**bundle, 'samples': [dict(row) for row in bundle['samples']]}
        damaged['samples'][-1]['specimen'] = damaged['samples'][0]['specimen']
        damaged['samples'][-1]['label'] = damaged['samples'][0]['label']
        assert '跨越分区' in call(base, '/api/studies', damaged, expect=400)['error']
        result['import'] = study['splits']

    fit = call(base, prefix + 'fit', {'shrinkage': .35})
    if active('fit'):
        assert fit['training_rows'] == 108 and sum(p['training_rows'] for p in fit['profiles']) == 108
        assert call(base, prefix + 'fit', {'shrinkage': .35}) == fit
        call(base, prefix + 'fit', {'shrinkage': True}, expect=400)
        result['fit'] = fit['training_rows']

    def calibrate(alpha, model=fit):
        return call(base, prefix + 'calibrate', {'model_id': model['id'], 'alpha': alpha})

    cal = calibrate(.12)
    pair = {'calibration_id': cal['id']}
    if active('calibrate') or active('gate'):
        thin = calibrate(.01)
        assert all(rule['threshold'] is None and rule['samples'] == 57 for rule in thin['groups'].values())
        assert all(rule['rank'] == 52 and rule['supported'] for rule in cal['groups'].values())
        result['calibrate'] = {key: (rule['samples'], rule['rank']) for key, rule in cal['groups'].items()}
    report = call(base, prefix + 'evaluate', pair)
    if active('evaluate'):
        totals = report['overall']
        observed = report['samples']
        assert len(observed) == totals['eligible'] == totals['observed'] == 72
        assert totals['covered'] == sum(item['truth'] in item['labels'] for item in observed)
        assert sum(totals['routes'].values()) == 72
        result['evaluate'] = totals
    if active('evaluate') or active('compare'):
        foreign = call(base, '/api/studies', {**bundle, 'name': '独立评估试批'})
        foreign_prefix = f"/api/studies/{foreign['id']}/"
        call(base, foreign_prefix + 'evaluate', pair, expect=404)
        call(base, foreign_prefix + 'compare', {'left': cal['id'], 'right': cal['id']}, expect=404)
    if active('inspect'):
        sample = report['samples'][0]
        detail = call(base, prefix + 'inspect', {**pair, 'sample_id': sample['id']})
        assert abs(sum(detail['probabilities'].values()) - 1) < 1e-12
        assert len(detail['bands']) == len(detail['values']) == 6
        assert detail['labels'] == sample['labels'] and detail['route'] == sample['route']
        call(base, prefix + 'inspect', {**pair, 'sample_id': 'missing'}, expect=404)
        result['inspect'] = detail['route']
    if active('compare'):
        other = call(base, prefix + 'fit', {'shrinkage': .04})
        other_cal = calibrate(.23, other)
        comparison = call(base, prefix + 'compare', {'left': cal['id'], 'right': other_cal['id']})
        assert comparison['pairs'] == sum(row['count'] for row in comparison['transitions']) == 72
        assert comparison['changes']
        result['compare'] = {'paired': 72, 'changed': len(comparison['changes'])}
    if active('replay'):
        empty = call(base, prefix + 'replay', {**pair, 'tick': study['earliest_trial'] - 1})
        early = call(base, prefix + 'replay', {**pair, 'tick': study['earliest_trial']})
        full = call(base, prefix + 'replay', {**pair, 'tick': study['final_truth']})
        assert empty['issued'] == 0 and empty['overall']['coverage'] is None
        assert early['issued'] == early['pending_truth'] == 3
        assert all(row['truth'] is None for row in early['samples'])
        assert full['pending_truth'] == 0 and full['overall'] == report['overall']
        result['replay'] = {'early_pending': early['pending_truth'], 'final_observed': full['overall']['observed']}
    gate_input = {**pair, 'policy': POLICY}
    if active('gate') or active('seal') or active('receipt'):
        qualified = call(base, prefix + 'gate', gate_input)
        assert qualified['passed'], qualified
    if active('gate'):
        blocked = call(base, prefix + 'gate', {'calibration_id': thin['id'], 'policy': POLICY})
        assert not blocked['passed'] and any(r['check'] == 'calibration_support' for r in blocked['reasons'])
        result['gate'] = {'passed': qualified['passed'], 'unsupported_blocked': not blocked['passed']}
    if active('seal') or active('receipt'):
        release_url = prefix + 'releases'
        strict = {**POLICY, 'min_rows': 37}
        call(base, release_url, {**pair, 'policy': strict}, expect=409)
        before = call(base, prefix[:-1])['releases']
        receipt = call(base, release_url, gate_input)
        assert call(base, release_url, gate_input) == receipt
        assert len(call(base, prefix[:-1])['releases']) == len(before) + (receipt['id'] not in {r['id'] for r in before})
        result['seal'] = receipt['id']
        if active('receipt'):
            result['receipt'] = receipt
            call(base, '/api/releases/release-unknown', expect=404)
    return result


ROLLOUT_CHECKS = ('shadow_wait', 'stage_advance', 'guardrail', 'rollback', 'shadow_receipt')


def shadow_workflow(base):
    bundle = call(base, '/api/example')
    study = call(base, '/api/studies', bundle)
    path = f"/api/studies/{study['id']}/"
    releases = []
    for shrinkage in (.35, .04):
        model = call(base, path + 'fit', {'shrinkage': shrinkage})
        calibration = call(base, path + 'calibrate', {'model_id': model['id'], 'alpha': .12})
        releases.append(call(base, path + 'releases', {'calibration_id': calibration['id'], 'policy': POLICY})['id'])
    incumbent, candidate = releases
    first = dict(through=376, min_pairs=3, max_extra_errors=1, max_extra_reviews=1)
    final = dict(first, through=394)
    create = dict(incumbent=incumbent, candidate=candidate, stages=[first, final])
    initial = call(base, path + 'rollouts', create)
    route = path + "rollouts/" + initial['id']
    assert initial['active_release'] == incumbent and initial['revision'] == 0
    waited = call(base, route + '/observe', {'expected': 0, 'tick': first['through']})
    assert waited['report']['reason'] == 'truth_pending' and waited['stage'] == 0
    assert waited['active_release'] == incumbent
    assert call(base, route + '/observe', {'expected': 1, 'tick': first['through']}) == waited
    call(base, route + '/observe', {'expected': 0, 'tick': study['final_truth']}, expect=409)
    call(base, route + '/observe', {'expected': 1, 'tick': first['through'] - 1}, expect=400)
    stage_one = call(base, route + '/observe', {'expected': 1, 'tick': study['final_truth']})
    assert stage_one['stage'] == 1 and stage_one['active_release'] == incumbent
    promoted = call(base, route + '/observe', {'expected': 2, 'tick': study['final_truth']})
    assert promoted['stage'] == 2 and promoted['status'] == 'promoted' and promoted['active_release'] == candidate
    blocked = call(base, path + 'rollouts', {**create, 'stages': [dict(final, min_pairs=37)]})
    rejected = call(base, path + 'rollouts/' + blocked['id'] + '/observe', {'expected': 0, 'tick': study['final_truth']})
    assert rejected['status'] == 'blocked' and rejected['active_release'] == incumbent
    assert {check['check'] for check in rejected['report']['checks']} == {'pair_support'}
    rolled_back = call(base, route + '/rollback', {'expected': 3, 'reason': '仪器复校'})
    assert rolled_back['status'] == 'rolled_back' and rolled_back['active_release'] == incumbent
    assert call(base, path + 'rollouts', create) == rolled_back
    return {'shadow_wait': waited['report']['instruments'], 'stage_advance': ['observing', 'promoted'],
            'guardrail': rejected['report']['checks'], 'rollback': rolled_back['status'],
            'shadow_receipt': {'route': route, 'current': rolled_back}}


def _notated_bundle(base, name, mode, pending_ids=()):
    """Build a re-notated copy of the demo bundle.

    mode='decimal' keeps numeric fractions; 'percent' declares percent per row and scales values;
    'mixed' alternates decimal / percent / string-percent; pending_ids carry an explicit null unit.
    """
    bundle = json.loads(json.dumps(base))
    bundle['name'] = name
    pending = set(pending_ids)
    for index, row in enumerate(bundle['samples']):
        original = base['samples'][index]
        if row['id'] in pending:
            row['unit'] = None
            continue
        if mode == 'percent' or (mode == 'mixed' and index % 2 == 0):
            row['unit'] = 'percent'
            row['values'] = [round(value * 100, 5) for value in original['values']]
        else:
            row['unit'] = 'decimal'
            row['values'] = list(original['values'])
    if mode == 'mixed':
        spelled = next(row for row in bundle['samples'] if row.get('unit') == 'percent')
        spelled['values'] = [f'{value:g}%' for value in spelled['values']]
    return bundle


def _full_pipeline(base, bundle, policy):
    study = call(base, '/api/studies', bundle)
    prefix = f"/api/studies/{study['id']}/"
    fit = call(base, prefix + 'fit', {'shrinkage': .35})
    cal = call(base, prefix + 'calibrate', {'model_id': fit['id'], 'alpha': .12})
    report = call(base, prefix + 'evaluate', {'calibration_id': cal['id']})
    gate = call(base, prefix + 'gate', {'calibration_id': cal['id'], 'policy': policy})
    return study, fit, cal, report, gate


def unit_workflow(base):
    demo = call(base, '/api/example')
    result = {}

    # 1. Mixed notations produce the same physical readings, routes and probabilities as decimal.
    decimal_bundle = _notated_bundle(demo, '统一小数读数', 'decimal')
    percent_bundle = _notated_bundle(demo, '百分数读数', 'percent')
    mixed_bundle = _notated_bundle(demo, '小数与百分数混用', 'mixed')
    decimal_study, dec_fit, dec_cal, dec_report, dec_gate = _full_pipeline(base, decimal_bundle, POLICY)
    pct_study, pct_fit, pct_cal, pct_report, _ = _full_pipeline(base, percent_bundle, POLICY)
    mix_study, mix_fit, mix_cal, mix_report, mix_gate = _full_pipeline(base, mixed_bundle, POLICY)

    # Raw readings and units survive persistence and can be read back per spectrum.
    samples = call(base, f"/api/studies/{mix_study['id']}/samples")['samples']
    by_id = {row['id']: row for row in samples}
    percent_row = next(row for row in samples if row['unit'] == 'percent')
    string_row = next(row for row in samples if any(isinstance(v, str) for v in row['raw_values']))
    assert all(isinstance(v, str) and v.endswith('%') for v in string_row['raw_values'])
    assert percent_row['status'] == 'declared' and string_row['unit'] == 'percent'
    assert mix_study['unit_summary']['counts']['decimal'] + mix_study['unit_summary']['counts']['percent'] == len(samples)
    result['mixed_units'] = {'units': mix_study['unit_summary']['counts'],
                             'raw_reading_example': percent_row['raw_values'][:2]}

    # Same physical inputs -> identical routes, release status; probabilities within 1e-8.
    for label, report in (('percent', pct_report), ('mixed', mix_report)):
        assert [s['route'] for s in report['samples']] == [s['route'] for s in dec_report['samples']], label
        assert [s['labels'] for s in report['samples']] == [s['labels'] for s in dec_report['samples']], label
        for left, right in zip(report['samples'], dec_report['samples'], strict=True):
            for material, probability in left['probabilities'].items():
                assert abs(probability - right['probabilities'][material]) <= PROB_TOLERANCE, (label, left['id'])
    assert mix_gate['passed'] == dec_gate['passed']
    dec_receipt = call(base, f"/api/studies/{decimal_study['id']}/releases",
                       {'calibration_id': dec_cal['id'], 'policy': POLICY})
    mix_receipt = call(base, f"/api/studies/{mix_study['id']}/releases",
                       {'calibration_id': mix_cal['id'], 'policy': POLICY})
    assert dec_receipt['qualification']['passed'] == mix_receipt['qualification']['passed']
    assert dec_receipt['qualification']['metrics']['overall']['routes'] == \
        mix_receipt['qualification']['metrics']['overall']['routes']
    result['mixed_units']['max_probability_error'] = max(
        abs(a['probabilities'][key] - b['probabilities'][key])
        for a, b in zip(mix_report['samples'], dec_report['samples'], strict=True)
        for key in a['probabilities'])

    # Scaler and class parameters are numerically equal across unit spellings.
    dec_scaler, mix_scaler = dec_fit['scaler'], mix_fit['scaler']
    for a, b in zip(dec_scaler['centers'], mix_scaler['centers'], strict=True):
        assert abs(a - b) <= PROB_TOLERANCE
    for a, b in zip(dec_scaler['scales'], mix_scaler['scales'], strict=True):
        assert abs(a - b) <= PROB_TOLERANCE

    # Bundle-level default unit applies to rows that omit their own unit; explicit null still pending.
    default_bundle = json.loads(json.dumps(percent_bundle))
    default_bundle['name'] = '包级百分数默认单位'
    default_bundle['unit'] = 'percent'
    null_row = default_bundle['samples'][5]
    null_row['unit'] = None
    for row in default_bundle['samples']:
        if row is not null_row and 'unit' in row:
            del row['unit']
    default_study = call(base, '/api/studies', default_bundle)
    default_samples = call(base, f"/api/studies/{default_study['id']}/samples")['samples']
    assert all(row['unit'] == 'percent' for row in default_samples if row['id'] != null_row['id'])
    assert next(row for row in default_samples if row['id'] == null_row['id'])['status'] == 'pending'
    # Legacy bundle without any unit field keeps reading as decimal.
    legacy = json.loads(json.dumps(demo))
    assert 'unit' not in legacy
    legacy_study = call(base, '/api/studies', legacy)
    assert legacy_study['unit_summary']['counts'] == {'decimal': len(legacy['samples']), 'percent': 0, 'pending': 0}
    result['mixed_units']['bundle_default_unit'] = 'percent'

    # 2. Explicitly undeclared spectra stay pending, block training and block automatic release.
    train_pending = demo['samples'][0]['id']
    cal_pending = next(row['id'] for row in demo['samples'] if row['split'] == 'calibration')
    trial_pending = next(row['id'] for row in demo['samples'] if row['split'] == 'trial')
    pending_bundle = _notated_bundle(demo, '含待确认单位光谱', 'decimal',
                                     pending_ids=(train_pending, cal_pending, trial_pending))
    pending_study = call(base, '/api/studies', pending_bundle)
    assert set(pending_study['unit_summary']['pending_samples']) == {train_pending, cal_pending, trial_pending}
    pending_prefix = f"/api/studies/{pending_study['id']}/"
    call(base, pending_prefix + 'fit', {'shrinkage': .35}, expect=400)
    # Confirm the training spectrum; training then works, but the calibration spectrum still blocks it.
    confirmed = call(base, pending_prefix + 'units', {'sample_id': train_pending, 'unit': 'decimal'})
    assert confirmed['status'] == 'confirmed'
    call(base, pending_prefix + 'units', {'sample_id': train_pending, 'unit': 'decimal'}, expect=400)
    fit = call(base, pending_prefix + 'fit', {'shrinkage': .35})
    call(base, pending_prefix + 'calibrate', {'model_id': fit['id'], 'alpha': .12}, expect=400)
    call(base, pending_prefix + 'units', {'sample_id': cal_pending, 'unit': 'percent'})
    cal = call(base, pending_prefix + 'calibrate', {'model_id': fit['id'], 'alpha': .12})
    call(base, pending_prefix + 'evaluate', {'calibration_id': cal['id']})
    # Confirming the last pending spectrum clears the unit gate.
    call(base, pending_prefix + 'units', {'sample_id': trial_pending, 'unit': 'decimal'})
    cleared_gate = call(base, pending_prefix + 'gate', {'calibration_id': cal['id'], 'policy': POLICY})
    assert all(reason['check'] != 'unit_pending' for reason in cleared_gate['reasons'])
    # Reopen a fresh pending study to verify the pending route blocks sealing.
    blocked_bundle = _notated_bundle(demo, '试批含未确认光谱', 'decimal', pending_ids=(trial_pending,))
    blocked_study = call(base, '/api/studies', blocked_bundle)
    blocked_prefix = f"/api/studies/{blocked_study['id']}/"
    bfit = call(base, blocked_prefix + 'fit', {'shrinkage': .35})
    bcal = call(base, blocked_prefix + 'calibrate', {'model_id': bfit['id'], 'alpha': .12})
    blocked_gate = call(base, blocked_prefix + 'gate', {'calibration_id': bcal['id'], 'policy': POLICY})
    assert not blocked_gate['passed']
    assert any(reason['check'] == 'unit_pending' for reason in blocked_gate['reasons'])
    call(base, blocked_prefix + 'releases', {'calibration_id': bcal['id'], 'policy': POLICY}, expect=409)
    pending_sample = next(s for s in call(base, blocked_prefix + 'evaluate',
                                          {'calibration_id': bcal['id']})['samples']
                          if s['id'] == trial_pending)
    assert pending_sample['route'] == 'unit_pending' and pending_sample['probabilities'] == {}
    detail = call(base, blocked_prefix + 'inspect',
                  {'calibration_id': bcal['id'], 'sample_id': trial_pending})
    assert detail['route'] == 'unit_pending' and detail['unit_status'] == 'pending'
    assert detail['raw_values'] == next(r for r in blocked_bundle['samples'] if r['id'] == trial_pending)['values']
    result['unit_pending'] = {'gate_reasons': sorted({r['check'] for r in blocked_gate['reasons']}),
                              'confirmed': [train_pending, cal_pending, trial_pending],
                              'study_id': pending_study['id']}

    # 3. After the study data is taken offline, the sealed receipt alone judges new spectra,
    #    and the original receipt remains byte-for-byte unchanged.
    receipt_before = json.dumps(dec_receipt, sort_keys=True, ensure_ascii=False)
    trial_row = next(row for row in demo['samples'] if row['split'] == 'trial')
    judge_payload = {
        'sealed_unit': 'decimal',
        'samples': [
            {'id': 'new-decimal', 'instrument': trial_row['instrument'],
             'values': list(trial_row['values']), 'unit': 'decimal'},
            {'id': 'new-percent', 'instrument': trial_row['instrument'],
             'values': [round(v * 100, 5) for v in trial_row['values']], 'unit': 'percent'},
            {'id': 'new-string', 'instrument': trial_row['instrument'],
             'values': [f'{v * 100:g}%' for v in trial_row['values']], 'unit': 'percent'},
        ],
    }
    judged = call(base, f"/api/releases/{dec_receipt['id']}/judge", judge_payload)
    routes = {row['id']: row['route'] for row in judged['samples']}
    assert len({row['route'] for row in judged['samples']}) == 1
    assert all(abs(a['probabilities'][key] - b['probabilities'][key]) <= PROB_TOLERANCE
               for a, b in zip(judged['samples'], judged['samples'][1:])
               for key in a['probabilities'])
    # Percent-sealed receipt: callers may declare the archived unit and still pass percent readings.
    pct_receipt = call(base, f"/api/studies/{pct_study['id']}/releases",
                       {'calibration_id': pct_cal['id'], 'policy': POLICY})
    pct_judged = call(base, f"/api/releases/{pct_receipt['id']}/judge", {
        'sealed_unit': 'percent',
        'samples': [{'id': 'archived-percent', 'instrument': trial_row['instrument'],
                     'values': [round(v * 100, 5) for v in trial_row['values']], 'unit': 'percent'}]})
    assert pct_judged['samples'][0]['route'] == judged['samples'][0]['route']
    assert all(abs(pct_judged['samples'][0]['probabilities'][key] - judged['samples'][0]['probabilities'][key])
               <= PROB_TOLERANCE for key in judged['samples'][0]['probabilities'])
    # New spectra without a unit stay pending and never auto-release through the receipt.
    unresolved = call(base, f"/api/releases/{dec_receipt['id']}/judge", {
        'sealed_unit': 'decimal',
        'samples': [{'id': 'new-unknown', 'instrument': trial_row['instrument'],
                     'values': list(trial_row['values']), 'unit': None}]})
    assert unresolved['samples'][0]['route'] == 'unit_pending'
    assert call(base, f"/api/releases/{dec_receipt['id']}") == dec_receipt
    assert json.dumps(call(base, f"/api/releases/{dec_receipt['id']}"),
                      sort_keys=True, ensure_ascii=False) == receipt_before
    result['release_judge'] = {'routes': routes, 'sealed_unit': judged['sealed_unit'],
                               'receipt_unchanged': True}
    return result


def main():
    parser = argparse.ArgumentParser(description='运行有界试批生产工作流')
    parser.add_argument('workflow', choices=['all', *CHECKS, *ROLLOUT_CHECKS, *UNIT_CHECKS], default='all', nargs='?')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='spectragate-') as directory:
        database = Path(directory) / 'store.sqlite3'
        with serve(database) as base:
            result = run(base, args.workflow) if args.workflow not in ROLLOUT_CHECKS + UNIT_CHECKS else {}
            if args.workflow == 'all' or args.workflow in ROLLOUT_CHECKS:
                shadow = shadow_workflow(base)
                result.update(shadow if args.workflow == 'all' else {args.workflow: shadow[args.workflow]})
            if args.workflow == 'all' or args.workflow in UNIT_CHECKS:
                units = unit_workflow(base)
                result.update(units if args.workflow == 'all' else {args.workflow: units[args.workflow]})
        if 'receipt' in result:
            expected = result['receipt']
            with serve(database) as base:
                assert call(base, f"/api/releases/{expected['id']}") == expected
            result['receipt'] = '关闭服务后重新打开，封存证据完整'
        if 'shadow_receipt' in result:
            saved = result['shadow_receipt']
            with serve(database) as base:
                recovered = call(base, saved['route'])
            assert recovered['current'] == saved['current']
            assert [item['revision'] for item in recovered['history']] == list(range(5))
            result['shadow_receipt'] = {'history_revisions': len(recovered['history']), 'restarted': True}
        if args.workflow in ('all', *UNIT_CHECKS):
            with serve(database) as base:
                assert call(base, '/api/studies')  # studies remain readable
                if 'unit_pending' in result:
                    info = result['unit_pending']
                    rows = call(base, f"/api/studies/{info['study_id']}/samples")['samples']
                    by_id = {row['id']: row for row in rows}
                    for sample_id in info['confirmed']:
                        assert by_id[sample_id]['status'] == 'declared'
                        assert by_id[sample_id]['raw_values'] is not None
                    description = call(base, f"/api/studies/{info['study_id']}")
                    assert all(sample_id not in description['unit_summary']['pending_samples']
                               for sample_id in info['confirmed'])
                    result['unit_pending']['restarted'] = True
    print(json.dumps({'python': platform.python_version(), 'system': platform.system(),
                      'machine': platform.machine(), 'verified': result}, ensure_ascii=False))


if __name__ == '__main__':
    main()
