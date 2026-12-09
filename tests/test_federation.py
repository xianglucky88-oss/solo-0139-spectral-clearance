"""多工位联邦试验的单元/集成测试（标准库 unittest，亦可被 pytest 收集）。

直接运行：

    python3 -B tests/test_federation.py

这些测试把任务验收口径固化为可重复的自动化检查：1e-8 概率误差、复核去向
一致、未交齐阻断封存、封存件离线判定，以及真实 HTTP 工位链路。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from spectragate.errors import GateBlocked, MissingArtifact, TrialIncomplete  # noqa: E402
from spectragate.fixture import example_bundle  # noqa: E402
from spectragate.federation import (Coordinator, InProcessLink, SealedArtifact,  # noqa: E402
                                    StationNode, make_station_server,
                                    run_distributed_trial)
from spectragate.federation.coordinator import StationUnavailable  # noqa: E402
from spectragate.federation.manifest import write_fragment  # noqa: E402
from spectragate.server import make_server  # noqa: E402
from spectragate.store import ArtifactStore  # noqa: E402

POLICY = dict(min_coverage=.8, max_review_rate=.55,
              min_automatic_accuracy=.8, min_rows=12)
TOLERANCE = 1e-8
STATIONS = ('station-alpha', 'station-beta', 'station-gamma')


def split_demo(bundle):
    """与 scripts/verify_distributed 相同的三工位拆分（折镜台校准跨两工位）。"""
    rows = {sid: [] for sid in STATIONS}
    zhejing = {r['id'] for r in bundle['samples']
               if r['split'] == 'calibration' and r['instrument'] == '折镜台'}
    for index, row in enumerate(bundle['samples']):
        if row['id'] in zhejing:
            sid = STATIONS[0] if index % 2 == 0 else STATIONS[2]
        elif row['split'] == 'calibration' and row['instrument'] == '棱镜台':
            sid = STATIONS[1]
        else:
            sid = STATIONS[index % 3]
        rows[sid].append(row)
    return rows


def http_json(base, path, payload=None, expect=None):
    data = None if payload is None else json.dumps(payload).encode()
    request = Request(f'{base}{path}', data=data,
                      headers={'Content-Type': 'application/json'} if data else {})
    try:
        with urlopen(request, timeout=10) as response:
            status, raw = response.status, response.read()
    except HTTPError as error:
        status, raw = error.code, error.read()
    if expect is not None:
        assert status == expect, (path, status, raw[:400])
    return status, json.loads(raw) if raw else None


class FederationEquivalenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = example_bundle()
        cls.rows = split_demo(cls.bundle)
        cls.outcome = run_distributed_trial(
            cls.bundle, cls.rows, shrinkage=.35, alpha=.12, policy=POLICY)

    def test_probabilities_match_centralized_within_tolerance(self):
        self.assertLessEqual(self.outcome.max_prob_abs_error, TOLERANCE)
        self.assertLess(self.outcome.max_prob_abs_error, 1e-12)

    def test_review_routes_and_sets_identical(self):
        self.assertEqual(self.outcome.route_mismatches, [])
        control = {item['id']: item for item in self.outcome.control['samples']}
        for item in self.outcome.trial['report']['samples']:
            expected = control[item['id']]
            self.assertEqual(item['route'], expected['route'])
            self.assertEqual(item['labels'], expected['labels'])
            self.assertEqual(item['automatic_label'], expected['automatic_label'])

    def test_release_status_consistent(self):
        self.assertTrue(self.outcome.release_status_consistent)
        self.assertEqual(self.outcome.trial['status'], 'sealed')
        self.assertTrue(self.outcome.receipt['qualification']['passed'])
        self.assertTrue(self.outcome.control_gate['passed'])
        self.assertEqual(self.outcome.trial['report']['overall'],
                         self.outcome.control['overall'])

    def test_same_instrument_calibration_merged_across_stations(self):
        groups = self.outcome.receipt['calibration']['groups']
        self.assertEqual(groups['折镜台']['samples'], 57)
        self.assertEqual(groups['折镜台']['rank'], 52)
        self.assertEqual(groups['棱镜台']['samples'], 57)
        # 两个工位都在封存证据中留下折镜台校准覆盖
        evidence = {item['station_id']: item for item in self.outcome.receipt['federation']['stations']}
        self.assertEqual(evidence['station-alpha']['coverage']['calibration']['received'], 28)
        self.assertEqual(evidence['station-gamma']['coverage']['calibration']['received'], 29)

    def test_sealed_artifact_offline_classify_matches(self):
        seal = self.outcome.seal
        with tempfile.TemporaryDirectory() as directory:
            path = seal.save(Path(directory) / 'seal.json')
            loaded = SealedArtifact.load(path)
            sample = self.outcome.trial['report']['samples'][0]
            spectrum = {'id': sample['id'], 'instrument': sample['instrument'],
                        'values': next(r['values'] for r in self.bundle['samples']
                                       if r['id'] == sample['id'])}
            prediction = loaded.classify(spectrum)
            self.assertEqual(prediction['route'], sample['route'])
            self.assertEqual(prediction['labels'], sample['labels'])
            for label, probability in sample['probabilities'].items():
                self.assertAlmostEqual(prediction['probabilities'][label], probability, delta=1e-15)
            self.assertTrue(prediction['offline'])

    def test_rerun_and_reseal_is_deterministic(self):
        coordinator = self.outcome.coordinator
        trial_id = self.outcome.trial['id']
        first_seal_id = self.outcome.receipt['id']
        view = coordinator.run_trial(trial_id)
        self.assertEqual(view['status'], 'gate_passed')
        receipt = coordinator.seal_trial(trial_id)
        self.assertEqual(receipt['id'], first_seal_id)
        self.assertEqual(coordinator.get_trial(trial_id)['status'], 'sealed')


class IncompleteGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'fed.sqlite3'
        self.coordinator = Coordinator(ArtifactStore(self.db))
        self.bundle = example_bundle()
        self.rows = split_demo(self.bundle)
        for sid in STATIONS:
            self.coordinator.register_station(
                StationNode(sid, sid, self.bundle['bands'], self.rows[sid]))

    def tearDown(self):
        self.tmp.cleanup()

    def test_fresh_trial_is_incomplete_and_seal_denied(self):
        trial = self.coordinator.create_trial('未交齐', list(STATIONS), .35, .12, POLICY,
                                              bands=self.bundle['bands'])
        self.assertEqual(trial['status'], 'incomplete')
        self.assertFalse(trial['completeness']['complete'])
        self.assertEqual(len(trial['completeness']['missing']), 3)
        with self.assertRaises(TrialIncomplete):
            self.coordinator.seal_trial(trial['id'])
        view = self.coordinator.get_trial(trial['id'])
        self.assertIsNone(view['seal_id'])

    def test_unreachable_registered_station_blocks(self):
        class DeadLink:
            station_id = 'station-dead'
            base_url = None

            def __init__(self, bands):
                self.bands = bands

            def info(self):
                return {'station_id': 'station-dead', 'name': '离线工位',
                        'bands': self.bands,
                        'manifest': [{'id': 'd1', 'specimen': 'd1', 'instrument': '折镜台',
                                      'label': '合金', 'split': 'trial', 'acquired': 1,
                                      'revealed': 2, 'bands': 6, 'value_digest': 'x'}]}

            def train_raw_stats(self, trial_id):
                raise StationUnavailable('connection refused')

            def train_scale_deviations(self, *args):
                raise StationUnavailable('offline')

            def train_class_sums(self, *args):
                raise StationUnavailable('offline')

            def train_class_deviations(self, *args):
                raise StationUnavailable('offline')

            def calibration_scores(self, *args):
                raise StationUnavailable('offline')

            def trial_predictions(self, *args):
                raise StationUnavailable('offline')

        self.coordinator.register_station(DeadLink(self.bundle['bands']))
        trial = self.coordinator.create_trial(
            '含离线工位', [*STATIONS, 'station-dead'], .35, .12, POLICY, bands=self.bundle['bands'])
        with self.assertRaises(TrialIncomplete) as context:
            self.coordinator.run_trial(trial['id'])
        view = context.exception.view
        self.assertEqual(view['status'], 'incomplete')
        self.assertTrue(any(m['station_id'] == 'station-dead'
                            and 'station_unreachable' in m['reasons']
                            for m in view['completeness']['missing']))
        with self.assertRaises(TrialIncomplete):
            self.coordinator.seal_trial(trial['id'])
        with self.assertRaises(TrialIncomplete):
            self.coordinator.trial_seal(trial['id'])

    def test_coverage_shortfall_blocks(self):
        node = StationNode(STATIONS[0], STATIONS[0], self.bundle['bands'], self.rows[STATIONS[0]])

        class Truncated:
            station_id = STATIONS[0]
            base_url = None

            def __init__(self):
                self.link = InProcessLink(node)

            def info(self):
                return self.link.info()

            def train_raw_stats(self, trial_id):
                part = self.link.train_raw_stats(trial_id)
                part['train_ids'] = part['train_ids'][:-1]
                return part

            def train_scale_deviations(self, *args):
                return self.link.train_scale_deviations(*args)

            def train_class_sums(self, *args):
                return self.link.train_class_sums(*args)

            def train_class_deviations(self, *args):
                return self.link.train_class_deviations(*args)

            def calibration_scores(self, *args):
                return self.link.calibration_scores(*args)

            def trial_predictions(self, *args):
                return self.link.trial_predictions(*args)

        # 用截断链接替换已登记的同编号工位
        self.coordinator._links[STATIONS[0]] = Truncated()
        trial = self.coordinator.create_trial('覆盖缺失', list(STATIONS), .35, .12, POLICY,
                                              bands=self.bundle['bands'])
        with self.assertRaises(TrialIncomplete) as context:
            self.coordinator.run_trial(trial['id'])
        self.assertTrue(any(item['reason'] == 'coverage_shortfall'
                            and item['station_id'] == STATIONS[0]
                            for item in context.exception.view['missing']))

    def test_strict_policy_blocks_after_complete_data(self):
        trial = self.coordinator.create_trial('严格政策', list(STATIONS), .35, .12, POLICY,
                                              bands=self.bundle['bands'])
        view = self.coordinator.run_trial(trial['id'])
        self.assertEqual(view['status'], 'gate_passed')
        with self.assertRaises(GateBlocked):
            self.coordinator.seal_trial(trial['id'], policy=dict(POLICY, min_rows=37))
        self.assertEqual(self.coordinator.get_trial(trial['id'])['status'], 'blocked')


class HttpFederationTest(unittest.TestCase):
    def test_workbench_station_http_flow_and_release_path(self):
        bundle = example_bundle()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / 'workbench.sqlite3'
            station_dir = root / 'station'
            station_dir.mkdir()
            (station_dir / 'station.json').write_text(
                json.dumps({'station_id': 'solo', 'name': '独工位'}), encoding='utf-8')
            write_fragment(station_dir / 'fragment.json', 'solo', '独工位',
                           bundle['bands'], bundle['samples'])
            station = StationNode.from_directory(station_dir)
            station_server = make_station_server('127.0.0.1', 0, station)
            station_thread = Thread(target=station_server.serve_forever, args=(.04,), daemon=True)
            station_thread.start()
            workbench = make_server('127.0.0.1', 0, str(db))
            wb_thread = Thread(target=workbench.serve_forever, args=(.04,), daemon=True)
            wb_thread.start()
            try:
                base = f'http://127.0.0.1:{workbench.server_port}'
                station_base = f'http://127.0.0.1:{station_server.server_port}'
                _, info = http_json(station_base, '/station/info')
                self.assertEqual(info['station_id'], 'solo')
                self.assertEqual(len(info['manifest']), len(bundle['samples']))

                _, record = http_json(base, '/api/distributed/stations',
                                      {'station_id': 'solo', 'name': '独工位',
                                       'base_url': station_base}, expect=200)
                self.assertEqual(record['station_id'], 'solo')
                _, trial = http_json(base, '/api/federation/trials',
                                     {'name': 'HTTP 单工位试验', 'station_ids': ['solo'],
                                      'shrinkage': .35, 'alpha': .12, 'policy': POLICY,
                                      'bands': bundle['bands']}, expect=200)
                self.assertEqual(trial['status'], 'incomplete')
                _, run = http_json(base, f"/api/federation/trials/{trial['id']}/run", {}, expect=200)
                self.assertEqual(run['status'], 'gate_passed')
                self.assertEqual(len(run['report']['samples']), 72)

                from spectragate.calibration import calibrate as centralized_calibrate
                from spectragate.assessment import evaluate as centralized_evaluate
                from spectragate.fitting import fit_model
                model = fit_model('control', bundle, .35)
                cal = centralized_calibrate('control', bundle, 'm', model, .12)
                control = centralized_evaluate(bundle, model, cal)
                max_error = max(
                    abs(fed['probabilities'][label]
                        - next(c['probabilities'] for c in control['samples'] if c['id'] == fed['id'])[label])
                    for fed in run['report']['samples'] for label in fed['probabilities'])
                self.assertLessEqual(max_error, TOLERANCE)

                _, receipt = http_json(base, f"/api/federation/trials/{trial['id']}/seal", {}, expect=200)
                seal_id = receipt['id']
                _, via_release = http_json(base, f'/api/releases/{seal_id}', expect=200)
                self.assertEqual(via_release['id'], seal_id)
                _, via_fed = http_json(base, f'/api/federation/seals/{seal_id}', expect=200)
                self.assertEqual(via_fed['id'], seal_id)
                # 未知封存件 404
                http_json(base, '/api/federation/seals/release-missing', expect=404)
            finally:
                workbench.shutdown()
                wb_thread.join()
                workbench.server_close()
                station_server.shutdown()
                station_thread.join()
                station_server.server_close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
