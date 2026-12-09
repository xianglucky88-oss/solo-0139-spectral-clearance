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

### 双原料定量试批

分类分数不能回答限用原料最多占多少。新增的双原料定量工作流在已知训练片
质量比例、纯料参考片可缺席的条件下，用最小二乘交付总平方残差最小的两份
纯料参考谱；训练比例恒定、参考谱不可识别时明确声明。独立校准片按
「各仪器各波段最大绝对偏差」给出偏差限额，缺校准不得判达标；再结合每片
质量与整批领料比例范围，返回每片限用料占比的最小/最大可达端点，并区分
无解试片与单片可行但整批不相容——整批无解时不出具单片达标结论。

```bash
# 11 组检查：Fraction 独立预言机精度（<=1e-8，实测 ~1e-16）、
# 顺序/等价质量单位不变性、缺校准、比例不可识别、无解、整批不相容、
# 批约束投影、边界归类、HTTP 与 CLI。
python3 -B -m scripts.verify_quantitative all

# 导出内置确定性演示包，求解并查看报告
python3 -B -m spectragate.quantitative --example --output examples/dual_material_quantitative.json
python3 -B -m spectragate.quantitative --input examples/dual_material_quantitative.json
```

服务启动后可打开 `http://127.0.0.1:8080/quant.html`，或调用
`GET /api/quantitative/example` 与 `POST /api/quantitative/evaluate`
（别名 `/api/quantmix/evaluate`、`/api/dual_mix/evaluate`）。
完整契约见 [`QUANTITATIVE_SPEC.md`](QUANTITATIVE_SPEC.md)。原单材质
分类试批的十条工作流与 `scripts.verify_workbench` 保持兼容。

### 封存模型的分阶段灰度放行

通过 `POST /api/studies/{id}/rollouts` 创建计划。请求给出 `incumbent`、`candidate` 两个已封存版本的 ID，以及按 `through` 严格递增的 `stages`。每段配置 `min_pairs`、`max_extra_errors` 和 `max_extra_reviews`。

- `POST /api/studies/{id}/rollouts/{rollout}/observe` 接收 `expected` 和 `tick`。阶段结束后仍等待已发出预测的真值全部揭晓。按工位计算净新增错误率与复核率，并检查最低支持数。只有最后一段通过后，计划的 `active_release` 才切换到候选。
- `POST /api/studies/{id}/rollouts/{rollout}/rollback` 接收 `expected` 和 `reason`。已晋升的计划可恢复原放行。过期版本返回 HTTP 409。
- `GET /api/studies/{id}/rollouts/{rollout}` 返回当前状态和历史。候选使用原有封存模型和校准结果。灰度指针属于该计划，可供调用方读取消费。

使用 `python3 -B -m scripts.verify_workbench` 重放正常与失败场景。
