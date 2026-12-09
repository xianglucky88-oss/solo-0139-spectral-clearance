"""按标本聚合的校准证据、试批处置与回放。

逐扫描口径下每条观测独立计数；按标本口径下，同一工位对同一件标本只出具一项
处置，校准支撑与试批统计均以独立标本数为单位。不同标本即使光谱完全相同也依靠
标本编号分别计数。
"""
from collections import defaultdict
from itertools import chain

from .errors import InputError, MissingArtifact
from .metrics import by_instrument, summarize
from .prediction import predict
from .probabilities import class_scores, mismatch_scores
from .routing import route
from .splits import in_split

GRANULARITIES = ('sample', 'specimen')


def read_granularity(value):
    if value is None:
        return 'sample'
    if value not in GRANULARITIES:
        raise InputError('统计口径必须是 sample（逐扫描）或 specimen（按标本）')
    return value


def calibration_granularity(calibration):
    return calibration.get('granularity', 'sample')


def specimen_calibration_scores(rows, model):
    """每件标本在每个工位只贡献一个分数：取各次复扫中最保守的真值失配分。"""
    worst = {}
    for row in rows:
        scores = mismatch_scores(class_scores(model, row['values']))
        key = (row['instrument'], row['specimen'])
        value = scores[row['label']]
        if key not in worst or value > worst[key]:
            worst[key] = value
    grouped = defaultdict(list)
    for (instrument, _specimen), value in worst.items():
        grouped[instrument].append(value)
    return grouped


def _unit_id(instrument, specimen):
    return f'{instrument}\x1f{specimen}'


def specimen_units(predictions):
    """把同一工位、同一件标本的多次扫描合并为单项处置。

    候选材质必须与每一份有效扫描相容，因此取各扫描预测集合的交集，并按跨扫描
    的最低模型分数排序。校准不足时保留全标签集合并交由人工复核。
    """
    grouped = {}
    for item in predictions:
        grouped.setdefault((item['instrument'], item['specimen']), []).append(item)
    units = []
    for (instrument, specimen), scans in sorted(grouped.items()):
        supported = all(scan['route'] != 'no_support' for scan in scans)
        if supported:
            labels = set(scans[0]['labels'])
            for scan in scans[1:]:
                labels &= set(scan['labels'])
            labels = sorted(labels, key=lambda label: (
                -min(scan['probabilities'][label] for scan in scans), label))
        else:
            labels = sorted(set(chain.from_iterable(scan['labels'] for scan in scans)))
        decision, automatic_label = route(labels, supported)
        units.append(dict(id=_unit_id(instrument, specimen), specimen=specimen, instrument=instrument,
                          acquired=min(scan['acquired'] for scan in scans), labels=labels, route=decision,
                          automatic_label=automatic_label, calibration=scans[0]['calibration'],
                          probabilities={label: min(scan['probabilities'][label] for scan in scans)
                                         for label in scans[0]['probabilities']},
                          scan_count=len(scans), scans=scans))
    return units


def specimen_report(units, labels):
    return dict(overall=summarize(units, labels), instruments=by_instrument(units, labels))


def _scan_view(scan, row):
    return dict(id=row['id'], specimen=row['specimen'], instrument=row['instrument'],
                acquired=row['acquired'], revealed=row['revealed'], labels=scan['labels'],
                route=scan['route'], automatic_label=scan['automatic_label'])


def _public_unit(unit, rows_by_id, known_truth):
    truth = known_truth.get(unit['id'])
    return dict(specimen=unit['specimen'], instrument=unit['instrument'], acquired=unit['acquired'],
                labels=unit['labels'], route=unit['route'], automatic_label=unit['automatic_label'],
                calibration=unit['calibration'], probabilities=unit['probabilities'],
                scan_count=unit['scan_count'], truth=truth,
                scans=[dict(_scan_view(scan, rows_by_id[scan['id']]), truth=truth)
                       for scan in unit['scans']])


def specimen_evaluate(rows, predictions, granularity):
    units = specimen_units(predictions)
    rows_by_id = {row['id']: row for row in rows}
    known_truth = {unit['id']: rows_by_id[unit['scans'][0]['id']]['label'] for unit in units}
    return dict(granularity=granularity, **specimen_report(units, known_truth),
                specimens=[_public_unit(unit, rows_by_id, known_truth) for unit in units])


def specimen_replay(rows, predictions, tick, granularity):
    units = specimen_units(predictions)
    rows_by_id = {row['id']: row for row in rows}
    known_truth = {}
    for unit in units:
        # 标本真值按最早揭晓的一份扫描计入；已计入的标本再次扫描不改变覆盖。
        if min(rows_by_id[scan['id']]['revealed'] for scan in unit['scans']) <= tick:
            known_truth[unit['id']] = rows_by_id[unit['scans'][0]['id']]['label']
    return dict(tick=tick, granularity=granularity, issued=len(units), issued_scans=len(predictions),
                pending_truth=len(units) - len(known_truth), **specimen_report(units, known_truth),
                specimens=[_public_unit(unit, rows_by_id, known_truth) for unit in units])


def inspect_specimen(bundle, model, calibration, specimen_id, granularity):
    rows = [row for row in in_split(bundle['samples'], 'trial') if row['specimen'] == specimen_id]
    if not rows:
        raise MissingArtifact('该试批中不存在对应标本')
    predictions = [predict(model, calibration, row) for row in rows]
    units = specimen_units(predictions)
    rows_by_id = {row['id']: row for row in rows}
    known_truth = {unit['id']: rows_by_id[unit['scans'][0]['id']]['label'] for unit in units}
    detailed = []
    for unit in units:
        record = _public_unit(unit, rows_by_id, known_truth)
        record['bands'] = bundle['bands']
        for scan in record['scans']:
            scan['values'] = rows_by_id[scan['id']]['values']
        detailed.append(record)
    return dict(granularity=granularity, specimen=specimen_id, bands=bundle['bands'], units=detailed)
