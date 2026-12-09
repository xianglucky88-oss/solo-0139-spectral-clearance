# 谱阈放行产品规格

## 角色与证据流

材料实验室工程师用光谱预测一件试料的材质类别，并估算自动分流和人工复核的工作量。工程师可以将同一输入经两套校准检测是否改变判定，也可查看真值姗姗来迟时的已知结果。放行依据以试批为单位保存，封存条件分别作用于每台仪器。

数据包、模型、校准、放行回执都有独立的内容标识。训练只读 `train`，校准只读 `calibration`，成对对比只读同一 `trial`。训练阶段计算波段尺度和各类对角高斯参数，类概率经稳定归一化得到。校准使用真实类别的 `1 - p` 分数，在工位内取向上修正的有限样本秩。样本过少或工位缺失时返回全标签、标记校准不足并进入复核。有效校准下单元素集合自动判定，多元素集合和空集合进入复核。

## API 与可观察结果

除导入外，下表中的 POST 路径相对于 `/api/studies/{id}`。可通过 `GET /api/studies` 和 `GET /api/studies/{id}` 取回最近入口与候选列表。每类列表最多呈现最近 100 条，可通过对应内容标识读取关联证据。

| 工作流 | 生产入口 | 产物或失败表现 |
|---|---|---|
| 数据包导入 | `POST /api/studies` | 分区摘要和稳定标识，标本跨分区时拒绝 |
| 模型训练 | `POST /fit`，输入 `shrinkage` | 类原型、方差与训练样本统计，非法收缩量拒绝 |
| 分仪器校准 | `POST /calibrate`，输入 `model_id`、`alpha` | 每台仪器的样本数、有序秩及有效阈值。有限样本不足时阈值为空 |
| 试批评估 | `POST /evaluate`，输入 `calibration_id` | 工位指标与逐条结果。不接受外部试批的校准标识 |
| 单样本检查 | `POST /inspect`，另传 `sample_id` | 波长、反射值、模型分数和预测集合，未知样本返回 404 |
| 配对对比 | `POST /compare`，输入 `left`、`right` 校准标识 | 同条样本的集合和去向变化，跨试批标识拒绝 |
| 回放 | `POST /replay`，另传整数 `tick` | 截点内采样、已知真值和待回报数量。早于首样时返回空证据 |
| 检查门禁 | `POST /gate`，另传 `policy` | 给出未通过的工位和具体条件 |
| 封存 | `POST /releases`，另传 `policy` | 生成内容标识。未通过门禁返回 409 |
| 取回回执 | `GET /api/releases/{id}` | 返回同一份模型、校准与门禁证据，可跨服务重启读取 |

## 指标与放行边界

覆盖率统计真值已经可见、校准有效的观测中，真值在预测集合内的比例。空集合在有效校准下计未覆盖。人工复核率按所有已采样观测计算。自动准确率只按已知真值的自动判定观测计算。没有分母时指标返回 `null`。当前统计单位是逐条观测。两次扫描共享同一标本时，导入按标本检查隔离，评估依然逐条计数。

门禁政策由 `min_coverage`、`max_review_rate`、`min_automatic_accuracy` 和 `min_rows` 组成。每台试批仪器均须具备有效校准、足够试批行数，并同时满足三项质量门限。空准确率或覆盖率会阻断放行。封存时服务使用选中校准和同一政策重新计算门禁。生成的回执包含模型参数、校准阈值、政策和工位指标，重复运行相同输入得到相同标识。预测集合的理论覆盖依赖工位内校准和未来数据的可交换性。试批指标报告实测结果。

## 职责划分

- `imports`、`sample_set`、`splits` 定义输入和实体隔离。`clock` 约束时刻。
- `fitting`、`scaling`、`statistics` 持有训练和归一化规则。`probabilities` 执行数值推断。
- `calibration`、`quantile` 以独立数据取阈值。`prediction`、`routing` 应用阈值并确定去向。
- `assessment`、`metrics`、`comparison`、`inspection` 呈现完整试批证据。`replay`、`truth` 负责截至回放截点的真值可见性。
- `qualification`、`release`、`documents` 校验工作量、覆盖与证据身份。`store`、`registry` 管理不可变产物与摘要索引。
- `transport`、`api` 处理 HTTP 和命令边界。`web` 管理交互和报告渲染。

