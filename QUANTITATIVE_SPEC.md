# 双原料定量试批规格（quantitative dual-material batch）

本文件定义在「谱阈放行」分类工作台之外新增的**双原料混配定量核验**能力。
它回答分类分数无法回答的两个问题：限用原料在每片试片中的质量占比端点，
以及整批读数能否同时符合领料记录的比例范围。原单材质分类试批工作流
（`scripts.verify_workbench`）保持完全兼容。

实现：`spectragate/quantitative.py`（纯标准库）；兼容导入别名
`spectragate/quantmix.py`、`spectragate/dual_mix.py`、
`spectragate/mixing.py`、`spectragate/blend.py`。
验证：`python3 -B -m scripts.verify_quantitative all`（11 组检查，含
`fractions.Fraction` 独立预言机、HTTP 与 CLI 端到端）。

## 1. 物理模型与符号

- 两种原料：**限用原料** A（`limited`，被限额的一种）与**其他原料** B
  （`other`）。
- 波段网格 `bands`，长度 K（2–64，严格递增）。
- 片 i 的限用料**质量占比** `f_i ∈ [0,1]`，即
  `f_i = m_A / (m_A + m_B)`。质量单位整体缩放不改变 `f_i`。
- 线性质量混合光谱模型（每波段独立）：

  `y_i[k] ≈ f_i · a[k] + (1 − f_i) · b[k]`

  其中 `a`、`b` 是两份纯料参考谱。

## 2. 纯料参考谱的最小二乘交付

训练片给出已知质量比例 `f_i`（可以是分数、`[m_A,m_B]` 质量对、
`{"limited":..,"other":..}`、`"1:3"` 文本比、`50%` 等等价写法），
纯料参考片可以缺席。对每个波段 k 求解

`min_{a_k,b_k} Σ_i (x_i[k] − f_i a_k − (1−f_i) b_k)²`。

等价的稳定居中回归（实现采用）：令 `f̄ = mean(f)`、`x̄_k = mean(x[:,k])`、
`S_ff = Σ(f_i−f̄)²`、`S_fx = Σ(f_i−f̄)(x_i[k]−x̄_k)`，则

- `Δ_k = a_k − b_k = S_fx / S_ff`
- `b_k = x̄_k − f̄·Δ_k`，`a_k = b_k + Δ_k`。

输出 `reference_fit.references.{limited,other}`、
`total_squared_residual` 与分波段/分片残差。

**可识别性**：设计矩阵两列 `[f, 1−f]` 秩为 2 当且仅当训练比例不全相同
（`S_ff > 1e-14`）。比例恒定（或变化量不足）时：

- 报告 `reference_fit.identifiable = false` 与明确中文原因；
- 仍交付一个达到最小 SSE 的规范解 `a = b = x̄`（训练均值谱）；
- 整批状态为 `reference_unidentified`，所有片判定为「待复核」，
  不出具任何达标/超限结论。

干净数据下参考谱与生成真值/独立 Fraction 复算的最大绝对误差约 1e-16，
合同要求 ≤ 1e-8。

## 3. 仪器波段偏差限额（独立校准片）

校准分区是**独立校准片**。每台仪器 `j`、每个波段 `k` 的偏差限额为

`d[j][k] = max_c |measured_c[k] − baseline_c[k]|`

其中基准可以是：校准记录自带的 `reference` 已知光谱；或校准片已知比例
`f_c` 时由拟合参考谱生成的期望谱；或直接给出的 `deviations` 向量。

报告 `calibration.limits[j].limits`。生产片所用仪器若没有任何校准记录
（或波段不全），记 `calibration_complete = false`：

- 该片不计算权威端点，判定强制为「待复核」，原因
  `missing_calibration_for_instrument`；
- 整批状态至少为 `calibration_incomplete`，`certification.certifiable=false`；
- **缺校准不得判为达标**。

## 4. 单片可行占比区间（光谱 + 偏差盒）

对生产片 i（仪器 j），逐波段施加硬偏差盒：

`|y_i[k] − (b_k + f·(a_k−b_k))| ≤ d[j][k]`。

令 `Δ_k = a_k−b_k`、`t_lo = y_i[k] − d[j][k] − b_k`、
`t_hi = y_i[k] + d[j][k] − b_k`，则该波段给出 f 的区间：

- `Δ_k > 0`：`[t_lo/Δ_k, t_hi/Δ_k]`
- `Δ_k < 0`：`[t_hi/Δ_k, t_lo/Δ_k]`
- `Δ_k = 0`：约束与 f 无关；不满足则该波段无解。

