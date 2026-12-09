# 多工位联邦试验（原始光谱留本地）

`谱阈放行` 的单工作台流程把完整光谱包导入一处；本目录新增的
`spectragate.federation` 层支持任务书要求的**多工位同场试验**：

- 训练、校准、试批光谱分布在多个工位；同一台仪器的校准样本也可由几个工位
  分别保管；
- 各工位在**原始光谱不离开本地**的前提下完成同一场试验；协调端只收到
  波段充分统计量、校准分数、逐样本预测与内容摘要；
- 与“相同数据、相同配置”的集中结果对照，每个试批样本的材质概率绝对误差
  ≤ `1e-8`（固定演示数据实测约 `4e-15`），预测集合、复核去向
  （`route` / `labels` / `automatic_label`）与放行状态完全一致；
- 已登记工位的数据未交齐时，试验可查询为 `incomplete`，`run`/`seal`
  返回 `409`，取不到已通过的封存件；
- 放行后，工位把封存件复制到本地，即使工作台与其他工位全部离线，也能用
  封存件对本地新采光谱完成同一条判定链路。

## 验收命令

```bash
python3 -m compileall -q spectragate scripts
python3 -B -m scripts.verify_distributed all     # 端到端验收（进程内 + 真实 HTTP + 离线 CLI）
python3 -B tests/test_federation.py             # 10 个 unittest（亦可被 pytest 收集）
```

`scripts/verify_distributed.py` 会：

1. 取固定演示包，按“三工位 + 折镜台校准跨甲/丙两工位”拆分并写入各工位
   本地目录；
2. 经生产 HTTP 把**同一数据包**集中导入工作台，完成 fit/calibrate/evaluate
   作为对照；
3. 启动三个工位代理 HTTP 服务，经工作台 `/api/federation` 登记、建试验、
   运行、封存，逐项比对概率（≤1e-8）与复核去向；
4. 构造“第四工位登记后离线/覆盖缺失”，断言试验 `incomplete` 且封存被拒；
5. 重启工作台验证回执持久化；关闭全部服务后，用
   `python -m spectragate.federation classify` 子进程仅凭本地封存件判定
   两条新光谱，并与封存件及集中模型对照。

## 协议（与集中路径同一套数值规则）

六轮交换：`train_raw`（波段和）→ `train_scale_dev`（波段离差）→
`train_sums`（类特征和）→ `train_dev`（类离差）→ `calibration`（跨工位
按仪器合并校准分数）→ `trial`（逐样本预测）。

| 阶段 | 工位本地计算（读原始 `values`） | 跨边界消息 | 协调端聚合 |
|---|---|---|---|
| `train_raw` | 每波段 `fsum` 和、训练样本 ID | 波段和 + ID 清单 | 聚合全局波段中心 |
| `train_scale_dev` | 各波段相对全局中心的离差平方和 | 离差和 | 按 `statistics.population_variance` 同式求波段尺度 |
| `train_sums` | 用下发尺度变换后，各类各波段特征和 | 类和 + ID | 聚合类中心 |
| `train_dev` | 各类特征相对全局类中心的离差平方和 | 离差和 + ID | 按 `fitting` 的 `max(.04, (1-w)v + w)` 生成对角高斯剖面 |
| `calibration` | 用聚合模型算本地校准样本真实类别的 `1-p` | 每仪器分数记录（含样本 ID） | **跨工位按仪器合并分数**，交给同一个 `quantile.threshold` 求有限样本秩阈值 |
| `trial` | 用合并模型+校准执行 `prediction.predict` | 逐样本概率/集合/去向（无 `values`） | 按样本 ID 排序汇总 `assessment`，复用 `qualification.qualify` 门禁 |

消息中递归检查不到 `values` 字段（验收脚本含审计链接）。中心/尺度/类剖面
均采用“先聚合中心、再由工位回传离差”的同式算法，浮点差异仅 ULP 级；固定
演示拆分下各样本概率最大绝对误差约 `3e-16`（远小于 `1e-8`），阈值秩与
阈值数值与集中一致，因此离散的集合/去向不发生翻转。

## HTTP 接口（工作台，前缀 `/api/federation`，别名 `/api/distributed`）

