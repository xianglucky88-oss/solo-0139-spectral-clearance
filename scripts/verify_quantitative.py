"""双原料定量试批的有界验证：独立 Fraction 预言机 + 边界/不变量/HTTP/CLI。

运行（仓库根目录）::

    python3 -B -m scripts.verify_quantitative all
    python3 -B -m scripts.verify_quantitative precision

每条检查都把求解器输出与独立复算结果对照，端点与参考谱的合同误差
上限为 1e-8（干净数据上实际达到 1e-14 以下）。
"""
import argparse
import copy
import json
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from fractions import Fraction as Fr
from pathlib import Path
from random import Random
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

# 允许直接 ``python3 scripts/verify_quantitative.py`` 运行（把仓库根放入 sys.path）。
REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from spectragate.quantitative import (  # noqa: E402
    example_package, example_truth, solve_package,
)
from spectragate.server import make_server  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
TOL = 1e-8
CHECK_NAMES = ('precision', 'invariance', 'ratio_forms', 'calibration', 'identifiability',
               'no_solution', 'batch_incompatible', 'batch_projection',
               'classification', 'http', 'cli')


# ---------------------------------------------------------------------------
# 独立预言机：用 Fraction 对 JSON 浮点的精确二进值重算整条合同流水线
# ---------------------------------------------------------------------------

def F(value):
    return Fr(float(value))


def oracle(pkg):
    bands = pkg['bands']
    bcount = len(bands)
    train = pkg['training']
    n = len(train)
    fractions = [F(row['fraction']) for row in train]
    fbar = sum(fractions, Fr(0)) / n
    spread = sum((f - fbar) ** 2 for f in fractions)
    mean_spectrum = [sum(F(row['values'][k]) for row in train) / n for k in range(bcount)]

    if spread == 0:
        ref_limited = list(mean_spectrum)
        ref_other = list(mean_spectrum)
        identifiable = False
    else:
        slope = []
        for k in range(bcount):
            covariance = sum(
                (fractions[i] - fbar) * (F(train[i]['values'][k]) - mean_spectrum[k])
                for i in range(n))
            slope.append(covariance / spread)
        ref_other = [mean_spectrum[k] - fbar * slope[k] for k in range(bcount)]
        ref_limited = [ref_other[k] + slope[k] for k in range(bcount)]
        identifiable = True

    limits = {}
    cal_counts = {}
    for cal in pkg.get('calibration', []):
        instrument = cal['instrument']
        if 'deviations' in cal and cal['deviations'] is not None:
            devs = [F(d) for d in cal['deviations']]
        elif cal.get('reference') is not None:
            devs = [abs(F(cal['values'][k]) - F(cal['reference'][k])) for k in range(bcount)]
        elif cal.get('fraction') is not None:
            f = F(cal['fraction'])
            devs = [abs(F(cal['values'][k]) - (f * ref_limited[k] + (1 - f) * ref_other[k]))
                    for k in range(bcount)]
        else:
            raise AssertionError('oracle: calibration without baseline')
        slot = limits.setdefault(instrument, [Fr(0)] * bcount)
        for k, dev in enumerate(devs):
            slot[k] = max(slot[k], dev)
        cal_counts[instrument] = cal_counts.get(instrument, 0) + 1

    def spectral_interval(values, limit_vec):
        low, high = Fr(0), Fr(1)
        for k, y in enumerate(values):
            delta = ref_limited[k] - ref_other[k]
            target_low = F(y) - limit_vec[k] - ref_other[k]
            target_high = F(y) + limit_vec[k] - ref_other[k]
            if delta == 0:
                if not (target_low <= 0 <= target_high):
                    return None
                continue
            if delta > 0:
                band_low, band_high = target_low / delta, target_high / delta
            else:
                band_low, band_high = target_high / delta, target_low / delta
            low = max(low, band_low)
            high = min(high, band_high)
        if low > high:
            return None
        return (float(low), float(high))

    prod = pkg['production']
    intervals = {}
    raw_intervals = {}
    missing = []
    no_solution = []
    for row in prod:
        sid = row['id']
        limit_vec = limits.get(row['instrument'])
        if not identifiable or limit_vec is None:
            missing.append(sid)
            intervals[sid] = (0.0, 1.0)
            continue
        interval = spectral_interval(row['values'], limit_vec)
        raw_intervals[sid] = interval
        if interval is None:
            no_solution.append(sid)
            intervals[sid] = None
        else:
            intervals[sid] = interval

    req = pkg.get('requisition')
    masses = {row['id']: F(row['mass']) for row in prod}
    total_mass = sum(masses.values(), Fr(0))
    if req is None:
        c_lo, c_hi = Fr(0), total_mass
    elif 'min_ratio' in req:
        c_lo = F(req['min_ratio']) * total_mass
        c_hi = F(req['max_ratio']) * total_mass
    else:
        c_lo = F(req['min_mass'])
        c_hi = F(req['max_mass'])

    joint_feasible = False
    projections = {}
    if identifiable and not no_solution:
        usable = {sid: (raw_intervals[sid] if sid in raw_intervals else (Fr(0), Fr(1)))
                  for sid in (row['id'] for row in prod)}
        lower_sum = sum(masses[sid] * usable[sid][0] for sid in usable)
        upper_sum = sum(masses[sid] * usable[sid][1] for sid in usable)
        if max(lower_sum, c_lo) <= min(upper_sum, c_hi):
            joint_feasible = True
            slack = upper_sum - lower_sum
            upward = max(Fr(0), c_lo - lower_sum)
            downward = max(Fr(0), upper_sum - c_hi)
            for row in prod:
                sid = row['id']
                mass = masses[sid]
                lo, hi = usable[sid]
                others_slack = slack - mass * (hi - lo)
                shift_up = max(Fr(0), upward - others_slack) / mass
                shift_down = max(Fr(0), downward - others_slack) / mass
                blo = min(max(lo + shift_up, lo), hi)
                bhi = min(max(hi - shift_down, lo), hi)
                projections[sid] = (float(blo), float(bhi))

    return {'refs_limited': [float(v) for v in ref_limited],
            'refs_other': [float(v) for v in ref_other],
            'identifiable': identifiable, 'limits': {k: [float(d) for d in v] for k, v in limits.items()},
            'raw_intervals': raw_intervals, 'projections': projections,
            'joint_feasible': joint_feasible, 'missing': missing,
            'no_solution': no_solution}


