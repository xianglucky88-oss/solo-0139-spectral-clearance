# 有限样本置信灰度放行（Confidence-Gated Rollout）

针对「按各工位新增错误率与复核率点估计晋升、两版共同出错/分别出错可能得到同一判断」
的问题，在谱阈放行工作台的灰度计划（rollout）上新增**有限样本配对置信层**与
**全计划误放行风险额度记账**。默认的逐阶段点估计模式保持不变；创建计划时给出
`risk_cap`（或 `confidence` 配置）即启用本协议。

## 1. 需求对照

| 需求 | 实现位置 | 验证证据 |
| --- | --- | --- |
| 预定累计核验时刻、工位、两项新增风险限额、全计划误放行上限 | `scripts/verify_workbench.py` 的 `confidence_workflow`；`spectragate/confidence_plan.py:read_confidence`；`spectragate/paired_risk.py:allocate_budget` | `confidence` 工作流 C1/C3 断言额度表 |
| 每个独立标本只计一次两版配对，保留差值方向 | `confidence_plan.py:canonical_specimen_rows`（按 `(instrument,specimen)` 去重，最早扫描为代表）、`collect_look_evidence`；`paired_risk.py:add_pair` | `tests/test_confidence_rollout.py::test_canonical_specimen_dedup_...`；HTTP C1 计数 n=18 且 2×2 求和=n |
| 工位内 i.i.d. 配对评定，允许两项指标相关 | 每工位每指标独立成单元；上界只依赖该指标配对计数；额度用联合 Bonferroni，不对指标/工位独立性作假设 | `scripts/validate_risk_guarantee.py` 在 ρ=0.6 相关注入下 FWER=0/2000 |
| 公布配对计数、风险差单侧上界、各核验风险额度 | 报告 `cells[].counts`（2×2+方向）、`upper_bound`、`bound_detail`、`alpha`；文档 `budget.looks/cells`；`spectragate/confidence_ledger.py` 渲染 `reports/confidence_ledger.md`；经 `GET .../rollouts/{id}` 持久化取回 | `reports/confidence_ledger.md`；C1 断言 4 个单元字段与重启相等 |
| 跨工位、指标、核验时点误放行风险 ≤ 配置上限 | `allocate_budget` 把 `risk_cap` 分到 W·M·K 个单元，Σα≤cap；并事件界证明 | 单元测试 `test_equal_cell_accounting...`；蒙特卡洛 95% CP 上界 0.0015 ≤ 0.05 |
| 真值未齐等待；重复查询不增加核验机会 | `assess_confidence_look` 的 `window_open`/`truth_pending` 分支；`ShadowRollout._observe_confidence` 中 wait 不推进 `look_index`；同截点同报告短路返回原文档 | HTTP C1：tick=376 等待 → 同载荷重复响应完全相等、history 仍为 [0,1]；单元测试同名用例 |
| 某次两项上界在各工位均达标即终结并晋升 | `paired_risk.assess_look` 返回 `promote`；`_observe_confidence` 置 `promoted`+候选生效，后续 look 不再评估 | HTTP C1（look0/2 即晋升）、C3（K=3 在 look1 中途晋升，只评估 [0,1]） |
| 无法确认则继续累计 | `continue` 推进 `look_index` 到下一累计边界，队列按 `acquired ≤ through_k` 累计 | HTTP C2/C3/C4；单元测试 `test_tight_limit_small_sample_continues...` |
| 最后一次仍未满足留用原版 | `retain` 终态，`active_release=incumbent` | HTTP C2（支持量）、C5（上界）；单元测试 `test_confidence_final_failure_retains_incumbent` |
| 与既有生产接口/持久化/回滚兼容 | 仅新增可选请求字段与新状态值 `retained`；旧模式代码路径与修订事件表不变；置信计划复用 `spectragate_rollout_event` | `python3 -m scripts.verify_workbench all` 全绿（16 项旧工作流 + confidence）；16 个 unittest 通过；晋升后回滚单测 |

## 2. 统计协议

### 2.1 配对观测与方向

对工位 `w` 的独立标本 `i`，用同一输入分别跑原版封存回执 `incumbent` 与候选
`candidate`（各自的模型+校准），对两项指标定义二值不利事件：

- `extra_errors`：版本去向为 `automatic` 且自动标签与真值不符（空集/歧义/无支持
  不计为自动错误，而计入复核）；
- `extra_reviews`：版本去向不是 `automatic`（人工复核、空集合、校准无支持）。

令 `a_old,a_new∈{0,1}`，差值方向 `d = a_new − a_old`：

| 2×2 计数 | 含义 | d |
| --- | --- | --- |
| `both` | 两版都发生不利（共同出错/共同复核） | 0 |
| `old_only` | 仅原版不利（候选修复） | −1（`n₋`） |
| `new_only` | 仅候选不利（新增错误/新增复核） | +1（`n₊`） |
| `neither` | 两版都无不利 | 0 |

