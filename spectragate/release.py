from .assessment import assessment, specimen_assessment, trial_predictions
from .documents import release_document
from .errors import GateBlocked
from .qualification import qualify
from .registry import resolve_pair
from .specimens import calibration_granularity


def _report(bundle, model, calibration):
    rows, predictions = trial_predictions(bundle, model, calibration)
    if calibration_granularity(calibration) == 'specimen':
        return dict(granularity='specimen', **specimen_assessment(rows, predictions))
    return dict(granularity='sample', **assessment(rows, predictions))


def preview(store, study, bundle, calibration_id, policy):
    model, calibration = resolve_pair(store, study, calibration_id)
    report = _report(bundle, model, calibration)
    return qualify(report, policy), model, calibration


def seal(store, study, bundle, calibration_id, policy):
    gate, model, calibration = preview(store, study, bundle, calibration_id, policy)
    if not gate['passed']:
        raise GateBlocked(gate)
    document = release_document(study, calibration['model_id'], calibration_id, gate, model, calibration)
    return {'id': store.save('release', document, {'calibration_id': calibration_id}, study), **document}


def receipt(store, identifier):
    return {'id': identifier, **store.read('release', identifier)}
