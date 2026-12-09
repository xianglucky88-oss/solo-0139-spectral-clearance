#!/usr/bin/env python3
"""有限样本置信灰度的风险保证数值验证（固定种子，纯标准库）。

验证三件事：

1. 额度记账：W×M×K 个检验单元的 α 之和恰为配置上限；
2. 单元覆盖：配对风险差单侧上界的经验覆盖不低于名义置信；
3. 整计划误放行率（FWER）：在所有单元真实风险差都等于限额（全局零假设）
   且两项指标强相关时，按真实状态机（逐核验累计、首个全达标即晋升、末次
   失败留用）模拟，经验误放行率的 95% CP 上界仍不超过 risk_cap。

另给一个候选确实更优的对照场景，确认门禁不是恒阻断。

用法：python3 -B scripts/validate_risk_guarantee.py [replicates]
"""
import json
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spectragate.paired_risk import (  # noqa: E402
    METRICS, allocate_budget, assess_look, cp_upper, empty_cross,
    paired_rd_upper_bound,
)

SEED = 20261208


def correlated_directions(rng, n, p_plus, p_minus, rho):
    """生成 n 个标本上两项指标的配对方向，边际均为 (p_plus,p_minus,tie)。

    以概率 rho 让两项指标共享同一方向（诱发跨指标相关），否则独立抽取。
    返回 (err_dirs, review_dirs)，方向取值 +1/-1/0。
    """
    def draw_one():
        u = rng.random()
        if u < p_plus:
            return 1
        if u < p_plus + p_minus:
            return -1
        return 0

    err, review = [], []
    for _ in range(n):
        if rng.random() < rho:
            d = draw_one()
            err.append(d)
            review.append(d)
        else:
            err.append(draw_one())
            review.append(draw_one())
    return err, review


def crosses_from_dirs(directions):
    cross = empty_cross()
    for d in directions:
        if d == 1:
            cross['new_only'] += 1
        elif d == -1:
            cross['old_only'] += 1
        else:
            cross['neither'] += 1
    return cross


def simulate_plan(rng, budget, checkpoints, limit, p_plus, p_minus, rho,
                  min_pairs=10):
    """模拟一个完整计划，返回最终决策与晋升所在 look（未晋升为 None）。"""
    w_count = len(budget['stations'])
    k_count = budget['look_count']
    n_max = checkpoints[-1]
    # 每个工位生成全量累计流（两项指标相关）
    streams = {}
    for station in budget['stations']:
        err_dirs, rev_dirs = correlated_directions(rng, n_max, p_plus, p_minus, rho)
        streams[station] = {'extra_errors': err_dirs, 'extra_reviews': rev_dirs}

    stage = {'through': 0, 'min_pairs': min_pairs,
             'max_extra_errors': limit, 'max_extra_reviews': limit}
    for k in range(k_count):
        n_k = checkpoints[k]
        evidence = {}
        for station in budget['stations']:
            evidence[station] = {
                'specimens': n_k,
                'pending_truth': 0,
                'unsupported': 0,
                'metrics': {
                    metric: {'cross': crosses_from_dirs(streams[station][metric][:n_k])}
                    for metric in METRICS},
            }
        result = assess_look(budget=budget, look=k, stage=stage, evidence=evidence)
        if result['decision'] == 'promote':
            return 'promoted', k
        if result['decision'] == 'retain':
            return 'retained', None
    return 'retained', None


