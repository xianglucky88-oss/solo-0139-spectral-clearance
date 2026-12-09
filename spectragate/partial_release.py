"""Sealable partial-spectrum adjudication packages and restart-safe receipts."""
from .documents import PARTIAL_RELEASE_VERSION
from .errors import GateBlocked, MissingArtifact
from .partial_assessment import evaluate_combos, partial_gate
from .partial_registry import latest_registry
from .validation import text


def _resolve_pcals(store, study, model_id, body):
    requested = body.get('calibration_ids', body.get('pcal_ids'))
    if requested is not None:
        if not isinstance(requested, list) or not requested:
            from .errors import InputError
            raise InputError('calibration_ids 必须是非空列表')
        return [{'id': identifier, **store.read('pcal', text(identifier, '遮蔽校准标识'), study)}
                for identifier in requested]
    rows = store.summaries('pcal', study, limit=5000)
    pcals = []
    for identifier, summary in rows:
        if summary.get('model_id') == model_id:
            pcals.append({'id': identifier, **store.read('pcal', identifier, study)})
    return pcals


def evaluate(store, study, bundle, body):
    model_id = text(body.get('model_id', body.get('partial_model_id')), '部分模型标识')
    model = store.read('pmodel', model_id, study)
    pcals = _resolve_pcals(store, study, model_id, body)
    if not pcals:
        from .errors import InputError
        raise InputError('该部分模型还没有遮蔽校准，无法评估')
    return evaluate_combos(store, study, bundle, model, pcals)


def gate(store, study, bundle, body):
    policy = body.get('policy')
    if policy is None:
        from .errors import InputError
        raise InputError('部分门禁需要 policy')
    report = evaluate(store, study, bundle, body)
    return partial_gate(report, policy)


def seal(store, study, bundle, body):
    """Snapshot model + mask registry + independent calibrations + cases.

    With a ``policy`` the same per-combo quality gate is recomputed and a
    failing gate returns 409 via GateBlocked, mirroring the full flow.
    """
    model_id = text(body.get('model_id', body.get('partial_model_id')), '部分模型标识')
    model = store.read('pmodel', model_id, study)
    registry = latest_registry(store, study)
    pcals = _resolve_pcals(store, study, model_id, body)

    case_ids = [identifier for identifier, _ in store.summaries('pcase', study, limit=5000)]
    cases = [store.read('pcase', identifier, study) for identifier in case_ids]

    qualification = None
    policy = body.get('policy')
    if policy is not None:
        if not pcals:
            from .errors import InputError
            raise InputError('带门禁封存需要至少一个遮蔽校准')
        report = evaluate_combos(store, study, bundle, model, pcals)
        qualification = partial_gate(report, policy)
        if not qualification['passed']:
            raise GateBlocked(qualification)

    note = body.get('note', body.get('reason'))
    document = dict(version=PARTIAL_RELEASE_VERSION, kind='partial_release', study_id=study,
                    model_id=model_id, model=model, registry=registry, calibrations=pcals,
                    cases=cases, policy=qualification['policy'] if qualification else None,
                    qualification=qualification, note=note if isinstance(note, str) else None)
    summary = {'model_id': model_id, 'calibration_count': len(pcals), 'case_count': len(cases)}
    identifier = store.save('prelease', document, summary, study)
    return {'id': identifier, **document}


def receipt(store, identifier):
    return {'id': identifier, **store.read('prelease', identifier)}


def unified_receipt(store, identifier):
    """Read either a full-flow release or a partial release receipt.

    Full-flow receipts are returned byte-for-byte (the existing verifier
    compares the restarted response with the sealed document exactly).
    """
    try:
        from .release import receipt as full_receipt
        return full_receipt(store, identifier)
    except MissingArtifact:
        return receipt(store, identifier)
