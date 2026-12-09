"""Independent per-station, per-occlusion-combination calibration.

Every approved ``(instrument, mask)`` combination gets its own calibration
artifact: calibration-partition spectra are scored through the same marginal
Gaussian posterior under the same mask, and the finite-sample upward rank
threshold is computed independently (reusing the workbench rank rule).
"""
from collections import defaultdict  # noqa: F401  (kept for symmetry with calibration groups)

from .documents import PARTIAL_CALIBRATION_VERSION
from .errors import InputError
from .partial_mask import parse_mask_spec
from .partial_math import posterior_probabilities
from .quantile import threshold
from .splits import in_split  # noqa: F401
from .validation import real, text


def _resolve_partition_rows(bundle, partition):
    if partition is None:
        partition = 'calibration'
    partition = text(partition, '校准分区名称', limit=40)
    rows = [row for row in bundle['samples'] if row['split'] == partition]
    if not rows:
        raise InputError(f'校准分区 {partition} 不存在或为空')
    return rows


def calibrate_combo(store, study, bundle, body):
    model_id = text(body.get('model_id', body.get('partial_model_id')), '部分模型标识')
    model = store.read('pmodel', model_id, study)
    instrument = text(body.get('instrument', body.get('station', body.get('workstation'))), '工位名称')
    mask_spec = body.get('mask', body.get('occluded', body.get('mask_spec')))
    if mask_spec is None:
        raise InputError('部分遮蔽校准需要 mask 遮蔽组合')
    mask = parse_mask_spec(mask_spec, bundle['bands'])
    alpha = real(body.get('alpha', .12), '容许失覆盖率', .01, .5)
    partition = body.get('partition', body.get('calibration_partition', 'calibration'))
    rows = _resolve_partition_rows(bundle, partition)

    scores = []
    used = 0
    for row in rows:
        if row['instrument'] != instrument:
            continue
        observed_indices = [i for i in range(len(bundle['bands'])) if i not in set(mask['indices'])]
        observed_values = [row['values'][i] for i in observed_indices]
        probabilities, _ = posterior_probabilities(model, observed_indices, observed_values)
        scores.append(1.0 - probabilities[row['label']])
        used += 1

    rule = threshold(scores, alpha)
    document = dict(version=PARTIAL_CALIBRATION_VERSION, study_id=study, model_id=model_id,
                    instrument=instrument, mask=mask, mask_key=mask['key'],
                    alpha=alpha, partition=partition, samples_seen=used, rule=rule)
    summary = {'model_id': model_id, 'instrument': instrument, 'mask_key': mask['key'],
               'alpha': alpha, 'samples': rule['samples'], 'supported': rule['supported']}
    identifier = store.save('pcal', document, summary, study)
    return {'id': identifier, **document}


def calibrate_registered(store, study, bundle, body):
    """Calibrate every registered combination (or a filtered subset) independently."""
    from .partial_registry import latest_registry
    model_id = body.get('model_id', body.get('partial_model_id'))
    if not model_id:
        raise InputError('批量遮蔽校准需要 model_id')
    registry = latest_registry(store, study)
    only_instrument = body.get('instrument')
    results = []
    for entry in registry['entries']:
        if only_instrument is not None and entry['instrument'] != only_instrument:
            continue
        for mask in entry['masks']:
            request = dict(body)
            request['instrument'] = entry['instrument']
            request['mask'] = mask
            results.append(calibrate_combo(store, study, bundle, request))
    if not results:
        raise InputError('登记簿中没有可校准的遮蔽组合，请先登记')
    return {'calibrations': results, 'count': len(results)}


def find_calibration(store, study, model_id, instrument, mask_key):
    """Latest pcal artifact matching (model, station, mask), with its id."""
    rows = store.summaries('pcal', study, limit=5000)
    matches = [identifier for identifier, summary in rows
               if summary.get('model_id') == model_id
               and summary.get('instrument') == instrument
               and summary.get('mask_key') == mask_key]
    if not matches:
        return None
    document = store.read('pcal', matches[0], study)
    return {'id': matches[0], **document}
