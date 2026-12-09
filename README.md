# 谱阈放行

材料分类模型的本地评估工作台。导入已标注的反射光谱，用训练分区拟合材质模型，用独立校准分区确定各仪器的预测集合，再在试批上衡量覆盖率、人工复核量与自动判定准确率。通过全部工位的规则后，可封存模型、校准证据和放行判定。

## 启动

需要 Python **3.11.2**。后端使用标准库和 SQLite，前端使用原生 HTML、CSS 和 JavaScript。从 Linux 上的仓库根目录启动服务。

```bash
python3 --version
python3 -m compileall -q spectragate scripts
python3 -m spectragate --port 8080
```

在浏览器打开 `http://127.0.0.1:8080`。默认持久化位置为 `.state/calibration.sqlite3`。通过 `--database` 可指定其他路径。服务面向本机的单工作台，部署命令将端口绑定在回环地址。

也可以用 Docker 构建并启动 Linux 容器。

```bash
docker build -t spectral-clearance .
docker volume create spectral-data
docker run --rm -p 127.0.0.1:8080:8080 -v spectral-data:/data spectral-clearance
```

## 操作

1. 载入演示试批，或导入同一波长网格的 JSON 光谱包。
2. 训练候选模型，再输入容许失覆盖率完成仪器校准。
3. 运行试批评估并查看单条样本的预测集合和反射光谱。可训练并校准另一候选版本，用同一批样本并排对照。
4. 在回放中输入截点，检查采样已发生但真值尚未到达时的指标分母。
5. 设置工位门限，检查各项证据，再封存并下载 JSON 放行回执。

## 导入协议

`GET /api/example` 提供完整且可直接导入的演示包。顶层字段为 `version`（当前为 `1`）、`name`、升序数值数组 `bands`（nm）与 `samples`。每条样本包含 `id`、`specimen`、`instrument`、`label`、`split`、`acquired`、`revealed`、`values`。分区名称为 `train`、`calibration` 和 `trial`。`id` 全局唯一，同一 `specimen` 必须在同一分区且共享真值。`values` 与波长网格等长。时间为同一时钟的非负整数，真值时刻须不早于采样时刻。

请求体最大 8 MiB。每包 6–6000 次观测、2–64 个波段、2–16 个训练类别，训练每类至少有两条观测。校准和试批使用训练中已有的标签。演示数据由固定随机种子生成，反映演示业务流程。

## 验证

下面的命令创建临时 SQLite 文件，从本地 HTTP 入手检查所有十条工作流。`PROJECT_SPEC.md` 记录各接口与指标语义。正式测试套件延后。

```bash
python3 -m scripts.verify_workbench all
docker run --rm --network none spectral-clearance python -m scripts.verify_workbench all
```

### 封存模型的分阶段灰度放行

通过 `POST /api/studies/{id}/rollouts` 创建计划。请求给出 `incumbent`、`candidate` 两个已封存版本的 ID，以及按 `through` 严格递增的 `stages`。每段配置 `min_pairs`、`max_extra_errors` 和 `max_extra_reviews`。

- `POST /api/studies/{id}/rollouts/{rollout}/observe` 接收 `expected` 和 `tick`。阶段结束后仍等待已发出预测的真值全部揭晓。按工位计算净新增错误率与复核率，并检查最低支持数。只有最后一段通过后，计划的 `active_release` 才切换到候选。
- `POST /api/studies/{id}/rollouts/{rollout}/rollback` 接收 `expected` 和 `reason`。已晋升的计划可恢复原放行。过期版本返回 HTTP 409。
- `GET /api/studies/{id}/rollouts/{rollout}` 返回当前状态和历史。候选使用原有封存模型和校准结果。灰度指针属于该计划，可供调用方读取消费。

使用 `python3 -B -m scripts.verify_workbench` 重放正常与失败场景。

#### 有限样本置信灰度（风险额度模式）

创建计划时在请求体中加入 `risk_cap`（全计划误放行风险上限，如 `0.05`），或 `confidence` 对象（`{risk_cap, method, allocation, stations}`），即切换到有限样本置信模式；不带该字段的计划仍走上面的逐阶段点估计流程，契约不变。

