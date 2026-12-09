"""Partial-spectrum submission, adjudication and specimen-keyed retrieval."""
from .documents import PARTIAL_CASE_VERSION
from .errors import CaseConflict, InputError, MissingArtifact
from .partial_calibration import find_calibration
from .partial_mask import parse_observation
from .partial_math import posterior_probabilities, ranking
from .partial_registry import latest_registry, registered_keys
from .routing import route
from .validation import text

REASON_TEXT = {
    'automatic': '单元素预测集合，自动判定',
    'ambiguous_set': '多元素预测集合，转人工复核',
    'empty_set': '预测集合为空，转人工复核',
    'mask_unregistered': '遮蔽组合未在该工位登记，转人工复核',
    'calibration_missing': '该工位与遮蔽组合缺少独立校准，转人工复核',
    'calibration_unsupported': '校准有限样本阈值无效，转人工复核',
}

SPECIMEN_FIELDS = ('specimen', 'specimen_id', 'specimen_code')
INSTRUMENT_FIELDS = ('instrument', 'station', 'workstation', 'instrument_id')
MODEL_FIELDS = ('model_id', 'partial_model_id', 'gaussian_model_id')
CALIBRATION_FIELDS = ('calibration_id', 'partial_calibration_id', 'pcal_id')


def _first(body, fields):
    for field in fields:
        if field in body and body[field] is not None:
            return body[field]
    return None


def existing_specimen(store, study, specimen):
    for identifier, summary in store.summaries('pcase', study, limit=5000):
        if summary.get('specimen') == specimen:
            return identifier
    return None


def decision_for(model, mask, observed_indices, observed_values, instrument, registry, calibration):
    """Pure adjudication for one observation; shared by submissions and batch eval."""
    probabilities, _ = posterior_probabilities(model, observed_indices, observed_values)
    order = ranking(probabilities)
    candidates = [dict(label=label, probability=probabilities[label],
                       mismatch=1.0 - probabilities[label]) for label in order]
    scores = {label: 1.0 - probabilities[label] for label in probabilities}

    registered = mask['key'] in registered_keys(registry, instrument)
    if not registered:
        reason = 'mask_unregistered'
        supported = False
        rule = calibration['rule'] if calibration else None
    elif calibration is None:
        reason = 'calibration_missing'
        supported = False
        rule = None
    else:
        rule = calibration['rule']
        if not rule['supported'] or rule['threshold'] is None:
            reason = 'calibration_unsupported'
            supported = False
        else:
            supported = True

    if supported:
        threshold = rule['threshold']
        labels = sorted((label for label in order if scores[label] <= threshold),
                        key=lambda label: (-probabilities[label], label))
        decision, automatic_label = route(labels, True)
        reason = {'automatic': 'automatic', 'ambiguous': 'ambiguous_set',
                  'empty': 'empty_set'}[decision]
    else:
        labels = sorted(probabilities)
        decision, automatic_label = route(labels, False)

    disposition = 'automatic' if decision == 'automatic' else 'manual_review'
    return dict(probabilities=probabilities, candidates=candidates, labels=labels,
                route=decision, automatic_label=automatic_label, disposition=disposition,
                reason=reason, reason_text=REASON_TEXT[reason], registered=registered,
                calibration=rule)


def _latest_model_id(store, study):
    rows = store.summaries('pmodel', study, limit=1)
    return rows[0][0] if rows else None


