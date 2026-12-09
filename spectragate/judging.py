from .errors import InputError, MissingArtifact
from .prediction import predict
from .units import canonical, parse_reading, read_unit
from .validation import fields


def judge_release(store, release_id, body):
    """Judge new spectra against a sealed receipt, without needing the original study bundle.

    ``sealed_unit`` states the reading convention of the archived training data. The sealed model
    itself always operates on canonical decimal fractions, so every new reading is normalized to
    that scale. The sealed convention also resolves spectra that omit their own unit declaration.
    """
    receipt = store.read('release', release_id)
    fields(body, ('sealed_unit', 'samples'), ('unit',))
    sealed_unit = read_unit(body['sealed_unit'], '封存数据读数单位')
    if sealed_unit is None:
        raise InputError('封存数据读数单位必须声明为 decimal 或 percent')
    default_unit = read_unit(body.get('unit'), '光谱包读数单位')
    fallback_unit = default_unit if default_unit is not None else sealed_unit
    width = len(receipt['model']['scaler']['centers'])
    if type(body['samples']) is not list or not body['samples']:
        raise InputError('至少提供一条待判定光谱')
    if len(body['samples']) > 6000:
        raise InputError('单次判定最多 6000 条光谱')
    results = []
    for entry in body['samples']:
        fields(entry, ('id', 'instrument', 'values'), ('unit',))
        sample_id = entry['id']
        if type(sample_id) is not str or not sample_id.strip():
            raise InputError('光谱编号必须为非空字符串')
        if entry['instrument'] not in receipt['calibration']['groups']:
            raise MissingArtifact(f'封存回执中不存在工位 {entry["instrument"]} 的校准')
        explicit = 'unit' in entry
        unit = read_unit(entry['unit'], '读数单位') if explicit else fallback_unit
        if type(entry['values']) is not list or len(entry['values']) != width:
            raise InputError('反射向量长度必须与封存波长网格一致')
        raw_values, numbers, spellings = [], [], []
        for token in entry['values']:
            kept, number, spelled_percent = parse_reading(token)
            raw_values.append(kept)
            numbers.append(number)
            spellings.append(spelled_percent)
        if unit is None:
            row = dict(id=sample_id, specimen=sample_id, instrument=entry['instrument'],
                       acquired=0, unit=None, raw_values=raw_values)
            result = predict(receipt['model'], receipt['calibration'], row)
            result.pop('specimen', None)
            result.pop('acquired', None)
            results.append(result)
            continue
        if unit == 'decimal' and any(spellings):
            raise InputError('声明为小数单位的光谱不能使用百分号写法')
        values = [canonical(number, unit) for number in numbers]
        row = dict(id=sample_id, specimen=sample_id, instrument=entry['instrument'],
                   acquired=0, unit=unit, raw_values=raw_values, values=values)
        result = predict(receipt['model'], receipt['calibration'], row)
        result.pop('specimen', None)
        result.pop('acquired', None)
        result['values'] = values
        results.append(result)
    return dict(release_id=release_id, sealed_unit=sealed_unit, samples=results)
