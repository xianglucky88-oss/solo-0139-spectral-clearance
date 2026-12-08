from collections import Counter

from .splits import in_split


def describe(study_id, bundle, artifacts):
    rows = bundle['samples']
    trial = in_split(rows, 'trial')
    return dict(id=study_id, name=bundle['name'], bands=bundle['bands'],
                splits=dict(Counter(row['split'] for row in rows)), labels=sorted({row['label'] for row in rows}),
                instruments=sorted({row['instrument'] for row in rows}),
                earliest_trial=min(row['acquired'] for row in trial), final_truth=max(row['revealed'] for row in trial),
                **artifacts)
