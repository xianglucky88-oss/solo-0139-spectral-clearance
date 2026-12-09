from .metrics import by_instrument, summarize
from .prediction import predict
from .specimens import calibration_granularity, specimen_evaluate, specimen_report, specimen_units
from .splits import in_split


def trial_predictions(bundle, model, calibration):
    rows = in_split(bundle['samples'], 'trial')
    return rows, [predict(model, calibration, row) for row in rows]


def assessment(rows, predictions):
    labels = {row['id']: row['label'] for row in rows}
    return dict(overall=summarize(predictions, labels), instruments=by_instrument(predictions, labels))


def specimen_assessment(rows, predictions):
    units = specimen_units(predictions)
    truth_by_row = {row['id']: row['label'] for row in rows}
    labels = {unit['id']: truth_by_row[unit['scans'][0]['id']] for unit in units}
    return specimen_report(units, labels)


def evaluate(bundle, model, calibration):
    granularity = calibration_granularity(calibration)
    rows, predictions = trial_predictions(bundle, model, calibration)
    if granularity == 'specimen':
        return specimen_evaluate(rows, predictions, granularity)
    return dict(granularity='sample', **assessment(rows, predictions), samples=[
        {**prediction, 'truth': row['label']} for row, prediction in zip(rows, predictions, strict=True)
    ])
