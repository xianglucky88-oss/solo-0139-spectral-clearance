from .units import PENDING_ROUTE
from .validation import fields, integer, real


def read_policy(data):
    fields(data, ('min_coverage', 'max_review_rate', 'min_automatic_accuracy', 'min_rows'))
    return dict(min_coverage=real(data['min_coverage'], '覆盖率下限', 0, 1),
                max_review_rate=real(data['max_review_rate'], '复核比例上限', 0, 1),
                min_automatic_accuracy=real(data['min_automatic_accuracy'], '自动判定准确率下限', 0, 1),
                min_rows=integer(data['min_rows'], '每工位最少试批样本数', 1, 6000))


def qualify(report, spec):
    policy = read_policy(spec)
    reasons = []
    for name, group in report['instruments'].items():
        if group['routes'].get(PENDING_ROUTE):
            reasons.append({'instrument': name, 'check': 'unit_pending'})
        if group['samples'] < policy['min_rows']:
            reasons.append({'instrument': name, 'check': 'trial_support'})
        if group['routes'].get('no_support'):
            reasons.append({'instrument': name, 'check': 'calibration_support'})
        if group['coverage'] is None or group['coverage'] < policy['min_coverage']:
            reasons.append({'instrument': name, 'check': 'coverage'})
        if group['review_rate'] > policy['max_review_rate']:
            reasons.append({'instrument': name, 'check': 'review_load'})
        if group['automatic_accuracy'] is None or group['automatic_accuracy'] < policy['min_automatic_accuracy']:
            reasons.append({'instrument': name, 'check': 'automatic_accuracy'})
    return {'passed': not reasons, 'policy': policy, 'reasons': reasons, 'metrics': report}
