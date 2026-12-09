"""Per-station registry of approved occlusion combinations.

Each workstation (instrument) has its own set of registered masks.  A partial
submission is only eligible for automatic routing when its actual mask key is
present in the registry for that instrument; otherwise it is sent to manual
review with ``mask_unregistered``.
"""
from .documents import MASK_REGISTRY_VERSION
from .errors import InputError
from .partial_mask import parse_mask_spec
from .validation import text


def empty_registry(study_id):
    return dict(version=MASK_REGISTRY_VERSION, study_id=study_id, entries=[])


def latest_registry(store, study):
    rows = store.summaries('maskreg', study, limit=1)
    if not rows:
        return empty_registry(study)
    identifier, summary = rows[0]
    return store.read('maskreg', identifier, study)


def _normalise_entry(entry, bands):
    if not isinstance(entry, dict):
        raise InputError('遮蔽登记条目必须是对象')
    instrument = text(entry.get('instrument', entry.get('station', entry.get('workstation'))),
                      '工位名称')
    specs = []
    if 'masks' in entry and entry['masks'] is not None:
        if not isinstance(entry['masks'], list):
            raise InputError('masks 必须是遮蔽组合列表')
        specs.extend(entry['masks'])
    for field in ('mask', 'occluded', 'combination'):
        if field in entry and entry[field] is not None:
            specs.append(entry[field])
    if not specs:
        raise InputError(f'工位 {instrument} 的登记缺少遮蔽组合')
    masks = [parse_mask_spec(spec, bands) for spec in specs]
    # De-duplicate identical combinations within one entry.
    unique = {}
    for mask in masks:
        unique[mask['key']] = mask
    return instrument, list(unique.values())


def register_masks(store, study, bundle, body):
    """Merge requested combinations into the study registry and persist it."""
    bands = bundle['bands']
    raw_entries = body.get('entries')
    if raw_entries is None:
        raw_entries = [body]
    if not isinstance(raw_entries, list) or not raw_entries:
        raise InputError('遮蔽登记需要至少一个工位条目')

    registry = latest_registry(store, study)
    merged = {}
    for entry in registry['entries']:
        merged[entry['instrument']] = {mask['key']: mask for mask in entry['masks']}

    for raw in raw_entries:
        instrument, masks = _normalise_entry(raw, bands)
        bucket = merged.setdefault(instrument, {})
        for mask in masks:
            bucket[mask['key']] = mask

    entries = [dict(instrument=instrument, masks=[bucket[key] for key in sorted(bucket)])
               for instrument, bucket in sorted(merged.items())]
    document = dict(version=MASK_REGISTRY_VERSION, study_id=study, entries=entries)
    summary = {'instruments': {entry['instrument']: len(entry['masks']) for entry in entries}}
    identifier = store.save('maskreg', document, summary, study)
    return {'id': identifier, **document}


def registered_keys(registry, instrument):
    for entry in registry['entries']:
        if entry['instrument'] == instrument:
            return {mask['key'] for mask in entry['masks']}
    return set()


def registry_view(store, study):
    registry = latest_registry(store, study)
    rows = store.summaries('maskreg', study, limit=1)
    return {'id': rows[0][0] if rows else None, **registry}