`n = both+old_only+new_only+neither`，风险差 `θ = E[d] = p₊ − p₋`，
点估计 `d̄ = (n₊−n₋)/n`，与既有「净新增错误率/净复核率」同尺度。

### 2.2 有限样本单侧上界（默认 exact_paired）

`p₊` 与 `p₋` 是边缘二项概率。对单元显著性 `α` 做 α/2 对半，取单侧
Clopper–Pearson 界（纯标准库实现正则化不完全 Beta + 二分求 Beta 分位）：

```
U₊ = CP_Upper(n₊, n; α/2) = Beta⁻¹(1−α/2; n₊+1, n−n₊)
L₋ = CP_Lower(n₋, n; α/2) = Beta⁻¹(α/2; n₋, n−n₋+1)
UCB(θ) = U₊ − L₋
```

由两个 CP 界各自的有限样本覆盖与 Bonferroni 并事件界，
`P(θ ≤ UCB(θ)) ≥ 1−α`，对任意样本量成立（离散精确界，偏保守）。
备选 `hoeffding`：`UCB = d̄ + √(2 ln(1/α)/n)`（`d∈[−1,1]`）。

判定：在核验 `k`、工位 `w`、指标 `m` 上，当且仅当 `UCB_{w,m,k} ≤ L_{w,m,k}`
（`L` 为该阶段 `max_extra_errors`/`max_extra_reviews`）且配对数
`n_w ≥ min_pairs`、候选无校准无支持路由时，该单元/工位达标。

### 2.3 全计划风险额度与保证

计划有 `W` 个工位、`M=2` 项指标、`K` 个预定累计核验，共 `WMK` 个检验单元。
默认 `equal_cell`：

```
α_{w,m,k} = risk_cap / (W·M·K)
q_k（第 k 次核验总额度）= Σ_{w,m} α = risk_cap / K
```

也支持 `look_quotas=[q_0,…,q_{K-1}]`（要求 Σq_k ≤ risk_cap，单元 α=q_k/(WM)）。

误放行（在真实风险差不满足限额时仍晋升）要求某次核验全部单元通过，因而必然
包含至少一个单元的上界覆盖失败；对全部 `WMK` 个“工位×指标×时点”单元取并集：

```
P(误放行) ≤ Σ_{k,w,m} P(UCB_{w,m,k} ≤ L | θ ≥ L)
          ≤ Σ_{k,w,m} α_{w,m,k} ≤ risk_cap
```

该证明只使用并事件界，**不要求两项指标相关为零、不要求工位独立、不要求各时点
样本嵌套独立**。早停（某次达标即晋升）只会减少实际使用的机会，不会破坏上界。

### 2.4 时序与真值门

- 核验时刻由阶段 `through`（累计采样边界）与观测请求 `tick`（因果时钟/真值
  可见性截点）共同确定；队列是所有 `acquired ≤ min(through, tick)` 的试批
  标本经标本去重后的累计集合。
- `tick < through`：`window_open` 等待；否则若任一工位队列中存在
  `revealed > tick` 的标本（错误指标无法判定）：`truth_pending` 等待。
  等待不评估界、不推进 `look_index`、不消耗额度；同 `tick` 同报告的重复
  `observe` 由状态机短路返回原文档。
- 真值齐全后评估；通过→`promoted`（终态，候选生效）；未通过且非末次→
  `continue`（指针 +1，下一累计时点）；末次未通过→`retained`（终态，原版
  保持生效）。`promoted` 仍可经既有 `/rollback` 回滚为 `rolled_back`。

## 3. HTTP 用法

```bash
# 先按既有流程导入试批、训练两个收缩量、各做 alpha=.12 校准、用同一 POLICY 封存
POST /api/studies/{id}/rollouts
{
  "incumbent": "release-...", "candidate": "release-...",
  "risk_cap": 0.05,                         # 全计划误放行风险上限
  "stations": ["折镜台", "棱镜台"],           # 可选；缺省为试批全部仪器
  "confidence_method": "exact_paired",       # 可选：exact_paired | hoeffding
  "allocation": "equal_cell",               # 或 {"scheme":"look_quotas","quotas":[...]}
  "stages": [
    {"through": 376, "min_pairs": 3, "max_extra_errors": 1.0, "max_extra_reviews": 1.0},
    {"through": 394, "min_pairs": 3, "max_extra_errors": 0.30, "max_extra_reviews": 0.30}
  ]
}
POST /api/studies/{id}/rollouts/{rollout}/observe
{"expected": <当前 revision>, "tick": 446}
GET  /api/studies/{id}/rollouts/{rollout}
GET  /api/studies/{id}/rollouts/{rollout}/ledger   # 同内容的 Markdown 台账 {"markdown": ...}
```

