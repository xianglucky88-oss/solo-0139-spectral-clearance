from .calibration import calibrate
from .fitting import fit_model
from .partial_registry import latest_registry
from .validation import text


def training(store, study, bundle, shrinkage):
    model = fit_model(study, bundle, shrinkage)
    return {'id': store.save('model', model, {'shrinkage': model['shrinkage']}, study), **model}


def calibration_run(store, study, bundle, model_id, alpha):
    model = store.read('model', text(model_id, '模型标识'), study)
    artifact = calibrate(study, bundle, model_id, model, alpha)
    return {'id': store.save('cal', artifact, {'model_id': model_id, 'alpha': artifact['alpha']}, study), **artifact}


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
    partial_models = []
    for identifier, _summary in store.summaries('pmodel', study):
        doc = store.read('pmodel', identifier, study)
        partial_models.append(dict(id=identifier, shrinkage=doc['shrinkage'],
                                   noise_scale=doc.get('noise_scale'), bands=len(doc['bands']),
                                   labels=[profile['label'] for profile in doc['profiles']]))
    partial_calibrations = [dict(id=identifier, model_id=summary['model_id'],
                                 instrument=summary['instrument'], mask_key=summary['mask_key'],
                                 alpha=summary['alpha'], supported=summary.get('supported'))
                            for identifier, summary in store.summaries('pcal', study)]
    partial_releases = [dict(id=identifier, model_id=summary.get('model_id'),
                             calibration_count=summary.get('calibration_count'),
                             case_count=summary.get('case_count'))
                        for identifier, summary in store.summaries('prelease', study)]
    partial_cases = [dict(id=identifier, **summary)
                     for identifier, summary in store.summaries('pcase', study, limit=100)]
    return {'models': [dict(id=identifier, shrinkage=model['shrinkage']) for identifier, model in known.items()],
            'calibrations': [dict(id=identifier, model_id=cal['model_id'], alpha=cal['alpha'])
                             for identifier, cal in calibrations],
            'releases': [dict(id=identifier, calibration_id=release['calibration_id']) for identifier, release in
                         store.summaries('release', study)],
            'partial_models': partial_models,
            'partial_calibrations': partial_calibrations,
            'partial_releases': partial_releases,
            'partial_cases': partial_cases,
            'mask_registry': latest_registry(store, study)}
