"""多工位同场试验的协调端。

协调端登记工位及其无原始光谱的清单，创建一场试验并按阶段驱动各工位在
本地计算；所有工位交齐且门禁通过后才生成内容寻址的封存件（放行回执）。
试验未交齐时状态可查询为 ``incomplete``，且封存与取回已通过封存件都会被
拒绝。
"""
from collections import Counter
from contextlib import closing

from ..codec import decode, encode
from ..documents import RELEASE_VERSION, artifact_id
from ..errors import GateBlocked, InputError, MissingArtifact, TrialIncomplete
from ..qualification import read_policy
from ..validation import real, text
from . import aggregation
from .manifest import manifest_digest
from .seal import SealedArtifact  # noqa: F401  (对外复用)
from .station import InProcessLink

PROTOCOL_VERSION = 'spectragate-federated-stats-v2'
PHASES = ('train_raw', 'train_scale_dev', 'train_sums', 'train_dev', 'calibration', 'trial')
SPLITS = ('train', 'calibration', 'trial')


class StationError(InputError):
    """工位链路或工位本地计算失败。"""


class StationUnavailable(StationError):
    """工位不可达或没有按协议响应。"""


class CoverageShortfall(StationError):
    def __init__(self, station_id, split, expected_missing, unexpected):
        self.station_id = station_id
        self.split = split
        self.expected_missing = expected_missing
        self.unexpected = unexpected
        super().__init__(f'工位 {station_id} 的 {split} 数据未交齐，缺少 {len(expected_missing)} 条')


