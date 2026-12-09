"""Public facade for the registered-mask partial-spectrum adjudication feature.

The HTTP boundary lives in :mod:`spectragate.api` / :mod:`spectragate.transport`;
this module re-exports the stable service and numerical entry points so the
capability can also be used directly from Python.
"""
from .partial_case import (REASON_TEXT, adjudicate, decision_for, list_cases,
                           query_specimen)
from .partial_calibration import (calibrate_combo, calibrate_registered,
                                  find_calibration)
from .partial_mask import parse_mask_spec, parse_observation
from .partial_math import (marginal_log_density, posterior_probabilities,
                           ranking)
from .partial_model import fit_partial_model, read_partial_fit, verify_model
from .partial_registry import latest_registry, register_masks, registry_view
from .partial_release import (evaluate as evaluate_partial, gate as partial_gate,
                              receipt as partial_receipt, seal as seal_partial,
                              unified_receipt)

# Semantic aliases.
fit_gaussian_model = fit_partial_model
register_mask_combinations = register_masks
calibrate_mask_combo = calibrate_combo
submit_partial_spectrum = adjudicate
classify_partial = adjudicate
judge_partial = decision_for
get_specimen = query_specimen
query_by_specimen = query_specimen
seal_partial_release = seal_partial

__all__ = [
    'fit_partial_model', 'fit_gaussian_model', 'verify_model', 'read_partial_fit',
    'parse_mask_spec', 'parse_observation',
    'posterior_probabilities', 'marginal_log_density', 'ranking',
    'register_masks', 'register_mask_combinations', 'latest_registry', 'registry_view',
    'calibrate_combo', 'calibrate_mask_combo', 'calibrate_registered', 'find_calibration',
    'adjudicate', 'submit_partial_spectrum', 'classify_partial', 'decision_for',
    'judge_partial', 'query_specimen', 'get_specimen', 'query_by_specimen', 'list_cases',
    'evaluate_partial', 'partial_gate', 'seal_partial', 'seal_partial_release',
    'partial_receipt', 'unified_receipt', 'REASON_TEXT',
]
