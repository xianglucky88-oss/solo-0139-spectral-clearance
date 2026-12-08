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


def main():
    parser = argparse.ArgumentParser(description='运行有界试批生产工作流')
    parser.add_argument('workflow', choices=['all', *CHECKS, *ROLLOUT_CHECKS], default='all', nargs='?')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='spectragate-') as directory:
        database = Path(directory) / 'store.sqlite3'
        with serve(database) as base:
            result = run(base, args.workflow) if args.workflow not in ROLLOUT_CHECKS else {}
            if args.workflow == 'all' or args.workflow in ROLLOUT_CHECKS:
                shadow = shadow_workflow(base)
                result.update(shadow if args.workflow == 'all' else {args.workflow: shadow[args.workflow]})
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
    print(json.dumps({'python': platform.python_version(), 'system': platform.system(),
                      'machine': platform.machine(), 'verified': result}, ensure_ascii=False))


if __name__ == '__main__':
    main()
