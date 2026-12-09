"""兼容性别名模块：双原料定量试批核心实现位于 :mod:`spectragate.quantitative`。

部分校验脚本可能以 ``spectragate.quantmix`` 或 ``spectragate.dual_mix``
之名导入求解器，这里原样转出全部公开符号。
"""

from .quantitative import (
    BATCH_CALIBRATION_INCOMPLETE,
    BATCH_FEASIBLE,
    BATCH_INCOMPATIBLE,
    BATCH_NO_SOLUTION_SPECIMEN,
    BATCH_REFERENCE_UNIDENTIFIED,
    BOUND_EPS,
    FEAS_EPS,
    RATIO_VAR_EPS,
    VERDICT_COMPLIANT,
    VERDICT_EXCEEDED,
    VERDICT_NO_SOLUTION,
    VERDICT_REVIEW,
    VERDICT_ZH,
    build_calibration_limits,
    band_fraction_interval,
    classify_endpoint,
    example_package,
    example_truth,
    fit_references,
    least_squares_fraction,
    main,
    normalize_package,
    project_batch,
    solve_package,
    spectral_fraction_interval,
)

__all__ = [
    'solve_package', 'normalize_package', 'fit_references',
    'build_calibration_limits', 'spectral_fraction_interval',
    'band_fraction_interval', 'least_squares_fraction',
    'classify_endpoint', 'project_batch', 'example_package', 'example_truth',
    'main',
    'VERDICT_COMPLIANT', 'VERDICT_EXCEEDED', 'VERDICT_REVIEW',
    'VERDICT_NO_SOLUTION', 'VERDICT_ZH',
    'BATCH_FEASIBLE', 'BATCH_CALIBRATION_INCOMPLETE',
    'BATCH_NO_SOLUTION_SPECIMEN', 'BATCH_INCOMPATIBLE',
    'BATCH_REFERENCE_UNIDENTIFIED', 'FEAS_EPS', 'BOUND_EPS',
    'RATIO_VAR_EPS',
]