def assert_close(actual, expected, label, tol=TOL):
    error = abs(actual - expected)
    assert error <= tol, f'{label} 误差 {error:.3e} 超过 {tol:.0e}（actual={actual!r}, expected={expected!r}）'
    return error


def max_ref_error(report, truth):
    fit = report['reference_fit']['references']
    return max(max(abs(a - b) for a, b in zip(fit['limited'], truth['limited_reference'])),
               max(abs(a - b) for a, b in zip(fit['other'], truth['other_reference'])))


# ---------------------------------------------------------------------------
# 场景构造
# ---------------------------------------------------------------------------

BANDS4 = [400, 500, 600, 700]
A4 = [0.90, 0.20, 0.70, 0.10]   # 限用原料纯谱
B4 = [0.10, 0.80, 0.30, 0.90]   # 其他原料纯谱


def mix4(fraction, a=A4, b=B4):
    return [fraction * a[k] + (1 - fraction) * b[k] for k in range(4)]


def cal_record(cid, instrument, deviations, reference=None):
    reference = [0.5, 0.5, 0.5, 0.5] if reference is None else reference
    return {'id': cid, 'instrument': instrument,
            'reference': list(reference),
            'values': [reference[k] + deviations[k] for k in range(4)]}


def base_package():
    """两个仪器、两片生产片、比例范围 [0.2,0.8] 的干净基准包。"""
    training = [{'id': f'T-{i}', 'instrument': 'I1', 'values': mix4(f), 'fraction': f}
                 for i, f in enumerate((0.0, 0.25, 0.5, 0.75, 1.0), 1)]
    calibration = [
        cal_record('C-I1', 'I1', [0.02, 0.03, 0.01, 0.02]),
        cal_record('C-I2', 'I2', [0.025, 0.02, 0.03, 0.015]),
    ]
    production = [
        {'id': 'P1', 'instrument': 'I1', 'mass': 10.0, 'limit': 0.30, 'values': mix4(0.30)},
        {'id': 'P2', 'instrument': 'I2', 'mass': 5.0, 'limit': 0.50, 'values': mix4(0.70)},
    ]
    return {'version': 1, 'name': '基准双原料批', 'bands': BANDS4,
            'limited_material': '限用料', 'other_material': '其他料',
            'requisition': {'min_ratio': 0.20, 'max_ratio': 0.80},
            'training': training, 'calibration': calibration, 'production': production}


