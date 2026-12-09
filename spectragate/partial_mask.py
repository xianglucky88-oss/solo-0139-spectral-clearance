"""Canonical occlusion-mask registration and partial observation parsing.

A mask is the set of *occluded* wavelength-grid positions.  It can be supplied
as band indices (preferred), as wavelengths present in the study grid, or as
an ``observed``/``observed_bands`` complement.  Every accepted spelling
normalizes to the same canonical document and content key, so registration
and adjudication always compare the same combination.
"""
from hashlib import sha256
from math import isfinite

from .codec import encode
from .errors import InputError
from .validation import real

MASK_KEY_PREFIX = 'mask-'


def mask_key(indices):
    ordered = sorted(indices)
    digest = sha256(encode({'indices': ordered})).hexdigest()[:16]
    return f'{MASK_KEY_PREFIX}{digest}'


def make_mask(indices, bands):
    ordered = sorted(set(indices))
    width = len(bands)
    if any(type(index) is not int or not 0 <= index < width for index in ordered):
        raise InputError('遮蔽波段序号必须是波长网格内的整数下标')
    return {'indices': ordered, 'wavelengths': [bands[i] for i in ordered], 'key': mask_key(ordered)}


def _index_from_item(item, bands):
    if type(item) is bool:
        raise InputError('遮蔽波段不能是布尔值')
    width = len(bands)
    if type(item) is int:
        # Canonical mask spelling is a grid position.  Integer values outside
        # the index range are accepted as wavelength numbers (the demo grid
        # uses integer nm values such as 560).
        if 0 <= item < width:
            return item
        return _wavelength_index(float(item), bands)
    if type(item) is float:
        return _wavelength_index(item, bands)
    raise InputError('遮蔽组合需要波段下标或波长数值列表')


def _wavelength_index(value, bands):
    if not isfinite(value):
        raise InputError('遮蔽波长必须为有限数值')
    matches = [i for i, wavelength in enumerate(bands)
               if abs(wavelength - value) <= 1e-9 * max(1.0, abs(wavelength), abs(value))]
    if len(matches) != 1:
        raise InputError(f'遮蔽波长 {value} 不在波长网格上')
    return matches[0]


def parse_mask_spec(spec, bands):
    """Parse any supported mask spelling into a canonical mask document."""
    if spec is None:
        return make_mask([], bands)
    if isinstance(spec, dict):
        for field in ('indices', 'bands', 'occluded', 'missing', 'mask'):
            if field in spec:
                return parse_mask_spec(spec[field], bands)
        raise InputError('遮蔽组合对象需要 indices 或 bands 字段')
    if isinstance(spec, (list, tuple)):
        return make_mask([_index_from_item(item, bands) for item in spec], bands)
    raise InputError('遮蔽组合必须是波段列表或包含 indices/bands 的对象')


def _as_index_list(value, bands, field):
    if isinstance(value, str):
        # Allow "0,2,4" style compact input from the workbench form.
        parts = [part.strip() for part in value.split(',') if part.strip()]
        value = [int(part) for part in parts]
    if not isinstance(value, (list, tuple)):
        raise InputError(f'{field} 必须是波段列表')
    return [_index_from_item(item, bands) for item in value]


def extract_mask(body, bands):
    """Find an explicitly declared occlusion mask in a request body."""
    for field in ('mask', 'occluded', 'occluded_bands', 'missing', 'missing_bands',
                  'shadow_bands', 'mask_bands', 'masked_bands', 'blocked_bands',
                  'registered_mask', 'occlusion', 'masked'):
        if field in body and body[field] is not None:
            return parse_mask_spec(body[field], bands), True
    return make_mask([], bands), False


def extract_observed_indices(body, bands):
    """Find an explicitly declared measured-band set (complement of occlusion)."""
    for field in ('observed_bands', 'measured_bands', 'observed_indices', 'observed'):
        if field in body and body[field] is not None:
            value = body[field]
            if isinstance(value, dict):
                for inner in ('indices', 'bands', 'positions'):
                    if inner in value:
                        return make_mask(_as_index_list(value[inner], bands, field), bands)['indices']
            return make_mask(_as_index_list(value, bands, field), bands)['indices']
    return None


def parse_observation(body, bands):
    """Normalize a partial spectrum submission.

    Returns ``(mask, observed_indices, observed_values)`` where ``mask`` is the
    canonical *actual* occlusion pattern (explicit mask union null positions
    and the complement of an explicit observed set) and observed values are
    aligned to ``observed_indices`` in grid order.  Values sitting at missing
    positions — whatever placeholder they carry — are discarded.
    """
    width = len(bands)
    explicit_mask, has_mask = extract_mask(body, bands)
    explicit_observed = extract_observed_indices(body, bands)

    full_values = body.get('values') if 'values' in body else body.get('full_values')
    paired_values = body.get('observed_values') or body.get('measured_values')
    observed_dict = body.get('observed') if isinstance(body.get('observed'), dict) else None
    if observed_dict is not None and 'values' in observed_dict and paired_values is None:
        paired_values = observed_dict['values']

    observed = {}

    if explicit_observed is not None:
        observed_positions = sorted(set(explicit_observed))
        if paired_values is None:
            if not isinstance(full_values, list) or len(full_values) != width:
                raise InputError('声明实测波段时需要与波长网格等长的 values 或配对 observed_values')
            for index in observed_positions:
                observed[index] = real(full_values[index], '实测波段反射值', -1_000_000, 1_000_000)
        else:
            if not isinstance(paired_values, list) or len(paired_values) != len(observed_positions):
                raise InputError('实测值长度必须与实测波段数量一致')
            for index, value in zip(observed_positions, paired_values, strict=True):
                observed[index] = real(value, '实测波段反射值', -1_000_000, 1_000_000)
        missing = [i for i in range(width) if i not in observed]
        mask = make_mask(missing, bands)
        return mask, sorted(observed), [observed[i] for i in sorted(observed)]

    if isinstance(full_values, list):
        if len(full_values) != width:
            raise InputError('反射向量长度必须与波长网格一致；缺测位置可用 null 或占位值')
        missing = set(explicit_mask['indices']) if has_mask else set()
        for index, value in enumerate(full_values):
            if value is None:
                missing.add(index)
                continue
            if index in missing:
                # Placeholder at a declared occluded position: ignore it entirely.
                continue
            observed[index] = real(value, '实测波段反射值', -1_000_000, 1_000_000)
        if not observed:
            raise InputError('部分光谱至少需要一个实测波段')
        missing = [i for i in range(width) if i not in observed]
        return make_mask(missing, bands), sorted(observed), [observed[i] for i in sorted(observed)]

    if explicit_observed is not None and paired_values is not None:
        positions = sorted(set(explicit_observed))
        if len(paired_values) != len(positions):
            raise InputError('实测值长度必须与实测波段数量一致')
        for index, value in zip(positions, paired_values, strict=True):
            observed[index] = real(value, '实测波段反射值', -1_000_000, 1_000_000)
        missing = [i for i in range(width) if i not in observed]
        return make_mask(missing, bands), sorted(observed), [observed[i] for i in sorted(observed)]

    raise InputError('部分光谱需要 values（缺测位置可放 null/占位值）或 observed_bands + observed_values')
