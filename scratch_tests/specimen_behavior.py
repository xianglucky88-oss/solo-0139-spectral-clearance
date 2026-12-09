"""按标本口径的临时行为验证（开发期脚本，非交付测试套件）。"""
import copy
import sys

sys.path.insert(0, '/workspace')

from spectragate.fixture import example_bundle
from spectragate.fitting import fit_model
from spectragate.calibration import calibrate
from spectragate.assessment import evaluate, trial_predictions
from spectragate.replay import replay
from spectragate.inspection import inspect
from spectragate.qualification import qualify
from spectragate.specimens import specimen_units, specimen_calibration_scores
from spectragate.probabilities import class_scores, mismatch_scores

POLICY = dict(min_coverage=.8, max_review_rate=.55, min_automatic_accuracy=.8, min_rows=12)


def duplicate_rescans(bundle):
    """为校准与试批的每条观测追加一份等值复扫（新 id、同一标本/工位/真值）。"""
    data = copy.deepcopy(bundle)
    additions = []
    for row in data['samples']:
        if row['split'] in ('calibration', 'trial'):
            twin = dict(row)
            twin['id'] = row['id'] + '-r'
            twin['acquired'] = row['acquired'] + 1
            twin['revealed'] = row['revealed'] + 1
            additions.append(twin)
    data['samples'] = data['samples'] + additions
    return data


def main():
    base = example_bundle()
    dup = duplicate_rescans(base)
    model = fit_model('s', dup, .35)

    cal_scan = calibrate('s', dup, 'm', model, .12, 'sample')
    cal_spec = calibrate('s', dup, 'm', model, .12, 'specimen')

    # 1. 校准支撑：逐扫描翻倍，按标本保持独立标本数。
    scan_support = {k: v['samples'] for k, v in cal_scan['groups'].items()}
    spec_support = {k: v['samples'] for k, v in cal_spec['groups'].items()}
    print('scan support:', scan_support)
    print('spec support:', spec_support)
    assert scan_support == {'折镜台': 114, '棱镜台': 114}
    assert spec_support == {'折镜台': 57, '棱镜台': 57}
    assert all(v['rank'] == 52 and v['supported'] for v in cal_spec['groups'].values())

    # 2. 等值复扫下，按标本的阈值与原始逐扫描口径一致。
    base_model = fit_model('s', base, .35)
    base_cal = calibrate('s', base, 'm', base_model, .12, 'sample')
    for name in cal_spec['groups']:
        assert cal_spec['groups'][name]['threshold'] == base_cal['groups'][name]['threshold']

    # 3. 试批：每件标本每个工位只有一项处置，扫描计数翻倍而标本数不变。
    rep_scan = evaluate(dup, model, cal_scan)
    rep_spec = evaluate(dup, model, cal_spec)
    print('scan trial rows:', rep_scan['overall']['samples'])
    print('spec trial units:', rep_spec['overall']['samples'])
    assert rep_scan['overall']['samples'] == 144
    assert rep_spec['overall']['samples'] == 72
    assert all(unit['scan_count'] == 2 for unit in rep_spec['specimens'])
    # 同一工位对一件标本只有一项处置
    keys = [(u['instrument'], u['specimen']) for u in rep_spec['specimens']]
    assert len(keys) == len(set(keys))

    # 4. 等值复扫下标本口径的统计与原始逐扫描结果一致。
    base_report = evaluate(base, base_model, base_cal)
    assert rep_spec['overall'] == base_report['overall'], (rep_spec['overall'], base_report['overall'])
    assert rep_spec['instruments'] == base_report['instruments']
    print('specimen metrics equal baseline scan metrics: OK')

    # 5. 候选与每份扫描相容：交集语义 + 白盒构造不一致集合。
    rows, predictions = trial_predictions(dup, model, cal_spec)
    units = specimen_units(predictions)
    for unit in units:
        expected = set(unit['scans'][0]['labels'])
        for scan in unit['scans'][1:]:
            expected &= set(scan['labels'])
        assert set(unit['labels']) == expected
    print('intersection candidates: OK')

    # 6. 不同标本即使光谱相同也分别计数：构造同光谱不同标本。
    twin_bundle = copy.deepcopy(base)
    first_trial = next(r for r in twin_bundle['samples'] if r['split'] == 'trial')
    clone = dict(first_trial)
    clone['id'] = first_trial['id'] + '-clone'
    clone['specimen'] = first_trial['specimen'] + '-clone'
    twin_bundle['samples'].append(clone)
    rows2, preds2 = trial_predictions(twin_bundle, fit_model('s', twin_bundle, .35),
                                      calibrate('s', twin_bundle, 'm', fit_model('s', twin_bundle, .35), .12, 'specimen'))
    units2 = specimen_units(preds2)
    names = {u['specimen'] for u in units2}
    assert first_trial['specimen'] in names and clone['specimen'] in names
    print('distinct specimens counted separately despite identical spectrum: OK')

    # 7. 回放：真值公布前后；已计入标本不重复计数。
    from spectragate.study import describe
    desc = describe('s', dup, {'models': [], 'calibrations': [], 'releases': []})
    early_tick = desc['earliest_trial'] + 1
    early = replay(dup, model, cal_spec, early_tick)
    late = replay(dup, model, cal_spec, desc['final_truth'] + 2)
    again = replay(dup, model, cal_spec, desc['final_truth'] + 2)
    print('early:', early['issued'], early['overall']['observed'], early['overall']['coverage'])
    print('late:', late['issued'], late['overall']['observed'], late['overall']['coverage'])
    first = replay(dup, model, cal_spec, desc['earliest_trial'])
    assert first['issued'] == 3 and first['issued_scans'] == 3
    assert early['issued'] == 6 and early['issued_scans'] == 9
    assert late['issued'] == 72 and late['issued_scans'] == 144
    assert early['overall']['observed'] < late['overall']['observed']
    assert early['overall']['coverage'] is None  # 截点内尚无真值 -> 缺证据表现
    assert late['overall'] == again['overall']
    assert late['specimens'] == again['specimens']
    # 同一截点重复回放不改变任何标本计数
    repeat_early = replay(dup, model, cal_spec, early_tick)
    assert repeat_early == early
    # 无可计入标本时沿用缺证据表现（coverage None）
    empty = replay(dup, model, cal_spec, desc['earliest_trial'] - 1)
    assert empty['overall']['coverage'] is None and empty['issued'] == 0
    print('replay before/after truth and idempotent coverage: OK')

    # 8. 门禁与放行结论：按标本口径使用调用方门限。
    gate = qualify(rep_spec, POLICY)
    assert gate['passed'], gate['reasons']
    strict = dict(POLICY, min_rows=73)
    blocked = qualify(rep_spec, strict)
    assert not blocked['passed']
    assert any(r['check'] == 'trial_support' for r in blocked['reasons'])
    print('gate specimen min_rows uses specimen count: OK')

    # 9. 标本检查。
    specimen_id = rep_spec['specimens'][0]['specimen']
    detail = inspect(dup, model, cal_spec, specimen_id)
    assert detail['granularity'] == 'specimen'
    assert all(len(u['scans']) == u['scan_count'] == 2 for u in detail['units'])
    missing = None
    try:
        inspect(dup, model, cal_spec, 'no-such-specimen')
    except Exception as exc:
        missing = exc
    assert missing is not None
    print('specimen inspect: OK')

    print('ALL SCRATCH CHECKS PASSED')


if __name__ == '__main__':
    main()
