from .calibration import calibrate
from .fitting import fit_model
from .specimens import read_granularity
from .validation import text


def training(store, study, bundle, shrinkage):
    model = fit_model(study, bundle, shrinkage)
    return {'id': store.save('model', model, {'shrinkage': model['shrinkage']}, study), **model}


def calibration_run(store, study, bundle, model_id, alpha, granularity=None):
    model = store.read('model', text(model_id, '模型标识'), study)
    granularity = read_granularity(granularity)
    artifact = calibrate(study, bundle, model_id, model, alpha, granularity)
    return {'id': store.save('cal', artifact,
                             {'model_id': model_id, 'alpha': artifact['alpha'], 'granularity': granularity},
                             study), **artifact}


def resolve_pair(store, study, calibration_id):
    calibration = store.read('cal', text(calibration_id, '校准标识'), study)
    model = store.read('model', calibration['model_id'], study)
    return model, calibration


def list_candidates(store, study):
    models = store.summaries('model', study)
    calibrations = store.summaries('cal', study)
    known = {identifier: model for identifier, model in models}
    for _, cal in calibrations:
        model_id = cal['model_id']
        if model_id not in known:
            known[model_id] = store.read('model', model_id, study)
    return {'models': [dict(id=identifier, shrinkage=model['shrinkage']) for identifier, model in known.items()],
            'calibrations': [dict(id=identifier, model_id=cal['model_id'], alpha=cal['alpha'],
                                  granularity=cal.get('granularity', 'sample'))
                             for identifier, cal in calibrations],
            'releases': [dict(id=identifier, calibration_id=release['calibration_id']) for identifier, release in
                         store.summaries('release', study)]}