`scripts.verify_workbench` 是有界的生产接口验证命令。正式测试套件延后。

## 阶段采样窗、真值观测门禁与灰度放行日志

- `POST /api/studies/{id}/rollouts/{rollout}/observe` 执行延迟真值待齐。窗口关停但真值未齐时保留当前放行。边界为旧版本或回退时间被拒绝。
- `POST /api/studies/{id}/rollouts/{rollout}/observe` 执行配对证据推进和晋升。最后阶段通过才切换候选。边界为前一阶段通过也不会提前切换。
- `POST /api/studies/{id}/rollouts/{rollout}/observe` 执行逐工位门槛。配对不足时保持原放行。边界为单工位缺证据不能被总量掩盖。
- `POST /api/studies/{id}/rollouts/{rollout}/rollback` 执行晋升后回滚。恢复原放行并保留晋升记录。边界为未晋升不能回滚。
- `GET /api/studies/{id}/rollouts/{rollout}` 执行灰度计划持久化。历史按版本重放且当前指针一致。边界为其他试批不能读取该计划。

### 有限样本置信灰度与全计划风险额度

默认点估计模式保持“逐阶段窗口、最后阶段通过才切换”的既有契约。创建 rollout 时额外给出 `risk_cap`（`(0,1)`；别名 `false_release_cap`/`alpha_cap`）或 `confidence`（`true` 或 `{risk_cap, method, allocation, stations}`）即启用置信模式；该模式的计划标识包含风险配置，与点估计计划分别寻址。

- 计划预定 `stages[].through` 严格递增的累计核验时刻、`stations`（缺省为试批全部分工位）、每段 `max_extra_errors`/`max_extra_reviews` 两项风险差限额，以及 `risk_cap` 全计划误放行风险上限。
- 每个独立标本在同一工位只计一次两版配对：同一 `specimen` 的多次扫描按 `(acquired,id)` 取最早代表。两项指标为二值不利事件（错误的自动判定；非自动去向即复核/无支持），保留方向 `d=a_candidate-a_incumbent∈{-1,0,+1}`，按工位内 i.i.d. 配对观测评定，不假设两项指标相关。
- 每个“工位×指标×核验”单元公布 2×2 配对计数（共同不利、原版独发、候选独发、共同无事）、方向计数、点估计风险差、所用 α 与风险差单侧上界。默认 `exact_paired` 为 `CP_U(n₊,n;α/2)-CP_L(n₋,n;α/2)` 的有限样本保守界；`hoeffding` 为备选。
- 额度表 `budget` 在创建文档与每次核验报告中公布：`equal_cell` 下单元 α=`risk_cap/(W·M·K)`、每核验额度 `risk_cap/K`；`look_quotas` 自定义各核验额度且总和不得超过 `risk_cap`。全部单元 α 之和 ≤ `risk_cap`，由联合并事件界保证跨工位、两项指标与全部核验时点的误放行风险不超过上限。
- `observe` 语义：`tick<through` 返回 `wait/window_open`；窗口关停但队列真值未齐返回 `wait/truth_pending`，核验指针 `look_index` 不前进、不消耗额度；同截点同报告的重复查询返回原文档（不新增事件）。数据齐全后逐单元求界：某核验在所有工位的两项上界均不超过限额且 `min_pairs`、校准支持满足时，计划立即 `promoted` 并切换候选，未到达的预定核验不再评估；任一单元不能确认则 `continue` 并把指针推进到下一累计核验；最后一次仍不满足时状态 `retained`、`active_release` 保持原版。晋升后仍可 `rollback`；终态计划再观测返回 400，修订号冲突返回 409，非法配置返回 400，跨试批读取返回 404。
- 置信证据经既有 rollout 事件表持久化，`GET .../rollouts/{id}` 的 `current.budget` 与 `history[].report.cells/checks/budget/quota` 可跨重启读取，`GET .../rollouts/{id}/ledger` 返回 Markdown 台账；`scripts.verify_workbench confidence` 为生产接口级验证，`tests/` 为单元测试，`scripts/validate_risk_guarantee.py` 为蒙特卡洛风险保证验证。
