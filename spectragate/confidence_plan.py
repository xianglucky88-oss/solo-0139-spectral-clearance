"""有限样本置信灰度计划：配置解析、配对证据采集与核验报告。

本模块把 :mod:`spectragate.paired_risk` 的统计协议接到工作台的光谱试批与
两个已封存版本上：

* 每个独立标本在同一工位内只计一次两版配对（同一 ``specimen`` 的多次扫描
  按 ``(acquired, id)`` 取最早一条作为该标本的代表观测）；
* 两项指标（新增错误、复核率）在同一标本上配对，允许彼此相关——统计层
  不对指标独立性作任何假设；
* 真值未在观测截点前揭晓时返回 ``wait/truth_pending``，不推进核验指针、
  不消耗任何单元额度；重复查询得到同一报告；
* 一次核验中所有工位的两项风险差单侧上界都不超过限额且支持量充足时，
  立即 ``promote``；否则继续累计；最后一个核验仍不达标时 ``retain``。
"""

from .errors import InputError
from .paired_risk import (METRICS, METHOD_EXACT, METHODS, SCHEME_EQUAL_CELL,
                          SCHEME_LOOK_QUOTAS, allocate_budget, add_pair,
                          empty_cross)
from .prediction import predict
from .splits import in_split

#: 全计划误放行风险上限在请求体中可能使用的字段名。
CAP_ALIASES = ('risk_cap', 'false_release_cap', 'alpha_cap', 'family_alpha_cap',
               'max_false_release_risk', 'false_positive_cap', 'familywise_alpha',
               'fw_error_cap', 'alpha_total')
STATION_ALIASES = ('stations', 'workstations')
METHOD_ALIASES = ('method', 'bound_method', 'confidence_method')


def _as_cap(value):
    if type(value) is bool or not isinstance(value, (int, float)):
        raise InputError('全计划误放行风险上限必须是 0 与 1 之间的数值')
    cap = float(value)
    if not 0.0 < cap < 1.0:
        raise InputError('全计划误放行风险上限必须在 (0, 1) 区间内')
    return cap


def read_confidence(body, trial_instruments, stage_count):
    """从创建灰度计划的请求体解析置信配置。

    未启用置信模式（没有任何风险上限/confidence 字段）时返回 ``None``，
    调用方据此走既有逐阶段点估计流程，保持向后兼容。

    返回存入灰度文档的配置片段（含已分配好的额度表 ``budget``）。
    """
    if type(body) is not dict:
        raise InputError('灰度计划请求体必须是 JSON 对象')

    cap = None
    enabled = False
    for key in CAP_ALIASES:
        if key in body:
            enabled = True
            cap = _as_cap(body[key])

    conf = body.get('confidence')
    conf_dict = {}
    if conf is True:
        enabled = True
    elif isinstance(conf, dict):
        enabled = True
        conf_dict = conf
        for key in CAP_ALIASES + ('cap', 'alpha'):
            if key in conf_dict:
                cap = _as_cap(conf_dict[key]) if cap is None else cap
    elif conf is not None:
        raise InputError('confidence 配置必须为 true 或对象')

    stations = None
    for key in STATION_ALIASES:
        if key in body:
            stations = body[key]
            break
    if stations is None and 'stations' in conf_dict:
        stations = conf_dict['stations']
    if stations is not None:
        if not isinstance(stations, list) or not stations or \
                not all(type(name) is str and name.strip() for name in stations):
            raise InputError('工位列表必须是非空字符串数组')
        stations = [name.strip() for name in stations]
        if len(set(stations)) != len(stations):
            raise InputError('工位列表不得重复')
        unknown = [name for name in stations if name not in set(trial_instruments)]
        if unknown:
            raise InputError(f'计划工位不在试批仪器中：{ "、".join(unknown) }')
    else:
        stations = sorted(trial_instruments)
    if not stations:
        raise InputError('试批中没有可用工位')

    method = METHOD_EXACT
    for key in METHOD_ALIASES:
        if key in body:
            method = body[key]
            break
    if 'method' in conf_dict:
        method = conf_dict['method']
    if method not in METHODS:
        raise InputError(f'置信界方法必须是 {"/".join(METHODS)} 之一')

    scheme = SCHEME_EQUAL_CELL
    look_quotas = None
    allocation = body.get('allocation', conf_dict.get('allocation'))
    if isinstance(allocation, dict):
        scheme = allocation.get('scheme', SCHEME_EQUAL_CELL)
        look_quotas = allocation.get('quotas', allocation.get('look_quotas'))
    elif isinstance(allocation, str):
        scheme = allocation
    if 'look_quotas' in body:
        look_quotas = body['look_quotas']
    if scheme not in (SCHEME_EQUAL_CELL, SCHEME_LOOK_QUOTAS):
        raise InputError(f'额度分配方案必须是 {SCHEME_EQUAL_CELL} 或 {SCHEME_LOOK_QUOTAS}')
    if scheme == SCHEME_LOOK_QUOTAS:
        if not isinstance(look_quotas, list) or len(look_quotas) != stage_count:
            raise InputError('look_quotas 必须是与核验时点等长的额度数组')
        look_quotas = [_as_cap(q) for q in look_quotas]

    if not enabled:
        return None
    if cap is None:
        cap = 0.05  # 显式启用 confidence 但未给上限时的产品默认值

    throughs = None  # 通过 stages 传入更稳妥；这里由 create 补全
    try:
        budget = allocate_budget(stations=stations, metric_keys=METRICS,
                                 look_count=stage_count, risk_cap=cap, scheme=scheme,
                                 look_quotas=look_quotas, throughs=throughs)
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    return {
        'mode': 'confidence',
        'risk_cap': cap,
        'confidence_method': method,
        'stations': stations,
        'budget': budget,
    }


