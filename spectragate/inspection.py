from .errors import MissingArtifact
from .prediction import predict
from .specimens import calibration_granularity, inspect_specimen
from .splits import in_split


def inspect_sample(bundle, model, calibration, sample_id):
    for row in in_split(bundle['samples'], 'trial'):
        if row['id'] == sample_id:
            return dict(granularity=calibration_granularity(calibration),
                        **predict(model, calibration, row), bands=bundle['bands'],
                        values=row['values'], truth=row['label'], revealed=row['revealed'])
    raise MissingArtifact('该试批中不存在对应样本')


def inspect(bundle, model, calibration, sample_id):
    if calibration_granularity(calibration) == 'specimen':
        return inspect_specimen(bundle, model, calibration, sample_id, 'specimen')
    return inspect_sample(bundle, model, calibration, sample_id)
