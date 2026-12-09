from .errors import MissingArtifact
from .prediction import predict
from .splits import in_split


def inspect_sample(bundle, model, calibration, sample_id):
    for row in in_split(bundle['samples'], 'trial'):
        if row['id'] == sample_id:
            return {**predict(model, calibration, row), 'bands': bundle['bands'], 'values': row['values'],
                    'raw_values': row['raw_values'], 'unit': row['unit'],
                    'unit_status': 'pending' if row['unit'] is None else 'declared',
                    'truth': row['label'], 'revealed': row['revealed']}
    raise MissingArtifact('该试批中不存在对应样本')