class FederationState:
    def __init__(self, store):
        self.store = store
        with closing(store.connect()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS spectragate_federation_station (
                          id TEXT PRIMARY KEY, body BLOB NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS spectragate_federation_trial (
                          id TEXT PRIMARY KEY, body BLOB NOT NULL)''')

    def save_station(self, record):
        with closing(self.store.connect()) as db, db:
            db.execute('INSERT OR REPLACE INTO spectragate_federation_station VALUES (?, ?)',
                       (record['station_id'], encode(record)))
        return record

    def read_station(self, station_id):
        with closing(self.store.connect()) as db:
            row = db.execute('SELECT body FROM spectragate_federation_station WHERE id=?',
                             (station_id,)).fetchone()
        if row is None:
            raise MissingArtifact(f'未登记工位：{station_id}')
        return decode(row[0])

    def list_stations(self):
        with closing(self.store.connect()) as db:
            rows = db.execute('SELECT body FROM spectragate_federation_station ORDER BY rowid').fetchall()
        return [decode(row[0]) for row in rows]

    def save_trial(self, doc):
        with closing(self.store.connect()) as db, db:
            db.execute('INSERT OR REPLACE INTO spectragate_federation_trial VALUES (?, ?)',
                       (doc['id'], encode(doc)))
        return doc

    def read_trial(self, trial_id):
        with closing(self.store.connect()) as db:
            row = db.execute('SELECT body FROM spectragate_federation_trial WHERE id=?',
                             (trial_id,)).fetchone()
        if row is None:
            raise MissingArtifact('找不到该多工位试验')
        return decode(row[0])

    def list_trials(self, limit=100):
        with closing(self.store.connect()) as db:
            rows = db.execute('SELECT body FROM spectragate_federation_trial ORDER BY rowid DESC LIMIT ?',
                              (limit,)).fetchall()
        return [decode(row[0]) for row in rows]


class Coordinator:
    """登记工位、运行联邦试验并封存放行回执。"""

    def __init__(self, store):
        self.store = store
        self.state = FederationState(store)
        self._links = {}

    # -- 工位登记 -----------------------------------------------------------

    def register_station(self, link_or_node):
        if hasattr(link_or_node, 'node'):
            link = link_or_node
        elif hasattr(link_or_node, 'info') and hasattr(link_or_node, 'train_raw_stats'):
            link = InProcessLink(link_or_node) if hasattr(link_or_node, 'rows') else link_or_node
        else:
            raise InputError('工位必须提供 info 与阶段计算接口')
        info = link.info()
        station_id = text(info['station_id'], '工位编号')
        manifest = info['manifest']
        bands = list(info['bands'])
        record = {'station_id': station_id, 'name': info.get('name') or station_id,
                  'base_url': getattr(link, 'base_url', None), 'bands': bands,
                  'manifest': manifest, 'manifest_digest': manifest_digest(manifest)}
        self.state.save_station(record)
        self._links[station_id] = link
        return self.station_view(record)

    def register_remote(self, base_url, name=None, station_id=None):
        from .http_link import HttpStationLink
        link = HttpStationLink(base_url)
        info = link.info()
        if station_id is not None and station_id != info['station_id']:
            raise InputError('工位自报编号与登记编号不一致')
        if name is not None:
            info['name'] = name
        return self.register_station(link)

    def list_stations(self):
        return [self.station_view(record) for record in self.state.list_stations()]

    def get_station(self, station_id):
        return self.station_view(self.state.read_station(station_id))

    @staticmethod
    def station_view(record):
        counts = Counter(item['split'] for item in record['manifest'])
        return {'station_id': record['station_id'], 'name': record['name'],
                'base_url': record.get('base_url'), 'bands': record['bands'],
                'manifest_digest': record['manifest_digest'], 'manifest': record['manifest'],
                'counts': {split: counts.get(split, 0) for split in SPLITS}}

    def _link_for(self, record):
        station_id = record['station_id']
        link = self._links.get(station_id)
        if link is not None:
            return link
        if record.get('base_url'):
            from .http_link import HttpStationLink
            return HttpStationLink(record['base_url'])
        raise StationUnavailable(f'工位 {station_id} 没有可用的连接')

    # -- 试验创建与状态 -----------------------------------------------------

    def create_trial(self, name, station_ids, shrinkage, alpha, policy, bands=None):
        name = text(name or '多工位材料同场试验', '试验名称')
        shrinkage = real(shrinkage, '尺度收缩量', 0, 1)
        alpha = real(alpha, '容许失覆盖率', .01, .5)
        policy = read_policy(policy)
        if not isinstance(station_ids, list) or not station_ids:
            raise InputError('试验至少需要一个已登记工位')
        station_ids = [text(sid, '工位编号') for sid in station_ids]
        if len(set(station_ids)) != len(station_ids):
            raise InputError('工位编号不能重复')
        records = []
        for sid in station_ids:
            record = self.state.read_station(sid)
            records.append(record)
        if bands is None:
            bands = records[0]['bands']
        bands = [real(value, '波长', 1, 1_000_000) for value in bands]
        if any(a >= b for a, b in zip(bands, bands[1:])):
            raise InputError('波长网格必须严格递增')
        for record in records:
            if list(record['bands']) != bands:
                raise InputError(f"工位 {record['station_id']} 的波长网格与试验配置不一致")
        self._validate_global_contract(records)
        design = {'name': name,
                  'config': {'shrinkage': shrinkage, 'alpha': alpha, 'policy': policy, 'bands': bands},
                  'stations': [{'station_id': r['station_id'], 'manifest_digest': r['manifest_digest']}
                               for r in records]}
        trial_id = artifact_id('ftrial', design)
        try:
            existing = self.state.read_trial(trial_id)
        except MissingArtifact:
            existing = None
        if existing is not None:
            return self.view(existing)
        doc = {'id': trial_id, 'name': name, 'config': design['config'], 'station_ids': station_ids,
               'stations': {r['station_id']: r for r in records}, 'status': 'incomplete',
               'ledger': {}, 'missing': [], 'model': None, 'model_id': None,
               'calibration': None, 'calibration_id': None, 'report': None, 'gate': None,
               'seal_id': None}
        self.state.save_trial(doc)
        return self.view(doc)

    @staticmethod
    def _validate_global_contract(records):
        train_labels = Counter()
        for record in records:
            for item in record['manifest']:
                if item['split'] == 'train':
                    train_labels[item['label']] += 1
        if not 2 <= len(train_labels) <= 16 or min(train_labels.values()) < 2:
            raise InputError('多工位合计训练分区需要 2 至 16 类，每类至少两条观测')
        for record in records:
            for item in record['manifest']:
                if item['split'] in ('calibration', 'trial') and item['label'] not in train_labels:
                    raise InputError(f"工位 {record['station_id']} 的 {item['split']} 标签 {item['label']} "
                                     '不在训练类别中')
        for split in SPLITS:
            if sum(1 for r in records for item in r['manifest'] if item['split'] == split) == 0:
                raise InputError(f'全部工位合计缺少 {split} 分区数据')

    def completeness(self, doc):
        per_station, missing = [], []
        for sid in doc['station_ids']:
            record = doc['stations'][sid]
            expected = Counter(item['split'] for item in record['manifest'])
            ledger = doc['ledger'].get(sid, {})
            coverage = ledger.get('coverage', {})
            phases = ledger.get('phases', {})
            submitted, ready_parts = {}, {}
            for split in SPLITS:
                entry = coverage.get(split) or {}
                submitted[split] = entry.get('received', 0)
                if expected[split] == 0:
                    ready_parts[split] = True
                else:
                    ready_parts[split] = bool(entry.get('ok'))
            phases_ok = all(phase in phases and phases[phase].get('ok') for phase in PHASES)
            ready = all(ready_parts.values()) and phases_ok
            per_station.append({'station_id': sid, 'name': record['name'],
                                'base_url': record.get('base_url'),
                                'expected': {s: expected[s] for s in SPLITS},
                                'submitted': submitted, 'phases': sorted(phases),
                                'reachable': bool(ledger.get('reachable')), 'complete': ready})
            if not ready:
                reasons = []
                if not ledger.get('reachable'):
                    reasons.append('station_unreachable')
                for split in SPLITS:
                    if expected[split] > 0 and not ready_parts[split]:
                        reasons.append(f'{split}_data_not_submitted')
                for phase in PHASES:
                    if phase not in phases or not phases[phase].get('ok'):
                        if f'{phase}_phase_missing' not in reasons:
                            reasons.append(f'{phase}_phase_missing')
                missing.append({'station_id': sid, 'reasons': reasons,
                                'expected': {s: expected[s] for s in SPLITS}, 'submitted': submitted})
        return {'complete': not missing, 'per_station': per_station, 'missing': missing}

    def view(self, doc):
        completeness = self.completeness(doc)
        return {'id': doc['id'], 'name': doc['name'], 'status': doc['status'],
                'config': doc['config'], 'station_ids': doc['station_ids'],
                'stations': [self.station_view(doc['stations'][sid]) for sid in doc['station_ids']],
                'completeness': completeness, 'missing': doc.get('missing') or completeness['missing'],
                'model': doc.get('model'), 'model_id': doc.get('model_id'),
                'calibration': doc.get('calibration'), 'calibration_id': doc.get('calibration_id'),
                'seal_id': doc.get('seal_id'), 'gate': doc.get('gate'), 'report': doc.get('report')}

    def get_trial(self, trial_id):
        return self.view(self.state.read_trial(trial_id))

    def list_trials(self):
        return [{'id': doc['id'], 'name': doc['name'], 'status': doc['status'],
                 'config': doc['config'], 'station_ids': doc['station_ids'], 'seal_id': doc.get('seal_id')}
                for doc in self.state.list_trials()]

    # -- 联邦执行 -----------------------------------------------------------

    def run_trial(self, trial_id):
        doc = self.state.read_trial(trial_id)
        doc.update(model=None, model_id=None, calibration=None, calibration_id=None,
                   report=None, gate=None, missing=[])
        ledger = {sid: {'phases': {}, 'coverage': {}, 'reachable': False}
                  for sid in doc['station_ids']}
        doc['ledger'] = ledger
        links = {}
        for sid in doc['station_ids']:
            try:
                links[sid] = self._link_for(doc['stations'][sid])
            except StationUnavailable as exc:
                return self._fail(doc, [{'station_id': sid, 'reason': 'station_unreachable',
                                         'detail': str(exc)}])
        try:
            raw_parts = self._phase_raw(doc, links)
            centers, total_n = aggregation.aggregate_centers(raw_parts)
            scale_dev_parts = self._phase_scale_dev(doc, links, centers)
            scaler = aggregation.build_scaler(centers, scale_dev_parts, total_n)
            sum_parts = self._phase_class_sums(doc, links, scaler)
            labels = sorted({item['label'] for sid in doc['station_ids']
                             for item in doc['stations'][sid]['manifest'] if item['split'] == 'train'})
            centers, counts = aggregation.aggregate_class_centers(
                sum_parts, labels, len(scaler['centers']))
            dev_parts = self._phase_class_dev(doc, links, scaler, centers)
            model = aggregation.build_federated_model(
                trial_id, doc['config']['shrinkage'], scaler, centers, counts, dev_parts)
            model_id = artifact_id('model', model)
            score_parts = self._phase_calibration(doc, links, model)
            calibration, _records = aggregation.merge_calibration(
                score_parts, doc['config']['alpha'], trial_id, model_id)
            calibration_id = artifact_id('cal', calibration)
            pred_parts = self._phase_trial(doc, links, model, calibration)
            report = aggregation.assemble_report(pred_parts)
            gate = aggregation.evaluate_gate(report, doc['config']['policy'])
        except CoverageShortfall as exc:
            return self._fail(doc, [{'station_id': exc.station_id, 'reason': 'coverage_shortfall',
                                     'split': exc.split, 'missing_ids': exc.expected_missing,
                                     'unexpected_ids': exc.unexpected}])
        except StationError as exc:
            sid = getattr(exc, 'station_id', None) or doc['station_ids'][0]
            reason = 'station_unreachable' if isinstance(exc, StationUnavailable) else 'station_error'
            return self._fail(doc, [{'station_id': sid, 'reason': reason, 'detail': str(exc)}])
        doc.update(model=model, model_id=model_id, calibration=calibration,
                   calibration_id=calibration_id, report=report, gate=gate, missing=[],
                   status='gate_passed' if gate['passed'] else 'blocked')
        self.state.save_trial(doc)
        return self.view(doc)

    def _fail(self, doc, missing):
        doc['status'] = 'incomplete'
        doc['missing'] = missing
        self.state.save_trial(doc)
        raise TrialIncomplete(self.view(doc))

    @staticmethod
    def _call(station_id, operation, *args):
        try:
            return operation(*args)
        except StationError as error:
            error.station_id = station_id
            raise

    def _check_ids(self, doc, sid, split, received_ids, entry):
        expected = {item['id'] for item in doc['stations'][sid]['manifest'] if item['split'] == split}
        received = list(received_ids or [])
        received_set = set(received)
        ok = received_set == expected and len(received) == len(received_set)
        entry['coverage'][split] = {'expected': len(expected), 'received': len(received), 'ok': ok}
        if not ok:
            raise CoverageShortfall(sid, split, sorted(expected - received_set), sorted(received_set - expected))

    def _phase_raw(self, doc, links):
        parts = []
        for sid in doc['station_ids']:
            entry = doc['ledger'][sid]
            part = self._call(sid, links[sid].train_raw_stats, doc['id'])
            entry['reachable'] = True
            self._check_ids(doc, sid, 'train', part.get('train_ids'), entry)
            entry['phases']['train_raw'] = {'ok': True, 'n': part['n']}
            parts.append(part)
            self.state.save_trial(doc)
        return parts

    def _phase_scale_dev(self, doc, links, centers):
        parts = []
        for sid in doc['station_ids']:
            entry = doc['ledger'][sid]
            part = self._call(sid, links[sid].train_scale_deviations, doc['id'], centers)
            entry['phases']['train_scale_dev'] = {'ok': True}
            parts.append(part)
            self.state.save_trial(doc)
        return parts

    def _phase_class_sums(self, doc, links, scaler):
        parts = []
        for sid in doc['station_ids']:
            entry = doc['ledger'][sid]
            part = self._call(sid, links[sid].train_class_sums, doc['id'], scaler)
            entry['phases']['train_sums'] = {'ok': True}
            parts.append(part)
            self.state.save_trial(doc)
        return parts

    def _phase_class_dev(self, doc, links, scaler, centers):
        parts = []
        for sid in doc['station_ids']:
            entry = doc['ledger'][sid]
            part = self._call(sid, links[sid].train_class_deviations, doc['id'], scaler, centers)
            entry['phases']['train_dev'] = {'ok': True}
            parts.append(part)
            self.state.save_trial(doc)
        return parts

    def _phase_calibration(self, doc, links, model):
        parts = []
        for sid in doc['station_ids']:
            entry = doc['ledger'][sid]
            part = self._call(sid, links[sid].calibration_scores, doc['id'], model)
            ids = [item['id'] for items in part.get('groups', {}).values() for item in items]
            self._check_ids(doc, sid, 'calibration', ids, entry)
            entry['phases']['calibration'] = {'ok': True, 'n': len(ids)}
            parts.append(part)
            self.state.save_trial(doc)
        return parts

    def _phase_trial(self, doc, links, model, calibration):
        parts = []
        for sid in doc['station_ids']:
            entry = doc['ledger'][sid]
            part = self._call(sid, links[sid].trial_predictions, doc['id'], model, calibration)
            ids = [item['id'] for item in part.get('predictions', [])]
            self._check_ids(doc, sid, 'trial', ids, entry)
            entry['phases']['trial'] = {'ok': True, 'n': len(ids)}
            parts.append(part)
            self.state.save_trial(doc)
        return parts

    # -- 封存与取回 ---------------------------------------------------------

    def seal_trial(self, trial_id, policy=None):
        doc = self.state.read_trial(trial_id)
        if not self.completeness(doc)['complete']:
            raise TrialIncomplete(self.view(doc))
        effective_policy = read_policy(policy) if policy is not None else doc['config']['policy']
        if doc.get('report') is None or doc.get('model') is None:
            raise TrialIncomplete(self.view(doc))
        gate = aggregation.evaluate_gate(doc['report'], effective_policy)
        if not gate['passed']:
            doc['config']['policy'] = effective_policy
            doc['gate'] = gate
            doc['status'] = 'blocked'
            self.state.save_trial(doc)
            raise GateBlocked(gate)
        evidence_stations = []
        for sid in doc['station_ids']:
            record = doc['stations'][sid]
            led = doc['ledger'].get(sid, {})
            evidence_stations.append({'station_id': sid, 'name': record['name'],
                                      'base_url': record.get('base_url'),
                                      'manifest_digest': record['manifest_digest'],
                                      'counts': Counter({s: sum(1 for i in record['manifest']
                                                                 if i['split'] == s) for s in SPLITS}),
                                      'coverage': led.get('coverage', {})})
        seal_doc = {'version': RELEASE_VERSION, 'kind': 'federated-release',
                    'protocol': PROTOCOL_VERSION, 'study_id': trial_id, 'trial_id': trial_id,
                    'name': doc['name'], 'model_id': doc['model_id'],
                    'calibration_id': doc['calibration_id'], 'model': doc['model'],
                    'calibration': doc['calibration'], 'qualification': gate,
                    'federation': {'protocol': PROTOCOL_VERSION, 'bands': doc['config']['bands'],
                                   'stations': evidence_stations,
                                   'completeness': self.completeness(doc),
                                   'data_residency': 'raw spectra remain at registered stations'}}
        seal_id = self.store.save('release', seal_doc,
                                  {'calibration_id': doc['calibration_id'], 'trial_id': trial_id},
                                  study=trial_id)
        doc['config']['policy'] = effective_policy
        doc['gate'] = gate
        doc['seal_id'] = seal_id
        doc['status'] = 'sealed'
        doc['missing'] = []
        self.state.save_trial(doc)
        return {'id': seal_id, **seal_doc}

    def get_seal(self, seal_id):
        document = self.store.read('release', text(seal_id, '封存件标识'))
        return {'id': seal_id, **document}

    def trial_seal(self, trial_id):
        """取一场试验当前的封存件；未完成/未通过时按状态拒绝。"""
        doc = self.state.read_trial(trial_id)
        if doc.get('seal_id'):
            return self.get_seal(doc['seal_id'])
        if doc['status'] == 'blocked' and doc.get('gate'):
            raise GateBlocked(doc['gate'])
        raise TrialIncomplete(self.view(doc))

    def export_seal_file(self, seal_id, path):
        receipt = self.get_seal(seal_id)
        artifact = SealedArtifact(receipt)
        return artifact.save(path)
