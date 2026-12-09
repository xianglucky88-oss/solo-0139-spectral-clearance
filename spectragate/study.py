from collections import Counter, defaultdict

from .splits import in_split


def describe(study_id, bundle, artifacts):
    rows = bundle['samples']
    trial = in_split(rows, 'trial')
    specimens = defaultdict(set)
    for row in rows:
        specimens[row['split']].add(row['specimen'])
    return dict(id=study_id, name=bundle['name'], bands=bundle['bands'],
                splits=dict(Counter(row['split'] for row in rows)),
                specimen_splits={name: len(members) for name, members in sorted(specimens.items())},
                labels=sorted({row['label'] for row in rows}),
                instruments=sorted({row['instrument'] for row in rows}),
                earliest_trial=min(row['acquired'] for row in trial), final_truth=max(row['revealed'] for row in trial),
                **artifacts)
