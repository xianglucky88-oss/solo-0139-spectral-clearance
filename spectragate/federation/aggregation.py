"""联邦试验的数值协议。

设计目标是让“各工位原始光谱留在本地”的分布式计算，与把同一数据、同一配置
集中导入 ``spectragate`` 的结果在材质概率上相差不超过 1e-8（实测约 1e-14），
预测集合与复核去向完全一致。

协议分三轮训练统计 + 一轮校准分数合并 + 一轮试批预测：

1. 工位只回传训练原始波段的 ``fsum`` 与平方和（充分统计量）；
2. 协调端聚合出与 ``fitting.fit_scaler`` 同公式的波段尺度，下发尺度；
3. 工位在本地变换特征后回传各类特征和，协调端聚合类中心并回发；
4. 工位回传各类相对全局中心的离差平方和，协调端按 ``fitting`` 的同一
   收缩公式生成对角高斯剖面；
5. 工位用聚合模型对本地校准样本计算真实类别的 ``1-p`` 分数，按仪器回传；
   同一仪器的校准样本可能来自多个工位，协调端合并后交给同一个
   ``quantile.threshold`` 求有限样本秩阈值；
6. 工位用合并后的模型与校准规则对本地试批样本执行同一个 ``prediction.predict``。

任何阶段的消息都不含原始 ``values``。
"""
from collections import defaultdict
from math import fsum, sqrt

from ..documents import CALIBRATION_VERSION, MODEL_VERSION
from ..prediction import predict
from ..probabilities import class_scores, mismatch_scores
from ..qualification import qualify
from ..quantile import threshold
from ..scaling import transform
from ..splits import in_split
from ..statistics import population_variance  # noqa: F401  (保留与集中路径一致的公式入口)

MIN_SCALE = 1e-6


# ---------------------------------------------------------------------------
# 工位侧：在本地原始光谱上计算，只输出统计量/分数/预测
# ---------------------------------------------------------------------------

def train_raw_stats(station_id, rows, band_count):
    train = in_split(rows, 'train')
    sums = [fsum(row['values'][band] for row in train) for band in range(band_count)]
    labels = defaultdict(int)
    for row in train:
        labels[row['label']] += 1
    return {'station_id': station_id, 'phase': 'train_raw', 'n': len(train),
            'bands': band_count, 'sums': sums,
            'label_counts': dict(sorted(labels.items())),
            'train_ids': [row['id'] for row in train]}


def train_scale_deviations(station_id, rows, centers):
    """各波段相对全局中心的离差平方和（公式同 statistics.population_variance）。"""
    train = in_split(rows, 'train')
    deviations = [
        fsum((row['values'][band] - centers[band]) ** 2 for row in train)
        for band in range(len(centers))]
    return {'station_id': station_id, 'phase': 'train_scale_dev', 'deviations': deviations}


def _train_groups(rows):
    groups = defaultdict(list)
    for row in in_split(rows, 'train'):
        groups[row['label']].append(row)
    return groups


def train_class_sums(station_id, rows, scaler):
    classes = {}
    for label, group in sorted(_train_groups(rows).items()):
        features = [transform(row['values'], scaler) for row in group]
        classes[label] = {
            'n': len(features),
            'sums': [fsum(column) for column in zip(*features)] if features
                     else [0.0] * len(scaler['centers']),
            'ids': [row['id'] for row in group],
        }
    return {'station_id': station_id, 'phase': 'train_sums', 'classes': classes}


def train_class_deviations(station_id, rows, scaler, centers):
    classes = {}
    for label, group in sorted(_train_groups(rows).items()):
        center = centers[label]
        features = [transform(row['values'], scaler) for row in group]
        deviations = []
        for band in range(len(scaler['centers'])):
            deviations.append(fsum((feature[band] - center[band]) ** 2 for feature in features))
        classes[label] = {'n': len(features), 'deviations': deviations,
                          'ids': [row['id'] for row in group]}
    return {'station_id': station_id, 'phase': 'train_dev', 'classes': classes}


