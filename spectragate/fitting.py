from collections import defaultdict

from .documents import MODEL_VERSION
from .errors import InputError
from .scaling import fit_scaler, transform
from .splits import in_split
from .statistics import mean_vector, population_variance
from .validation import real


def fit_model(study_id, bundle, shrinkage):
    weight = real(shrinkage, '尺度收缩量', 0, 1)
    rows = in_split(bundle['samples'], 'train')
    pending = [row['id'] for row in rows if row['unit'] is None]
    if pending:
        raise InputError(f'训练光谱存在待确认读数单位，确认前不能训练：{", ".join(pending[:5])}')
    scaler = fit_scaler([row['values'] for row in rows])
    groups = defaultdict(list)
    for row in rows:
        groups[row['label']].append(transform(row['values'], scaler))
    profiles = []
    for label, vectors in sorted(groups.items()):
        centers = mean_vector(vectors)
        variances = [max(.04, (1 - weight) * population_variance(column, center) + weight)
                     for center, column in zip(centers, zip(*vectors))]
        profiles.append(dict(label=label, centers=centers, variances=variances, training_rows=len(vectors)))
    return dict(version=MODEL_VERSION, study_id=study_id, shrinkage=weight, scaler=scaler,
                profiles=profiles, training_rows=len(rows))