def check_precision():
    pkg = example_package()
    report = solve_package(pkg)
    truth = example_truth()
    ref_error = max_ref_error(report, truth)
    assert ref_error <= TOL, f'演示包参考谱误差 {ref_error}'
    assert report['reference_fit']['total_squared_residual'] < 1e-20
    gold = oracle(pkg)
    assert gold['identifiable']
    fit = report['reference_fit']['references']
    ref_oracle_err = max(
        max(abs(fit['limited'][k] - gold['refs_limited'][k]) for k in range(8)),
        max(abs(fit['other'][k] - gold['refs_other'][k]) for k in range(8)))
    assert ref_oracle_err <= 1e-10
    endpoint_errors = []
    for sid, item in report['results_by_id'].items():
        if not item['calibration_complete']:
            assert item['verdict'] == 'review' and item['min_fraction'] is None
            continue
        g_lo, g_hi = gold['raw_intervals'][sid]
        endpoint_errors.append(assert_close(item['spectral_min_fraction'], g_lo, f'{sid} spectral lo', 1e-10))
        endpoint_errors.append(assert_close(item['spectral_max_fraction'], g_hi, f'{sid} spectral hi', 1e-10))
        if gold['joint_feasible'] and sid in gold['projections']:
            p_lo, p_hi = gold['projections'][sid]
            endpoint_errors.append(assert_close(item['batch_min_fraction'], p_lo, f'{sid} batch lo', 1e-10))
            endpoint_errors.append(assert_close(item['batch_max_fraction'], p_hi, f'{sid} batch hi', 1e-10))
            assert item['endpoint_scope'] == 'batch_conditioned'
    # JSON 可序列化且无 NaN
    encoded = json.dumps(report, ensure_ascii=False, allow_nan=False)
    assert json.loads(encoded)['kind'] == 'dual_material_quantitative_report'
    return {'reference_vs_truth_max_err': ref_error,
            'reference_vs_fraction_oracle_max_err': ref_oracle_err,
            'endpoint_max_err': max(endpoint_errors),
            'report_bytes': len(encoded.encode())}


