from math import exp, fsum, log

from .scaling import transform


def class_scores(model, vector):
    features = transform(vector, model['scaler'])
    logits = {}
    for profile in model['profiles']:
        logits[profile['label']] = -.5 * fsum(
            (value - center) ** 2 / variance + log(variance)
            for value, center, variance in zip(features, profile['centers'], profile['variances'])
        )
    maximum = max(logits.values())
    weights = {label: exp(score - maximum) for label, score in logits.items()}
    total = fsum(weights.values())
    return {label: weight / total for label, weight in weights.items()}


def mismatch_scores(probabilities):
    return {label: 1 - probability for label, probability in probabilities.items()}
