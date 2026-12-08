from collections import Counter, defaultdict


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def summarize(predictions, labels):
    routes = Counter(item['route'] for item in predictions)
    observed = [item for item in predictions if item['id'] in labels]
    eligible = [item for item in observed if item['route'] != 'no_support']
    hits = sum(labels[item['id']] in item['labels'] for item in eligible)
    automatic = [item for item in observed if item['route'] == 'automatic']
    correct = sum(item['automatic_label'] == labels[item['id']] for item in automatic)
    return dict(samples=len(predictions), observed=len(observed), eligible=len(eligible), covered=hits,
                coverage=ratio(hits, len(eligible)), mean_set_size=ratio(sum(len(p['labels']) for p in eligible), len(eligible)),
                automatic_observed=len(automatic), automatic_correct=correct, automatic_accuracy=ratio(correct, len(automatic)),
                review_rate=ratio(len(predictions) - routes['automatic'], len(predictions)), routes=dict(sorted(routes.items())))


def by_instrument(predictions, labels):
    groups = defaultdict(list)
    for item in predictions:
        groups[item['instrument']].append(item)
    return {group: summarize(items, labels) for group, items in sorted(groups.items())}
