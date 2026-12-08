import json

from .errors import InputError


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':')).encode('utf-8')


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InputError('JSON 对象包含重复键')
    return result


def reject_constant(value):
    raise InputError(f'JSON 包含非有限常量 {value}')


def decode(data):
    try:
        return json.loads(data, object_pairs_hook=unique_object, parse_constant=reject_constant)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise InputError('无法读取合法的 JSON') from exc