def attach_stage_throughs(config, stages):
    """把各核验的累计采样边界写入已分配的额度表（公布用）。"""
    for look in config['budget']['looks']:
        look['through'] = stages[look['look']]['through']
    return config


def canonical_specimen_rows(rows):
    """每个 ``(仪器, 标本)`` 只保留一条代表观测。

    选择规则确定性：采样时刻最早、其次样本编号最小。返回按
    ``(instrument, acquired, id)`` 排序的列表。
    """
    chosen = {}
    for row in rows:
        key = (row['instrument'], row['specimen'])
        incumbent = chosen.get(key)
        rank = (row['acquired'], row['id'])
        if incumbent is None or rank < (incumbent['acquired'], incumbent['id']):
            chosen[key] = row
    return sorted(chosen.values(), key=lambda row: (row['instrument'], row['acquired'], row['id']))


def _new_station_evidence():
    return {
        'specimens': 0,
        'pending_truth': 0,
        'error_ready': 0,
        'unsupported': 0,
        'metrics': {
            'extra_errors': {'cross': empty_cross()},
            'extra_reviews': {'cross': empty_cross()},
        },
    }


def collect_look_evidence(bundle, releases, stations, stage, tick):
    """采集某累计核验时点的全部配对证据。

    累计队列包含所有 ``acquired <= min(stage.through, tick)`` 的试批行，
    再按标本去重。``releases`` 为 ``(incumbent_release, candidate_release)``
    两个完整封存回执文档。
    """
    incumbent_release, candidate_release = releases
    boundary = min(int(stage['through']), int(tick))
    rows = [row for row in in_split(bundle['samples'], 'trial')
            if row['acquired'] <= boundary]
    canonical = canonical_specimen_rows(rows)

    station_set = set(stations)
    evidence = {station: _new_station_evidence() for station in stations}
    for row in canonical:
        station = row['instrument']
        if station not in station_set:
            continue
        station_evidence = evidence[station]
        station_evidence['specimens'] += 1

        incumbent_pred = predict(incumbent_release['model'],
                                 incumbent_release['calibration'], row)
        candidate_pred = predict(candidate_release['model'],
                                candidate_release['calibration'], row)

        if candidate_pred['route'] == 'no_support':
            station_evidence['unsupported'] += 1

        # 复核率：所有已采样标本都有两版去向，不需要真值。
        inc_review = incumbent_pred['route'] != 'automatic'
        cand_review = candidate_pred['route'] != 'automatic'
        add_pair(station_evidence['metrics']['extra_reviews']['cross'],
                 inc_review, cand_review)

        # 新增错误率：只有真值在截点前揭晓才能判定“自动判定错误”。
        if row['revealed'] <= tick:
            truth = row['label']
            inc_error = (incumbent_pred['route'] == 'automatic'
                         and incumbent_pred['automatic_label'] != truth)
            cand_error = (candidate_pred['route'] == 'automatic'
                          and candidate_pred['automatic_label'] != truth)
            add_pair(station_evidence['metrics']['extra_errors']['cross'],
                     inc_error, cand_error)
            station_evidence['error_ready'] += 1
        else:
            station_evidence['pending_truth'] += 1

    return evidence