def calibration_scores(station_id, rows, model):
    """对本地校准样本计算真实类别失配分数，按仪器分组回传（不含光谱）。"""
    groups = defaultdict(list)
    for row in in_split(rows, 'calibration'):
        probabilities = class_scores(model, row['values'])
        score = mismatch_scores(probabilities)[row['label']]
        groups[row['instrument']].append(
            {'id': row['id'], 'specimen': row['specimen'], 'label': row['label'], 'score': score})
    return {'station_id': station_id, 'phase': 'calibration',
            'groups': {instrument: sorted(records, key=lambda item: item['id'])
                       for instrument, records in sorted(groups.items())}}


def trial_predictions(station_id, rows, model, calibration):
    """用合并校准规则在本地试批光谱上执行与集中路径完全相同的预测。"""
    predictions = []
    for row in in_split(rows, 'trial'):
        item = predict(model, calibration, row)
        item['truth'] = row['label']
        item['revealed'] = row['revealed']
        predictions.append(item)
    return {'station_id': station_id, 'phase': 'trial', 'predictions': predictions}


# ---------------------------------------------------------------------------
# 协调端：聚合
# ---------------------------------------------------------------------------

def aggregate_centers(raw_parts):
    """由各工位原始波段和重建全局中心（公式同 scaling.fit_scaler 的 center）。"""
    band_count = raw_parts[0]['bands'] if raw_parts else 0
    total_n = sum(part['n'] for part in raw_parts)
    centers = [
        fsum(part['sums'][band] for part in raw_parts) / total_n if total_n else 0.0
        for band in range(band_count)]
    return centers, total_n


def build_scaler(centers, deviation_parts, total_n):
    """用各工位离差平方和按 population_variance 同式重建波段尺度。"""
    scales = []
    for band, center in enumerate(centers):
        deviation_sum = fsum(part['deviations'][band] for part in deviation_parts)
        variance = deviation_sum / total_n if total_n else 0.0
        scales.append(max(MIN_SCALE, sqrt(max(0.0, variance))))
    return {'centers': centers, 'scales': scales}


def aggregate_class_centers(sum_parts, labels, band_count):
    centers, counts = {}, {}
    for label in labels:
        parts = [part['classes'][label] for part in sum_parts if label in part.get('classes', {})]
        count = sum(part['n'] for part in parts)
        centers[label] = [
            fsum(part['sums'][band] for part in parts) / count if count else 0.0
            for band in range(band_count)]
        counts[label] = count
    return centers, counts


def build_federated_model(trial_id, shrinkage, scaler, centers, counts, dev_parts):
    profiles = []
    for label in sorted(centers):
        parts = [part['classes'][label] for part in dev_parts if label in part.get('classes', {})]
        band_count = len(centers[label])
        deviations = [fsum(part['deviations'][band] for part in parts) for band in range(band_count)]
        count = counts[label]
        variances = [max(.04, (1 - shrinkage) * (deviations[band] / count if count else 0.0) + shrinkage)
                     for band in range(band_count)]
        profiles.append({'label': label, 'centers': centers[label], 'variances': variances,
                         'training_rows': count})
    return {'version': MODEL_VERSION, 'study_id': trial_id, 'shrinkage': shrinkage,
            'scaler': scaler, 'profiles': profiles, 'training_rows': sum(counts.values())}


def merge_calibration(score_parts, alpha, trial_id, model_id):
    """合并跨工位（含同一仪器被多工位保管）的校准分数并求统一秩阈值。"""
    grouped = defaultdict(list)
    records = []
    for part in score_parts:
        for instrument, items in part.get('groups', {}).items():
            for item in items:
                grouped[instrument].append(item['score'])
                records.append({'station_id': part['station_id'], 'instrument': instrument, **item})
    groups = {instrument: threshold(scores, alpha)
              for instrument, scores in sorted(grouped.items())}
    document = {'version': CALIBRATION_VERSION, 'study_id': trial_id, 'model_id': model_id,
                'alpha': alpha, 'groups': groups}
    return document, sorted(records, key=lambda item: (item['instrument'], item['id'], item['station_id']))


def assemble_report(prediction_parts):
    """按样本编号排序汇总试批预测，产出与 assessment.evaluate 同形的报告。"""
    predictions = [item for part in prediction_parts for item in part['predictions']]
    predictions.sort(key=lambda item: item['id'])
    truth_rows = [{'id': item['id'], 'label': item['truth']} for item in predictions]
    from ..assessment import assessment
    report = assessment(truth_rows, predictions)
    report['samples'] = predictions
    return report


def evaluate_gate(report, policy):
    return qualify(report, policy)
