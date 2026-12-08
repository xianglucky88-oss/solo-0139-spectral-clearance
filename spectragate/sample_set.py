from .clock import ordered_ticks
from .errors import InputError
from .validation import fields, real, text


def read_bands(bands):
    if type(bands) is not list or not 2 <= len(bands) <= 64:
        raise InputError('波长网格需要 2 至 64 个波段')
    grid = [real(b, '波长', 1, 1_000_000) for b in bands]
    if any(a >= b for a, b in zip(grid, grid[1:])):
        raise InputError('波长必须严格递增')
    return grid


def read_sample(row, bands):
    fields(row, ('id', 'specimen', 'instrument', 'label', 'split', 'acquired', 'revealed', 'values'))
    if type(row['values']) is not list or len(row['values']) != len(bands):
        raise InputError('反射向量长度必须与波长网格一致')
    values = [real(v, '波段反射值', -1_000_000, 1_000_000) for v in row['values']]
    acquired, revealed = ordered_ticks(row['acquired'], row['revealed'])
    return {**{key: text(row[key], key) for key in ('id', 'specimen', 'instrument', 'label', 'split')},
            'values': values, 'acquired': acquired, 'revealed': revealed}
