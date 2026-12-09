"""有限样本配对风险差置信界与全计划风险额度。

本模块不依赖第三方库，也不依赖工作台其余模块，便于单独审计与测试。

统计约定
--------
对同一独立标本上的两个版本（原版 incumbent / 候选 candidate），为每项风险
指标构造二值不利事件 ``a_old, a_new in {0, 1}``（例如版本是否作出错误的
自动判定、是否转入人工复核）。保留差值方向：

    d = a_new - a_old ∈ {-1, 0, +1}

* ``d = +1``：候选新增不利事件（候选独错 / 候选新增复核），计数 ``new_only``；
* ``d = -1``：候选消除不利事件（原版独错被修复 / 复核减少），计数 ``old_only``；
* ``d = 0``：两版同向（共同不利 ``both`` 或共同无事 ``neither``）。

风险差 ``theta = E[d] = p_+ - p_-``，其中 ``p_+ = P(d=+1)``、
``p_- = P(d=-1)``。晋升判定要求单侧上界 ``UCB(theta) <= 限额 L``。

有限样本上界（默认 ``exact_paired``）
--------------------------------------
对 ``p_+`` 与 ``p_-`` 分别取一个单侧 Clopper-Pearson 精确二项界，并把
单元显著性 ``alpha`` 对半分（Bonferroni）：

    U(theta) = CP_Upper(n_+, n; alpha/2) - CP_Lower(n_-, n; alpha/2)

由并事件界，``P(theta <= U(theta)) >= 1 - alpha``。该构造不要求两项指标
独立，也不要求工位之间独立——跨工位、跨指标、跨核验时点的多重性由
:func:`allocate_budget` 的联合 Bonferroni 额度统一覆盖。

备选 ``hoeffding`` 界对 ``d in [-1, 1]`` 直接给出
``d_bar + sqrt(2 ln(1/alpha)/n)``，更保守但无需 Beta 分位。
"""

from math import exp, fsum, isfinite, lgamma, log, log1p, sqrt

#: 两项固定风险指标的键（与灰度阶段配置字段对应）。
METRIC_ERRORS = 'extra_errors'
METRIC_REVIEWS = 'extra_reviews'
METRICS = (METRIC_ERRORS, METRIC_REVIEWS)

#: 指标的中文公布名称。
METRIC_LABELS = {
    METRIC_ERRORS: '新增错误风险差（候选−原版）',
    METRIC_REVIEWS: '复核率风险差（候选−原版）',
}

#: 指标键 -> 阶段配置中的限额字段。
LIMIT_FIELDS = {
    METRIC_ERRORS: 'max_extra_errors',
    METRIC_REVIEWS: 'max_extra_reviews',
}

#: 指标键 -> 门禁未达标原因码（与既有 shadow_policy 对齐）。
CHECK_CODES = {
    METRIC_ERRORS: 'extra_errors',
    METRIC_REVIEWS: 'extra_reviews',
}

METHOD_EXACT = 'exact_paired'
METHOD_HOEFFDING = 'hoeffding'
METHODS = (METHOD_EXACT, METHOD_HOEFFDING)

SCHEME_EQUAL_CELL = 'equal_cell'
SCHEME_LOOK_QUOTAS = 'look_quotas'
SCHEMES = (SCHEME_EQUAL_CELL, SCHEME_LOOK_QUOTAS)


# ---------------------------------------------------------------------------
# 正则化不完全 Beta 与 Beta 分位（纯标准库，Numerical Recipes 连分式）
# ---------------------------------------------------------------------------