def check_invariance():
    pkg = base_package()
    r1 = solve_package(pkg)
    rng = Random(20261209)
    shuffled = copy.deepcopy(pkg)
    rng.shuffle(shuffled['training'])
    rng.shuffle(shuffled['calibration'])
    rng.shuffle(shuffled['production'])
    r2 = solve_package(shuffled)
    assert {s['id'] for s in r2['specimens']} == {'P1', 'P2'}
    max_order_err = 0.0
    for sid, a in r1['results_by_id'].items():
        b = r2['results_by_id'][sid]
        assert a['verdict'] == b['verdict'], (sid, a['verdict'], b['verdict'])
        for key in ('min_fraction', 'max_fraction', 'spectral_min_fraction',
                    'spectral_max_fraction', 'batch_min_fraction', 'batch_max_fraction'):
            if a[key] is None:
                assert b[key] is None
            else:
                max_order_err = max(max_order_err, abs(a[key] - b[key]))
                assert abs(a[key] - b[key]) <= 1e-12
    assert r1['reference_fit']['references'] == r2['reference_fit']['references']

    # 等价质量单位：全部质量 ×1000，比例型领料范围不变 -> 端点不变
    scaled = copy.deepcopy(pkg)
    for row in scaled['production']:
        row['mass'] *= 1000.0
    r3 = solve_package(scaled)
    max_unit_err = 0.0
    for sid, a in r1['results_by_id'].items():
        b = r3['results_by_id'][sid]
        assert a['verdict'] == b['verdict']
        for key in ('min_fraction', 'max_fraction'):
            max_unit_err = max(max_unit_err, abs(a[key] - b[key]))
            assert abs(a[key] - b[key]) <= 1e-12

    # 绝对质量型领料范围随单位一起换算（克 -> 千克量级）
    mass_mode = copy.deepcopy(pkg)
    mass_mode['requisition'] = {'min_mass': 3.0, 'max_mass': 12.0}  # 0.2*15 .. 0.8*15
    r4 = solve_package(mass_mode)
    mass_scaled = copy.deepcopy(mass_mode)
    for row in mass_scaled['production']:
        row['mass'] *= 0.001
    mass_scaled['requisition'] = {'min_mass': 0.003, 'max_mass': 0.012}
    r5 = solve_package(mass_scaled)
    max_mass_unit_err = 0.0
    for sid in r4['results_by_id']:
        a, b = r4['results_by_id'][sid], r5['results_by_id'][sid]
        for key in ('min_fraction', 'max_fraction'):
            max_mass_unit_err = max(max_mass_unit_err, abs(a[key] - b[key]))
            assert abs(a[key] - b[key]) <= 1e-12
    return {'order_max_err': max_order_err, 'ratio_mass_unit_max_err': max_unit_err,
            'absolute_mass_unit_max_err': max_mass_unit_err}


def check_ratio_forms():
    """同一组比例用分数、质量对、文本比、百分号等等价写法给出，结果一致。"""
    forms = [
        ({'fraction': 0.0}, 0.0),
        ({'masses': {'limited': 1, 'other': 3}}, 0.25),
        ({'mass_ratio': [1, 1]}, 0.5),
        ({'ratio': '3:1'}, 0.75),
        ({'ratio': '1/0'}, 1.0),
        ({'limited_mass': 2, 'other_mass': 2}, 0.5),
        ({'质量比例': '1：3'}, 0.25),
        ({'ratio': '50%'}, 0.5),
    ]
    training = [{'id': f'T{i}', 'values': mix4(f), **extra} for i, (extra, f) in enumerate(forms)]
    pkg = {'version': 1, 'name': '比例写法', 'bands': BANDS4,
           'training': training,
           'calibration': [cal_record('C-I1', 'I1', [0.02] * 4)],
           'production': [{'id': 'P1', 'instrument': 'I1', 'mass': 1.0,
                           'limit': 0.9, 'values': mix4(0.5)}]}
    report = solve_package(pkg)
    fit = report['reference_fit']['references']
    err_a = max(abs(fit['limited'][k] - A4[k]) for k in range(4))
    err_b = max(abs(fit['other'][k] - B4[k]) for k in range(4))
    assert max(err_a, err_b) <= TOL
    # 等价质量单位：质量对整体放大不改变分数（1:3 与 2:6 同义）
    pkg2 = copy.deepcopy(pkg)
    pkg2['training'][1]['masses'] = {'limited': 10, 'other': 30}
    r2 = solve_package(pkg2)
    assert r2['reference_fit']['references'] == report['reference_fit']['references']
    return {'ratio_forms': len(forms), 'reference_max_err': max(err_a, err_b)}


def check_calibration_gate():
    pkg = base_package()
    pkg['production'].append({'id': 'P3', 'instrument': 'I9', 'mass': 7.0,
                             'limit': 0.30, 'values': mix4(0.20)})
    report = solve_package(pkg)
    p3 = report['results_by_id']['P3']
    assert p3['calibration_complete'] is False
    assert p3['feasible'] is None  # 缺校准：未评估，而非“无解”
    assert p3['verdict'] == 'review'
    assert p3['min_fraction'] is None and p3['max_fraction'] is None
    assert 'missing_calibration_for_instrument' in p3['reasons']
    assert report['calibration']['missing_instruments'] == ['I9']
    assert report['calibration']['complete'] is False
    assert report['batch_analysis']['status'] == 'calibration_incomplete'
    assert report['certification']['certifiable'] is False
    assert any('missing_calibration:I9' in reason for reason in report['certification']['block_reasons'])
    assert report['verdicts']['P3'] != 'compliant'
    # 已校准仪器的片仍可正常归类，且整批数学相容
    assert report['batch_analysis']['joint_feasible'] is True
    assert report['results_by_id']['P1']['verdict'] in ('compliant', 'review', 'exceeded')
    return {'missing_instrument': 'I9', 'p3_verdict': p3['verdict']}


