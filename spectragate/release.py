from .assessment import assessment, trial_predictions
from .documents import release_document
from .errors import GateBlocked
from .qualification import qualify
from .registry import resolve_pair


def preview(store, study, bundle, calibration_id, policy):
    model, calibration = resolve_pair(store, study, calibration_id)
    report = assessment(*trial_predictions(bundle, model, calibration))
    return qualify(report, policy), model, calibration


def seal(store, study, bundle, calibration_id, policy):
    gate, model, calibration = preview(store, study, bundle, calibration_id, policy)
    if not gate['passed']:
        raise GateBlocked(gate)
    document = release_document(study, calibration['model_id'], calibration_id, gate, model, calibration)
    return {'id': store.save('release', document, {'calibration_id': calibration_id}, study), **document}


def receipt(store, identifier):
    return {'id': identifier, **store.read('release', identifier)}
