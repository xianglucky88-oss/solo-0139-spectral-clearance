"""Batch partial-spectrum evaluation over the trial partition under masks."""
from .metrics import by_instrument, summarize
from .partial_case import decision_for
from .partial_registry import latest_registry
from .splits import in_split


def combo_predictions(bundle, model, pcal, registry):
    """Apply one registered (instrument, mask) calibration to that station's trial rows."""
    mask = pcal['mask']
    occluded = set(mask['indices'])
    observed_indices = [i for i in range(len(bundle['bands'])) if i not in occluded]
    rows = [row for row in in_split(bundle['samples'], 'trial')
            if row['instrument'] == pcal['instrument']]
    predictions = []
    for row in rows:
        values = [row['values'][i] for i in observed_indices]
        decision = decision_for(model, mask, observed_indices, values,
                                pcal['instrument'], registry, pcal)
        predictions.append(dict(id=row['id'], specimen=row['specimen'],
                                instrument=pcal['instrument'], acquired=row['acquired'],
                                labels=decision['labels'], probabilities=decision['probabilities'],
                                route=decision['route'],
                                automatic_label=decision['automatic_label'],
                                calibration=pcal['rule'], reason=decision['reason'],
                                mask_key=mask['key']))
    return rows, predictions


def evaluate_combos(store, study, bundle, model, pcals):
    registry = latest_registry(store, study)
    groups = {}
    samples = []
    for pcal in pcals:
        key = f"{pcal['instrument']}::{pcal['mask_key']}"
        rows, predictions = combo_predictions(bundle, model, pcal, registry)
        labels = {row['id']: row['label'] for row in rows}
        stats = summarize(predictions, labels)
        stats['instrument'] = pcal['instrument']
        stats['mask'] = pcal['mask']
        stats['mask_key'] = pcal['mask_key']
        stats['reason'] = None
        groups[key] = stats
        for row, prediction in zip(rows, predictions, strict=True):
            samples.append({**prediction, 'truth': row['label']})
    overall = summarize(samples, {item['id']: item['truth'] for item in samples}) if samples else \
        dict(samples=0, observed=0, eligible=0, covered=0, coverage=None,
             mean_set_size=None, automatic_observed=0, automatic_correct=0,
             automatic_accuracy=None, review_rate=None, routes={})
    return dict(overall=overall, instruments=groups, samples=samples)


def partial_gate(report, policy):
    """Qualify every (station, mask) group against the same four thresholds."""
    from .qualification import read_policy
    policy = read_policy(policy)
    reasons = []
    for key, group in report['instruments'].items():
        instrument = f"{group['instrument']} / {group['mask_key']}"
        if group['samples'] < policy['min_rows']:
            reasons.append({'instrument': instrument, 'check': 'trial_support',
                            'instrument_key': key})
        if group['routes'].get('no_support'):
            reasons.append({'instrument': instrument, 'check': 'calibration_support',
                            'instrument_key': key})
        if group['coverage'] is None or group['coverage'] < policy['min_coverage']:
            reasons.append({'instrument': instrument, 'check': 'coverage', 'instrument_key': key})
        if group['review_rate'] > policy['max_review_rate']:
            reasons.append({'instrument': instrument, 'check': 'review_load', 'instrument_key': key})
        if group['automatic_accuracy'] is None or \
                group['automatic_accuracy'] < policy['min_automatic_accuracy']:
            reasons.append({'instrument': instrument, 'check': 'automatic_accuracy',
                            'instrument_key': key})
    return {'passed': not reasons, 'policy': policy, 'reasons': reasons, 'metrics': report}
