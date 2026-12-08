from collections import defaultdict

from .documents import CALIBRATION_VERSION
from .probabilities import class_scores, mismatch_scores
from .quantile import threshold
from .splits import in_split
from .validation import real


def calibrate(study_id, bundle, model_id, model, alpha):
    alpha = real(alpha, '容许失覆盖率', .01, .5)
    grouped_scores = defaultdict(list)
    for row in in_split(bundle['samples'], 'calibration'):
        scores = mismatch_scores(class_scores(model, row['values']))
        grouped_scores[row['instrument']].append(scores[row['label']])
    groups = {group: threshold(scores, alpha) for group, scores in sorted(grouped_scores.items())}
    return dict(version=CALIBRATION_VERSION, study_id=study_id, model_id=model_id, alpha=alpha, groups=groups)
