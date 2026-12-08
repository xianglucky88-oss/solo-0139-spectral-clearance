from collections import Counter

from .assessment import assessment, trial_predictions


def compare(bundle, left, right):
    rows, before = trial_predictions(bundle, *left)
    _, after = trial_predictions(bundle, *right)
    transitions = Counter()
    changes = []
    for source, old, new in zip(rows, before, after, strict=True):
        transitions[(old['route'], new['route'])] += 1
        if old['route'] != new['route'] or set(old['labels']) != set(new['labels']):
            changes.append(dict(id=source['id'], instrument=source['instrument'], truth=source['label'],
                                before=old['labels'], after=new['labels'],
                                before_route=old['route'], after_route=new['route']))
    return dict(pairs=len(rows), left=assessment(rows, before), right=assessment(rows, after), changes=changes,
                transitions=[dict(before=a, after=b, count=count) for (a, b), count in sorted(transitions.items())])
