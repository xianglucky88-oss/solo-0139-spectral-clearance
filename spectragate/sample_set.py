from .clock import ordered_ticks
from .errors import InputError
from .units import canonical, parse_reading, read_unit
from .validation import fields, real, text

REQUIRED_SAMPLE_FIELDS = ('id', 'specimen', 'instrument', 'label', 'split', 'acquired', 'revealed', 'values')


def read_bands(bands):
    if type(bands) is not list or not 2 <= len(bands) <= 64:
        raise InputError('波长网格需要 2 至 64 个波段')
    grid = [real(b, '波长', 1, 1_000_000) for b in bands]
    if any(a >= b for a, b in zip(grid, grid[1:])):
        raise InputError('波长必须严格递增')
    return grid


def read_sample(row, bands, default_unit=None, default_declared=False):
    fields(row, REQUIRED_SAMPLE_FIELDS, ('unit',))
    if type(row['values']) is not list or len(row['values']) != len(bands):
        raise InputError('反射向量长度必须与波长网格一致')
    default_unit = read_unit(default_unit, '光谱包读数单位')
    if 'unit' in row:
        unit = read_unit(row['unit'], '样本读数单位')
    else:
        # 历史数据包未携带单位字段：按小数读数兼容；显式 null 才进入待确认。
        unit = 'decimal' if default_declared else default_unit
    raw_values, numbers, percent_spellings = [], [], []
    for entry in row['values']:
        token, number, spelled_percent = parse_reading(entry)
        raw_values.append(token)
        numbers.append(number)
        percent_spellings.append(spelled_percent)
    values = [real(number, '波段反射值', -1_000_000, 1_000_000) for number in numbers]
    if unit is None:
        if any(percent_spellings):
            raise InputError('单位待确认的光谱不能使用百分号写法')
        canonical_values = values
    else:
        if unit == 'decimal' and any(percent_spellings):
            raise InputError('声明为小数单位的光谱不能使用百分号写法')
        canonical_values = [canonical(number, unit) for number in values]
    acquired, revealed = ordered_ticks(row['acquired'], row['revealed'])
    return {**{key: text(row[key], key) for key in ('id', 'specimen', 'instrument', 'label', 'split')},
            'unit': unit, 'raw_values': raw_values, 'values': canonical_values,
            'acquired': acquired, 'revealed': revealed}
