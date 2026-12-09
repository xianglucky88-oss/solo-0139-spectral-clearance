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
from spectragate.confidence_ledger import render_ledger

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


CONFIDENCE_CHECK = 'confidence'


def confidence_workflow(base, database):
    """有限样本置信灰度：风险额度、配对上界、等待幂等、即达标即晋升与末次留用。"""
    bundle = call(base, '/api/example')
    study = call(base, '/api/studies', bundle)
    prefix = f"/api/studies/{study['id']}/"
    final_tick = study['final_truth']
    releases = []
    for shrinkage in (.35, .04):
        model = call(base, prefix + 'fit', {'shrinkage': shrinkage})
        calibration = call(base, prefix + 'calibrate', {'model_id': model['id'], 'alpha': .12})
        releases.append(call(base, prefix + 'releases',
                             {'calibration_id': calibration['id'], 'policy': POLICY})['id'])
    incumbent, candidate = releases
    generous = [dict(through=376, min_pairs=3, max_extra_errors=1.0, max_extra_reviews=1.0),
                dict(through=394, min_pairs=3, max_extra_errors=1.0, max_extra_reviews=1.0)]

    def create_plan(stages, **extra):
        payload = dict(incumbent=incumbent, candidate=candidate, stages=stages)
        payload.update(extra)
        return call(base, prefix + 'rollouts', payload)

    def observe(route, expected, tick):
        return call(base, route + '/observe', {'expected': expected, 'tick': tick})

    summary = {}

    # C1：真值未齐等待 + 重复查询幂等 + 首个核验（look 0）上界达标即晋升；额度公布。
    c1 = create_plan(generous, risk_cap=.05)
    c1_route = prefix + 'rollouts/' + c1['id']
    assert c1['mode'] == 'confidence' and c1['revision'] == 0
    assert c1['status'] == 'observing' and c1['active_release'] == incumbent
    budget = c1['budget']
    assert budget['risk_cap'] == .05 and budget['look_count'] == 2
    assert budget['stations'] == ['折镜台', '棱镜台']
    assert abs(budget['cells'][0]['alpha'] - .05 / 8) < 1e-15
    assert [look['quota'] for look in budget['looks']] == [.025, .025]
    assert budget['accounted_cell_alpha'] <= .05 + 1e-12
    waited = observe(c1_route, 0, 376)
    assert waited['revision'] == 1 and waited['look_index'] == 0 and waited['stage'] == 0
    assert waited['report']['decision'] == 'wait' and waited['report']['reason'] == 'truth_pending'
    assert waited['status'] == 'observing' and waited['active_release'] == incumbent
    assert waited['report']['quota']['cell_alpha'] == .00625
    repeated = observe(c1_route, 1, 376)
    assert repeated == waited  # 重复查询不新增事件/核验机会
    assert [item['revision'] for item in call(base, c1_route)['history']] == [0, 1]
    promoted = observe(c1_route, 1, final_tick)
    assert promoted['revision'] == 2
    assert promoted['status'] == 'promoted' and promoted['active_release'] == candidate
    assert promoted['look_index'] == 1
    report = promoted['report']
    assert report['decision'] == 'promote' and report['look'] == 0 and report['look_consumed'] is True
    assert len(report['cells']) == 4  # 2 工位 × 2 指标
    for cell in report['cells']:
        counts = cell['counts']
        assert counts['n'] == 18
        assert (counts['both'] + counts['old_only'] + counts['new_only'] + counts['neither']) == counts['n']
        assert cell['alpha'] == .00625 and cell['method'] == 'exact_paired'
        assert cell['passed'] is True and cell['upper_bound'] <= cell['limit'] + 1e-12
    view = call(base, c1_route)
    assert view['current'] == promoted
    assert [item['revision'] for item in view['history']] == [0, 1, 2]
    assert [item['report']['look'] if item['report'] else None for item in view['history']] == [None, 0, 0]
    with serve(database) as restart_base:
        recovered = call(restart_base, c1_route)
    assert recovered['current'] == promoted
    assert [item['revision'] for item in recovered['history']] == [0, 1, 2]
    ledger_path = Path(__file__).resolve().parent.parent / 'reports' / 'confidence_ledger.md'
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_markdown = render_ledger(
        view['current'], [item['report'] for item in view['history']])
    ledger_path.write_text(ledger_markdown, encoding='utf-8')
    published_ledger = call(base, c1_route + '/ledger')
    assert published_ledger['markdown'] == ledger_markdown
    assert '各核验风险额度' in published_ledger['markdown']
    assert '配对计数与风险差单侧上界' in published_ledger['markdown']
    summary['early_promote'] = {
        'promoted_at_look': report['look'], 'history_revisions': 3, 'restarted': True,
        'ledger': str(ledger_path),
        'cells': [[cell['station'], cell['metric'], cell['counts']['n'],
                   cell['counts']['new_only'], cell['counts']['old_only'],
                   round(cell['upper_bound'], 6)] for cell in report['cells']]}

    # C2：支持量不足逐工位阻断，继续累计；末次仍不足 -> retained 且留用原版。
    retain_stages = [dict(through=376, min_pairs=19, max_extra_errors=1.0, max_extra_reviews=1.0),
                     dict(through=394, min_pairs=37, max_extra_errors=1.0, max_extra_reviews=1.0)]
    c2 = create_plan(retain_stages, risk_cap=.05)
    c2_route = prefix + 'rollouts/' + c2['id']
    r0 = observe(c2_route, 0, final_tick)
    assert r0['report']['decision'] == 'continue' and r0['look_index'] == 1
    assert {check['check'] for check in r0['report']['checks']} == {'pair_support'}
    assert len(r0['report']['cells']) == 4  # 支持不足也公布配对计数与上界
    r1 = observe(c2_route, 1, final_tick)
    assert r1['report']['decision'] == 'retain'
    assert r1['status'] == 'retained' and r1['active_release'] == incumbent
    assert r1['look_index'] == 2
    assert {check['check'] for check in r1['report']['checks']} == {'pair_support'}
    summary['final_retain'] = {'first_decision': r0['report']['decision'], 'final_status': r1['status'],
                               'active_release': r1['active_release'] == incumbent}

    # C3：三个预定累计核验；look0 支持不足继续，look1 全部达标即晋升，look2 不再评估。
    advance_stages = [dict(through=376, min_pairs=19, max_extra_errors=1.0, max_extra_reviews=1.0),
                      dict(through=390, min_pairs=3, max_extra_errors=1.0, max_extra_reviews=1.0),
                      dict(through=394, min_pairs=3, max_extra_errors=1.0, max_extra_reviews=1.0)]
    c3 = create_plan(advance_stages, risk_cap=.05)
    c3_route = prefix + 'rollouts/' + c3['id']
    assert c3['budget']['look_count'] == 3
    assert abs(c3['budget']['cells'][0]['alpha'] - .05 / 12) < 1e-15
    assert abs(sum(look['quota'] for look in c3['budget']['looks']) - .05) < 1e-15
    a0 = observe(c3_route, 0, final_tick)
    assert a0['report']['decision'] == 'continue' and a0['report']['look'] == 0
    a1 = observe(c3_route, 1, final_tick)
    assert a1['status'] == 'promoted' and a1['active_release'] == candidate
    assert a1['report']['look'] == 1 and a1['look_index'] == 2
    view3 = call(base, c3_route)
    assert [item['revision'] for item in view3['history']] == [0, 1, 2]
    assert [item['report']['look'] for item in view3['history'] if item['report']] == [0, 1]
    summary['mid_plan_promote'] = {'promoted_at_look': a1['report']['look'],
                                 'evaluated_looks': [0, 1], 'scheduled_looks': 3}

    # C4：上界驱动未达标 -> 继续累计；累计样本使上界收缩后在末次达标晋升。
    bound_stages = [dict(through=376, min_pairs=3, max_extra_errors=.30, max_extra_reviews=.30),
                    dict(through=394, min_pairs=3, max_extra_errors=.30, max_extra_reviews=.30)]
    c4 = create_plan(bound_stages, risk_cap=.05)
    c4_route = prefix + 'rollouts/' + c4['id']
    b0 = observe(c4_route, 0, final_tick)
    assert b0['report']['decision'] == 'continue'
    assert any(check['check'] == 'extra_reviews' and check['instrument'] == '折镜台'
               for check in b0['report']['checks'])
    b1 = observe(c4_route, 1, final_tick)
    assert b1['status'] == 'promoted' and b1['report']['decision'] == 'promote'
    summary['bound_then_pass'] = {'look0_checks': sorted({c['check'] for c in b0['report']['checks']}),
                                 'look1_status': b1['status']}

    # C5：限额过紧，两次上界均不达标 -> 末次留用原版（上界型阻断，而非仅支持量）。
    tight_stages = [dict(through=376, min_pairs=3, max_extra_errors=.20, max_extra_reviews=.20),
                    dict(through=394, min_pairs=3, max_extra_errors=.20, max_extra_reviews=.20)]
    c5 = create_plan(tight_stages, risk_cap=.05)
    c5_route = prefix + 'rollouts/' + c5['id']
    t0 = observe(c5_route, 0, final_tick)
    assert t0['report']['decision'] == 'continue'
    assert any(check['check'] in ('extra_errors', 'extra_reviews') for check in t0['report']['checks'])
    t1 = observe(c5_route, 1, final_tick)
    assert t1['status'] == 'retained' and t1['active_release'] == incumbent
    assert any(check['check'] == 'extra_reviews' for check in t1['report']['checks'])
    summary['bound_retain'] = {'final_status': t1['status'],
                              'final_checks': sorted({c['check'] for c in t1['report']['checks']})}

    # C6：非法风险配置 400；其他试批不能读取该计划。
    def raw_plan(**overrides):
        payload = dict(incumbent=incumbent, candidate=candidate, stages=generous)
        payload.update(overrides)
        return payload

    call(base, prefix + 'rollouts', raw_plan(risk_cap=1.5), expect=400)
    call(base, prefix + 'rollouts', raw_plan(stations=['不存在的工位']), expect=400)
    call(base, prefix + 'rollouts', raw_plan(confidence={'method': 'bogus'}), expect=400)
    call(base, prefix + 'rollouts', raw_plan(risk_cap=.05,
                                             allocation={'scheme': 'look_quotas', 'quotas': [.04, .04]}),
         expect=400)
    foreign = call(base, '/api/studies', {**bundle, 'name': '置信隔离试批'})
    call(base, f"/api/studies/{foreign['id']}/rollouts/{c1['id']}", expect=404)
    summary['rejected_configs'] = 4
    summary['cross_study_isolation'] = True
    return summary


def main():
    parser = argparse.ArgumentParser(description='运行有界试批生产工作流')
    parser.add_argument('workflow', choices=['all', *CHECKS, *ROLLOUT_CHECKS, CONFIDENCE_CHECK],
                        default='all', nargs='?')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='spectragate-') as directory:
        database = Path(directory) / 'store.sqlite3'
        with serve(database) as base:
            if args.workflow == CONFIDENCE_CHECK:
                result = confidence_workflow(base, database)
            elif args.workflow in ROLLOUT_CHECKS:
                result = {}
                shadow = shadow_workflow(base)
                result.update(shadow if args.workflow == 'all' else {args.workflow: shadow[args.workflow]})
            else:
                result = run(base, args.workflow)
                if args.workflow == 'all':
                    shadow = shadow_workflow(base)
                    result.update(shadow)
                    result['confidence'] = confidence_workflow(base, database)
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
