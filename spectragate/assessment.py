from .metrics import by_instrument, summarize
from .prediction import predict
from .splits import in_split


def trial_predictions(bundle, model, calibration):
    rows = in_split(bundle['samples'], 'trial')
    return rows, [predict(model, calibration, row) for row in rows]


def assessment(rows, predictions):
    labels = {row['id']: row['label'] for row in rows}
    return dict(overall=summarize(predictions, labels), instruments=by_instrument(predictions, labels))


def evaluate(bundle, model, calibration):
    rows, predictions = trial_predictions(bundle, model, calibration)
    return {**assessment(rows, predictions), 'samples': [
        {**prediction, 'truth': row['label']} for row, prediction in zip(rows, predictions, strict=True)
    ]}