风险上限字段除 `risk_cap` 外也接受 `false_release_cap`、`alpha_cap`、
`family_alpha_cap`、`max_false_release_risk` 等别名，或
`confidence: true`（默认 cap=0.05）。

响应文档新增/使用字段：`mode="confidence"`、`risk_cap`、`confidence_method`、
`stations`、`look_index`、`budget{risk_cap,scheme,stations,metrics,looks[],cells[],
accounted_cell_alpha,guarantee}`；每次 `report` 含 `decision`
（`wait/continue/promote/retain`）、`reason`、`look`、`quota`、`budget`、
`instruments`（与旧报告同形的点估计摘要 + `paired_counts`）、`cells[]`
（`station,metric,limit,alpha,method,upper_bound,passed,counts,bound_detail`）、
`checks[]`（`pair_support/calibration_support/extra_errors/extra_reviews`）。

## 4. 文件

- `spectragate/paired_risk.py` — 纯标准库统计核心：Beta/CP 界、配对计数、
  风险差 UCB、额度分配与单时点判定（无项目内依赖，可单独复用）。
- `spectragate/confidence_plan.py` — 配置解析/校验、标本去重、从封存回执采集
  配对证据、组装等待/评估报告。
- `spectragate/confidence_ledger.py` — 把额度表与逐单元配对证据渲染为 Markdown 台账。
- `spectragate/rollout.py` — `ShadowRollout` 增加置信模式状态机分支；旧模式原样保留。
- `spectragate/api.py` — rollout 创建接受风险配置可选字段并透传。
- `scripts/verify_workbench.py` — 新增 `confidence` 工作流并纳入 `all`；
  原 16 个工作流命令与断言不变。
- `scripts/validate_risk_guarantee.py` — 蒙特卡洛覆盖/FWER/功效验证。
- `tests/test_paired_risk.py`、`tests/test_confidence_rollout.py` — 16 个 unittest。
- `reports/confidence_ledger.md`、`reports/risk_guarantee_validation.json` — 示例公布台账与验证数据。

## 5. 验证结果（本机 Python 3.11.2 / aarch64，纯标准库）

- `python3 -B -m scripts.verify_workbench all`：退出码 0；原 10 条生产工作流与
  5 条灰度工作流（含重启历史 0..4）全部保持通过，新增 `confidence` 六组场景通过：
  C1 等待幂等 + look0 即晋升 + 重启一致 + 台账落盘；C2 支持量不足 continue→retain；
  C3 K=3 在 look1 中途晋升且 look2 未评估；C4 上界驱动 continue 后末次达标晋升；
  C5 紧限额上界型 retain；C6 四类非法配置 400 与跨试批 404。
- `python3 -B -m unittest discover -s tests`：16/16 通过（约 2.5s）。
- `python3 -B scripts/validate_risk_guarantee.py 2000`（约 9s，种子固定）：
  - 记账：W=2,M=2,K=3,cap=0.05 → 单元 α=0.0041667，Σα=0.05；
  - 单元覆盖：3000 次、名义 0.99，经验覆盖 1.00（保守界）；
  - 全局零假设（各单元 θ=L=0.02）+ 指标相关注入 ρ=0.6：2000 个整计划
    零误晋升，经验 FWER=0，其 95% 单侧 CP 上界 0.00150 ≤ 0.05；
    独立指标对照同样为 0；
  - 有利替代 θ=−0.10（W=1,M=2,K=1,n=400）：功效 796/800=0.995。
- 演示数据上的真实单元表（cap=0.05,K=2,look0 n=18/工位，α=0.00625）：
  折镜台复核配对 `both=1,old_only=1,new_only=2,neither=14`，点估计 RD=0.0556，
  UCB=0.4410；错误指标两版均无自动错误（18 对全 `neither`），UCB=0.2742；
  这些数值与 `reports/confidence_ledger.md` 一致。

## 6. 使用注意

- 精确 CP + α/2 对半 + 联合 Bonferroni 是**保守**保证：小样本下 UCB 可能明显
  高于点估计，计划应按所需限额反推样本量（台账与验证脚本可用于试算）。
- 限额尺度是**配对风险差**（候选减原版的净率差，∈[−1,1]），与旧
  `max_extra_*` 的“净新增比例”点估计同尺度；若业务想约束毛新增率
  `P(new_only)` 而非净差，可在 `paired_risk` 上直接用 `cp_upper(n₊,n,α)`
  另立单元，额度记账机制不变。
- 真值门只作用于错误指标；复核去向来自模型输出，任何截点都可计算，但计划级
  等待以错误真值齐备为准（与既有产品语义一致）。
- 风险额度在创建时即全额预分并公布；即使早停，`accounted_cell_alpha` 仍等于
  配置上限的分配表（未使用的后续额度不重新分配），这是可审计性优先于统计
  效率的选择。