def main():
    replicates = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
    started = time.time()
    rng = random.Random(SEED)
    report = {'seed': SEED, 'replicates': replicates}

    # 1) 记账恒等式
    cap = 0.05
    stations = ['折镜台', '棱镜台']
    checkpoints = [40, 80, 160]
    budget = allocate_budget(stations=stations, metric_keys=METRICS, look_count=3,
                            risk_cap=cap, throughs=checkpoints)
    report['budget'] = {'W': len(stations), 'M': len(METRICS), 'K': 3,
                        'cell_alpha': budget['cells'][0]['alpha'],
                        'accounted_alpha': budget['accounted_cell_alpha']}
    assert budget['accounted_cell_alpha'] <= cap + 1e-12
    assert abs(budget['cells'][0]['alpha'] - cap / (2 * 2 * 3)) < 1e-15

    # 2) 单元覆盖（名义 1-alpha，精确 CP+对半 split 应保守）
    cov_trials = 3000
    n, alpha = 80, 0.01
    p_plus, p_minus = 0.10, 0.05
    theta = p_plus - p_minus
    covered = 0
    cov_rng = random.Random(SEED + 1)
    for _ in range(cov_trials):
        dirs, _ = correlated_directions(cov_rng, n, p_plus, p_minus, 0.0)
        upper, _ = paired_rd_upper_bound(crosses_from_dirs(dirs), alpha)
        covered += int(theta <= upper + 1e-12)
    coverage = covered / cov_trials
    report['cell_coverage'] = {'trials': cov_trials, 'nominal': 1 - alpha,
                              'observed': coverage}
    assert coverage >= 1 - alpha - 0.02, coverage

    # 3) 全局零假设下的整计划误放行率（指标强相关 rho=0.6）
    limit = 0.02
    null_p_plus, null_p_minus = limit + 0.02, 0.02  # theta = 0.02 = L
    false_promos = 0
    promo_looks = {}
    plan_rng = random.Random(SEED + 2)
    for _ in range(replicates):
        decision, look = simulate_plan(plan_rng, budget, checkpoints, limit,
                                       null_p_plus, null_p_minus, rho=0.6)
        if decision == 'promoted':
            false_promos += 1
            promo_looks[look] = promo_looks.get(look, 0) + 1
    fwer = false_promos / replicates
    fwer_cp_upper95 = cp_upper(false_promos, replicates, 0.05)
    report['fwer_null_correlated'] = {
        'rho_metric_correlation': 0.6,
        'true_rd': limit, 'limit': limit,
        'false_promotions': false_promos,
        'observed_fwer': fwer,
        'cp_one_sided_upper95': fwer_cp_upper95,
        'configured_cap': cap, 'promotion_looks': promo_looks,
    }
    assert fwer_cp_upper95 <= cap, (fwer_cp_upper95, cap)

    # 3b) 独立指标对照（rho=0），结论应一致
    false_ind = 0
    ind_rng = random.Random(SEED + 3)
    for _ in range(replicates):
        decision, _ = simulate_plan(ind_rng, budget, checkpoints, limit,
                                    null_p_plus, null_p_minus, rho=0.0)
        false_ind += int(decision == 'promoted')
    report['fwer_null_independent'] = {
        'false_promotions': false_ind,
        'observed_fwer': false_ind / replicates,
        'cp_one_sided_upper95': cp_upper(false_ind, replicates, 0.05),
        'configured_cap': cap}
    assert cp_upper(false_ind, replicates, 0.05) <= cap

    # 4) 功效对照：候选真实明显更优（theta=-0.10），单时点设计应能确认晋升
    power_budget = allocate_budget(stations=['W1'], metric_keys=METRICS, look_count=1,
                                   risk_cap=0.05, throughs=[400])
    power_rng = random.Random(SEED + 4)
    power_trials = 800
    promos = 0
    for _ in range(power_trials):
        decision, _ = simulate_plan(power_rng, power_budget, [400], limit=0.0,
                                    p_plus=0.02, p_minus=0.12, rho=0.3, min_pairs=10)
        promos += int(decision == 'promoted')
    report['power_favorable_alternative'] = {
        'design': 'W=1,M=2,K=1,n=400/cell,L=0',
        'true_rd': -0.10, 'promotions': promos, 'observed_power': promos / power_trials}
    assert promos / power_trials > 0.9

    report['elapsed_seconds'] = round(time.time() - started, 2)
    out = json.dumps(report, ensure_ascii=False, indent=2)
    print(out)
    out_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            'reports', 'risk_guarantee_validation.json')
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, 'w', encoding='utf-8') as handle:
        handle.write(out + '\n')
    print(f'\n[ok] 风险保证验证通过，结果已写入 {out_path}', file=sys.stderr)


if __name__ == '__main__':
    main()
