from math import sqrt

from .statistics import mean, population_variance

MIN_SCALE = 1e-6


def fit_scaler(vectors):
    centers, scales = [], []
    for column in zip(*vectors):
        center = mean(column)
        centers.append(center)
        scales.append(max(MIN_SCALE, sqrt(population_variance(column, center))))
    return {'centers': centers, 'scales': scales}


def transform(vector, scaler):
    return [(value - center) / scale for value, center, scale
            in zip(vector, scaler['centers'], scaler['scales'], strict=True)]
