from .documents import BUNDLE_VERSION
from .errors import InputError
from .sample_set import read_bands, read_sample
from .splits import validate_partition
from .units import read_unit
from .validation import fields, integer, text


def read_bundle(data):
    fields(data, ('version', 'name', 'bands', 'samples'), ('unit',))
    integer(data['version'], '输入版本', BUNDLE_VERSION, BUNDLE_VERSION)
    legacy_default = 'unit' not in data
    default_unit = read_unit(data.get('unit'), '光谱包读数单位')
    bands = read_bands(data['bands'])
    if type(data['samples']) is not list or not 6 <= len(data['samples']) <= 6000:
        raise InputError('输入包需要 6 至 6000 个样本')
    rows = sorted((read_sample(row, bands, default_unit,
                               default_declared=legacy_default and 'unit' not in row)
                   for row in data['samples']), key=lambda row: row['id'])
    validate_partition(rows)
    return {'version': BUNDLE_VERSION, 'name': text(data['name'], '试批名称'),
            'unit': default_unit, 'bands': bands, 'samples': rows}