def _betacf(a, b, x, itmax=200, eps=3e-14):
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < 1e-300:
        d = 1e-300
    d = 1.0 / d
    h = d
    for m in range(1, itmax + 1):
        m2 = m + m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < 1e-300:
            d = 1e-300
        c = 1.0 + aa / c
        if abs(c) < 1e-300:
            c = 1e-300
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < 1e-300:
            d = 1e-300
        c = 1.0 + aa / c
        if abs(c) < 1e-300:
            c = 1e-300
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def regularized_incomplete_beta(x, a, b):
    """正则化不完全 Beta 函数 ``I_x(a, b)``。"""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    if a <= 0 or b <= 0:
        raise ValueError('Beta 参数必须为正')
    log_bt = lgamma(a + b) - lgamma(a) - lgamma(b) + a * log(x) + b * log1p(-x)
    try:
        bt = exp(log_bt)
    except OverflowError:
        bt = float('inf')
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def beta_quantile(p, a, b, iterations=60):
    """``I_x(a, b) = p`` 的解（二分法），用于精确二项界。"""
    if not 0.0 < p < 1.0:
        if p <= 0.0:
            return 0.0
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(iterations):
        mid = (lo + hi) / 2.0
        if mid == lo or mid == hi:
            break
        if regularized_incomplete_beta(mid, a, b) <= p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


# ---------------------------------------------------------------------------
# 单侧 Clopper-Pearson 二项界
# ---------------------------------------------------------------------------

def cp_upper(k, n, tail):
    """ successes ``k``/``n`` 的单侧 CP 上界（尾概率 ``tail``，置信度 1-tail）。

    解 ``P_U(X <= k) = tail``，等价于
    ``U = Beta^{-1}(1 - tail; k + 1, n - k)``。
    """
    if n <= 0:
        raise ValueError('样本数必须为正')
    if k < 0 or k > n:
        raise ValueError('成功数越界')
    if tail <= 0.0:
        return 1.0
    if tail >= 1.0:
        return 0.0
    if k >= n:
        return 1.0
    return beta_quantile(1.0 - tail, k + 1, n - k)


def cp_lower(k, n, tail):
    """ successes ``k``/``n`` 的单侧 CP 下界（尾概率 ``tail``）。

    解 ``P_L(X >= k) = tail``，等价于
    ``L = Beta^{-1}(tail; k, n - k + 1)``。
    """
    if n <= 0:
        raise ValueError('样本数必须为正')
    if k < 0 or k > n:
        raise ValueError('成功数越界')
    if tail <= 0.0:
        return 0.0
    if tail >= 1.0:
        return 1.0
    if k <= 0:
        return 0.0
    return beta_quantile(tail, k, n - k + 1)


# ---------------------------------------------------------------------------
# 配对计数与风险差上界
# ---------------------------------------------------------------------------

def empty_cross():
    """2x2 配对计数：两版不利事件的四种组合。"""
    return {'both': 0, 'old_only': 0, 'new_only': 0, 'neither': 0}


def add_pair(cross, old_adverse, new_adverse):
    """把一个独立标本的两版二值结果计入配对列联表，返回差值方向。"""
    old_adverse = int(bool(old_adverse))
    new_adverse = int(bool(new_adverse))
    if old_adverse and new_adverse:
        cross['both'] += 1
        direction = 0
    elif old_adverse and not new_adverse:
        cross['old_only'] += 1
        direction = -1
    elif new_adverse and not old_adverse:
        cross['new_only'] += 1
        direction = 1
    else:
        cross['neither'] += 1
        direction = 0
    return direction


def cross_total(cross):
    return sum(cross.values())


def paired_counts(cross):
    """由 2x2 配对计数导出方向计数与点估计。"""
    n = cross_total(cross)
    plus = cross['new_only']   # d=+1：候选更差
    minus = cross['old_only']  # d=-1：候选更好
    tie = cross['both'] + cross['neither']
    old_events = cross['both'] + cross['old_only']
    new_events = cross['both'] + cross['new_only']
    return {
        'n': n,
        'plus': plus,
        'minus': minus,
        'tie': tie,
        'both': cross['both'],
        'old_only': cross['old_only'],
        'new_only': cross['new_only'],
        'neither': cross['neither'],
        'old_adverse_rate': old_events / n if n else None,
        'new_adverse_rate': new_events / n if n else None,
        'observed_rd': (plus - minus) / n if n else None,
    }