各波段区间与物理区间 `[0,1]` 求交，得到单片光谱可达区间
`[l_i, h_i]`（报告 `spectral_min/max_fraction`）。交集为空即
**无解试片**：`feasible=false`、判定 `no_solution`，整批状态
`no_solution_specimen`。

## 5. 整批领料比例范围与联合端点投影

领料记录给出整批限用料比例范围 `[Q_lo, Q_hi]`（`requisition.min_ratio`/
`max_ratio`，或顶层 `batch_ratio_range`；也支持与片质量同单位的绝对质量
范围 `min_mass/max_mass`）。设片质量 `w_i > 0`、`W = Σ w_i`，比例约束
等价于加权和板：

`C_lo ≤ Σ w_i f_i ≤ C_hi`

比例模式下 `C_lo = Q_lo·W`、`C_hi = Q_hi·W`（因此质量单位整体缩放、
质量数值整体乘除同一常数不改变结果）；绝对质量模式下直接使用质量界。

每片在联合可行域 `∏[l_i,h_i] ∩ 板` 上的投影端点（报告
`batch_min/max_fraction`，即权威 `min/max_fraction`）为闭式：

- `W_l = Σ w_i l_i`，`W_h = Σ w_i h_i`，`U = W_h − W_l`；
- `O_i = Σ_{r≠i} w_r (h_r−l_r) = U − w_i(h_i−l_i)`（其他片的可调余量）；
- 下界投影：`l_i' = l_i + max(0, max(0,C_lo−W_l) − O_i) / w_i`；
- 上界投影：`h_i' = h_i − max(0, max(0,W_h−C_hi) − O_i) / w_i`。

联合可行当且仅当 `[W_l,W_h]` 与 `[C_lo,C_hi]` 相交。缺校准片的有效
区间取物理区间 `[0,1]` 参与投影（其自身仍不出端点结论）。

若所有单片区间非空但两区间不相交，为**单片可行但整批不相容**：
整批状态 `batch_incompatible`，权威端点回退为单片光谱区间，所有片权威
判定一律「待复核」，但保留 `solo_verdict` 记录其仅凭单片限额得到的归类。

## 6. 判定与整批治理

每片可有包级 `specimen_limit` 或片级 `limit`（单片限额 L）：

- `max_fraction ≤ L`（含边界，数值容差 1e-12）→ `compliant` 达标；
- `min_fraction > L` → `exceeded` 超限；
- 区间跨越 L 或缺限额 → `review` 待复核。

整批治理（硬规则）：

1. 参考谱不可识别 → 全部待复核；
2. 存在无解试片 → 该片刻 `no_solution`，其余片即使单片证据达标也
   强制 `review`（原因
   `batch_joint_constraint_not_feasible_withholds_compliance`）；
3. 整批与领料范围不相容 → 全部片不出达标结论；
4. 缺校准的仪器对应片一律待复核；
5. 只有参考可识别、无无解片、联合可行、全部生产仪器校准完整且每片
   都有限额时，`certification.certifiable=true`。

报告同时给出 `specimens`（输入顺序）、`results_by_id` 与 `verdicts`
（按片编号归集），因此**试片顺序置换不改变任何按编号的结果**；
自检断言顺序置换与等价质量单位下端点逐位/近逐位一致。

## 7. 接口

- `GET /api/quantitative/example`：确定性演示包（8 波段、11 训练片、
  10 校准片、7 生产片，含一台缺校准仪器与覆盖达标/超限/待复核的设计）。
- `GET /api/quantitative/spec`：契约摘要。
- `POST /api/quantitative/evaluate`：请求体为定量包，返回完整报告。
  别名前缀：`/api/quantmix/...`、`/api/dual_mix/...`、
  `/api/dual-mix/...`、`/api/quant/...`；动作别名
  `solve|analyze|batch|report`。
- CLI：`python3 -m spectragate.quantitative --example`（导出演示包）、
  `--input pkg.json [--output report.json]`、`--demo-report`。
- 网页：`/quant.html`（载入演示、导入 JSON、参考谱 SVG、偏差限额表、
  逐片端点与判定、整批相容性），首页顶栏有入口。

输入契约与宽松别名（中文键、`samples`+`split` 旧包形状、多种比例写法）
见模块 docstring 与 `scripts/verify_quantitative.py`。所有数值输出为
JSON 数字（不做有损舍入），端点与参考谱对独立参考实现的绝对误差
不超过 1e-8（自检阈值 1e-10，实测约 1e-16）。