- **预定四要素**：`stages` 中严格递增的 `through` 是预定的累计核验时刻（每次按截至该边界的累计标本队列评定）；工位默认为试批分区内全部仪器，也可用顶层 `stations`（或 `confidence.stations`）显式指定；每段 `max_extra_errors`、`max_extra_reviews` 是两项新增风险差的限额；`risk_cap` 是跨整个计划的误放行风险上限。
- **配对与方向**：同一独立标本在同一工位内只计一次两版配对（同一 `specimen` 多次扫描时取 `(acquired, id)` 最早的代表观测）。两项指标分别为“错误的自动判定”与“转入人工/无支持去向”的二值不利事件，保留差值方向 `d = a_candidate - a_incumbent ∈ {-1,0,+1}`。报告公布 2×2 配对计数（`both` 共同不利、`old_only` 原版独发即候选修复、`new_only` 候选独发即新增、`neither` 共同无事）、方向计数、点估计风险差与单侧上界。
- **有限样本上界**：默认 `exact_paired`，对 `p₊=P(d=+1)`、`p₋=P(d=-1)` 分别取单侧 Clopper–Pearson 精确二项界并把单元 α 对半：`UCB(θ) = CP_U(n₊,n;α/2) − CP_L(n₋,n;α/2)`，对风险差 `θ=E[d]` 有有限样本覆盖保证；可选 `method: "hoeffding"`（`d̄ + √(2 ln(1/α)/n)`）。不假设两项指标或工位相互独立。
- **风险额度记账**：`W` 工位 × `M=2` 指标 × `K` 核验时点共 `WMK` 个检验单元。默认 `equal_cell` 方案每单元 `α = risk_cap/(WMK)`，每个核验的总额度 `q_k = risk_cap/K`；也可用 `allocation: {"scheme":"look_quotas","quotas":[...]}` 预分各核验额度（之和不得超过 `risk_cap`）。额度表在创建回执 `budget` 中公布，并随每次核验报告的 `budget`/`quota` 再次公布；由联合并事件界，跨工位、指标、核验时点的误放行概率不超过 `risk_cap`。
- **状态机**：`tick < through` 返回 `wait/window_open`；窗口已关但队列内真值未齐返回 `wait/truth_pending`，核验指针 `look_index` 不前进、不消耗单元额度；同一截点的重复查询返回同一文档（不新增修订事件）。某次核验中所有工位的两项 `UCB ≤ 限额` 且 `min_pairs` 与校准支持满足时，计划立即 `promoted` 并把 `active_release` 切到候选，后续预定时点不再评估；不能确认则 `continue` 并累计到下一时点；最后一次仍未满足时状态为 `retained`，`active_release` 保持原版。晋升后仍可用 `rollback` 回滚。
- **证据取回**：`GET .../rollouts/{rollout}` 的 `current` 含完整 `budget` 与当前报告，`history` 含每次观测的报告（`cells` 中逐单元给出配对计数、`alpha`、`upper_bound`、`bound_detail`、限额与达标位，`checks` 给出未满足条件）；`GET .../rollouts/{rollout}/ledger` 返回同一证据渲染的 Markdown 台账。`python3 -B -m scripts.verify_workbench confidence` 会把示例计划的台账渲染到 `reports/confidence_ledger.md`。

置信模式的自动化验证：

```bash
python3 -B -m scripts.verify_workbench confidence   # HTTP 端到端六组场景 + 重启持久化
python3 -B -m unittest discover -s tests            # 16 个统计/状态机单元测试
python3 -B scripts/validate_risk_guarantee.py 2000   # 蒙特卡洛覆盖/FWER/功效（约 9 秒）
```

蒙特卡洛（种子 20261208，W=2×M=2×K=3，cap=0.05）：全局零假设且两项指标相关系数注入 ρ=0.6 时，2000 个计划零误晋升，经验 FWER 的 95% Clopper–Pearson 上界为 0.0015；单元覆盖经验值 1.00（名义 0.99）；候选真实优 0.10 时功效 0.995。
