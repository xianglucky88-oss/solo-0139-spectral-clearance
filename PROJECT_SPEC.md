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

## 登记遮蔽波段的部分光谱判定

当提交的光谱带有工位已登记的遮蔽（缺测）波段时，完整对角模型入口不再适用；新增一条与原完整流程并存的部分光谱工作流。原 `fit/calibrate/evaluate/inspect/releases` 行为与标识保持不变。

### 模型与数值契约

- `POST /api/studies/{id}/partial-fit`，输入 `shrinkage`（可选 `noise_scale`、`noise_scales`、`priors`）。只读 `train` 分区的**完整**光谱，为每个材质拟合一个全波段正则化联合高斯：均值为类内均值；协方差 `C=(1-w)·S+w·diag(noise²)+ridge`，其中 `S` 为类内总体协方差，`noise_scales` 为按波段由训练光谱汇总的类内噪声尺度（显式 `noise_scale` 时取 `max(汇总尺度, 标量)`）。回执文档含 `bands`/`wavelengths`、`noise_scales`、`priors`（默认均匀先验）与每类 `mean`、对称正定 `covariance`、`training_rows`，内容标识为 `pmodel-<sha256>`；重复请求得到同一标识。
- `POST /api/studies/{id}/partial-verify` 输入 `model_id`，用同一训练分区与超参重拟合并比较封存参数，返回最大绝对差与 `matches`。
- 部分光谱的类概率只使用实测波段：取封存联合高斯在实测坐标上的边缘均值与边缘协方差（子矩阵），以 Cholesky/对数行列式计算高斯对数密度，加上模型同一 `priors` 后在对数域稳定归一化。它必须等于“同一分布、相同先验、只观测实测波段”的独立后验，绝对误差不超过 `1e-9`（自有验证脚本实测约 `1e-16`）。缺测位置的 `null` 或任意占位数值在任何计算前被丢弃，占位值变化不改变概率。

### 遮蔽登记与同遮蔽校准

- 遮蔽组合规范化为波段下标集合（整数且落在网格内按下标解释；越界整数/浮点按波长匹配网格），规范文档含 `indices`、`wavelengths` 与内容键 `mask-<sha256(indices)[:16]>`。
- `POST /api/studies/{id}/mask-registry`（别名 `masks`、`register-masks`、`occlusion-registry`）登记并合并各工位获准的组合；请求可为 `{instrument, mask}`、`{instrument, masks:[...]}` 或 `{entries:[...]}`。`GET /api/studies/{id}/mask-registry`（别名 `masks`）取回当前登记簿；试批摘要 `GET /api/studies/{id}` 含 `mask_registry`。
- `POST /api/studies/{id}/partial-calibrate` 输入 `model_id`、`instrument`、`mask`、`alpha`（可选 `partition`，默认 `calibration`）。每个“工位 × 遮蔽组合”使用独立校准产物（`pcal-` 内容标识）：校准分区中该工位的光谱在**同样遮蔽**下经边缘高斯打分，取真实类别 `1-p` 分数，复用有限样本向上秩规则得到 `samples/rank/supported/threshold`；样本不足时阈值为空。`POST /api/studies/{id}/partial-calibrate-all` 对登记簿中全部组合分别独立校准。

### 提交、处置与按标本查询

- `POST /api/studies/{id}/partial-cases`（别名 `partial-inspect`、`partial-judge`、`partial-submit`、`masked-inspect`，以及路径 `studies/{id}/partial/inspect`）提交一条部分光谱。请求含 `specimen`、`instrument`、`model_id`（缺省取最新 `pmodel`）与遮蔽/实测描述：`mask`/`occluded`/`missing_bands`/`shadow_bands` 等给出遮蔽下标或波长；`values` 为等长数组，缺测位置可为 `null` 或任意占位值；也支持 `observed_bands`+`observed_values`。
- 处置优先级与原因码：组合未在该工位登记 → `mask_unregistered`；已登记但无对应 `pcal` → `calibration_missing`；校准秩不支持 → `calibration_unsupported`；校准有效时按 `1-p <= threshold` 形成预测集合，单元素 `automatic`（`automatic_label`）、多元素 `ambiguous_set`、空集 `empty_set`。前三类及集合复核的 `disposition` 为 `manual_review`，`route` 沿用 `automatic/ambiguous/empty/no_support` 词汇。**任何路径都返回按概率排序的 `candidates`（含 `label/probability/mismatch`）与完整 `probabilities`**。
- 每标本在该试批只允许一条部分光谱；重复 `specimen` 返回 409。
- `GET /api/studies/{id}/specimens/{specimen}`（别名 `specimen`、`partial-cases/{specimen}`；`POST .../partial-query` 同体）返回该标本的封存模型 `model`、`candidates`/`probabilities`、预测集合、`route`、`disposition`、`reason`/`reason_text` 与所用校准。`GET /api/studies/{id}/partial-cases[?specimen=]` 列出最近记录。
- `POST /api/studies/{id}/partial-evaluate` 按给定（或该模型全部）`pcal` 在试批分区对对应工位逐组合计算覆盖率/复核率/自动准确率；`POST /api/studies/{id}/partial-gate` 接受同一四项政策并给出分工位×组合原因。
- `POST /api/studies/{id}/partial-releases`（别名 `partial-seal`；也可向 `POST /api/studies/{id}/releases` 提交带 `model_id` 的部分封存体）生成 `prelease-` 回执，内含完整模型、遮蔽登记簿、各独立校准、全部标本判定与可选门禁证据；重复请求同一标识。`GET /api/partial-releases/{id}` 取回回执；`GET /api/releases/{id}` 对完整/部分回执统一可读。所有产物落 SQLite，服务重启后按标本查询与回执逐字段一致。

验证命令：`python3 -B -m scripts.verify_partial all`（临时库、真实 HTTP、独立 Gauss–Jordan 参考后验、重启比对）。
