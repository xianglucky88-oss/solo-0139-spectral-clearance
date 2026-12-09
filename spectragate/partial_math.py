"""Regularized joint Gaussian models and marginal posterior for partial spectra.

The partial-spectrum flow fits one full-grid class-conditional Gaussian per
material from the *complete* training spectra.  Occluded bands are handled by
marginalizing the stored joint Gaussian to the measured coordinates: the
sub-mean and sub-covariance are the exact marginal parameters, so placeholder
values at missing positions are never read.

All arithmetic is double precision and stdlib only.  Probabilities are
normalized in log space with a stable max subtraction so the reported class
posterior agrees with an independent marginal-Gaussian reference to well
inside 1e-9.
"""
from math import exp, fsum, log, sqrt

LOG_TWO_PI = log(2.0 * 3.141592653589793)
# Numerical positive-definiteness floor relative to the covariance scale.
PD_RIDGE = 1e-12


def column_means(vectors):
    return [fsum(column) / len(column) for column in zip(*vectors)]


def population_covariance(vectors, means):
    """Population (divide by n) covariance of raw full-length vectors."""
    n = len(vectors)
    width = len(means)
    cov = [[0.0] * width for _ in range(width)]
    for vector in vectors:
        delta = [vector[i] - means[i] for i in range(width)]
        for i in range(width):
            di = delta[i]
            row = cov[i]
            for j in range(width):
                row[j] += di * delta[j]
    for i in range(width):
        for j in range(width):
            cov[i][j] /= n
            if i != j:
                # Multiplication is commutative in IEEE 754; force exact symmetry.
                cov[j][i] = cov[i][j]
    return cov


def pooled_noise_scales(grouped, width):
    """Per-band within-material noise scale supported by complete train spectra.

    ``grouped`` maps label -> list of complete training vectors.  The pooled
    population variance around each material mean is the data-supported noise
    floor for every wavelength.
    """
    total = sum(len(vectors) for vectors in grouped.values())
    variance = [0.0] * width
    for vectors in grouped.values():
        means = column_means(vectors)
        cov = population_covariance(vectors, means)
        for band in range(width):
            variance[band] += len(vectors) * cov[band][band]
    return [sqrt(max(1e-12, variance[band] / total)) for band in range(width)]


def regularize_covariance(sample_cov, shrinkage, noise_scales):
    """Shrink a joint sample covariance toward the noise-scaled diagonal.

    ``C = (1 - w) * S + w * diag(noise^2)`` with a tiny positive ridge on the
    diagonal so the matrix stays positive definite even with one effective
    sample direction (e.g. shrinkage 0 and duplicated training spectra).
    """
    width = len(sample_cov)
    keep = 1.0 - shrinkage
    regularized = [[0.0] * width for _ in range(width)]
    for i in range(width):
        for j in range(width):
            regularized[i][j] = keep * sample_cov[i][j]
    for i in range(width):
        target_variance = noise_scales[i] * noise_scales[i]
        regularized[i][i] += shrinkage * target_variance
        scale = max(1.0, sample_cov[i][i], target_variance)
        regularized[i][i] += PD_RIDGE * scale
    return regularized


def cholesky_log_density(values, mean, covariance):
    """Log density of ``N(mean, covariance)`` evaluated at ``values``.

    Uses a Cholesky factorization and two triangular solves; returns the
    log-density (not the normalized posterior).
    """
    m = len(values)
    lower = [[0.0] * m for _ in range(m)]
    for i in range(m):
        for j in range(i + 1):
            accumulated = fsum(lower[i][k] * lower[j][k] for k in range(j))
            if i == j:
                pivot = covariance[i][i] - accumulated
                if pivot <= 0.0:
                    # The regularization guarantees PD; this is a defensive
                    # fallback that keeps evaluation finite.
                    pivot = max(pivot, 1e-18)
                lower[i][j] = sqrt(pivot)
            else:
                lower[i][j] = (covariance[i][j] - accumulated) / lower[j][j]

    delta = [values[i] - mean[i] for i in range(m)]
    transformed = [0.0] * m
    for i in range(m):
        transformed[i] = (delta[i] - fsum(lower[i][j] * transformed[j] for j in range(i))) / lower[i][i]
    solved = [0.0] * m
    for i in range(m - 1, -1, -1):
        solved[i] = (transformed[i] - fsum(lower[j][i] * solved[j] for j in range(i + 1, m))) / lower[i][i]

    mahalanobis = fsum(delta[i] * solved[i] for i in range(m))
    log_determinant = 2.0 * fsum(log(lower[i][i]) for i in range(m))
    return -0.5 * (m * LOG_TWO_PI + log_determinant + mahalanobis)


def marginal_log_density(profile, observed_indices, values):
    """Log N of a class profile marginalized to the measured band coordinates.

    ``profile`` is a sealed partial-model profile with full-grid ``mean`` and
    regularized joint ``covariance``.  Only the coordinates in
    ``observed_indices`` are touched; missing-position placeholders never
    reach this function.
    """
    mean = [profile['mean'][i] for i in observed_indices]
    covariance = [[profile['covariance'][i][j] for j in observed_indices]
                  for i in observed_indices]
    return cholesky_log_density(values, mean, covariance)


def posterior_probabilities(model, observed_indices, values):
    """Posterior class probabilities under the model priors and marginal Gaussian.

    Returns ``(probabilities_by_label, log_posteriors_by_label)``.  The prior
    is the same ``priors`` mapping stored in the sealed model (uniform when the
    model was fitted without explicit priors).
    """
    priors = model.get('priors') or {}
    labels = [profile['label'] for profile in model['profiles']]
    default_prior = 1.0 / len(labels)
    log_posteriors = {}
    for profile in model['profiles']:
        log_likelihood = marginal_log_density(profile, observed_indices, values)
        prior = priors.get(profile['label'], default_prior)
        if not isinstance(prior, (int, float)) or prior <= 0.0:
            prior = default_prior
        log_posteriors[profile['label']] = log(prior) + log_likelihood

    maximum = max(log_posteriors.values())
    weights = {label: exp(score - maximum) for label, score in log_posteriors.items()}
    total = fsum(weights.values())
    probabilities = {label: weight / total for label, weight in weights.items()}
    return probabilities, log_posteriors


def ranking(probabilities):
    """Candidates sorted by descending probability with label tie-break."""
    return sorted(probabilities, key=lambda label: (-probabilities[label], label))
