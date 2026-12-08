from collections import defaultdict

from .clock import MAX_TICK
from .errors import InputError
from .prediction import predict
from .splits import in_split
from .validation import fields, integer, real


def read_stages(stages):
    if not isinstance(stages, list) or not 1 <= len(stages) <= 24:
        raise InputError('灰度计划需要 1 至 24 个观测阶段')
    normalized = []
    previous = -1
    for value in stages:
        fields(value, ('through', 'min_pairs', 'max_extra_errors', 'max_extra_reviews'))
        through = integer(value['through'], '阶段采样上限', 0, MAX_TICK)
        if through <= previous:
            raise InputError('阶段采样边界必须严格递增')
        normalized.append(dict(through=through,
                               min_pairs=integer(value['min_pairs'], '每工位最少配对真值', 1, 6000),
                               max_extra_errors=real(value['max_extra_errors'], '净新增错误比例上限', 0, 1),
                               max_extra_reviews=real(value['max_extra_reviews'], '净新增复核比例上限', 0, 1)))
        previous = through
    return normalized


def _paired_window(bundle, releases, lower, upper, tick):
    windows = defaultdict(list)
    for row in in_split(bundle['samples'], 'trial'):
        if not lower < row['acquired'] <= min(upper, tick):
            continue
        predictions = tuple(predict(release['model'], release['calibration'], row) for release in releases)
        truth = row['label'] if row['revealed'] <= tick else None
        windows[row['instrument']].append((predictions, truth))
    return windows


def _decision_metrics(items):
    known = new_errors = recovered = review_delta = no_support = 0
    for (incumbent, candidate), truth in items:
        review_delta += (candidate['route'] != 'automatic') - (incumbent['route'] != 'automatic')
        no_support += candidate['route'] == 'no_support'
        if truth is not None:
            known += 1
            left_wrong = incumbent['route'] == 'automatic' and incumbent['automatic_label'] != truth
            right_wrong = candidate['route'] == 'automatic' and candidate['automatic_label'] != truth
            new_errors += right_wrong and not left_wrong
            recovered += left_wrong and not right_wrong
    issued = len(items)
    return dict(issued=issued, observed_pairs=known, pending=issued - known,
                new_errors=new_errors, recovered_errors=recovered, extra_review_routes=review_delta,
                unsupported=no_support, net_error_rate=(new_errors - recovered) / known if known else None,
                net_review_rate=review_delta / issued if issued else None)


def assess_stage(bundle, releases, previous, stage, tick):
    windows = _paired_window(bundle, releases, previous, stage['through'], tick)
    instruments = sorted({row['instrument'] for row in in_split(bundle['samples'], 'trial')})
    report = {name: _decision_metrics(windows.get(name, ())) for name in instruments}
    reasons = []
    if tick < stage['through']:
        return dict(decision='wait', reason='window_open', instruments=report, checks=reasons)
    if any(metrics['pending'] for metrics in report.values()):
        return dict(decision='wait', reason='truth_pending', instruments=report, checks=reasons)
    for name, metrics in report.items():
        if metrics['observed_pairs'] < stage['min_pairs']:
            reasons.append(dict(instrument=name, check='pair_support'))
        if metrics['unsupported']:
            reasons.append(dict(instrument=name, check='calibration_support'))
        error_rate, review_rate = metrics['net_error_rate'], metrics['net_review_rate']
        if error_rate is not None and error_rate > stage['max_extra_errors']:
            reasons.append(dict(instrument=name, check='extra_errors'))
        if review_rate is not None and review_rate > stage['max_extra_reviews']:
            reasons.append(dict(instrument=name, check='extra_reviews'))
    return dict(decision='reject' if reasons else 'pass', reason='evaluated', instruments=report, checks=reasons)