def check_identifiability():
    pkg = base_package()
    pkg['training'] = [{'id': f'T-{i}', 'instrument': 'I1', 'values': mix4(0.4), 'fraction': 0.4}
                       for i in range(5)]
    report = solve_package(pkg)
    fit = report['reference_fit']
    assert fit['identifiable'] is False
    assert fit['identifiability'] == 'ratio_constant'
    assert '无法区分两份纯料参考谱' in fit['reason']
    refs = fit['references']
    canonical = mix4(0.4)
    assert max(abs(refs['limited'][k] - canonical[k]) for k in range(4)) < 1e-12
    assert refs['limited'] == refs['other']
    assert fit['total_squared_residual'] < 1e-24
    assert report['batch_analysis']['status'] == 'reference_unidentified'
    assert report['certification']['certifiable'] is False
    assert all(item['verdict'] == 'review' for item in report['specimens'])
    assert all('reference_not_identifiable' in item['reasons'] for item in report['specimens'])

    # 带噪声的恒定比例训练：规范解 a=b=均值谱，SSE 必须是全局最小
    noisy = copy.deepcopy(pkg)
    rng = Random(7)
    for i, row in enumerate(noisy['training']):
        row['values'] = [mix4(0.4)[k] + rng.uniform(-0.01, 0.01) for k in range(4)]
    r = solve_package(noisy)
    f2 = r['reference_fit']
    mean_spectrum = [sum(row['values'][k] for row in noisy['training']) / 5 for k in range(4)]
    assert max(abs(f2['references']['limited'][k] - mean_spectrum[k]) for k in range(4)) < 1e-12
    assert max(abs(f2['references']['other'][k] - mean_spectrum[k]) for k in range(4)) < 1e-12
    expected_sse = sum((v - mean_spectrum[k]) ** 2 for row in noisy['training']
                       for k, v in enumerate(row['values']))
    assert abs(f2['total_squared_residual'] - expected_sse) < 1e-12
    return {'constant_ratio_status': report['batch_analysis']['status'],
            'noisy_min_sse_err': abs(f2['total_squared_residual'] - expected_sse)}


def check_no_solution():
    pkg = base_package()
    pkg['production'][0]['limit'] = 0.35  # P1 单片上界约 0.325，单独判达标
    bad = {'id': 'PBAD', 'instrument': 'I1', 'mass': 6.0, 'limit': 0.30,
           'values': [mix4(0.5)[0] + 1.0, *mix4(0.5)[1:]]}
    pkg['production'].append(bad)
    report = solve_package(pkg)
    bad_item = report['results_by_id']['PBAD']
    assert bad_item['feasible'] is False
    assert bad_item['spectral_min_fraction'] is None and bad_item['spectral_max_fraction'] is None
    assert bad_item['verdict'] == 'no_solution'
    assert report['batch_analysis']['status'] == 'no_solution_specimen'
    assert report['batch_analysis']['has_no_solution_specimen'] is True
    assert 'PBAD' in report['batch_analysis']['no_solution_ids']
    # 整批无解：任何单片都不得出具达标结论
    assert not any(v == 'compliant' for v in report['verdicts'].values()), report['verdicts']
    p1 = report['results_by_id']['P1']
    assert p1['solo_verdict'] == 'compliant'  # 其单片证据本身仍达标
    assert p1['verdict'] == 'review'          # 权威结论被整批无解扣留
    assert report['certification']['certifiable'] is False
    assert 'specimen_no_solution' in report['certification']['block_reasons']
    gold = oracle(pkg)
    assert gold['no_solution'] == ['PBAD']
    return {'no_solution_ids': report['batch_analysis']['no_solution_ids'],
            'verdicts': report['verdicts']}


