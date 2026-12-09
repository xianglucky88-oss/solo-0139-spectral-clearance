from collections import Counter

from .splits import in_split


def describe(study_id, bundle, artifacts):
    rows = bundle['samples']
    trial = in_split(rows, 'trial')
    unit_counts = Counter(row['unit'] if row['unit'] is not None else 'pending' for row in rows)
    pending = [row['id'] for row in rows if row['unit'] is None]
    return dict(id=study_id, name=bundle['name'], bands=bundle['bands'],
                splits=dict(Counter(row['split'] for row in rows)), labels=sorted({row['label'] for row in rows}),
                instruments=sorted({row['instrument'] for row in rows}),
                earliest_trial=min(row['acquired'] for row in trial), final_truth=max(row['revealed'] for row in trial),
                reading_unit=bundle.get('unit'),
                unit_summary={'counts': {name: unit_counts.get(name, 0)
                                         for name in ('decimal', 'percent', 'pending')},
                              'pending_samples': pending},
                **artifacts)