| 方法与路径 | 作用 |
|---|---|
| `GET /api/federation` | 接口索引 |
| `GET /api/federation/stations` | 已登记工位及其无光谱清单、分区计数 |
| `POST /api/federation/stations` | 登记远程工位：`{name, base_url, station_id?}`；协调端立即 `GET {base_url}/station/info` 取清单 |
| `GET /api/federation/stations/{id}` | 工位详情（含逐样本描述符与 `value_digest`） |
| `GET /api/federation/trials` | 试验列表（最近 100） |
| `POST /api/federation/trials` | 建试验：`{name?, station_ids, shrinkage, alpha, policy, bands?}`；内容标识 `ftrial-<sha256>` |
| `GET /api/federation/trials/{id}` | 状态机视图：`status`、`completeness`、`missing`、报告、门禁、`seal_id` |
| `POST /api/federation/trials/{id}/run` | 驱动六轮联邦协议；数据未交齐 `409`（体含 `trial`），门禁失败状态 `blocked` |
| `POST /api/federation/trials/{id}/seal` | 用试验政策（或 body 内覆盖 `policy`）重算门禁并封存；未完成 `409`、门禁不过 `409 GateBlocked`；重复请求同一回执 |
| `GET /api/federation/trials/{id}/seal` | 取该试验封存件；未封存时按 `incomplete/blocked` 返回 `409` |
| `GET /api/federation/seals/{id}` | 取联邦封存回执（与 `GET /api/releases/{id}` 同一份 `release` 产物，可跨重启读取） |

试验状态：`incomplete`（登记工位贡献未交齐/不可达/覆盖缺失）→
`gate_passed`（数据齐且门禁通过）或 `blocked`（数据齐但政策不过）→
`sealed`。封存件以 `release-<sha256(文档)>` 内容寻址，存入工作台 SQLite，
文档形状兼容既有放行回执，并附加 `kind: "federated-release"` 与
`federation` 工位证据块。

## 工位代理（独立进程，原始数据只在本地目录）

```bash
python3 -B -m spectragate.federation serve \
  --data-dir /data/stations/station-alpha --host 127.0.0.1 --port 8901
# 或 python3 -B scripts/station_agent.py --data-dir ... --port 8901
```

工位目录：`station.json`（可选 `{station_id, name}`）+ 若干 `*.json`
分片（`{version:1, station_id, name, bands, samples:[...]}`，样本契约同
导入协议；`seals/` 子目录存放已安装封存件）。

工位 HTTP 接口：`GET /station/info`（清单无 `values`）、
`POST /station/rpc`（`phase` 为 `train_raw|train_scale_dev|train_sums|train_dev|
calibration|trial`）、`POST /station/install-seal`、
`POST /station/classify-local`、`POST /station/classify`、
`GET /station/seals`。

## 离线判定（其他工位与工作台均离线）

```bash
python3 -B -m spectragate.federation classify \
  --seal /path/to/release-<hash>.json \
  --spectrum /path/to/new-spectrum.json
```

新光谱 JSON：`{"id":"new-1","instrument":"折镜台","bands":[460,...],
"values":[...]}`（`bands` 可省略但长度须与封存网格一致）。输出与试批
评估同形：`probabilities`、`labels`（预测集合）、`route`
（`automatic|ambiguous|empty|no_support`）、`automatic_label`，并带
`seal_id` 与 `offline: true`。也可在 Python 中使用
`spectragate.federation.SealedArtifact.load(path).classify(spectrum)`。

## Python API

```python
from spectragate.fixture import example_bundle
from spectragate.federation import run_distributed_trial, StationNode, Coordinator
from spectragate.store import ArtifactStore

bundle = example_bundle()
rows = {'alpha': [...], 'beta': [...], 'gamma': [...]}  # 各工位本地行

outcome = run_distributed_trial(bundle, rows, shrinkage=.35, alpha=.12, policy=POLICY)
outcome.assert_acceptance()                 # 概率 <= 1e-8、去向一致、放行一致
print(outcome.max_prob_abs_error)           # ~4e-15
print(outcome.receipt['id'])                # release-<内容标识>
outcome.seal.classify({'instrument': '折镜台', 'values': [...]})  # 离线新光谱

# 或显式驱动：
coordinator = Coordinator(ArtifactStore('/path/to/workbench.sqlite3'))
coordinator.register_station(StationNode('alpha', '工位甲', bundle['bands'], rows['alpha']))
trial = coordinator.create_trial('同场试验', ['alpha', ...], .35, .12, POLICY)
view = coordinator.run_trial(trial['id'])   # 未交齐抛 TrialIncomplete
receipt = coordinator.seal_trial(trial['id'])
```

顶层别名模块 `spectragate.distributed` 重新导出上述全部公共名称；工作台
HTTP 同时接受 `/api/distributed/*` 别名路径。