def check_batch_incompatible():
    pkg = {'version': 1, 'name': '整批不相容', 'bands': BANDS4,
           'requisition': {'min_ratio': 0.80, 'max_ratio': 1.00},
           'training': [{'id': f'T-{i}', 'values': mix4(f), 'fraction': f}
                        for i, f in enumerate((0.0, 0.25, 0.5, 0.75, 1.0), 1)],
           'calibration': [cal_record('C-I1', 'I1', [0.005] * 4)],
           'production': [
               {'id': 'QL1', 'instrument': 'I1', 'mass': 10.0, 'limit': 0.30,
                'values': mix4(0.05)},
               {'id': 'QL2', 'instrument': 'I1', 'mass': 10.0, 'limit': 0.30,
                'values': mix4(0.08)},
           ]}
    report = solve_package(pkg)
    ba = report['batch_analysis']
    assert ba['status'] == 'batch_incompatible', ba['status']
    assert ba['joint_feasible'] is False
    assert ba['has_no_solution_specimen'] is False
    assert all(item['feasible'] for item in report['specimens'])
    assert ba['aggregate_interval'][1] < 0.20, ba['aggregate_interval']
    # 两片单独看都在限额内（solo 达标），但整批领料范围无法同时满足
    for sid in ('QL1', 'QL2'):
        item = report['results_by_id'][sid]
        assert item['spectral_max_fraction'] < 0.15
        assert item['solo_verdict'] == 'compliant'
        assert item['verdict'] == 'review'
        assert 'batch_joint_constraint_not_feasible_withholds_compliance' in item['reasons']
    assert not any(v == 'compliant' for v in report['verdicts'].values())
    assert report['certification']['certifiable'] is False
    assert 'batch_requisition_incompatible' in report['certification']['block_reasons']
    gold = oracle(pkg)
    assert gold['joint_feasible'] is False
    assert not gold['no_solution']
    return {'status': ba['status'], 'aggregate_interval': ba['aggregate_interval'],
            'verdicts': report['verdicts']}


def check_batch_projection():
    # 宽偏差使单片区间均为 [0,1]；精确 0.5 领料比例 + 质量 10:1 ->
    # 大片被投影到 [0.45, 0.55]，小片保持 [0,1]。
    pkg = {'version': 1, 'name': '投影收紧', 'bands': BANDS4,
           'requisition': {'min_ratio': 0.5, 'max_ratio': 0.5},
           'training': [{'id': f'T-{i}', 'values': mix4(f), 'fraction': f}
                        for i, f in enumerate((0.0, 0.25, 0.5, 0.75, 1.0), 1)],
           'calibration': [cal_record('C-I1', 'I1', [1.0] * 4, reference=[0.0] * 4)],
           'production': [
               {'id': 'BIG', 'instrument': 'I1', 'mass': 10.0, 'limit': 0.50,
                'values': mix4(0.5)},
               {'id': 'SMALL', 'instrument': 'I1', 'mass': 1.0, 'limit': 0.90,
                'values': mix4(0.5)},
           ]}
    report = solve_package(pkg)
    big = report['results_by_id']['BIG']
    small = report['results_by_id']['SMALL']
    assert_close(big['batch_min_fraction'], 0.45, 'BIG batch lo', 1e-10)
    assert_close(big['batch_max_fraction'], 0.55, 'BIG batch hi', 1e-10)
    assert_close(small['batch_min_fraction'], 0.0, 'SMALL batch lo', 1e-10)
    assert_close(small['batch_max_fraction'], 1.0, 'SMALL batch hi', 1e-10)
    gold = oracle(pkg)
    assert_close(big['min_fraction'], gold['projections']['BIG'][0], 'BIG vs oracle lo', 1e-10)
    assert_close(big['max_fraction'], gold['projections']['BIG'][1], 'BIG vs oracle hi', 1e-10)
    # 大片区间跨越 0.5 限额 -> 待复核
    assert big['verdict'] == 'review', big['verdict']
    # 放宽单片限额到 0.56 -> 上界 0.55 <= 0.56 达标
    pkg2 = copy.deepcopy(pkg)
    pkg2['production'][0]['limit'] = 0.56
    r2 = solve_package(pkg2)
    assert r2['results_by_id']['BIG']['verdict'] == 'compliant'
    # 限额 0.44 -> 下界 0.45 > 0.44 超限
    pkg3 = copy.deepcopy(pkg)
    pkg3['production'][0]['limit'] = 0.44
    r3 = solve_package(pkg3)
    assert r3['results_by_id']['BIG']['verdict'] == 'exceeded'
    return {'big_interval': [big['batch_min_fraction'], big['batch_max_fraction']],
            'limit_0.50': big['verdict'], 'limit_0.56': r2['results_by_id']['BIG']['verdict'],
            'limit_0.44': r3['results_by_id']['BIG']['verdict']}