def paired_rd_upper_bound(cross, alpha, method=METHOD_EXACT):
    """风险差 ``theta = E[a_new - a_old]`` 的有限样本单侧上界。

    返回 ``(upper_bound, detail)``；``detail`` 记录所用分量界与尾概率，
    便于公布审计。``alpha`` 是该“工位 × 指标 × 核验”单元分得的显著性。
    """
    if not 0.0 < alpha < 1.0 or not isfinite(alpha):
        raise ValueError('单元显著性 alpha 必须在 (0, 1) 内')
    counts = paired_counts(cross)
    n = counts['n']
    if n == 0:
        raise ValueError('没有配对观测，无法评定风险')
    if method == METHOD_EXACT:
        tail = alpha / 2.0
        upper_plus = cp_upper(counts['plus'], n, tail)
        lower_minus = cp_lower(counts['minus'], n, tail)
        bound = upper_plus - lower_minus
        detail = {'method': METHOD_EXACT, 'alpha': alpha, 'split_tail': tail,
                  'cp_upper_p_plus': upper_plus, 'cp_lower_p_minus': lower_minus}
    elif method == METHOD_HOEFFDING:
        observed = counts['observed_rd']
        bound = observed + sqrt(2.0 * log(1.0 / alpha) / n)
        detail = {'method': METHOD_HOEFFDING, 'alpha': alpha,
                  'observed_rd': observed}
    else:
        raise ValueError(f'未知置信界方法：{method}')
    bound = min(1.0, max(-1.0, bound))
    return bound, detail


# ---------------------------------------------------------------------------
# 全计划风险额度（跨工位 × 指标 × 核验时点的联合 Bonferroni 记账）
# ---------------------------------------------------------------------------

def _positive_cap(value, name):
    if type(value) is bool or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f'{name} 必须是数值')
    if not 0.0 < float(value) < 1.0:
        raise ValueError(f'{name} 必须在 (0, 1) 区间内')
    return float(value)


def allocate_budget(*, stations, metric_keys=METRICS, look_count, risk_cap,
                    scheme=SCHEME_EQUAL_CELL, look_quotas=None, throughs=None):
    """把全计划误放行风险上限 ``risk_cap`` 分到每个检验单元。

    每个核验时点 ``k``、每个工位 ``w``、每项指标 ``m`` 构成一个检验单元，
    共 ``W*M*K`` 个。晋升要求某一时点所有单元同时达标；任一单元的错误
    放行都可能造成误晋升，因此用并事件界把全部单元的显著性之和压到
    ``risk_cap`` 以内。该记账对指标相关、工位相关、时点嵌套均稳健。

    返回可直接公布的额度表（纯数据字典）。
    """
    cap = _positive_cap(risk_cap, '全计划误放行风险上限 risk_cap')
    stations = list(stations)
    metrics = list(metric_keys)
    k_count = int(look_count)
    if not stations:
        raise ValueError('计划必须指定至少一个工位')
    if not metrics:
        raise ValueError('计划必须指定至少一项风险指标')
    if not 1 <= k_count <= 24:
        raise ValueError('核验时点数量必须在 1 至 24 之间')
    if len(set(stations)) != len(stations):
        raise ValueError('工位列表不得重复')

    if scheme == SCHEME_EQUAL_CELL:
        cell_alpha = cap / (len(stations) * len(metrics) * k_count)
        quotas = [cap / k_count] * k_count
    elif scheme == SCHEME_LOOK_QUOTAS:
        if not look_quotas or len(look_quotas) != k_count:
            raise ValueError('自定义各核验额度必须与核验时点数量一致')
        quotas = [_positive_cap(q, '核验风险额度') for q in look_quotas]
        if fsum(quotas) > cap + 1e-12:
            raise ValueError('各核验风险额度之和不得超过全计划风险上限')
        cell_alpha = None  # 每个时点在使用时按 q_k/(W*M) 计算
    else:
        raise ValueError(f'未知额度分配方案：{scheme}')

    looks = []
    cumulative = 0.0
    for k in range(k_count):
        quota = quotas[k]
        cumulative += quota
        alpha_k = quota / (len(stations) * len(metrics)) if scheme == SCHEME_LOOK_QUOTAS \
            else cell_alpha
        looks.append({
            'look': k,
            'through': throughs[k] if throughs is not None else None,
            'quota': quota,
            'cell_alpha': alpha_k,
            'cumulative_quota': cumulative,
        })

    cells = []
    for k in range(k_count):
        alpha_k = looks[k]['cell_alpha']
        for station in stations:
            for metric in metrics:
                cells.append({'look': k, 'station': station, 'metric': metric,
                              'alpha': alpha_k})

    accounted = fsum(cell['alpha'] for cell in cells)
    budget = {
        'kind': 'paired_risk_budget',
        'risk_cap': cap,
        'scheme': scheme,
        'stations': stations,
        'metrics': metrics,
        'metric_labels': {m: METRIC_LABELS.get(m, m) for m in metrics},
        'look_count': k_count,
        'looks': looks,
        'cells': cells,
        'total_quota': fsum(look['quota'] for look in looks),
        'accounted_cell_alpha': accounted,
        'guarantee': 'union_bound: sum over look/station/metric of alpha <= risk_cap',
    }
    if accounted > cap + 1e-12:
        raise ValueError('风险额度记账超过配置上限')
    return budget


