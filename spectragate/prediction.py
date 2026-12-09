from .probabilities import class_scores, mismatch_scores
from .routing import route
from .units import PENDING_ROUTE


def predict(model, calibration, row):
    if row.get('unit') is None:
        return dict(id=row['id'], specimen=row['specimen'], instrument=row['instrument'], acquired=row['acquired'],
                    unit=None, unit_status='pending', raw_values=row['raw_values'],
                    labels=[], probabilities={}, route=PENDING_ROUTE, automatic_label=None, calibration=None)
    probabilities = class_scores(model, row['values'])
    scores = mismatch_scores(probabilities)
    rule = calibration['groups'].get(row['instrument'])
    supported = rule is not None and rule['supported']
    labels = sorted((label for label, score in scores.items() if score <= rule['threshold']),
                    key=lambda label: (-probabilities[label], label)) if supported else sorted(scores)
    decision, automatic_label = route(labels, supported)
    return dict(id=row['id'], specimen=row['specimen'], instrument=row['instrument'], acquired=row['acquired'],
                unit=row['unit'], unit_status='declared', raw_values=row['raw_values'],
                labels=labels, probabilities=probabilities, route=decision, automatic_label=automatic_label,
                calibration=rule)