def check_classification_boundaries():
    def boundary_package(y_values, limit):
        return {'version': 1, 'name': '边界归类', 'bands': BANDS4,
                'requisition': {'min_ratio': 0.0, 'max_ratio': 1.0},
                'training': [{'id': f'T-{i}', 'values': mix4(f), 'fraction': f}
                             for i, f in enumerate((0.0, 0.25, 0.5, 0.75, 1.0), 1)],
                'calibration': [cal_record('C-I1', 'I1', [0.02] * 4)],
                'production': [{'id': 'Q', 'instrument': 'I1', 'mass': 1.0,
                                'limit': limit, 'values': y_values}]}

    d = 0.02
    # 上界恰好 = 0.30：绑定波段 k=0（Δ=0.8, b=B4[0]=0.1），y0 = b + Δ*L - d
    y_upper = mix4(0.30)
    y_upper[0] = B4[0] + (A4[0] - B4[0]) * 0.30 - d
    r_up = solve_package(boundary_package(y_upper, 0.30))
    q_up = r_up['results_by_id']['Q']
    assert_close(q_up['max_fraction'], 0.30, 'upper boundary endpoint', 1e-12)
    assert q_up['verdict'] == 'compliant', (q_up['verdict'], q_up['reasons'])

    # 下界 0.40 > 限额 0.30 -> 超限
    y_lower = mix4(0.40)
    y_lower[0] = B4[0] + (A4[0] - B4[0]) * 0.40 + d
    r_low = solve_package(boundary_package(y_lower, 0.30))
    q_low = r_low['results_by_id']['Q']
    assert_close(q_low['min_fraction'], 0.40, 'lower boundary endpoint', 1e-12)
    assert q_low['verdict'] == 'exceeded', (q_low['verdict'], q_low['reasons'])

    # 区间 [约 .275, .325] 跨限额 0.30 -> 待复核
    r_straddle = solve_package(boundary_package(mix4(0.30), 0.30))
    q_str = r_straddle['results_by_id']['Q']
    assert q_str['min_fraction'] < 0.30 < q_str['max_fraction']
    assert q_str['verdict'] == 'review', q_str['verdict']

    gold_up = oracle(boundary_package(y_upper, 0.30))
    assert_close(q_up['max_fraction'], gold_up['raw_intervals']['Q'][1], 'upper vs oracle', 1e-12)
    gold_low = oracle(boundary_package(y_lower, 0.30))
    assert_close(q_low['min_fraction'], gold_low['raw_intervals']['Q'][0], 'lower vs oracle', 1e-12)
    return {'upper_equality': q_up['verdict'], 'clear_exceed': q_low['verdict'],
            'straddle': q_str['verdict'],
            'straddle_interval': [q_str['min_fraction'], q_str['max_fraction']]}


# ---------------------------------------------------------------------------
# HTTP 与 CLI 端到端
# ---------------------------------------------------------------------------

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
        assert response.status == expect, (path, response.status, data[:500])
        return json.loads(data) if response.headers.get_content_type() == 'application/json' else data


