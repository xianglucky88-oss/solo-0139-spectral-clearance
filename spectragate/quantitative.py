"""双原料定量试批（dual-material quantitative batch）。

业务问题
--------
两种原料混配的试片，现有分类分数只能给出材质类别，无法回答：

1. 限用原料（restricted material）在每片里最多/最少占多少质量比例；
2. 整批读数能否同时符合领料记录给出的整批领料比例范围。

本模块在“训练片已知质量比例、纯料参考片可以缺席”的条件下：

* 用已知比例的训练混配片做联合最小二乘，交付使混合光谱总平方残差
  （total sum of squared residuals）最小的两份纯料参考谱；
* 当训练比例没有变化（设计矩阵秩不足）时，明确声明参考谱不可识别，
  并仍交付一个达到最小残差的规范解（两份参考均取训练均值谱）；
* 以独立校准片在各仪器各波段的最大绝对偏差构造偏差限额
  ``limits[instrument][band]``；缺校准的仪器不得判达标；
* 逐片求光谱+偏差盒约束下限用料占比的可行区间（无解试片）；
* 再以每片质量和整批领料比例范围做联合约束投影，得到同时满足全部
  条件的每片占比端点；区分“单片无解”与“单片可行但整批不相容”；
* 整批无解（含参考不可识别）时，不出具任何单片达标结论。

数值约定
--------
* 仅使用 Python 标准库，浮点为 IEEE-754 double；
* 端点与参考谱的交付精度目标为绝对误差 <= 1e-8（自检脚本用
  ``fractions.Fraction`` 独立复算，断言更严的 1e-10 量级）；
* 试片顺序不影响按编号归集的结果；所有质量以正实数给出，质量单位
  整体缩放（等价质量单位）不改变比例端点。

输入包（canonical schema，version=1）::

    {
      "version": 1,
      "name": "双原料定量试批",
      "bands": [420, 470, ...],          # 2..64 个严格递增波长
      "limited_material": "限用原料",     # 可选
      "other_material": "其他原料",       # 可选
      "specimen_limit": 0.30,             # 可选：单片限额（占比）
      "requisition": {"min_ratio": 0.12, "max_ratio": 0.55},
      # 或 {"min_mass": 100.0, "max_mass": 200.0}（与片质量同单位）
      "training": [
        {"id": "t1", "instrument": "棱镜台",
         "values": [...],                # 与 bands 等长
         "fraction": 0.25}              # 限用料质量占比，或用
         # "masses": {"limited": 1, "other": 3} / "mass_ratio": [1,3]
         # / "ratio": "1:3" / "limited_mass": 1, "other_mass": 3
      ],
      "calibration": [
        {"id": "c1", "instrument": "棱镜台",
         "values": [实测...], "reference": [已知基准...]}
        # 或 {"values":..., "fraction": 0.5}（基准由拟合参考谱生成）
        # 或 {"deviations": [每波段绝对偏差...]}
      ],
      "production": [
        {"id": "p1", "instrument": "棱镜台", "mass": 10.0,
         "limit": 0.30, "values": [...]} # mass/limit 均可取包级默认
      ]
    }

也接受旧光谱包形状：顶层 ``samples`` 按 ``split`` 分为 train /
calibration / trial，比例字段同上，校准片带 ``reference``。
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from .errors import InputError, MissingArtifact
from .sample_set import read_bands

VERSION = 1

#: 端点相交时允许的浮点反转容差（占比单位），远小于 1e-8 合同精度。
FEAS_EPS = 1e-12
#: 边界归类的数值容差。
BOUND_EPS = 1e-12
#: 训练比例离差平方和低于此值视为比例不足以识别两份参考谱。
RATIO_VAR_EPS = 1e-14

VERDICT_COMPLIANT = 'compliant'
VERDICT_EXCEEDED = 'exceeded'
VERDICT_REVIEW = 'review'
VERDICT_NO_SOLUTION = 'no_solution'

VERDICT_ZH = {
    VERDICT_COMPLIANT: '达标',
    VERDICT_EXCEEDED: '超限',
    VERDICT_REVIEW: '待复核',
    VERDICT_NO_SOLUTION: '无解',
}

BATCH_FEASIBLE = 'feasible'
BATCH_CALIBRATION_INCOMPLETE = 'calibration_incomplete'
BATCH_NO_SOLUTION_SPECIMEN = 'no_solution_specimen'
BATCH_INCOMPATIBLE = 'batch_incompatible'
BATCH_REFERENCE_UNIDENTIFIED = 'reference_unidentified'

_REQUIRED_VECTOR_RANGE = (-1e12, 1e12)


# ---------------------------------------------------------------------------
# 基础解析工具
# ---------------------------------------------------------------------------

def _number(value, field, low=None, high=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputError(f'{field} 必须是数值')
    result = float(value)
    if not math.isfinite(result):
        raise InputError(f'{field} 必须是有限数值')
    if low is not None and result < low:
        raise InputError(f'{field} 必须不小于 {low}')
    if high is not None and result > high:
        raise InputError(f'{field} 必须不大于 {high}')
    return result


def _fraction(value, field):
    return _number(value, field, 0.0, 1.0)


def _positive(value, field):
    result = _number(value, field, 0.0, 1e300)
    if result <= 0.0:
        raise InputError(f'{field} 必须为正数')
    return result


def _vector(value, bands, field):
    if type(value) is not list or len(value) != bands:
        raise InputError(f'{field} 必须是长度 {bands} 的数值数组')
    return [_number(item, f'{field} 第 {k + 1} 波段', *_REQUIRED_VECTOR_RANGE)
            for k, item in enumerate(value)]


def _nonempty_str(value, field, limit=80):
    if type(value) is not str or not value.strip() or len(value) > limit:
        raise InputError(f'{field} 必须为 1 至 {limit} 字符的非空字符串')
    return value


def _parse_ratio_text(text_value, field):
    cleaned = str(text_value).strip().replace('：', ':').replace('／', '/')
    for separator in (':', '/'):
        if separator in cleaned:
            left, right = cleaned.split(separator, 1)
            try:
                ml = float(left.strip())
                mo = float(right.strip())
            except ValueError as exc:
                raise InputError(f'{field} 的质量比例必须是数值比，如 1:3') from exc
            if not (math.isfinite(ml) and math.isfinite(mo)) or ml < 0 or mo < 0 or ml + mo <= 0:
                raise InputError(f'{field} 的质量比例必须非负且总和为正')
            return ml / (ml + mo)
    percent = cleaned[:-1] + 'e-2' if cleaned.endswith('%') else cleaned
    try:
        return _fraction(float(percent), field)
    except (InputError, ValueError) as exc:
        raise InputError(f'{field} 无法解析为质量比例：{text_value!r}') from exc


def _mass_pair(value, field):
    """把多种“两原料质量/质量比”写法归一成 (限用料质量, 其他料质量)。"""
    if isinstance(value, str):
        return _parse_ratio_text(value, field), None  # 文本比例直接是分数
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        raise InputError(f'{field} 单个数值不能表示两种原料的质量比')
    if isinstance(value, (list, tuple)):
        if len(value) != 2:
            raise InputError(f'{field} 必须是 [限用料质量, 其他料质量] 两项')
        ml = _number(value[0], f'{field}.限用料', 0.0)
        mo = _number(value[1], f'{field}.其他料', 0.0)
        return ml, mo
    if isinstance(value, dict):
        keys_limited = ('limited', 'restricted', 'a', 'limited_mass', 'mass_limited',
                        '限用原料', '限用料', '受限原料')
        keys_other = ('other', 'ordinary', 'b', 'other_mass', 'mass_other',
                      '其他原料', '其他料', '主料')
        ml = next((value[k] for k in keys_limited if k in value), None)
        mo = next((value[k] for k in keys_other if k in value), None)
        if ml is None or mo is None:
            raise InputError(f'{field} 对象需要同时给出限用料与其他料质量')
        ml = _number(ml, f'{field}.限用料', 0.0)
        mo = _number(mo, f'{field}.其他料', 0.0)
        return ml, mo
    raise InputError(f'{field} 的质量比例写法不受支持')


def _extract_fraction(record, where):
    """从一条训练/校准记录中提取限用料质量占比 f ∈ [0,1]。"""
    scalar_keys = ('fraction', 'mass_fraction', 'restricted_fraction',
                   'limited_fraction', 'limited_share', 'restricted_share',
                   'share', 'proportion', 'ratio_fraction', 'f')
    for key in scalar_keys:
        if key in record and record[key] is not None:
            return _fraction(record[key], f'{where}.{key}')

    pair_keys = ('masses', 'mass_ratio', 'amounts', 'mass_pair', 'ratio_pair', 'mass')
    for key in pair_keys:
        if key in record and record[key] is not None:
            parsed = _mass_pair(record[key], f'{where}.{key}')
            if parsed[1] is None:  # 文本 "1:3" 已直接归一为分数
                return parsed[0]
            ml, mo = parsed
            total = ml + mo
            if total <= 0:
                raise InputError(f'{where}.{key} 的两种原料质量之和必须为正')
            return ml / total

    for ratio_key in ('ratio', '质量比例', '配比', '比例'):
        if ratio_key in record and record[ratio_key] is not None:
            ratio = record[ratio_key]
            if isinstance(ratio, str):
                return _parse_ratio_text(ratio, f'{where}.{ratio_key}')
            if isinstance(ratio, (list, tuple, dict)):
                ml, mo = _mass_pair(ratio, f'{where}.{ratio_key}')
                total = ml + mo
                if total <= 0:
                    raise InputError(f'{where}.{ratio_key} 的质量之和必须为正')
                return ml / total
            return _fraction(ratio, f'{where}.{ratio_key}')

    if 'limited_mass' in record or 'other_mass' in record:
        ml = _number(record.get('limited_mass', 0.0), f'{where}.limited_mass', 0.0)
        mo = _number(record.get('other_mass', 0.0), f'{where}.other_mass', 0.0)
        total = ml + mo
        if total <= 0:
            raise InputError(f'{where} 的 limited_mass/other_mass 之和必须为正')
        return ml / total

    raise InputError(f'{where} 缺少已知质量比例（需要 fraction，或两原料质量/质量比）')


def _extract_mass(record, where):
    for key in ('mass', 'weight', 'tablet_mass', 'sample_mass', 'mass_value', '质量'):
        if key in record and record[key] is not None:
            return _number(record[key], f'{where}.{key}', 1e-300, 1e300)
    return 1.0


def _extract_limit(record, global_limit, where):
    for key in ('limit', 'specimen_limit', 'single_limit', 'max_fraction',
                'compliance_limit', 'allowed_fraction', 'max_restricted_fraction',
                'upper_fraction', '单片限额', '限额'):
        if key in record and record[key] is not None:
            return _fraction(record[key], f'{where}.{key}')
    return global_limit


# ---------------------------------------------------------------------------
# 数据包归一化
# ---------------------------------------------------------------------------

def _row_id(row, index, prefix):
    for key in ('id', 'sample_id', 'specimen_id', '编号', '样本编号'):
        if key in row and row[key] is not None and str(row[key]).strip():
            return str(row[key])
    return f'{prefix}-{index:03d}'


def _row_instrument(row, where):
    for key in ('instrument', 'device', 'station', 'instrument_id', '仪器', '工位', '设备'):
        if key in row and row[key] is not None:
            return _nonempty_str(row[key], f'{where}.{key}')
    raise InputError(f'{where} 缺少 instrument（仪器/工位）')


def _row_values(row, band_count, where):
    for key in ('values', 'spectrum', 'reflectance', 'reflection', '光谱', '反射值', '反射光谱'):
        if key in row and row[key] is not None:
            return _vector(row[key], band_count, f'{where}.{key}')
    raise InputError(f'{where} 缺少与波长网格等长的光谱 values')


def _sections(data):
    train_keys = ('training', 'train', 'training_samples', '训练片', '训练')
    cal_keys = ('calibration', 'calibrations', 'calibration_samples', '校准片', '校准')
    prod_keys = ('production', 'production_samples', 'trial', 'production_rows', '生产片', '试批', '生产')
    if any(key in data for key in train_keys + cal_keys + prod_keys):
        def first(keys, default=()):
            for key in keys:
                if key in data and data[key] is not None:
                    return data[key]
            return list(default)
        training = first(train_keys)
        calibration = first(cal_keys)
        production = first(prod_keys)
        if type(training) is not list or type(calibration) is not list or type(production) is not list:
            raise InputError('training/calibration/production 必须是数组')
        return training, calibration, production
    samples = data.get('samples')
    if type(samples) is not list:
        raise InputError('定量试批包需要 training/calibration/production，或含 split 的 samples')
    training = [row for row in samples if isinstance(row, dict) and row.get('split') == 'train']
    calibration = [row for row in samples if isinstance(row, dict) and row.get('split') == 'calibration']
    production = [row for row in samples if isinstance(row, dict) and row.get('split') == 'trial']
    return training, calibration, production


def _read_bands_alias(data):
    for key in ('bands', 'wavelengths', 'wavelength', 'band_wavelengths', 'wavelength_grid', '波段', '波长'):
        if key in data and data[key] is not None:
            return read_bands(data[key])
    return read_bands(None)


def _pick_key(raw, keys, field):
    for key in keys:
        if key in raw and raw[key] is not None:
            return key
    raise InputError(f'{field} 缺少上下界字段（支持 {"/".join(keys)}）')


def _normalize_requisition(data):
    raw = data.get('requisition')
    if raw is None:
        for key in ('batch_ratio_range', 'requisition_range', 'ratio_range', '领料比例范围'):
            if key in data:
                raw = data[key]
                break
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        if len(raw) != 2:
            raise InputError('领料比例范围必须是 [下限, 上限] 两项')
        lo = _fraction(raw[0], '领料比例下限')
        hi = _fraction(raw[1], '领料比例上限')
        if lo > hi:
            raise InputError('领料比例范围下限不得大于上限')
        return {'mode': 'ratio', 'min_ratio': lo, 'max_ratio': hi}
    if not isinstance(raw, dict):
        raise InputError('requisition 必须是对象或 [下限, 上限] 数组')

    ratio_pair = raw.get('ratio_range', raw.get('range'))
    if isinstance(ratio_pair, (list, tuple)) and len(ratio_pair) == 2:
        lo = _fraction(ratio_pair[0], '领料比例下限')
        hi = _fraction(ratio_pair[1], '领料比例上限')
        if lo > hi:
            raise InputError('领料比例范围下限不得大于上限')
        return {'mode': 'ratio', 'min_ratio': lo, 'max_ratio': hi}

    if any(key in raw for key in ('min_ratio', 'ratio_min', 'lower_ratio', 'min', 'lo', 'lower')):
        lo_key = _pick_key(raw, ('min_ratio', 'ratio_min', 'lower_ratio', 'min', 'lo', 'lower'), '领料比例下限')
        hi_key = _pick_key(raw, ('max_ratio', 'ratio_max', 'upper_ratio', 'max', 'hi', 'upper'), '领料比例上限')
        lo = _fraction(raw[lo_key], f'领料范围.{lo_key}')
        hi = _fraction(raw[hi_key], f'领料范围.{hi_key}')
        if lo > hi:
            raise InputError('领料比例范围下限不得大于上限')
        return {'mode': 'ratio', 'min_ratio': lo, 'max_ratio': hi}

    mass_pair = raw.get('mass_range', raw.get('restricted_mass_range'))
    if isinstance(mass_pair, (list, tuple)) and len(mass_pair) == 2:
        lo = _number(mass_pair[0], '领料限用料质量下限', 0.0)
        hi = _number(mass_pair[1], '领料限用料质量上限', 0.0)
        if lo > hi:
            raise InputError('领料质量范围下限不得大于上限')
        return {'mode': 'mass', 'min_mass': lo, 'max_mass': hi}

    if any(key in raw for key in ('min_mass', 'restricted_min_mass', 'mass_min')):
        lo_key = _pick_key(raw, ('min_mass', 'restricted_min_mass', 'mass_min'), '领料质量下限')
        hi_key = _pick_key(raw, ('max_mass', 'restricted_max_mass', 'mass_max'), '领料质量上限')
        lo = _number(raw[lo_key], f'领料质量.{lo_key}', 0.0)
        hi = _number(raw[hi_key], f'领料质量.{hi_key}', 0.0)
        if lo > hi:
            raise InputError('领料质量范围下限不得大于上限')
        return {'mode': 'mass', 'min_mass': lo, 'max_mass': hi}

    raise InputError('领料记录需要比例范围（min_ratio/max_ratio）或质量范围（min_mass/max_mass）')


def normalize_package(data):
    if type(data) is not dict:
        raise InputError('定量试批包必须是 JSON 对象')
    bands = _read_bands_alias(data)
    band_count = len(bands)

    name = data.get('name', '双原料定量试批')
    if type(name) is not str or not name.strip() or len(name) > 120:
        raise InputError('name 必须为 1 至 120 字符的非空字符串')
    limited_name = data.get('limited_material', data.get('restricted_material', '限用原料'))
    other_name = data.get('other_material', data.get('ordinary_material', '其他原料'))
    limited_name = _nonempty_str(limited_name, '限用原料名称', 60)
    other_name = _nonempty_str(other_name, '其他原料名称', 60)

    global_limit = None
    for key in ('specimen_limit', 'single_specimen_limit', 'max_restricted_fraction',
                'compliance_limit', '单片限额'):
        if key in data and data[key] is not None:
            global_limit = _fraction(data[key], f'包级单片限额.{key}')
            break

    requisition = _normalize_requisition(data)
    train_rows_raw, cal_rows_raw, prod_rows_raw = _sections(data)

    if not train_rows_raw:
        raise InputError('训练分区需要至少一片已知质量比例的混配训练片')
    if type(prod_rows_raw) is not list or not prod_rows_raw:
        raise InputError('生产试批需要至少一片生产试片')

    training = []
    for index, row in enumerate(train_rows_raw, 1):
        if type(row) is not dict:
            raise InputError(f'第 {index} 条训练片必须是对象')
        row_id = _row_id(row, index, 'train')
        where = f'训练片 {row_id}'
        values = _row_values(row, band_count, where)
        fraction = _extract_fraction(row, where)
        instrument = ''
        for key in ('instrument', 'device', 'station', '仪器', '工位'):
            if key in row and row[key] is not None:
                instrument = str(row[key])
                break
        training.append({'id': row_id, 'instrument': instrument,
                         'values': values, 'fraction': fraction})

    calibration = []
    for index, row in enumerate(cal_rows_raw, 1):
        if type(row) is not dict:
            raise InputError(f'第 {index} 条校准片必须是对象')
        row_id = _row_id(row, index, 'cal')
        where = f'校准片 {row_id}'
        instrument = _row_instrument(row, where)
        values = _row_values(row, band_count, where)
        record = {'id': row_id,
                  'instrument': instrument, 'values': values,
                  'reference': None, 'fraction': None, 'deviations': None}
        for key in ('reference', 'expected', 'truth_values', 'standard', 'reference_values', '基准光谱'):
            if key in row and row[key] is not None:
                record['reference'] = _vector(row[key], band_count, f'{where}.{key}')
                break
        for key in ('deviations', 'abs_deviations', 'absolute_deviations', '偏差'):
            if key in row and row[key] is not None:
                deviations = _vector(row[key], band_count, f'{where}.{key}')
                if any(d < 0 for d in deviations):
                    raise InputError(f'{where}.{key} 必须为非负绝对偏差')
                record['deviations'] = deviations
                break
        if record['reference'] is None and record['deviations'] is None:
            # 校准片若带已知比例，则偏差在参考谱拟合后按模型期望谱计算。
            ratio_keys = ('fraction', 'mass_fraction', 'ratio', 'masses', 'mass_ratio')
            if any(key in row for key in ratio_keys):
                record['fraction'] = _extract_fraction(row, where)
        calibration.append(record)

    production = []
    seen_ids = set()
    for index, row in enumerate(prod_rows_raw, 1):
        if type(row) is not dict:
            raise InputError(f'第 {index} 条生产片必须是对象')
        specimen_id = _row_id(row, index, 'production')
        if not specimen_id.strip() or specimen_id in seen_ids:
            raise InputError(f'生产片编号为空或重复：{specimen_id}')
        seen_ids.add(specimen_id)
        where = f'生产片 {specimen_id}'
        instrument = _row_instrument(row, where)
        values = _row_values(row, band_count, where)
        mass = _extract_mass(row, where)
        limit = _extract_limit(row, global_limit, where)
        production.append({'id': specimen_id, 'instrument': instrument, 'mass': mass,
                           'limit': limit, 'values': values})

    return {'version': VERSION, 'name': name, 'bands': bands,
            'limited_material': limited_name, 'other_material': other_name,
            'specimen_limit': global_limit, 'requisition': requisition,
            'training': training, 'calibration': calibration, 'production': production}


# ---------------------------------------------------------------------------
# 1) 参考谱最小二乘拟合
# ---------------------------------------------------------------------------

def fit_references(training):
    """对每个波段独立做 ``x = b + f*(a-b)`` 的居中最小二乘。

    返回两份纯料参考谱及可识别性、残差证据。训练比例全部相同时斜率
    ``a-b`` 不可识别，规范解取 ``a = b = 训练均值谱``（仍是最小 SSE 解）。
    """
    count = len(training)
    band_count = len(training[0]['values'])
    fractions = [row['fraction'] for row in training]
    mean_fraction = math.fsum(fractions) / count
    ratio_spread = math.fsum((f - mean_fraction) ** 2 for f in fractions)
    identifiable = ratio_spread > RATIO_VAR_EPS

    mean_spectrum = [math.fsum(row['values'][k] for row in training) / count
                     for k in range(band_count)]

    limited = list(mean_spectrum)   # a：限用原料
    other = list(mean_spectrum)     # b：其他原料
    slope = [0.0] * band_count

    if identifiable:
        for k in range(band_count):
            covariance = math.fsum(
                (fractions[i] - mean_fraction) * (training[i]['values'][k] - mean_spectrum[k])
                for i in range(count))
            delta = covariance / ratio_spread
            slope[k] = delta
            other[k] = mean_spectrum[k] - mean_fraction * delta   # b = x̄ - f̄·Δ
            limited[k] = other[k] + delta                         # a = b + Δ

    band_sse = []
    row_sse = []
    for row in training:
        f = row['fraction']
        row_error = math.fsum(
            (row['values'][k] - (f * limited[k] + (1.0 - f) * other[k])) ** 2
            for k in range(band_count))
        row_sse.append(row_error)
    for k in range(band_count):
        band_error = math.fsum(
            (training[i]['values'][k] -
             (fractions[i] * limited[k] + (1.0 - fractions[i]) * other[k])) ** 2
            for i in range(count))
        band_sse.append(band_error)
    total_sse = math.fsum(band_sse)

    if ratio_spread == 0.0:
        identifiability = 'ratio_constant'
        reason = ('全部训练片的已知质量比例相同，设计矩阵两列线性相关，'
                  '只能识别该比例下的混合谱，无法区分两份纯料参考谱')
    elif not identifiable:
        identifiability = 'ratio_variation_insufficient'
        reason = ('训练片质量比例的变化量过小，参考谱在数值上不可稳定识别，'
                  '需要补充比例不同的训练混配片或纯料参考片')
    else:
        identifiability = 'identified'
        reason = '训练比例存在足够变化，两份纯料参考谱可由最小二乘唯一确定'

    return {'identifiable': identifiable, 'identifiability': identifiability,
            'reason': reason, 'training_rows': count,
            'mean_ratio': mean_fraction, 'ratio_spread': ratio_spread,
            'distinct_ratios': len(set(fractions)),
            'references': {'limited': limited, 'other': other},
            'reference_spectra': [
                {'material': 'limited', 'name': '限用原料参考谱', 'values': limited},
                {'material': 'other', 'name': '其他原料参考谱', 'values': other}],
            'total_squared_residual': total_sse,
            'band_squared_residuals': band_sse,
            'row_squared_residuals': row_sse}


# ---------------------------------------------------------------------------
# 2) 独立校准片 -> 分仪器分波段偏差限额
# ---------------------------------------------------------------------------

def build_calibration_limits(calibration, fit):
    """``limits[instrument][k] = 该仪器全部独立校准片第 k 波段最大绝对偏差``。"""
    limits = {}
    counts = {}
    for row in calibration:
        instrument = row['instrument']
        values = row['values']
        if row['deviations'] is not None:
            deviations = row['deviations']
        elif row['reference'] is not None:
            reference = row['reference']
            deviations = [abs(values[k] - reference[k]) for k in range(len(values))]
        elif row['fraction'] is not None:
            if not fit['identifiable']:
                raise InputError(
                    f"校准片 {row['id']} 按已知比例折算期望谱，但训练比例不足以识别参考谱；"
                    '请为校准片提供独立基准光谱或直接给出偏差')
            f = row['fraction']
            a = fit['references']['limited']
            b = fit['references']['other']
            deviations = [abs(values[k] - (f * a[k] + (1.0 - f) * b[k]))
                          for k in range(len(values))]
        else:  # 归一化阶段已尽量补齐，这里是防御性分支
            raise InputError(f"校准片 {row['id']} 缺少偏差基准")

        slot = limits.setdefault(instrument, [0.0] * len(values))
        for k, deviation in enumerate(deviations):
            if deviation > slot[k]:
                slot[k] = deviation
        counts[instrument] = counts.get(instrument, 0) + 1
    return limits, counts


# ---------------------------------------------------------------------------
# 3) 单片光谱可行占比区间
# ---------------------------------------------------------------------------

def band_fraction_interval(y, a_k, b_k, limit_k):
    """单个波段给出的 f 闭区间；返回 None 表示该波段约束无解。

    模型 ``y ≈ f*a + (1-f)*b = b + f*(a-b)``，
    偏差盒 ``|y - model(f)| <= limit_k``。
    """
    delta = a_k - b_k
    lower_target = y - limit_k - b_k   # y - d - b
    upper_target = y + limit_k - b_k   # y + d - b
    if delta == 0.0:
        if lower_target <= 0.0 <= upper_target:
            return (0.0, 1.0)  # 该波段对任意 f 都成立，不收紧区间
        return None
    if delta > 0.0:
        return (lower_target / delta, upper_target / delta)
    return (upper_target / delta, lower_target / delta)


def spectral_fraction_interval(values, limited_ref, other_ref, limits):
    """逐波段求交并与物理区间 [0,1] 相交；空集返回 None。"""
    low, high = 0.0, 1.0
    for k, y in enumerate(values):
        band = band_fraction_interval(y, limited_ref[k], other_ref[k], limits[k])
        if band is None:
            return None
        band_low, band_high = band
        if band_low > low:
            low = band_low
        if band_high < high:
            high = band_high
    if low > high + FEAS_EPS:
        return None
    if low > high:  # 仅浮点舍入造成的微小反转，收缩为中点单点
        middle = (low + high) * 0.5
        low = high = middle
    return (low, high)


def least_squares_fraction(values, limited_ref, other_ref):
    """忽略偏差盒时的单片最小二乘占比（诊断用），返回原始估计与截断值。"""
    numerator = math.fsum((limited_ref[k] - other_ref[k]) *
                          (values[k] - other_ref[k]) for k in range(len(values)))
    denominator = math.fsum((limited_ref[k] - other_ref[k]) ** 2
                            for k in range(len(values)))
    if denominator == 0.0:
        return None, None
    raw = numerator / denominator
    clipped = min(1.0, max(0.0, raw))
    return raw, clipped


def classify_endpoint(low, high, limit):
    """按合同规则归类：上界<=限额达标；下界>限额超限；其余待复核。"""
    if limit is None:
        return VERDICT_REVIEW, ['missing_specimen_limit']
    eps = BOUND_EPS * max(1.0, abs(limit), abs(low), abs(high))
    if high <= limit + eps:
        return VERDICT_COMPLIANT, []
    if low > limit + eps:
        return VERDICT_EXCEEDED, []
    return VERDICT_REVIEW, ['fraction_interval_straddles_single_limit']


# ---------------------------------------------------------------------------
# 4) 整批领料比例联合约束与端点投影
# ---------------------------------------------------------------------------

def _requisition_slab(requisition, total_mass):
    """把领料范围归一成加权和 S = Σ mass_i * f_i 的 [C_lo, C_hi]。"""
    if requisition is None:
        return 0.0, total_mass, 'ratio', 0.0, 1.0
    if requisition['mode'] == 'ratio':
        q_lo = requisition['min_ratio']
        q_hi = requisition['max_ratio']
        return q_lo * total_mass, q_hi * total_mass, 'ratio', q_lo, q_hi
    return (requisition['min_mass'], requisition['max_mass'], 'mass',
            requisition['min_mass'] / total_mass if total_mass > 0 else None,
            requisition['max_mass'] / total_mass if total_mass > 0 else None)


def project_batch(specimens, intervals, requisition):
    """计算盒 ∩ 领料板的联合可行性，并把每个坐标投影到其可达端点。

    ``intervals``: {id: (lo, hi)}，对缺校准等未知片传物理区间 (0,1)；
    调用方保证不存在无解片（无解片应先判整批无解）。

    返回 ``(joint_feasible, aggregate, projections, slab_info)``。
    """
    total_mass = math.fsum(s['mass'] for s in specimens)
    lower_sum = math.fsum(s['mass'] * intervals[s['id']][0] for s in specimens)
    upper_sum = math.fsum(s['mass'] * intervals[s['id']][1] for s in specimens)
    slack_sum = upper_sum - lower_sum

    c_lo, c_hi, mode, q_lo_ratio, q_hi_ratio = _requisition_slab(requisition, total_mass)

    overlap_low = max(lower_sum, c_lo)
    overlap_high = min(upper_sum, c_hi)
    feasible = overlap_low <= overlap_high + FEAS_EPS * max(1.0, abs(upper_sum), abs(c_hi))

    aggregate = ([lower_sum / total_mass, upper_sum / total_mass]
                 if total_mass > 0 else [0.0, 0.0])
    slab = {'mode': mode, 'weighted_lower': c_lo, 'weighted_upper': c_hi,
            'ratio_lower': q_lo_ratio, 'ratio_upper': q_hi_ratio,
            'aggregate_interval': aggregate,
            'overlap_interval': ([overlap_low / total_mass, overlap_high / total_mass]
                                 if total_mass > 0 and feasible else None)}

    projections = {}
    if feasible and total_mass > 0:
        upward_required = max(0.0, c_lo - lower_sum)      # 从全取下界起需补足的加权和
        downward_required = max(0.0, upper_sum - c_hi)    # 从全取上界起需压低的加权和
        for specimen in specimens:
            sid = specimen['id']
            mass = specimen['mass']
            lo, hi = intervals[sid]
            own_slack_weighted = mass * (hi - lo)
            others_slack = slack_sum - own_slack_weighted
            shift_up = max(0.0, upward_required - others_slack) / mass
            shift_down = max(0.0, downward_required - others_slack) / mass
            batch_low = lo + shift_up
            batch_high = hi - shift_down
            # 浮点保护：投影端点不得越出原区间或 [0,1]
            batch_low = min(max(batch_low, lo), hi)
            batch_high = min(max(batch_high, lo), hi)
            if batch_low > batch_high:
                middle = (batch_low + batch_high) * 0.5
                batch_low = batch_high = middle
            projections[sid] = (batch_low, batch_high)
    return feasible, aggregate, projections, slab


# ---------------------------------------------------------------------------
# 5) 主入口
# ---------------------------------------------------------------------------

def solve_package(data):
    """求解一个双原料定量试批包，返回完整判定报告（JSON 可序列化）。"""
    package = normalize_package(data)
    bands = package['bands']
    band_count = len(bands)

    fit = fit_references(package['training'])
    limits, cal_counts = build_calibration_limits(package['calibration'], fit)
    prod_rows = package['production']

    calibration_instruments = {}
    for instrument in sorted(limits):
        calibration_instruments[instrument] = {
            'records': cal_counts[instrument], 'bands': band_count,
            'complete': True, 'limits': list(limits[instrument])}
    production_instruments = sorted({row['instrument'] for row in prod_rows})
    missing_instruments = [inst for inst in production_instruments if inst not in limits]
    calibration_complete = not missing_instruments

    a_ref = fit['references']['limited']
    b_ref = fit['references']['other']

    specimens = []
    spectral_intervals = {}   # 可用于批投影的有效区间
    no_solution_ids = []
    uncalibrated_ids = []

    for row in prod_rows:
        sid = row['id']
        instrument = row['instrument']
        cal_limit = limits.get(instrument)
        cal_ok = cal_limit is not None
        item = {
            'id': sid, 'instrument': instrument, 'mass': row['mass'],
            'limit': row['limit'],
            'calibration_complete': cal_ok,
            'calibration_limits': list(cal_limit) if cal_ok else None,
            'point_fraction_raw': None, 'point_fraction': None,
            'spectral_interval': None, 'feasible': None,
            'infeasible_reason': None,
            'spectral_min_fraction': None, 'spectral_max_fraction': None,
            'batch_min_fraction': None, 'batch_max_fraction': None,
            'min_fraction': None, 'max_fraction': None,
            'endpoint_scope': None,
            'solo_verdict': None, 'solo_verdict_zh': None,
            'verdict': VERDICT_REVIEW, 'verdict_zh': VERDICT_ZH[VERDICT_REVIEW],
            'reasons': [],
        }

        if fit['identifiable'] and cal_ok:
            raw_point, clipped_point = least_squares_fraction(row['values'], a_ref, b_ref)
            item['point_fraction_raw'] = raw_point
            item['point_fraction'] = clipped_point
            interval = spectral_fraction_interval(row['values'], a_ref, b_ref, cal_limit)
            if interval is None:
                item['feasible'] = False
                item['infeasible_reason'] = 'spectrum_outside_instrument_deviation_limits'
                item['reasons'].append('spectrum_no_feasible_fraction')
                no_solution_ids.append(sid)
                # 无解片不参与联合投影（它使整批必然无解）
            else:
                item['feasible'] = True
                item['spectral_interval'] = [interval[0], interval[1]]
                item['spectral_min_fraction'] = interval[0]
                item['spectral_max_fraction'] = interval[1]
                spectral_intervals[sid] = interval
        elif not fit['identifiable']:
            item['reasons'].append('reference_not_identifiable')
        else:
            item['reasons'].append('missing_calibration_for_instrument')
            uncalibrated_ids.append(sid)

        specimens.append(item)

    # 联合批分析：缺校准/参考不可识别的片在投影中只受物理区间 [0,1] 约束。
    joint_feasible = False
    projections = {}
    slab_info = None
    aggregate_interval = None
    if fit['identifiable'] and not no_solution_ids:
        effective_intervals = dict(spectral_intervals)
        for item in specimens:
            sid = item['id']
            if sid not in effective_intervals:
                effective_intervals[sid] = (0.0, 1.0)
        joint_feasible, aggregate_interval, projections, slab_info = project_batch(
            prod_rows, effective_intervals, package['requisition'])

    # 整批状态优先级：参考不可识别 > 无解试片 > 整批不相容 > 缺校准 > 相容
    if not fit['identifiable']:
        batch_status = BATCH_REFERENCE_UNIDENTIFIED
        batch_message = '训练比例不足以识别两份纯料参考谱，不能出具定量占比结论'
    elif no_solution_ids:
        batch_status = BATCH_NO_SOLUTION_SPECIMEN
        batch_message = f'存在 {len(no_solution_ids)} 片光谱在仪器偏差限额内无解：{no_solution_ids}'
    elif not joint_feasible:
        batch_status = BATCH_INCOMPATIBLE
        batch_message = '各片光谱单独可行，但任意占比组合都无法同时满足整批领料比例范围'
    elif missing_instruments:
        batch_status = BATCH_CALIBRATION_INCOMPLETE
        batch_message = f'以下生产仪器缺少独立校准片：{missing_instruments}；相关试片不得判达标'
    else:
        batch_status = BATCH_FEASIBLE
        batch_message = '光谱、仪器偏差、单片限额与整批领料比例范围可同时满足'

    batch_no_solution = (batch_status in (BATCH_NO_SOLUTION_SPECIMEN,
                                          BATCH_INCOMPATIBLE,
                                          BATCH_REFERENCE_UNIDENTIFIED))

    # 逐片权威结论（应用整批治理：整批无解时不得出具单片达标结论）
    verdict_counts = {VERDICT_COMPLIANT: 0, VERDICT_EXCEEDED: 0,
                      VERDICT_REVIEW: 0, VERDICT_NO_SOLUTION: 0}
    for item, row in zip(specimens, prod_rows, strict=True):
        sid = item['id']
        if not fit['identifiable']:
            item['verdict'] = VERDICT_REVIEW
            item['verdict_zh'] = VERDICT_ZH[VERDICT_REVIEW]
            verdict_counts[VERDICT_REVIEW] += 1
            continue

        if sid in no_solution_ids:
            item['verdict'] = VERDICT_NO_SOLUTION
            item['verdict_zh'] = VERDICT_ZH[VERDICT_NO_SOLUTION]
            verdict_counts[VERDICT_NO_SOLUTION] += 1
            continue

        if not item['calibration_complete']:
            item['verdict'] = VERDICT_REVIEW
            item['verdict_zh'] = VERDICT_ZH[VERDICT_REVIEW]
            item['reasons'] = ['missing_calibration_for_instrument']
            verdict_counts[VERDICT_REVIEW] += 1
            continue

        solo_lo = item['spectral_min_fraction']
        solo_hi = item['spectral_max_fraction']
        solo_verdict, solo_codes = classify_endpoint(solo_lo, solo_hi, row['limit'])
        item['solo_verdict'] = solo_verdict
        item['solo_verdict_zh'] = VERDICT_ZH[solo_verdict]
        item['solo_reasons'] = solo_codes

        if joint_feasible and sid in projections:
            batch_lo, batch_hi = projections[sid]
            item['batch_min_fraction'] = batch_lo
            item['batch_max_fraction'] = batch_hi
            item['min_fraction'] = batch_lo
            item['max_fraction'] = batch_hi
            item['endpoint_scope'] = 'batch_conditioned'
            verdict, codes = classify_endpoint(batch_lo, batch_hi, row['limit'])
        else:
            item['min_fraction'] = solo_lo
            item['max_fraction'] = solo_hi
            item['endpoint_scope'] = 'spectral_only'
            verdict = solo_verdict
            codes = solo_codes

        if batch_no_solution:
            # 整批无解/不相容：保留单片自身归类，但权威结论一律待复核，
            # 绝不允许出具单片“达标”。
            item['verdict'] = VERDICT_REVIEW
            item['verdict_zh'] = VERDICT_ZH[VERDICT_REVIEW]
            item['reasons'] = ['batch_joint_constraint_not_feasible_withholds_compliance',
                               *solo_codes]
        else:
            item['verdict'] = verdict
            item['verdict_zh'] = VERDICT_ZH[verdict]
            item['reasons'] = codes
        verdict_counts[item['verdict']] += 1

    by_id = {item['id']: {
        'id': item['id'], 'instrument': item['instrument'], 'mass': item['mass'],
        'limit': item['limit'], 'calibration_complete': item['calibration_complete'],
        'feasible': item['feasible'],
        'min_fraction': item['min_fraction'], 'max_fraction': item['max_fraction'],
        'spectral_min_fraction': item['spectral_min_fraction'],
        'spectral_max_fraction': item['spectral_max_fraction'],
        'batch_min_fraction': item['batch_min_fraction'],
        'batch_max_fraction': item['batch_max_fraction'],
        'endpoint_scope': item['endpoint_scope'],
        'point_fraction': item['point_fraction'],
        'verdict': item['verdict'], 'verdict_zh': item['verdict_zh'],
        'solo_verdict': item['solo_verdict'],
        'reasons': item['reasons']} for item in specimens}
    verdicts = {sid: by_id[sid]['verdict'] for sid in by_id}

    block_reasons = []
    if not fit['identifiable']:
        block_reasons.append('reference_not_identifiable')
    if no_solution_ids:
        block_reasons.append('specimen_no_solution')
    if fit['identifiable'] and not no_solution_ids and not joint_feasible:
        block_reasons.append('batch_requisition_incompatible')
    if missing_instruments:
        block_reasons.append('missing_calibration:' + ','.join(missing_instruments))
    if any(row['limit'] is None for row in prod_rows):
        block_reasons.append('missing_specimen_limit')

    certifiable = (fit['identifiable'] and not no_solution_ids and joint_feasible
                   and calibration_complete
                   and all(row['limit'] is not None for row in prod_rows))

    report = {
        'version': VERSION,
        'kind': 'dual_material_quantitative_report',
        'name': package['name'],
        'bands': bands,
        'materials': {'limited': package['limited_material'],
                      'other': package['other_material']},
        'contract': {'endpoint_absolute_tolerance': 1e-8,
                     'order_invariant_by_id': True,
                     'mass_unit_invariant_for_ratio_requisition': True},
        'reference_fit': fit,
        'calibration': {'limits': calibration_instruments,
                        'production_instruments': production_instruments,
                        'missing_instruments': missing_instruments,
                        'complete': calibration_complete,
                        'rule': '各仪器各波段偏差限额=独立校准片最大绝对偏差；缺校准不得判达标'},
        'requisition': package['requisition'],
        'batch_analysis': {
            'status': batch_status, 'status_zh': {
                BATCH_FEASIBLE: '整批相容',
                BATCH_CALIBRATION_INCOMPLETE: '校准不完整',
                BATCH_NO_SOLUTION_SPECIMEN: '存在无解试片',
                BATCH_INCOMPATIBLE: '单片可行但整批不相容',
                BATCH_REFERENCE_UNIDENTIFIED: '参考谱不可识别'}[batch_status],
            'message': batch_message,
            'joint_feasible': bool(joint_feasible),
            'has_no_solution_specimen': bool(no_solution_ids),
            'no_solution_ids': no_solution_ids,
            'aggregate_interval': aggregate_interval,
            'slab': slab_info,
            'counts': verdict_counts,
            'specimen_count': len(specimens),
        },
        'specimens': specimens,
        'results_by_id': by_id,
        'verdicts': verdicts,
        'certification': {
            'certifiable': certifiable,
            'may_issue_compliance': certifiable,
            'block_reasons': block_reasons,
            'rule': '整批无解或参考谱不可识别时不得出具单片达标结论；缺校准仪器的试片不得判达标',
        },
    }
    return report


# 常见调用名别名，方便不同校验脚本接入同一实现。
evaluate_quantitative_batch = solve_package
analyze_quantitative_batch = solve_package
run_quantitative_batch = solve_package
solve_quantitative_batch = solve_package
evaluate_dual_material = solve_package


# ---------------------------------------------------------------------------
# 内置确定性演示包（真值见 example_truth）
# ---------------------------------------------------------------------------

EXAMPLE_BANDS = [420, 470, 520, 575, 630, 690, 750, 820]
EXAMPLE_LIMITED_REF = [0.18, 0.24, 0.31, 0.40, 0.50, 0.57, 0.61, 0.58]
EXAMPLE_OTHER_REF = [0.72, 0.67, 0.60, 0.53, 0.45, 0.39, 0.34, 0.30]
EXAMPLE_STANDARD = [0.50] * len(EXAMPLE_BANDS)
EXAMPLE_DEVIATION_LIMITS = {
    '棱镜台': [0.010, 0.012, 0.009, 0.011, 0.013, 0.010, 0.008, 0.012],
    '折镜台': [0.014, 0.011, 0.013, 0.010, 0.012, 0.015, 0.011, 0.009],
}


def _example_mix(fraction):
    return [fraction * EXAMPLE_LIMITED_REF[k] +
            (1.0 - fraction) * EXAMPLE_OTHER_REF[k]
            for k in range(len(EXAMPLE_BANDS))]


def example_truth():
    """演示包的生成真值，供独立校验对照。"""
    return {'bands': EXAMPLE_BANDS,
            'limited_reference': list(EXAMPLE_LIMITED_REF),
            'other_reference': list(EXAMPLE_OTHER_REF),
            'training_ratios': [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0],
            'deviation_limits_nominal': {k: list(v) for k, v in EXAMPLE_DEVIATION_LIMITS.items()},
            'production_true_fraction': {
                'P-01': 0.12, 'P-02': 0.29, 'P-03': 0.52,
                'P-04': 0.30, 'P-05': 0.22, 'P-06': 0.18, 'P-07': 0.25}}


def example_package():
    """生成一个确定性的双原料定量试批演示包（含缺校准仪器与混合判定）。"""
    bands = EXAMPLE_BANDS
    training = []
    for index, fraction in enumerate(example_truth()['training_ratios'], 1):
        training.append({'id': f'T-{index:02d}',
                         'instrument': '棱镜台' if index % 2 else '折镜台',
                         'values': _example_mix(fraction),
                         'fraction': fraction})

    calibration = []
    cal_index = 0
    for instrument, limits in EXAMPLE_DEVIATION_LIMITS.items():
        for tablet in range(5):
            cal_index += 1
            reference = list(EXAMPLE_STANDARD)
            if tablet == 0:
                deviations = list(limits)  # 每仪器每波段恰好出现最大绝对偏差
            else:
                sign = 1.0 if tablet % 2 else -1.0
                deviations = [sign * (0.35 + 0.1 * tablet) * limits[k]
                              for k in range(len(bands))]
            values = [reference[k] + deviations[k] for k in range(len(bands))]
            calibration.append({'id': f'C-{cal_index:02d}', 'instrument': instrument,
                                'values': values, 'reference': reference})

    # 生产片偏差取限额内的确定性模式，避免越界。
    production_design = [
        ('P-01', '棱镜台', 10.0, 0.30, 0.12, 0.55, +1),
        ('P-02', '棱镜台', 12.0, 0.30, 0.29, 0.20, -1),
        ('P-03', '折镜台', 8.0, 0.30, 0.52, 0.80, -1),
        ('P-04', '折镜台', 15.0, 0.35, 0.30, 0.40, +1),
        ('P-05', '棱镜台', 9.0, 0.30, 0.22, 0.30, -1),
        ('P-06', '折镜台', 11.0, 0.30, 0.18, 0.60, +1),
        ('P-07', '未校准台', 11.0, 0.30, 0.25, 0.50, +1),
    ]
    production = []
    for sid, instrument, mass, limit, true_f, dev_fraction, sign in production_design:
        limits = EXAMPLE_DEVIATION_LIMITS.get(instrument)
        base = _example_mix(true_f)
        if limits is None:
            values = base  # 该仪器无校准；读数本身仍按混合模型生成
        else:
            values = [base[k] + sign * dev_fraction * limits[k]
                      for k in range(len(bands))]
        row = {'id': sid, 'instrument': instrument, 'mass': mass,
               'limit': limit, 'values': values}
        production.append(row)

    return {'version': VERSION,
            'name': '双原料混配定量试批（限用原料占比核验）',
            'bands': bands,
            'limited_material': '限用助剂',
            'other_material': '基础树脂',
            'specimen_limit': 0.30,
            'requisition': {'min_ratio': 0.10, 'max_ratio': 0.60},
            'training': training,
            'calibration': calibration,
            'production': production}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description='双原料定量试批：参考谱拟合与占比端点核验')
    parser.add_argument('--input', help='定量试批 JSON 包路径')
    parser.add_argument('--output', help='报告 JSON 输出路径（默认打印到 stdout）')
    parser.add_argument('--example', action='store_true', help='输出内置演示包')
    parser.add_argument('--demo-report', action='store_true', help='直接求解内置演示包并输出报告')
    args = parser.parse_args(argv)

    if args.demo_report:
        document = solve_package(example_package())
    elif args.example:
        document = example_package()
    else:
        if not args.input:
            parser.error('需要 --input 路径，或使用 --example / --demo-report')
        with Path(args.input).open('r', encoding='utf-8') as handle:
            package = json.load(handle)
        document = solve_package(package)

    rendered = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False)
    if args.output:
        Path(args.output).write_text(rendered + '\n', encoding='utf-8')
    else:
        print(rendered)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
