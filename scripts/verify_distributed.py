"""多工位联邦试验的有界生产验收命令。

从仓库根目录运行：

    python3 -B -m scripts.verify_distributed all

也可以直接：

    python3 -B scripts/verify_distributed.py all

验收对应任务要求：

1. 训练、校准、试批光谱分布在三个工位；同一台仪器（折镜台）的校准样本
   由工位甲、工位丙分别保管，协调端合并跨工位秩阈值；
2. 原始光谱始终留在工位本地分片，协调消息与试验结果中不出现 values；
3. 以生产 HTTP 集中导入同一数据包、同一配置出具的试批结果为对照，
   每个样本材质概率绝对误差 <= 1e-8，复核去向（route/集合/自动标签）
   与放行状态完全一致；
4. 已登记工位数据未交齐（工位离线/覆盖缺失）时，试验可查询为
   incomplete，run/seal 返回 409，且取不到已通过封存件；
5. 封存并重启工作台后回执完整；随后关闭工作台与全部工位服务，用工位
   本地封存件通过 CLI 离线判定新采光谱，结果与封存件及集中对照一致。
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from random import Random
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from spectragate.federation import (  # noqa: E402
    Coordinator, InProcessLink, SealedArtifact, StationNode,
    make_station_server, run_distributed_trial)
from spectragate.federation.manifest import write_fragment  # noqa: E402
from spectragate.fixture import SHAPES, example_bundle  # noqa: E402
from spectragate.server import make_server  # noqa: E402
from spectragate.store import ArtifactStore  # noqa: E402

POLICY = dict(min_coverage=.8, max_review_rate=.55, min_automatic_accuracy=.8, min_rows=12)
SHRINKAGE = .35
ALPHA = .12
TOLERANCE = 1e-8
STATION_IDS = ('station-alpha', 'station-beta', 'station-gamma')
STATION_NAMES = {'station-alpha': '工位甲·折镜台校准A', 'station-beta': '工位乙·棱镜台',
                 'station-gamma': '工位丙·折镜台校准B', 'station-delta': '工位丁·未交齐'}


# ---------------------------------------------------------------------------
# HTTP 辅助
# ---------------------------------------------------------------------------

def http_call(base, path, payload=None, expect=None, method=None):
    body = None
    headers = {}
    if payload is not None:
        body = json.dumps(payload).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    request = Request(f'{base}{path}', data=body, headers=headers,
                     method=method or ('POST' if payload is not None else 'GET'))
    try:
        response = urlopen(request, timeout=10)
        status = response.status
        raw = response.read()
    except HTTPError as error:
        status = error.code
        raw = error.read()
    data = json.loads(raw) if raw else None
    if expect is not None:
        assert status == expect, (path, status, raw[:600])
    return status, data


@contextmanager
def workbench_server(database):
    with make_server('127.0.0.1', 0, str(database)) as server:
        thread = Thread(target=server.serve_forever, args=(.04,), daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}', server
        finally:
            server.shutdown()
            thread.join()


class StationHandle:
    def __init__(self, directory):
        self.node = StationNode.from_directory(directory)
        self.server = make_station_server('127.0.0.1', 0, self.node)
        self.thread = Thread(target=self.server.serve_forever, args=(.04,), daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self._stopped = False

    def stop(self):
        if self._stopped:
            return
        self._stopped = True
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()  # 关闭监听套接字，端口立即拒绝连接


@contextmanager
def station_server(directory):
    handle = StationHandle(directory)
    try:
        yield handle
    finally:
        handle.stop()


def port_closed(base):
    host, port = base.replace('http://', '').split(':')
    try:
        with socket.create_connection((host, int(port)), timeout=1):
            return False
    except OSError:
        return True


# ---------------------------------------------------------------------------
# 数据准备：把演示试验拆到三个工位，折镜台校准跨甲/丙两工位
# ---------------------------------------------------------------------------

def assign_samples(bundle):
    assignment = {}
    zhejing_ids = {row['id'] for row in bundle['samples']
                    if row['split'] == 'calibration' and row['instrument'] == '折镜台'}
    for index, row in enumerate(bundle['samples']):
        if row['id'] in zhejing_ids:
            # 同一台仪器的校准样本按全局序号奇偶由两个工位分别保管
            assignment[row['id']] = STATION_IDS[0] if index % 2 == 0 else STATION_IDS[2]
        elif row['split'] == 'calibration' and row['instrument'] == '棱镜台':
            assignment[row['id']] = STATION_IDS[1]
        else:
            assignment[row['id']] = STATION_IDS[index % 3]
    return assignment


def build_station_dirs(root, bundle):
    assignment = assign_samples(bundle)
    dirs, rows_by_station = {}, {sid: [] for sid in STATION_IDS}
    for row in bundle['samples']:
        rows_by_station[assignment[row['id']]].append(row)
    for sid in STATION_IDS:
        directory = root / 'stations' / sid
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'station.json').write_text(
            json.dumps({'station_id': sid, 'name': STATION_NAMES[sid]}, ensure_ascii=False),
            encoding='utf-8')
        write_fragment(directory / 'fragment.json', sid, STATION_NAMES[sid],
                       bundle['bands'], rows_by_station[sid])
        dirs[sid] = directory
    return dirs, assignment, rows_by_station


def build_delta_dir(root, bundle):
    """登记但随后离线的第四工位，持有少量试批光谱（数据未交齐场景）。"""
    directory = root / 'stations' / 'station-delta'
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'station.json').write_text(
        json.dumps({'station_id': 'station-delta', 'name': STATION_NAMES['station-delta']},
                   ensure_ascii=False), encoding='utf-8')
    delta_rows = [row for row in bundle['samples'] if row['split'] == 'trial'
                  and row['instrument'] == '折镜台'][:6]
    write_fragment(directory / 'fragment.json', 'station-delta', STATION_NAMES['station-delta'],
                   bundle['bands'], delta_rows)
    return directory


def new_local_spectrum(seed, instrument, label):
    rng = Random(seed)
    offset = 0 if instrument == '棱镜台' else 1
    signature = SHAPES[label]
    glare = rng.uniform(-.075, .075) + offset * .035
    values = [round(base + glare + rng.gauss(0, .046 + offset * .016), 5) for base in signature]
    return {'id': f'new-local-{seed}', 'specimen': f'new-specimen-{seed}',
            'instrument': instrument, 'acquired': 200_000 + seed, 'revealed': 200_000 + seed,
            'bands': [460, 510, 560, 615, 680, 740], 'label': label, 'values': values}


def assert_no_raw_values(value, path='root'):
    """递归检查联邦消息/结果中不存在原始光谱字段。"""
    if isinstance(value, dict):
        assert 'values' not in value, f'原始光谱字段泄漏到 {path}'
        for key, child in value.items():
            assert_no_raw_values(child, f'{path}.{key}')
    elif isinstance(value, list):
        for index, child in enumerate(value):
            assert_no_raw_values(child, f'{path}[{index}]')


def compare_with_control(fed_samples, control_samples):
    control = {item['id']: item for item in control_samples}
    max_error = 0.0
    route_mismatches = []
    for item in fed_samples:
        expected = control[item['id']]
        for label, probability in item['probabilities'].items():
            max_error = max(max_error, abs(probability - expected['probabilities'][label]))
        fed_route = (item['route'], tuple(item['labels']), item['automatic_label'])
        ctrl_route = (expected['route'], tuple(expected['labels']), expected['automatic_label'])
        if fed_route != ctrl_route:
            route_mismatches.append({'id': item['id'], 'fed': fed_route, 'control': ctrl_route})
    return max_error, route_mismatches


# ---------------------------------------------------------------------------
# 第一部分：进程内协议、数值对照、数据驻留审计、覆盖缺失
# ---------------------------------------------------------------------------

class AuditingLink:
    """包装 InProcessLink，审计每条跨边界消息不含原始 values。"""

    def __init__(self, node):
        self.link = InProcessLink(node)
        self.station_id = node.station_id
        self.base_url = None

    def _audit(self, result):
        assert_no_raw_values(result, f'{self.station_id}.response')
        return result

    def info(self):
        result = self.link.info()
        assert_no_raw_values(result, f'{self.station_id}.info')
        return result

    def train_raw_stats(self, trial_id):
        return self._audit(self.link.train_raw_stats(trial_id))

    def train_scale_deviations(self, trial_id, centers):
        assert_no_raw_values(centers, f'{self.station_id}.request.centers')
        return self._audit(self.link.train_scale_deviations(trial_id, centers))

    def train_class_sums(self, trial_id, scaler):
        assert_no_raw_values(scaler, f'{self.station_id}.request.scaler')
        return self._audit(self.link.train_class_sums(trial_id, scaler))

    def train_class_deviations(self, trial_id, scaler, centers):
        assert_no_raw_values(scaler, f'{self.station_id}.request.scaler')
        assert_no_raw_values(centers, f'{self.station_id}.request.centers')
        return self._audit(self.link.train_class_deviations(trial_id, scaler, centers))

    def calibration_scores(self, trial_id, model):
        assert_no_raw_values(model, f'{self.station_id}.request.model')
        return self._audit(self.link.calibration_scores(trial_id, model))

    def trial_predictions(self, trial_id, model, calibration):
        assert_no_raw_values(model, f'{self.station_id}.request.model')
        assert_no_raw_values(calibration, f'{self.station_id}.request.calibration')
        return self._audit(self.link.trial_predictions(trial_id, model, calibration))


class TruncatedRawLink(AuditingLink):
    """模拟工位已登记但训练数据只交了一部分。"""

    def train_raw_stats(self, trial_id):
        part = self.link.train_raw_stats(trial_id)
        part['train_ids'] = part['train_ids'][:-1]
        return part


def part_inprocess(bundle, rows_by_station):
    outcome = run_distributed_trial(
        bundle, rows_by_station, shrinkage=SHRINKAGE, alpha=ALPHA, policy=POLICY)
    outcome.assert_acceptance(TOLERANCE)
    assert outcome.max_prob_abs_error <= TOLERANCE
    # 封存件自身的离线判定与联邦结果逐条一致
    for sample in outcome.trial['report']['samples'][:8]:
        spectrum = {'id': sample['id'], 'instrument': sample['instrument'],
                    'values': _raw_values_for(bundle, sample['id'])}
        offline = outcome.seal.classify(spectrum)
        assert offline['route'] == sample['route']
        assert offline['labels'] == sample['labels']
        for label, probability in sample['probabilities'].items():
            assert abs(offline['probabilities'][label] - probability) < 1e-15

    # 显式审计联邦协议消息：原始光谱不跨工位边界
    with tempfile.TemporaryDirectory(prefix='sg-fed-core-') as directory:
        db = Path(directory) / 'core.sqlite3'
        coordinator = Coordinator(ArtifactStore(db))
        links = {}
        for sid in STATION_IDS:
            node = StationNode(sid, STATION_NAMES[sid], bundle['bands'], rows_by_station[sid])
            link = AuditingLink(node)
            links[sid] = link
            coordinator.register_station(link)
        trial = coordinator.create_trial('审计试验', list(STATION_IDS), SHRINKAGE, ALPHA, POLICY,
                                         bands=bundle['bands'])
        view = coordinator.run_trial(trial['id'])
        assert view['status'] == 'gate_passed' and view['completeness']['complete']

    # 覆盖缺失：工位甲少交一条训练样本 → incomplete，封存被拒
    with tempfile.TemporaryDirectory(prefix='sg-fed-missing-') as directory:
        db = Path(directory) / 'missing.sqlite3'
        coordinator = Coordinator(ArtifactStore(db))
        for sid in STATION_IDS:
            node = StationNode(sid, STATION_NAMES[sid], bundle['bands'], rows_by_station[sid])
            link = TruncatedRawLink(node) if sid == STATION_IDS[0] else AuditingLink(node)
            coordinator.register_station(link)
        trial = coordinator.create_trial('缺数据试验', list(STATION_IDS), SHRINKAGE, ALPHA, POLICY,
                                         bands=bundle['bands'])
        from spectragate.errors import TrialIncomplete
        try:
            coordinator.run_trial(trial['id'])
            raise AssertionError('覆盖缺失时 run 应拒绝')
        except TrialIncomplete as error:
            view = error.view
            assert view['status'] == 'incomplete'
            assert any(item['station_id'] == STATION_IDS[0] and item['reason'] == 'coverage_shortfall'
                       for item in view['missing']), view['missing']
        fresh = coordinator.get_trial(trial['id'])
        assert fresh['status'] == 'incomplete' and fresh['seal_id'] is None
        try:
            coordinator.seal_trial(trial['id'])
            raise AssertionError('数据未交齐时不应能封存')
        except TrialIncomplete:
            pass
        from spectragate.errors import MissingArtifact
        try:
            coordinator.get_seal('release-not-present')
            raise AssertionError('未知封存件应 404')
        except MissingArtifact:
            pass
    return {'max_prob_abs_error': outcome.max_prob_abs_error,
            'route_mismatches': len(outcome.route_mismatches),
            'release_consistent': outcome.release_status_consistent,
            'residency_audited': True, 'coverage_shortfall_blocked': True}


def _raw_values_for(bundle, sample_id):
    return next(row['values'] for row in bundle['samples'] if row['id'] == sample_id)


# ---------------------------------------------------------------------------
# 第二部分：真实 HTTP 多进程（线程）工位 + 工作台 + 离线 CLI
# ---------------------------------------------------------------------------

def part_http(root, bundle, dirs):
    verdict = {}
    db = root / 'workbench.sqlite3'
    with workbench_server(db) as (base, _server):
        # --- 集中对照：同一数据包、同一配置走生产 HTTP 接口 ---
        status, example = http_call(base, '/api/example', expect=200)
        status, study = http_call(base, '/api/studies', example, expect=200)
        prefix = f"/api/studies/{study['id']}"
        _, fit = http_call(base, prefix + '/fit', {'shrinkage': SHRINKAGE}, expect=200)
        _, cal = http_call(base, prefix + '/calibrate',
                           {'model_id': fit['id'], 'alpha': ALPHA}, expect=200)
        _, control = http_call(base, prefix + '/evaluate', {'calibration_id': cal['id']}, expect=200)
        control_samples = control['samples']
        verdict['control'] = {'samples': len(control_samples),
                               'overall_routes': control['overall']['routes'],
                               'gate_policy': POLICY}

        # --- 启动三个工位代理并登记 ---
        handles = {}
        for sid in STATION_IDS:
            handle = StationHandle(dirs[sid])
            handles[sid] = handle
            status, record = http_call(base, '/api/federation/stations',
                                       {'station_id': sid, 'name': STATION_NAMES[sid],
                                        'base_url': handle.base}, expect=200)
            assert record['station_id'] == sid
            assert record['counts']['train'] == 36
        manifest_a = http_call(handles[STATION_IDS[0]].base, '/station/info')[1]
        assert_no_raw_values(manifest_a)
        assert all('values' not in item for item in manifest_a['manifest'])

        # --- 创建试验：刚登记、尚无贡献 → 可查到未完成 ---
        trial_body = {'name': '三工位同场材料试验', 'station_ids': list(STATION_IDS),
                       'shrinkage': SHRINKAGE, 'alpha': ALPHA, 'policy': POLICY,
                       'bands': bundle['bands']}
        status, trial = http_call(base, '/api/federation/trials', trial_body, expect=200)
        tid = trial['id']
        assert trial['status'] == 'incomplete', trial['status']
        assert trial['completeness']['complete'] is False
        assert len(trial['completeness']['missing']) == 3
        status, again = http_call(base, f'/api/federation/trials/{tid}')
        assert again['id'] == tid and again['status'] == 'incomplete'
        verdict['initial_incomplete'] = True

        # --- 运行联邦试验 ---
        status, run_view = http_call(base, f'/api/federation/trials/{tid}/run', {}, expect=200)
        assert run_view['status'] == 'gate_passed', run_view['status']
        fed_samples = run_view['report']['samples']
        assert len(fed_samples) == 72
        assert all('values' not in item for item in fed_samples)
        max_error, mismatches = compare_with_control(fed_samples, control_samples)
        assert max_error <= TOLERANCE, max_error
        assert not mismatches, mismatches[:5]
        # 指标与集中路径逐条统计一致（路由计数/覆盖/复核率/准确率）
        assert run_view['report']['overall'] == control['overall']
        assert run_view['report']['instruments'] == control['instruments']
        assert run_view['gate']['passed'] is True
        verdict['federated'] = {'samples': len(fed_samples), 'max_prob_abs_error': max_error,
                                'route_mismatches': len(mismatches),
                                'overall': run_view['report']['overall'],
                                'calibration_groups': {
                                    instrument: {key: rule[key] for key in
                                                 ('samples', 'rank', 'supported', 'threshold')}
                                    for instrument, rule in run_view['calibration']['groups'].items()}}

        # --- 封存：重复请求同一回执；既有 /api/releases 路径也可取 ---
        status, receipt = http_call(base, f'/api/federation/trials/{tid}/seal', {}, expect=200)
        seal_id = receipt['id']
        assert seal_id.startswith('release-')
        status, receipt_again = http_call(base, f'/api/federation/trials/{tid}/seal', {}, expect=200)
        assert receipt_again == receipt
        status, via_releases = http_call(base, f'/api/releases/{seal_id}', expect=200)
        assert via_releases == receipt
        status, via_fed = http_call(base, f'/api/federation/seals/{seal_id}', expect=200)
        assert via_fed == receipt
        status, trial_seal = http_call(base, f'/api/federation/trials/{tid}/seal', expect=200)
        assert trial_seal['id'] == seal_id
        verdict['seal_id'] = seal_id

        # --- 第四工位登记后离线：试验未交齐，不能取得封存件 ---
        delta_dir = build_delta_dir(root, bundle)
        delta = StationHandle(delta_dir)
        try:
            status, delta_record = http_call(base, '/api/federation/stations',
                                             {'station_id': 'station-delta',
                                              'name': STATION_NAMES['station-delta'],
                                              'base_url': delta.base}, expect=200)
            assert delta_record['counts']['trial'] == 6
            bad_body = dict(trial_body, name='含未交齐工位的试验',
                            station_ids=[*STATION_IDS, 'station-delta'])
            status, bad_trial = http_call(base, '/api/federation/trials', bad_body, expect=200)
            bad_tid = bad_trial['id']
            assert bad_trial['status'] == 'incomplete'
            delta.stop()  # 工位丁离线
            status, blocked_run = http_call(base, f'/api/federation/trials/{bad_tid}/run', {},
                                            expect=409)
            assert blocked_run['trial']['status'] == 'incomplete'
            assert any(m['station_id'] == 'station-delta'
                       and 'station_unreachable' in m['reasons']
                       for m in blocked_run['trial']['completeness']['missing']), blocked_run
            status, blocked_seal = http_call(base, f'/api/federation/trials/{bad_tid}/seal', {},
                                             expect=409)
            assert '未交齐' in blocked_seal['error']
            status, blocked_trial_seal = http_call(
                base, f'/api/federation/trials/{bad_tid}/seal', expect=409)
            assert blocked_trial_seal['trial']['status'] == 'incomplete'
            status, _ = http_call(base, '/api/federation/seals/release-unknown', expect=404)
            status, bad_view = http_call(base, f'/api/federation/trials/{bad_tid}')
            assert bad_view['status'] == 'incomplete' and bad_view['seal_id'] is None
            # 已通过的那场封存件不受影响、仍可取得
            status, still = http_call(base, f'/api/releases/{seal_id}', expect=200)
            assert still['id'] == seal_id
            verdict['incomplete_guard'] = True
        finally:
            delta.stop()

    # 重启工作台（同一数据库）
    with workbench_server(db) as (base2, _server):
        status, recovered_trial = http_call(base2, f'/api/federation/trials/{tid}', expect=200)
        assert recovered_trial['status'] == 'sealed' and recovered_trial['seal_id'] == seal_id
        status, recovered_receipt = http_call(base2, f'/api/releases/{seal_id}', expect=200)
        assert recovered_receipt['id'] == seal_id
        assert recovered_receipt['model']['profiles'] == receipt['model']['profiles']
        verdict['restart_persistence'] = True

        # --- 把封存件复制到工位甲本地，并导出一份独立封存文件 ---
        seal_path = root / 'sealed-release.json'
        seal_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf-8')
        installed = handles[STATION_IDS[0]].node.install_seal(receipt)
        local_seal_path = Path(installed['path'])
        assert local_seal_path.is_file()

        # 生成两条本地新采光谱（折镜台/棱镜台各一）
        spec_zhe = root / 'new-zhejing.json'
        spec_ling = root / 'new-lingjing.json'
        spec_zhe.write_text(json.dumps(new_local_spectrum(7001, '折镜台', '合金'),
                                       ensure_ascii=False), encoding='utf-8')
        spec_ling.write_text(json.dumps(new_local_spectrum(7002, '棱镜台', '树脂'),
                                        ensure_ascii=False), encoding='utf-8')

        # 与封存件同进程判定（参照），以及集中模型对照
        artifact = SealedArtifact(receipt)
        ref_zhe = artifact.classify(json.loads(spec_zhe.read_text(encoding='utf-8')))
        ref_ling = artifact.classify(json.loads(spec_ling.read_text(encoding='utf-8')))
        from spectragate.fitting import fit_model
        from spectragate.probabilities import class_scores
        control_model = fit_model('control', bundle, SHRINKAGE)
        ctrl_zhe = class_scores(control_model, json.loads(spec_zhe.read_text())['values'])
        ctrl_ling = class_scores(control_model, json.loads(spec_ling.read_text())['values'])

    # --- 关闭全部工位服务（工作台已随第二个 with 关闭）：所有对端均离线 ---
    for handle in handles.values():
        handle.stop()
    assert all(port_closed(h.base) for h in handles.values()), '工位端口应已关闭'

    # --- 子进程 CLI：仅依赖本地封存件与本地光谱，无网络 ---
    env = dict(os.environ)
    env['PYTHONPATH'] = str(ROOT) + os.pathsep + env.get('PYTHONPATH', '')
    cli_cmd = [sys.executable, '-B', '-m', 'spectragate.federation', 'classify']
    proc = subprocess.run(cli_cmd + ['--seal', str(seal_path), '--spectrum', str(spec_zhe)],
                          cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    offline_zhe = json.loads(proc.stdout)
    assert offline_zhe['route'] == ref_zhe['route']
    assert offline_zhe['labels'] == ref_zhe['labels']
    for label, probability in ref_zhe['probabilities'].items():
        assert abs(offline_zhe['probabilities'][label] - probability) < 1e-15
    max_new_error = max(abs(offline_zhe['probabilities'][k] - ctrl_zhe[k]) for k in ctrl_zhe)
    assert max_new_error <= TOLERANCE, max_new_error

    proc2 = subprocess.run(cli_cmd + ['--seal', str(local_seal_path), '--spectrum', str(spec_ling)],
                          cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=60)
    assert proc2.returncode == 0, proc2.stderr
    offline_ling = json.loads(proc2.stdout)
    assert offline_ling['route'] == ref_ling['route']
    max_new_error2 = max(abs(offline_ling['probabilities'][k] - ctrl_ling[k]) for k in ctrl_ling)
    assert max_new_error2 <= TOLERANCE, max_new_error2
    verdict['offline_classification'] = {
        'zhejing': {'route': offline_zhe['route'], 'labels': offline_zhe['labels'],
                    'max_prob_abs_error_vs_control': max_new_error},
        'lingjing': {'route': offline_ling['route'], 'labels': offline_ling['labels'],
                     'max_prob_abs_error_vs_control': max_new_error2},
        'servers_stopped': True, 'cli_subprocess': True}
    return verdict


def main():
    parser = argparse.ArgumentParser(description='多工位联邦试验验收')
    parser.add_argument('workflow', nargs='?', default='all',
                        choices=['all', 'core', 'http'])
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='spectragate-fed-verify-') as directory:
        root = Path(directory)
        bundle = example_bundle()
        dirs, assignment, rows_by_station = build_station_dirs(root, bundle)
        result = {'python': sys.version.split()[0], 'tolerance': TOLERANCE}
        if args.workflow in ('all', 'core'):
            result['core'] = part_inprocess(bundle, rows_by_station)
        if args.workflow in ('all', 'http'):
            result['http'] = part_http(root, bundle, dirs)
    print(json.dumps({'verified': result, 'ok': True}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:  # 验收失败时给出结构化结论而非裸 traceback
        print(json.dumps({'ok': False, 'error': f'{type(error).__name__}: {error}'},
                         ensure_ascii=False, indent=2), file=sys.stderr)
        raise
