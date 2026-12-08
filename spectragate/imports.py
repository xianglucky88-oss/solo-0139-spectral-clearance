from .documents import BUNDLE_VERSION
from .errors import InputError
from .sample_set import read_bands, read_sample
from .splits import validate_partition
from .validation import fields, integer, text


def read_bundle(data):
    fields(data, ('version', 'name', 'bands', 'samples'))
    integer(data['version'], '输入版本', BUNDLE_VERSION, BUNDLE_VERSION)
    bands = read_bands(data['bands'])
    if type(data['samples']) is not list or not 6 <= len(data['samples']) <= 6000:
        raise InputError('输入包需要 6 至 6000 个样本')
    rows = sorted((read_sample(row, bands) for row in data['samples']), key=lambda row: row['id'])
    validate_partition(rows)
    return {'version': BUNDLE_VERSION, 'name': text(data['name'], '试批名称'), 'bands': bands, 'samples': rows}
