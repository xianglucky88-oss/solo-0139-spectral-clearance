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

## 多工位联邦试验（原始光谱留在工位本地）

训练、校准（同一仪器的校准样本可由多个工位分别保管）与试批光谱分布在多个
工位时，工作台可通过 `spectragate.federation` 协调**同一场试验**：工位只在
本地读取原始光谱并回传充分统计量、校准分数与逐样本预测，协调端聚合出与集中
路径同一公式的模型、跨工位合并的仪器秩阈值和试批报告。与同数据、同配置的
集中结果对照，各样本材质概率绝对误差不超过 `1e-8`（演示拆分实测约
`4e-15`），复核去向与放行状态完全一致。

端到端验收（三工位、折镜台校准跨两工位、未交齐阻断、重启持久化、关闭全部
服务后用工位本地封存件离线判定新光谱）：

```bash
python3 -B -m scripts.verify_distributed all
python3 -B tests/test_federation.py
```

工作台启动后即可使用 `/api/federation/*`（别名 `/api/distributed/*`）：

```bash
# 启动工位代理（原始光谱目录在工位本地）
python3 -B -m spectragate.federation serve --data-dir /data/station-alpha --port 8901
# 登记工位 → 建试验 → 运行 → 封存
curl -s -X POST 127.0.0.1:8080/api/federation/stations \
  -H 'Content-Type: application/json' \
  -d '{"station_id":"station-alpha","name":"工位甲","base_url":"http://127.0.0.1:8901"}'
curl -s -X POST 127.0.0.1:8080/api/federation/trials -H 'Content-Type: application/json' -d '{
  "name":"多工位同场试验","station_ids":["station-alpha","station-beta","station-gamma"],
  "shrinkage":0.35,"alpha":0.12,
  "policy":{"min_coverage":0.8,"max_review_rate":0.55,"min_automatic_accuracy":0.8,"min_rows":12}}'
curl -s -X POST 127.0.0.1:8080/api/federation/trials/<id>/run
curl -s -X POST 127.0.0.1:8080/api/federation/trials/<id>/seal
```

已登记工位数据未交齐时 `GET /api/federation/trials/<id>` 显示
`status:"incomplete"` 与缺失明细，`run`/`seal` 返回 `409`，取不到封存件。
放行后把封存件 JSON 复制到工位，即可在所有对端离线时判定本地新采光谱：

```bash
python3 -B -m spectragate.federation classify \
  --seal /data/seals/release-<hash>.json --spectrum /data/new-spectrum.json
```

完整协议、接口与 Python API 见 [`DISTRIBUTED.md`](DISTRIBUTED.md)。
