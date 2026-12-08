from math import isfinite

from .errors import InputError


def fields(value, required, optional=()):
    if type(value) is not dict or set(required) - value.keys() or value.keys() - set(required) - set(optional):
        raise InputError('对象字段不符合接口契约')
    return value


def text(value, field, limit=80):
    if type(value) is not str or not 0 < len(value) <= limit or not value.strip():
        raise InputError(f'{field} 必须为非空字符串，最多 {limit} 字符')
    if any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise InputError(f'{field} 包含非法字符')
    return value


def real(value, field, low, high):
    if type(value) not in (int, float) or not low <= value <= high or not isfinite(value):
        raise InputError(f'{field} 必须介于 {low} 与 {high} 之间')
    return float(value)


def integer(value, field, low, high):
    if type(value) is not int or not low <= value <= high:
        raise InputError(f'{field} 必须为 {low} 至 {high} 间的整数')
    return value
