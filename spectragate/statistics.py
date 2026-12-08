from math import fsum


def mean(values):
    return fsum(values) / len(values)


def population_variance(values, center):
    return fsum((value - center) ** 2 for value in values) / len(values)


def mean_vector(vectors):
    return [mean(column) for column in zip(*vectors)]