def check_http():
    with tempfile.TemporaryDirectory(prefix='quant-verify-') as directory:
        database = Path(directory) / 'store.sqlite3'
        with serve(database) as base:
            root = call(base, '/')
            assert '谱阈放行'.encode() in root
            spec = call(base, '/api/quantitative/spec')
            assert spec['version'] == 1
            assert 'POST /api/quantitative/evaluate' in spec['endpoints']
            demo = call(base, '/api/quantitative/example')
            assert len(demo['bands']) == 8 and len(demo['training']) == 11
            report = call(base, '/api/quantitative/evaluate', demo)
            truth = example_truth()
            assert max_ref_error(report, truth) <= TOL
            assert report['kind'] == 'dual_material_quantitative_report'
            # 别名前缀同样可用
            small = base_package()
            alias_report = call(base, '/api/quantmix/evaluate', small)
            assert alias_report['version'] == 1 and len(alias_report['specimens']) == 2
            alias2 = call(base, '/api/dual_mix/evaluate', small)
            assert alias2['batch_analysis']['status'] in (
                'feasible', 'calibration_incomplete')
            # 非法包 -> 400
            call(base, '/api/quantitative/evaluate', {'bands': [1, 2]}, expect=400)
            call(base, '/api/quantitative/evaluate', {}, expect=400)
            # 旧单材质演示接口与工作台首页保持兼容
            bundle = call(base, '/api/example')
            assert len(bundle['samples']) == 294
            study = call(base, '/api/studies', bundle)
            assert study['splits'] == {'calibration': 114, 'train': 108, 'trial': 72}
    return {'http_endpoints': ['/api/quantitative/example', '/api/quantitative/evaluate',
                               '/api/quantmix/evaluate', '/api/dual_mix/evaluate',
                               '/api/quantitative/spec'],
            'legacy_example_still_works': True}


def check_cli():
    with tempfile.TemporaryDirectory(prefix='quant-cli-') as directory:
        directory = Path(directory)
        package_path = directory / 'package.json'
        report_path = directory / 'report.json'
        exported = subprocess.run(
            [sys.executable, '-B', '-m', 'spectragate.quantitative', '--example',
             '--output', str(package_path)],
            cwd=REPO, capture_output=True, text=True, timeout=60)
        assert exported.returncode == 0, exported.stderr
        assert json.loads(package_path.read_text(encoding='utf-8'))['name']
        run = subprocess.run(
            [sys.executable, '-B', '-m', 'spectragate.quantitative',
             '--input', str(package_path), '--output', str(report_path)],
            cwd=REPO, capture_output=True, text=True, timeout=60)
        assert run.returncode == 0, run.stderr
        report = json.loads(report_path.read_text(encoding='utf-8'))
        assert max_ref_error(report, example_truth()) <= TOL
        demo = subprocess.run(
            [sys.executable, '-B', '-m', 'spectragate.quantitative', '--demo-report'],
            cwd=REPO, capture_output=True, text=True, timeout=60)
        assert demo.returncode == 0, demo.stderr
        assert json.loads(demo.stdout)['kind'] == 'dual_material_quantitative_report'
    return {'cli_module': 'spectragate.quantitative', 'package_and_report_roundtrip': True}


CHECKS = {
    'precision': check_precision,
    'invariance': check_invariance,
    'ratio_forms': check_ratio_forms,
    'calibration': check_calibration_gate,
    'identifiability': check_identifiability,
    'no_solution': check_no_solution,
    'batch_incompatible': check_batch_incompatible,
    'batch_projection': check_batch_projection,
    'classification': check_classification_boundaries,
    'http': check_http,
    'cli': check_cli,
}


def main():
    parser = argparse.ArgumentParser(description='双原料定量试批验证')
    parser.add_argument('workflow', choices=['all', *CHECK_NAMES], default='all', nargs='?')
    args = parser.parse_args()
    selected = list(CHECK_NAMES) if args.workflow == 'all' else [args.workflow]
    results = {}
    for name in selected:
        results[name] = CHECKS[name]()
        print(f'[ok] {name}: {json.dumps(results[name], ensure_ascii=False, sort_keys=True)}', flush=True)
    print(json.dumps({'quantitative_verified': results}, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()