def adjudicate(store, study, bundle, body):
    """Validate, score, route and persist one partial-spectrum case."""
    if type(body) is not dict:
        raise InputError('请求体应为 JSON 对象')
    specimen_value = _first(body, SPECIMEN_FIELDS)
    specimen = text(specimen_value if specimen_value is not None else '', '标本编号', limit=120)
    instrument = text(_first(body, INSTRUMENT_FIELDS) or '', '工位名称')
    model_id = _first(body, MODEL_FIELDS)
    if model_id is None:
        model_id = _latest_model_id(store, study)
    if not model_id:
        raise InputError('请先训练部分光谱联合高斯模型并提供 model_id')
    model_id = text(model_id, '部分模型标识')
    calibration_id = _first(body, CALIBRATION_FIELDS)
    if calibration_id is not None:
        calibration_id = text(calibration_id, '遮蔽校准标识')

    if existing_specimen(store, study, specimen):
        raise CaseConflict(f'标本 {specimen} 已对应一条光谱；每标本只允许一条光谱')

    model = store.read('pmodel', model_id, study)
    mask, observed_indices, observed_values = parse_observation(body, bundle['bands'])

    registry = latest_registry(store, study)
    calibration = None
    if calibration_id:
        calibration = {'id': calibration_id, **store.read('pcal', calibration_id, study)}
        if calibration['instrument'] != instrument or calibration['mask_key'] != mask['key']:
            raise InputError('指定校准与提交光谱的工位或遮蔽组合不一致')
    else:
        calibration = find_calibration(store, study, model_id, instrument, mask['key'])

    decision = decision_for(model, mask, observed_indices, observed_values,
                           instrument, registry, calibration)
    document = dict(version=PARTIAL_CASE_VERSION, study_id=study, specimen=specimen,
                    instrument=instrument, model_id=model_id,
                    calibration_id=calibration['id'] if calibration else None,
                    mask=mask, observed_indices=observed_indices,
                    observed_wavelengths=[bundle['bands'][i] for i in observed_indices],
                    observed_values=observed_values,
                    candidate_labels=[item['label'] for item in decision['candidates']],
                    disposition_reason=decision['reason'],
                    **decision,
                    calibration_artifact=calibration)
    summary = {'specimen': specimen, 'instrument': instrument, 'mask_key': mask['key'],
              'model_id': model_id, 'route': decision['route'],
              'disposition': decision['disposition'], 'reason': decision['reason']}
    identifier = store.save('pcase', document, summary, study)
    return {'id': identifier, 'model': model, **document}


def _latest_release_id(store, study, model_id):
    rows = store.summaries('prelease', study, limit=100)
    for identifier, summary in rows:
        if summary.get('model_id') == model_id:
            return identifier
    return rows[0][0] if rows else None


def query_specimen(store, study, specimen):
    specimen = text(specimen, '标本编号', limit=120)
    case_id = existing_specimen(store, study, specimen)
    if case_id is None:
        raise MissingArtifact(f'找不到标本 {specimen} 的部分光谱记录')
    case = store.read('pcase', case_id, study)
    model = store.read('pmodel', case['model_id'], study)
    release_id = _latest_release_id(store, study, case['model_id'])
    return dict(id=case_id, specimen=specimen, study_id=study,
                model_id=case['model_id'], model=model,
                candidates=case['candidates'],
                candidate_labels=case.get('candidate_labels', [c['label'] for c in case['candidates']]),
                probabilities=case['probabilities'],
                labels=case['labels'], route=case['route'],
                automatic_label=case['automatic_label'],
                disposition=case['disposition'], reason=case['reason'],
                disposition_reason=case.get('disposition_reason', case['reason']),
                reason_text=case['reason_text'], mask=case['mask'],
                instrument=case['instrument'], observed_indices=case['observed_indices'],
                observed_wavelengths=case['observed_wavelengths'],
                observed_values=case['observed_values'],
                calibration=case['calibration'], registered=case['registered'],
                release_id=release_id, case=case)


def list_cases(store, study, specimen=None):
    rows = store.summaries('pcase', study, limit=100)
    cases = [dict(id=identifier, **summary) for identifier, summary in rows]
    if specimen is not None:
        wanted = text(specimen, '标本编号', limit=120)
        cases = [item for item in cases if item['specimen'] == wanted]
    return {'cases': cases, 'count': len(cases)}
