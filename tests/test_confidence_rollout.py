"""灰度状态机的进程内集成测试：真实夹具 + SQLite 存储 + 两种模式。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spectragate import registry, release  # noqa: E402
from spectragate.confidence_plan import canonical_specimen_rows  # noqa: E402
from spectragate.errors import InputError  # noqa: E402
from spectragate.fixture import example_bundle  # noqa: E402
from spectragate.rollout import ShadowRollout  # noqa: E402
from spectragate.store import ArtifactStore  # noqa: E402
from spectragate.study import describe  # noqa: E402

POLICY = dict(min_coverage=.8, max_review_rate=.55, min_automatic_accuracy=.8, min_rows=12)
GENEROUS = [dict(through=376, min_pairs=3, max_extra_errors=1.0, max_extra_reviews=1.0),
            dict(through=394, min_pairs=3, max_extra_errors=1.0, max_extra_reviews=1.0)]


class RolloutIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='rollout-test-')
        self.db = Path(self.tmp.name) / 'store.sqlite3'
        self.store = ArtifactStore(str(self.db))
        self.bundle = example_bundle()
        self.study_id = self.store.save('study', self.bundle, {'name': self.bundle['name']})
        self.final_tick = describe(self.study_id, self.bundle, {})['final_truth']
        self.incumbent = self._seal(.35)
        self.candidate = self._seal(.04)

    def tearDown(self):
        self.tmp.cleanup()

    def _seal(self, shrinkage):
        model = registry.training(self.store, self.study_id, self.bundle, shrinkage)
        calibration = registry.calibration_run(self.store, self.study_id, self.bundle,
                                               model['id'], .12)
        receipt = release.seal(self.store, self.study_id, self.bundle, calibration['id'], POLICY)
        return receipt['id']

    def _new_rollout(self):
        return ShadowRollout(ArtifactStore(str(self.db)))

    def test_confidence_wait_idempotent_early_promote_and_restart(self):
        rollout = ShadowRollout(self.store)
        plan = rollout.create(self.study_id, self.incumbent, self.candidate, GENEROUS,
                              body={'risk_cap': .05})
        self.assertEqual(plan['mode'], 'confidence')
        self.assertEqual(plan['budget']['look_count'], 2)
        route = plan['id']

        waited = rollout.observe(self.study_id, route, expected=0, tick=376)
        self.assertEqual(waited['report']['decision'], 'wait')
        self.assertEqual(waited['report']['reason'], 'truth_pending')
        self.assertEqual(waited['look_index'], 0)
        self.assertEqual(waited['revision'], 1)

        # 重复查询（携带新修订号、同一截点）返回同一文档，不新增事件
        repeated = rollout.observe(self.study_id, route, expected=1, tick=376)
        self.assertEqual(repeated, waited)

        promoted = rollout.observe(self.study_id, route, expected=1, tick=self.final_tick)
        self.assertEqual(promoted['status'], 'promoted')
        self.assertEqual(promoted['active_release'], self.candidate)
        self.assertEqual(promoted['report']['decision'], 'promote')
        self.assertEqual(promoted['report']['look'], 0)
        self.assertEqual(len(promoted['report']['cells']), 4)

        # 重新打开存储（模拟服务重启）：历史按修订重放，当前指针一致
        restarted = self._new_rollout()
        view = restarted.inspect(self.study_id, route)
        self.assertEqual(view['current']['status'], 'promoted')
        self.assertEqual(view['current']['active_release'], self.candidate)
        self.assertEqual([item['revision'] for item in view['history']], [0, 1, 2])

        # 晋升后仍可回滚，且保留晋升记录
        rolled = restarted.rollback(self.study_id, route, expected=2, reason='单元测试回滚')
        self.assertEqual(rolled['status'], 'rolled_back')
        self.assertEqual(rolled['active_release'], self.incumbent)
        self.assertEqual([item['revision'] for item in
                          restarted.inspect(self.study_id, route)['history']], [0, 1, 2, 3])

    def test_confidence_final_failure_retains_incumbent(self):
        stages = [dict(through=376, min_pairs=19, max_extra_errors=1.0, max_extra_reviews=1.0),
                  dict(through=394, min_pairs=37, max_extra_errors=1.0, max_extra_reviews=1.0)]
        rollout = ShadowRollout(self.store)
        plan = rollout.create(self.study_id, self.incumbent, self.candidate, stages,
                              body={'risk_cap': .05})
        first = rollout.observe(self.study_id, plan['id'], expected=0, tick=self.final_tick)
        self.assertEqual(first['report']['decision'], 'continue')
        self.assertEqual(first['look_index'], 1)
        final = rollout.observe(self.study_id, plan['id'], expected=1, tick=self.final_tick)
        self.assertEqual(final['status'], 'retained')
        self.assertEqual(final['active_release'], self.incumbent)
        self.assertEqual(final['report']['decision'], 'retain')
        # 末次报告仍公布全部单元的配对计数与上界
        self.assertEqual(len(final['report']['cells']), 4)
        self.assertTrue(all(cell['upper_bound'] is not None for cell in final['report']['cells']))

    def test_legacy_point_mode_keeps_final_stage_promotion(self):
        # 不带风险配置 -> 既有窗口阶段语义：第一阶段通过只推进 stage，不切换版本
        rollout = ShadowRollout(self.store)
        plan = rollout.create(self.study_id, self.incumbent, self.candidate, GENEROUS)
        waited = rollout.observe(self.study_id, plan['id'], expected=0, tick=376)
        self.assertEqual(waited['report']['reason'], 'truth_pending')
        stage_one = rollout.observe(self.study_id, plan['id'], expected=1, tick=self.final_tick)
        self.assertEqual(stage_one['stage'], 1)
        self.assertEqual(stage_one['status'], 'observing')
        self.assertEqual(stage_one['active_release'], self.incumbent)
        promoted = rollout.observe(self.study_id, plan['id'], expected=2, tick=self.final_tick)
        self.assertEqual(promoted['status'], 'promoted')
        self.assertEqual(promoted['active_release'], self.candidate)

    def test_bad_confidence_config_rejected(self):
        rollout = ShadowRollout(self.store)
        with self.assertRaises(InputError):
            rollout.create(self.study_id, self.incumbent, self.candidate, GENEROUS,
                           body={'risk_cap': 1.5})
        with self.assertRaises(InputError):
            rollout.create(self.study_id, self.incumbent, self.candidate, GENEROUS,
                           body={'risk_cap': .05, 'stations': ['火星工位']})
        with self.assertRaises(InputError):
            rollout.create(self.study_id, self.incumbent, self.candidate, GENEROUS,
                           body={'risk_cap': .05, 'allocation':
                                 {'scheme': 'look_quotas', 'quotas': [.04, .04]}})

    def test_canonical_specimen_dedup_keeps_one_pair_per_specimen(self):
        rows = [
            {'id': 'scan-a2', 'specimen': 'S1', 'instrument': 'W1', 'acquired': 10},
            {'id': 'scan-a1', 'specimen': 'S1', 'instrument': 'W1', 'acquired': 5},
            {'id': 'scan-b1', 'specimen': 'S2', 'instrument': 'W1', 'acquired': 7},
            {'id': 'scan-c1', 'specimen': 'S3', 'instrument': 'W2', 'acquired': 1},
        ]
        chosen = canonical_specimen_rows(rows)
        self.assertEqual([row['specimen'] for row in chosen], ['S1', 'S2', 'S3'])
        s1 = [row for row in chosen if row['specimen'] == 'S1'][0]
        self.assertEqual(s1['id'], 'scan-a1')  # 最早采样的扫描代表该标本


if __name__ == '__main__':
    unittest.main(verbosity=2)
