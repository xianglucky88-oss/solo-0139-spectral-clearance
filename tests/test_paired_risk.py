"""paired_risk 统计核心与风险额度的单元测试（仅标准库）。"""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spectragate.paired_risk import (  # noqa: E402
    METRICS, SCHEME_EQUAL_CELL, SCHEME_LOOK_QUOTAS, allocate_budget, assess_look,
    beta_quantile, cp_lower, cp_upper, empty_cross, paired_rd_upper_bound,
    regularized_incomplete_beta,
)


class BetaAndCPTests(unittest.TestCase):
    def test_beta_quantile_inverts_incomplete_beta(self):
        for p, a, b in [(0.01, 1, 10), (0.05, 1, 10), (0.5, 3, 7), (0.99, 5, 2)]:
            x = beta_quantile(p, a, b, iterations=70)
            self.assertAlmostEqual(regularized_incomplete_beta(x, a, b), p, places=10)

    def test_cp_endpoints_known_formulas(self):
        n = 20
        tail = 0.05
        # 0 次成功的单侧 CP 上界 = 1 - tail^(1/n)
        self.assertAlmostEqual(cp_upper(0, n, tail), 1 - tail ** (1 / n), places=12)
        # n 次成功的单侧 CP 下界 = tail^(1/n)
        self.assertAlmostEqual(cp_lower(n, n, tail), tail ** (1 / n), places=12)
        self.assertEqual(cp_upper(n, n, tail), 1.0)
        self.assertEqual(cp_lower(0, n, tail), 0.0)
        # 界的单调性：成功越多，上界越高
        uppers = [cp_upper(k, n, tail) for k in range(n + 1)]
        self.assertEqual(uppers, sorted(uppers))
        lowers = [cp_lower(k, n, tail) for k in range(n + 1)]
        self.assertEqual(lowers, sorted(lowers))

    def test_paired_bound_direction_and_bounds(self):
        # 全部候选更差：上界应接近 1
        cross = empty_cross()
        cross['new_only'] = 40
        upper, detail = paired_rd_upper_bound(cross, 0.05)
        self.assertGreater(upper, 0.9)
        self.assertEqual(detail['method'], 'exact_paired')
        # 全部候选更好：上界应为负（保守地承认风险差为负）
        cross = empty_cross()
        cross['old_only'] = 40
        upper, _ = paired_rd_upper_bound(cross, 0.05)
        self.assertLess(upper, 0.0)
        # 全部同向无不利：上界为正且随 n 收缩
        cross_small = empty_cross(); cross_small['neither'] = 10
        cross_large = empty_cross(); cross_large['neither'] = 400
        u_small, _ = paired_rd_upper_bound(cross_small, 0.05)
        u_large, _ = paired_rd_upper_bound(cross_large, 0.05)
        self.assertGreater(u_small, u_large)
        self.assertGreater(u_large, 0.0)
        # Hoeffding 备选界可计算且不越界
        cross = empty_cross(); cross['new_only'] = 5; cross['neither'] = 95
        u_h, detail_h = paired_rd_upper_bound(cross, 0.05, method='hoeffding')
        self.assertEqual(detail_h['method'], 'hoeffding')
        self.assertTrue(-1 <= u_h <= 1)

    def test_invalid_alpha_and_empty(self):
        with self.assertRaises(ValueError):
            paired_rd_upper_bound(empty_cross(), 0.0)
        with self.assertRaises(ValueError):
            paired_rd_upper_bound(empty_cross(), 1.2)
        cross = empty_cross()
        with self.assertRaises(ValueError):
            paired_rd_upper_bound(cross, 0.05)


class BudgetTests(unittest.TestCase):
    def test_equal_cell_accounting_covers_all_units(self):
        budget = allocate_budget(stations=['W1', 'W2', 'W3'], metric_keys=METRICS,
                                 look_count=4, risk_cap=0.05, scheme=SCHEME_EQUAL_CELL)
        w, m, k = 3, 2, 4
        self.assertEqual(len(budget['cells']), w * m * k)
        self.assertAlmostEqual(budget['cells'][0]['alpha'], 0.05 / (w * m * k), places=15)
        self.assertAlmostEqual(budget['accounted_cell_alpha'], 0.05, places=12)
        self.assertLessEqual(budget['accounted_cell_alpha'], budget['risk_cap'] + 1e-12)
        self.assertEqual([look['quota'] for look in budget['looks']], [0.0125] * 4)
        # 每个时点的额度等于该时点全部单元 alpha 之和
        for look in budget['looks']:
            units = [c for c in budget['cells'] if c['look'] == look['look']]
            self.assertAlmostEqual(sum(c['alpha'] for c in units), look['quota'], places=15)

    def test_custom_look_quotas(self):
        budget = allocate_budget(stations=['W1'], metric_keys=METRICS, look_count=2,
                                 risk_cap=0.10, scheme=SCHEME_LOOK_QUOTAS,
                                 look_quotas=[0.03, 0.05])
        self.assertAlmostEqual(budget['looks'][0]['cell_alpha'], 0.03 / 2, places=15)
        self.assertAlmostEqual(budget['looks'][1]['cell_alpha'], 0.05 / 2, places=15)
        self.assertAlmostEqual(budget['accounted_cell_alpha'], 0.08, places=12)

    def test_budget_validation(self):
        kw = dict(stations=['W1'], metric_keys=METRICS, look_count=2, risk_cap=0.05)
        with self.assertRaises(ValueError):
            allocate_budget(**{**kw, 'risk_cap': 1.0})
        with self.assertRaises(ValueError):
            allocate_budget(**{**kw, 'stations': []})
        with self.assertRaises(ValueError):
            allocate_budget(**{**kw, 'stations': ['W1', 'W1']})
        with self.assertRaises(ValueError):
            allocate_budget(**{**kw, 'look_count': 0})
        with self.assertRaises(ValueError):
            allocate_budget(**{**kw, 'scheme': 'bogus'})
        with self.assertRaises(ValueError):
            allocate_budget(**{**kw, 'scheme': SCHEME_LOOK_QUOTAS, 'look_quotas': [0.04, 0.04, 0.04]})
        with self.assertRaises(ValueError):
            allocate_budget(**{**kw, 'scheme': SCHEME_LOOK_QUOTAS, 'look_quotas': [0.04, 0.04]})  # 和 .08>.05


