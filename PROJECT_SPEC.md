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
