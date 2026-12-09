"""Sealable full-grid regularized joint Gaussian model for partial spectra."""
from collections import defaultdict

from .documents import PARTIAL_MODEL_VERSION
from .errors import InputError
from .partial_math import (column_means, pooled_noise_scales,
                           population_covariance, regularize_covariance)
from .splits import in_split
from .validation import real


def read_partial_fit(body):
    shrinkage_value = body.get('shrinkage', body.get('shrink', body.get('reg',
                               body.get('regularization', body.get('lambda', .35)))))
    shrinkage = real(shrinkage_value, '联合高斯收缩量', 0, 1)
    noise = body.get('noise_scale', body.get('noise', body.get('noise_sigma', body.get('noise_std'))))
    noise_scale = None if noise is None else real(noise, '噪声尺度', 1e-9, 10.0)
    noise_scales = body.get('noise_scales', body.get('noise_values'))
    if noise_scales is not None:
        if not isinstance(noise_scales, list):
            raise InputError('noise_scales 必须是每波段噪声尺度列表')
        noise_scales = [real(value, '波段噪声尺度', 1e-9, 10.0) for value in noise_scales]
    priors = body.get('priors')
    if priors is not None:
        if not isinstance(priors, dict) or not priors:
            raise InputError('priors 必须是非空材质先验对象')
        priors = {str(label): real(weight, '先验概率', 0.0, 1.0) for label, weight in priors.items()}
        total = sum(priors.values())
        if total <= 0:
            raise InputError('先验概率之和必须为正')
        priors = {label: weight / total for label, weight in priors.items()}
    return shrinkage, noise_scale, noise_scales, priors


def fit_partial_model(study_id, bundle, shrinkage=.35, noise_scale=None,
                      noise_scales=None, priors=None):
    """Fit per-material regularized joint Gaussians on complete train spectra."""
    rows = in_split(bundle['samples'], 'train')
    bands = bundle['bands']
    width = len(bands)
    grouped = defaultdict(list)
    for row in rows:
        if len(row['values']) != width:
            raise InputError('训练光谱长度与波长网格不一致')
        grouped[row['label']].append(list(row['values']))

    pooled_noise = pooled_noise_scales(grouped, width)
    if noise_scales is None:
        if noise_scale is None:
            resolved_noise = pooled_noise
        else:
            resolved_noise = [max(pooled_noise[i], noise_scale) for i in range(width)]
    else:
        if len(noise_scales) != width:
            raise InputError('噪声尺度数量必须与波段数一致')
        resolved_noise = noise_scales

    labels = sorted(grouped)
    if priors is None:
        resolved_priors = {label: 1.0 / len(labels) for label in labels}
    else:
        missing = [label for label in labels if label not in priors]
        if missing:
            raise InputError(f'先验缺少训练类别：{", ".join(missing)}')
        resolved_priors = {label: priors[label] for label in labels}

    profiles = []
    for label in labels:
        vectors = grouped[label]
        means = column_means(vectors)
        sample_cov = population_covariance(vectors, means)
        covariance = regularize_covariance(sample_cov, shrinkage, resolved_noise)
        profiles.append(dict(label=label, mean=means, covariance=covariance,
                            training_rows=len(vectors)))

    return dict(version=PARTIAL_MODEL_VERSION, study_id=study_id, kind='partial_model',
                shrinkage=shrinkage, noise_scale=noise_scale,
                noise_scales=resolved_noise, priors=resolved_priors,
                bands=list(bands), wavelengths=list(bands), profiles=profiles,
                training_rows=len(rows),
                regularization=dict(method='shrink_joint_covariance_to_noise_diagonal',
                                    formula='C=(1-w)*S+w*diag(noise^2)+ridge',
                                    ridge=1e-12))


def verify_model(model, bundle):
    """Re-fit from the complete train partition and compare sealed parameters.

    Returns max absolute differences so a sealed model can be re-audited.
    """
    refit = fit_partial_model(bundle and model['study_id'], bundle,
                              shrinkage=model['shrinkage'],
                              noise_scale=model.get('noise_scale'),
                              noise_scales=model.get('noise_scales')
                              if model.get('noise_scale') is not None else None,
                              priors=model.get('priors'))
    max_mean = max(abs(a - b) for profile, ref in zip(model['profiles'], refit['profiles'], strict=True)
                   for a, b in zip(profile['mean'], ref['mean'], strict=True))
    max_cov = max(abs(a - b) for profile, ref in zip(model['profiles'], refit['profiles'], strict=True)
                  for row_a, row_b in zip(profile['covariance'], ref['covariance'], strict=True)
                  for a, b in zip(row_a, row_b, strict=True))
    max_noise = max(abs(a - b) for a, b in zip(model['noise_scales'], refit['noise_scales'], strict=True))
    return dict(matches=max(max_mean, max_cov, max_noise) <= 1e-12,
               max_mean_diff=max_mean, max_cov_diff=max_cov, max_noise_diff=max_noise,
               training_rows=refit['training_rows'])
