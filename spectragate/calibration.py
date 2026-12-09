from collections import defaultdict

from .documents import CALIBRATION_VERSION
from .probabilities import class_scores, mismatch_scores
from .quantile import threshold
from .specimens import read_granularity, specimen_calibration_scores
from .splits import in_split
from .validation import real


def calibrate(study_id, bundle, model_id, model, alpha, granularity=None):
    alpha = real(alpha, '容许失覆盖率', .01, .5)
    granularity = read_granularity(granularity)
    rows = in_split(bundle['samples'], 'calibration')
    if granularity == 'specimen':
        # 校准支撑按独立标本数判断：同一工位、同一标本的等值复扫只保留一个分数。
        grouped_scores = specimen_calibration_scores(rows, model)
    else:
        grouped_scores = defaultdict(list)
        for row in rows:
            scores = mismatch_scores(class_scores(model, row['values']))
            grouped_scores[row['instrument']].append(scores[row['label']])
    groups = {group: threshold(scores, alpha) for group, scores in sorted(grouped_scores.items())}
    return dict(version=CALIBRATION_VERSION, study_id=study_id, model_id=model_id, alpha=alpha,
                granularity=granularity, groups=groups)
