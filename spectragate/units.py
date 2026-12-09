from decimal import Decimal, InvalidOperation

from .errors import InputError

DECIMAL = 'decimal'
PERCENT = 'percent'
UNITS = (DECIMAL, PERCENT)
PENDING_ROUTE = 'unit_pending'


def read_unit(value, field='读数单位'):
    if value is None:
        return None
    if value not in UNITS:
        raise InputError(f'{field} 必须为 decimal（小数）或 percent（百分数）')
    return value


def parse_reading(value):
    """Return (original token, numeric reading, percent-spelling flag)."""
    if type(value) in (int, float):
        return value, float(value), False
    if type(value) is str and value.endswith('%'):
        token = value[:-1].strip()
        try:
            number = float(Decimal(token))
        except (InvalidOperation, ValueError):
            raise InputError('百分号写法的反射值必须是形如 12.5% 的数值')
        return value, number, True
    raise InputError('反射值必须是数值，或形如 12.5% 的百分号字符串')


def canonical(number, unit):
    """Normalize a numeric reading to the decimal-fraction scale."""
    if unit == PERCENT:
        return float(Decimal(str(number)) / 100)
    return float(Decimal(str(number)))


def unit_status(unit):
    return 'pending' if unit is None else 'declared'