def instrument_summary(station_evidence):
    """生成与既有灰度报告同形的工位点估计摘要（方向保留）。"""
    error_cross = station_evidence['metrics']['extra_errors']['cross']
    review_cross = station_evidence['metrics']['extra_reviews']['cross']
    error_ready = station_evidence['error_ready']
    specimens = station_evidence['specimens']
    error_diff = error_cross['new_only'] - error_cross['old_only']
    review_diff = review_cross['new_only'] - review_cross['old_only']
    return {
        'issued': specimens,
        'observed_pairs': error_ready,
        'pending': station_evidence['pending_truth'],
        'new_errors': error_cross['new_only'],
        'recovered_errors': error_cross['old_only'],
        'extra_review_routes': review_diff,
        'unsupported': station_evidence['unsupported'],
        'net_error_rate': error_diff / error_ready if error_ready else None,
        'net_review_rate': review_diff / specimens if specimens else None,
        'paired_counts': {
            'extra_errors': dict(error_cross),
            'extra_reviews': dict(review_cross),
        },
    }


def _wait_report(config, stage, look, tick, evidence, reason):
    return {
        'decision': 'wait',
        'reason': reason,
        'mode': 'confidence',
        'look': look,
        'through': stage['through'],
        'tick': tick,
        'risk_cap': config['risk_cap'],
        'confidence_method': config['confidence_method'],
        'budget': config['budget'],
        'quota': config['budget']['looks'][look],
        'stations': config['stations'],
        'instruments': {name: instrument_summary(evidence[name]) for name in config['stations']},
        'cells': [],
        'checks': [],
        'look_consumed': False,
        'message': '核验条件未齐，等待真值或采样窗口；本次查询不增加核验机会',
    }


def assess_confidence_look(config, bundle, releases, stage, look, tick):
    """一次 ``observe`` 对应的完整置信核验报告（纯计算，不写状态）。"""
    evidence = collect_look_evidence(bundle, releases, config['stations'], stage, tick)

    # 1) 采样窗口尚未到预定累计边界：等待，不开启该核验。
    if tick < stage['through']:
        return _wait_report(config, stage, look, tick, evidence, 'window_open')

    # 2) 窗口已关但真值未齐：等待；重复查询只会重算同一结论。
    pending = {name: evidence[name]['pending_truth'] for name in config['stations']
               if evidence[name]['pending_truth']}
    if pending:
        report = _wait_report(config, stage, look, tick, evidence, 'truth_pending')
        report['pending_by_station'] = pending
        return report

    # 3) 真值齐、窗口关：计算有限样本上界并按额度判定。
    from .paired_risk import assess_look
    result = assess_look(budget=config['budget'], look=look, stage=stage,
                         evidence=evidence, method=config['confidence_method'])
    return {
        'decision': result['decision'],
        'reason': 'evaluated',
        'mode': 'confidence',
        'look': look,
        'through': stage['through'],
        'tick': tick,
        'risk_cap': config['risk_cap'],
        'confidence_method': config['confidence_method'],
        'budget': config['budget'],
        'quota': config['budget']['looks'][look],
        'stations': config['stations'],
        'instruments': {name: instrument_summary(evidence[name]) for name in config['stations']},
        'cells': result['cells'],
        'checks': result['checks'],
        'all_bounds_pass': result['all_bounds_pass'],
        'support_ok': result['support_ok'],
        'look_consumed': True,
        'guarantee': '跨工位、两项指标与全部核验时点的误放行风险之和不超过 risk_cap（联合并事件界）',
    }
