from .errors import InputError
from .validation import integer

MAX_TICK = 10**9


def ordered_ticks(acquired, revealed):
    captured = integer(acquired, '采样时刻', 0, MAX_TICK)
    available = integer(revealed, '真值到达时刻', 0, MAX_TICK)
    if available < captured:
        raise InputError('真值到达时刻不可早于采样时刻')
    return captured, available