def evidence_from_crosses(station_cross):
    """station_cross: {station: {metric: cross}}，工位标本数取错误指标 n。"""
    evidence = {}
    for station, metrics in station_cross.items():
        evidence[station] = {
            'specimens': sum(metrics[METRICS[0]].values()),
            'pending_truth': 0,
            'unsupported': 0,
            'metrics': {metric: {'cross': cross} for metric, cross in metrics.items()},
        }
    return evidence


class AssessLookDecisionTests(unittest.TestCase):
    def _budget(self, k=2, cap=0.05, stations=('W1', 'W2')):
        return allocate_budget(stations=list(stations), metric_keys=METRICS, look_count=k,
                               risk_cap=cap)

    def _stage(self, limit=.01, min_pairs=3):
        return {'through': 100, 'min_pairs': min_pairs,
                'max_extra_errors': limit, 'max_extra_reviews': limit}

    def test_tight_limit_small_sample_continues_then_large_sample_promotes(self):
        budget = self._budget(k=2)
        # look0：n=10 全同，alpha=.00625 下 UCB≈0.44，远超 L=.01 -> continue
        small = {s: {m: (lambda c: (c.update(neither=10) or c))(empty_cross())
                     for m in METRICS} for s in budget['stations']}
        r0 = assess_look(budget=budget, look=0, stage=self._stage(),
                         evidence=evidence_from_crosses(small))
        self.assertEqual(r0['decision'], 'continue')
        self.assertFalse(r0['all_bounds_pass'])
        self.assertEqual(len(r0['cells']), 4)
        self.assertTrue(any(c['check'] == 'extra_errors' for c in r0['checks']))
        for cell in r0['cells']:
            self.assertIn('upper_bound', cell)
            self.assertIn('alpha', cell)
            self.assertEqual(cell['alpha'], 0.05 / 8)

        # look1（累计）：n=1000 全同，UCB≈0.0058 <= .01 -> 全部达标 -> promote
        large = {s: {m: (lambda c: (c.update(neither=1000) or c))(empty_cross())
                     for m in METRICS} for s in budget['stations']}
        r1 = assess_look(budget=budget, look=1, stage=self._stage(),
                         evidence=evidence_from_crosses(large))
        self.assertEqual(r1['decision'], 'promote')
        self.assertTrue(r1['all_bounds_pass'] and r1['support_ok'])
        self.assertEqual(r1['checks'], [])

    def test_final_failure_retains(self):
        budget = self._budget(k=1)
        # 单时点计划，候选独发较多，限额 0.02 -> 上界不达标 -> retain
        crosses = {}
        for s in budget['stations']:
            crosses[s] = {}
            for m in METRICS:
                cross = empty_cross()
                cross['new_only'] = 20
                cross['neither'] = 80
                crosses[s][m] = cross
        result = assess_look(budget=budget, look=0,
                            stage={'through': 100, 'min_pairs': 3,
                                   'max_extra_errors': .02, 'max_extra_reviews': .02},
                            evidence=evidence_from_crosses(crosses))
        self.assertEqual(result['decision'], 'retain')
        self.assertTrue(any(c['check'] in ('extra_errors', 'extra_reviews')
                            for c in result['checks']))

    def test_support_gate_per_station_not_masked_by_totals(self):
        budget = self._budget(k=2)
        crosses = {
            'W1': {m: (lambda c: (c.update(neither=500) or c))(empty_cross()) for m in METRICS},
            'W2': {m: (lambda c: (c.update(neither=2) or c))(empty_cross()) for m in METRICS},
        }
        evidence = evidence_from_crosses(crosses)
        stage = {'through': 100, 'min_pairs': 10,
                'max_extra_errors': 1.0, 'max_extra_reviews': 1.0}
        result = assess_look(budget=budget, look=0, stage=stage, evidence=evidence)
        self.assertEqual(result['decision'], 'continue')
        support = [c for c in result['checks'] if c['check'] == 'pair_support']
        self.assertEqual({c['instrument'] for c in support}, {'W2'})

    def test_coverage_of_paired_ucb_is_at_least_nominal(self):
        # 有限样本覆盖的小型经验检查（精确界 + 对半 split 是保守的）。
        rng = random.Random(20261208)
        n, alpha, trials = 60, 0.05, 500
        p_plus, p_minus = 0.10, 0.05
        theta = p_plus - p_minus
        covered = 0
        for _ in range(trials):
            cross = empty_cross()
            for _ in range(n):
                u = rng.random()
                if u < p_plus:
                    cross['new_only'] += 1
                elif u < p_plus + p_minus:
                    cross['old_only'] += 1
                else:
                    cross['neither'] += 1
            upper, _ = paired_rd_upper_bound(cross, alpha)
            if theta <= upper + 1e-12:
                covered += 1
        self.assertGreaterEqual(covered / trials, 0.92)


if __name__ == '__main__':
    unittest.main(verbosity=2)
