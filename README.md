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

### 反射读数单位

同一反射率在报告上可能写成小数 `0.125` 或百分数 `12.5%`，工作台允许两种写法在同一光谱包内混用：

- 顶层可选 `unit` 声明整包默认读数单位，取值 `decimal`（小数）或 `percent`（百分数）。
- 每条样本可用 `unit` 覆盖整包默认值；`values` 仍按声明单位解释。百分数也支持字符串写法（如 `"12.5%"`），但字符串写法不能与 `decimal` 单位同时出现。
- 样本显式 `"unit": null` 表示读数单位待确认。该光谱保留原始读数并标记 `pending`，在确认前不能用于训练、校准，也不会被自动放行。
- 历史数据包（没有任何 `unit` 字段）按小数读数兼容导入。

导入后所有读数统一规范为小数刻度参与计算，原始读数（`raw_values`）与单位（`unit`）原样保存在试批产物中。`GET /api/studies/{id}/samples` 可逐条取回原始读数、单位与确认状态，服务重启后仍然可查。

待确认光谱通过 `POST /api/studies/{id}/units`（请求体 `sample_id`、`unit`）补登单位；确认记录持久化，重复确认或确认已声明光谱会被拒绝。确认前试批评估将这些光谱标记为 `unit_pending` 去向，门禁以 `unit_pending` 原因阻断封存。

### 封存回执的离线判定

历史训练数据下线后，仅凭封存回执即可判定新增光谱：`POST /api/releases/{id}/judge`，请求体给出 `sealed_unit`（封存数据采用的读数单位）与 `samples`。每条新光谱可自带 `unit`（小数或百分数，也支持百分号字符串），省略时按封存单位解释；显式 `null` 保持待确认、不自动放行。判定只读取回执内嵌的模型与校准，不依赖原始试批，也不会改动原放行回执。

请求体最大 8 MiB。每包 6–6000 次观测、2–64 个波段、2–16 个训练类别，训练每类至少有两条观测。校准和试批使用训练中已有的标签。演示数据由固定随机种子生成，反映演示业务流程。

## 验证

下面的命令创建临时 SQLite 文件，从本地 HTTP 入手检查所有工作流。`PROJECT_SPEC.md` 记录各接口与指标语义。正式测试套件延后。

```bash
python3 -m scripts.verify_workbench all
docker run --rm --network none spectral-clearance python -m scripts.verify_workbench all
```

读数单位相关的三条有界检查可单独运行：`mixed_units`（小数与百分数混用的等价性，逐项概率误差不超过 1e−8）、`unit_pending`（待确认光谱的阻断、确认与重启持久化）、`release_judge`（封存回执离线判定且原回执不变）。

### 封存模型的分阶段灰度放行

通过 `POST /api/studies/{id}/rollouts` 创建计划。请求给出 `incumbent`、`candidate` 两个已封存版本的 ID，以及按 `through` 严格递增的 `stages`。每段配置 `min_pairs`、`max_extra_errors` 和 `max_extra_reviews`。

- `POST /api/studies/{id}/rollouts/{rollout}/observe` 接收 `expected` 和 `tick`。阶段结束后仍等待已发出预测的真值全部揭晓。按工位计算净新增错误率与复核率，并检查最低支持数。只有最后一段通过后，计划的 `active_release` 才切换到候选。
- `POST /api/studies/{id}/rollouts/{rollout}/rollback` 接收 `expected` 和 `reason`。已晋升的计划可恢复原放行。过期版本返回 HTTP 409。
- `GET /api/studies/{id}/rollouts/{rollout}` 返回当前状态和历史。候选使用原有封存模型和校准结果。灰度指针属于该计划，可供调用方读取消费。

使用 `python3 -B -m scripts.verify_workbench` 重放正常与失败场景。