def cell_alpha(budget, look, station, metric):
    """读取某检验单元分得的显著性。"""
    for cell in budget['cells']:
        if cell['look'] == look and cell['station'] == station and cell['metric'] == metric:
            return cell['alpha']
    raise KeyError(f'预算中没有单元 {(look, station, metric)!r}')


def assess_cell(*, budget, look, station, metric, cross, limit, method=METHOD_EXACT):
    """计算单个“工位 × 指标 × 核验”单元的配对计数、上界与达标结论。"""
    alpha = cell_alpha(budget, look, station, metric)
    bound, detail = paired_rd_upper_bound(cross, alpha, method=method)
    counts = paired_counts(cross)
    passed = bound <= limit
    return {
        'look': look,
        'station': station,
        'metric': metric,
        'metric_label': METRIC_LABELS.get(metric, metric),
        'limit': float(limit),
        'alpha': alpha,
        'method': detail['method'],
        'upper_bound': bound,
        'passed': bool(passed),
        'counts': counts,
        'bound_detail': detail,
    }


def assess_look(*, budget, look, stage, evidence, method=METHOD_EXACT):
    """评定一个累计核验时点的全部工位 × 指标单元。

    ``evidence[station]['metrics'][metric]['cross']`` 为 2x2 配对计数；
    工位级另有 ``specimens``、``pending_truth``、``unsupported``。

    返回 ``decision``：

    * ``promote``：所有单元上界达标且支持量/校准无问题 —— 立即终结晋升；
    * ``continue``：尚不能确认且还有后续核验 —— 继续累计；
    * ``retain``：最后一个核验仍未达标 —— 留用原版。
    """
    cells = []
    checks = []
    for station in budget['stations']:
        station_evidence = evidence[station]
        n_specimens = station_evidence.get('specimens', 0)
        if n_specimens < stage['min_pairs']:
            checks.append({'instrument': station, 'check': 'pair_support',
                          'observed_pairs': n_specimens,
                          'required_pairs': stage['min_pairs']})
        if station_evidence.get('unsupported', 0):
            checks.append({'instrument': station, 'check': 'calibration_support',
                          'unsupported_routes': station_evidence['unsupported']})
        for metric in budget['metrics']:
            cross = station_evidence['metrics'][metric]['cross']
            limit = stage[LIMIT_FIELDS[metric]]
            cell = assess_cell(budget=budget, look=look, station=station,
                               metric=metric, cross=cross, limit=limit, method=method)
            cells.append(cell)
            if not cell['passed']:
                checks.append({
                    'instrument': station,
                    'check': CHECK_CODES[metric],
                    'metric': metric,
                    'upper_bound': cell['upper_bound'],
                    'limit': limit,
                    'alpha': cell['alpha'],
                    'paired': cell['counts'],
                })

    all_bounds_pass = all(cell['passed'] for cell in cells)
    support_ok = not any(check['check'] in ('pair_support', 'calibration_support')
                         for check in checks)
    if all_bounds_pass and support_ok:
        decision = 'promote'
    elif look + 1 >= budget['look_count']:
        decision = 'retain'
    else:
        decision = 'continue'
    return {'decision': decision, 'cells': cells, 'checks': checks,
            'all_bounds_pass': all_bounds_pass, 'support_ok': support_ok}
