# 存量客户画像：建模方法与配置

本文件说明 `scripts/modeling.py` 的公开接口、八种候选算法、发布门槛、本地/MCP 数据映射和可复现验证。模型只在用户明确选择建模任务后运行；只做概览时返回 `未运行`，不训练。

初始画像中的 `dimension_discovery` 是**现有名单的描述性探索**，无需另开模型。它回答“哪些条件在同一批主体上一起出现、下一次走访该问什么”，不验证“符合条件就更优质”。若要验证后者，需定义带日期的真实结果（如日均存款、复购或交付毛利），有可比对照且特征可知时间早于结果，再使用下面的分类／回归流程。不能把探索时挑中的组合当成独立验证。

## 1. 入口与状态

```python
from modeling import evaluate

models = evaluate(report, rows, settings)  # list[dict]
report["core_analysis"]["models"] = models
```

- `report`：标准报告；读取 `core_analysis.profiles/mappings/topics/evidence/coverage`。
- `rows`：输入行；只读取明确配置的 `row.local` 列。一企一行，先确权去重。
- `settings`：显式任务、方法、授权、特征、目标、切分和验证配置。

状态值只有四个：

| 状态 | 含义 | 是否可发布逐企结果 |
|---|---|---|
| `未运行` | 未指定任务、缺少授权/目标/特征/时点、或未达到**发布前**样本门槛；没有拟合 | 否 |
| `仅探索` | 已运行，但聚类本身无结果验证，或稳定性/验证只达探索标准 | 否（只可展示群/规则/验证摘要；稳定群可另给 `assignments`） |
| `通过验证` | 监督模型达到发布前门槛，并在最终留出集超过简单基线 | 是，且只在样本、期间和特征值域覆盖内 |
| `不采用` | 达到发布前门槛并完成了验证，但未超过简单基线、稳定性不足或缺乏可复现性 | 否 |

**发布前门槛不是“建议后补”**：不达标就不拟合，绝不先训练再解释。分群/组合先报独立主体数和门槛（例如“2 家 < 100 家”），再报特征缺口；不以“缺少 JSON 特征”掩盖样本不足。

## 2. 八种候选方法

| task | method | 说明 | 数据要求 |
|---|---|---|---|
| `cluster` | `kmeans` | K-Means，量纲标准化，按轮廓系数选 k | 数值特征为主；有效主体≥100 |
| `cluster` | `gower_kmedoids` | Gower 距离（数值/类别/多值集合，缺失维度按对重归一）＋K-Medoids 真实中心代表点 | 混合特征；有效主体≥100，距离矩阵≤`max_distance_subjects`（默认 2000） |
| `cluster` | `hdbscan` | HDBSCAN 密度聚类，允许未归群 | 数值、低维；有效主体≥100，`min_cluster_size`≥20 |
| `association` | `fp_growth` | 本地 FP-Tree 频繁项集＋关联规则，按主体计支持度 | 类别/多值特征；相关字段可判断主体≥100 |
| `classify` | `logistic` | 正则化逻辑回归，稀疏标签，训练折内选 C | 真实类别目标；训练每类≥30、留出每类≥10 |
| `classify` | `gradient_boosting` | HistGradientBoosting 分类，固定参数，比较非线性/交互 | 同上，同一目标与切分 |
| `regress` | `ridge` | 岭回归，训练折内选 alpha，原单位报告 MAE | 真实、同单位连续值；N≥200、留出≥40 |
| `regress` | `random_forest` | 随机森林回归，固定种子，比较非线性/交互 | 同上，同一目标与切分 |

`method="auto"` 只选一种：数值特征聚类选 K-Means，混合特征选 Gower＋K-Medoids；监督任务选逻辑回归/Ridge。需要非线性对照时，显式用 `methods:["ridge","random_forest"]` 或 `methods:["logistic","gradient_boosting"]`，它们在同一目标、同一固定切分上比较，不是八种全跑。

别名接受：`k-means`、`kmedoids`、`fp-growth`、`logistic_regression`、`gbdt`、`rf` 等。

## 3. 样本门槛与状态判定

| 任务 | 发布前门槛（不达标 → `未运行`，不拟合） | 拟合后判定 |
|---|---|---|
| 聚类 | 有效独立主体≥100；候选群数 k≤min(8, N//20)；每个发布群≥20 家 | 重采样 ARI≥0.5 才有结果；≥0.6 才 `adoptable:true`；≥0.5 且<0.6 为 `仅探索`、`adoptable:false`；<0.5 或无法评估 → `不采用`。聚类始终不标 `通过验证` |
| 组合挖掘 | 相关字段可判断主体≥100；组合支持度≥10 家且≥5% | 排除单一集团驱动、同义/层级必然共现、保留半样本未复现的组合；有规则→`仅探索`，无规则→`不采用` |
| 分类 | 每个目标类别总数≥40（才能切出训练30+留出10）；切分后训练每类≥30、最终留出每类≥10；否则 `未运行` | 留出平衡准确率至少比“多数类/可选业务规则”中较好的基线高 0.05，且二元 ROC-AUC≥0.55；否则 `不采用`。留出通过但训练折 CV 增益<0.02 或波动>0.2 → `仅探索` |
| 回归 | N≥200 且有真实目标；最终留出≥40；否则 `未运行` | 留出 MAE 相对“训练中位数/上期值”中较好基线改善≥5%；否则 `不采用`。整体改善≥5% 但剔除头部 5% 大客户后<5% → `仅探索` |

补充：

- 计数单位是**已确权独立主体**；门店、岗位、企业月记录、合同明细不增加客户数。
- 目标缺失、未披露、目标月缺报、历史未知一律保持未知，不填 0、不当反例，不进入监督样本。
- 聚类用全部有效主体拟合；其重采样稳定性每次重新拟合预处理。监督任务的插补、编码、缩放和参数选择只拟合训练折，最终留出只评一次。
- 组间相关不解释为因果；未通过验证不输出逐企类别或估值。

## 4. `settings` 配置

### 4.1 顶层

```json
{
  "task": "regress",
  "method": "ridge",
  "methods": ["ridge", "random_forest"],
  "seed": 20250601,
  "authorization": {"local_data": true, "target": true},
  "files": [],
  "features": {},
  "target": {},
  "split": {},
  "validation": {},
  "cluster": {},
  "association": {},
  "baseline": {},
  "debug": false
}
```

- `task`：`cluster|association|classify|regress|none`；缺省/`none` 返回一条 `未运行`，不训练。
- `method` 或 `methods`：二选一；`methods` 必须属于同一任务。
- `seed`：固定种子，默认 `20250601`；所有重采样、切分和模型使用它或其确定派生值。
- `authorization.local_data`：任何本地列/本地文件/本地目标都要求为 true。
- `target.authorized`：任何目标（含 MCP 历史目标）必须为 true。
- `debug`：仅用于开发；为 true 时错误结果可能带异常类型/简短调试串，生产保持 false。

### 4.2 本地 CSV/XLSX 文件（可选）

`row.local` 优先；确实需要独立文件时，文件必须是用户显式授权、CLI 已 `--allow-file` 的 CSV/XLSX：

```json
{
  "files": [{
    "id": "crm",
    "path": "/absolute/authorized/customers.xlsx",
    "format": "xlsx",
    "sheet": "客户",
    "header_row": 1,
    "key": {"kind": "social_credit_code", "column": "统一社会信用代码"},
    "authorized": true
  }]
}
```

`key.kind`：`row_id`（默认列名 row_id）、`local_column`、`social_credit_code`、`enterprise_name`、`subject_id`。名称/信用代码只做精确归一匹配，不做模糊匹配；文件内重复键不会任取一条，相关值按缺失处理。模型输出只保留文件名和 `sha256:` 摘要，不写绝对路径；CLI 对每个路径要求 `--allow-file`。

### 4.3 特征

```json
{
  "features": {
    "as_of": "2025-01-31T23:59:59Z",
    "as_of_column": null,
    "local_columns": [
      {"name": "annual_sales", "column": "2024年销售额", "type": "numeric", "unit": "万元"},
      {"name": "channel", "column": "渠道", "type": "categorical"},
      {"name": "tags", "column": "业务标签", "type": "set", "delimiters": [",", "，", ";", "；", "、"]}
    ],
    "profile_fields": ["industry", "size", "province"],
    "mcp_topics": [
      {"name": "store_count", "topic": "estore", "field": "store_count", "type": "numeric", "unit": "家"}
    ],
    "mcp_evidence": [
      {"name": "patent_activity", "aggregation": "count_records", "topic": "technology",
       "product_id": "<route product_id>", "source_field": "<evidence source_field>",
       "business_time": {"month": "2025-04"}, "statuses": ["observed"],
       "as_of": "2025-05-01T00:00:00Z", "unit": "件"}
    ],
    "max_features": 24,
    "forbidden": ["customer_role"]
  }
}
```

- `local_columns` 使用 `row.local` 的列；也可加 `"file":"crm"` 从已授权文件取。`type` 可为 `numeric|categorical|set`；未填时数值/类别自动判断，但监督任务建议显式。
- `profile_fields` 读取报告画像；`keywords` 自动按多值集合处理。
- `mcp_topics` 从 `core_analysis.topics` 取字段，重复时用 `aggregate: first|sum|mean|max|min`。
- `mcp_evidence` 从 `core_analysis.evidence` 聚合：`count`、`count_records`、`sum`、`mean`、`max`、`min`、`latest`、`distinct_values/set`；可限定 `topic/product_id/source_field/business_time/statuses`。历史目标下**必须**有 `as_of`，聚合时会剔除 `acquired_at > as_of` 的记录。
- `as_of`：单个 RFC3339/ISO 时间，表示全部本地特征在该时点前已可得。历史监督任务必须有 `as_of` 或 `as_of_column`。
- `as_of_column`：从 `row.local` 取每行“特征可得时点”列；缺失、无法解析或不早于结果期起始的主体被剔除并在 `sample`/`target.missing` 计数。不要用结果期列冒充特征可得时点。
- `forbidden`：额外禁止作为特征的列名。目标列、身份列自动禁止。
- **未手选特征时的无监督默认**：`task=cluster/association` 且完全未配置特征时，自动从已授权报告画像采用 `industry/size/province/city/keywords/main_business`，并从 `core_analysis.topics` 采用覆盖足够的数值字段（最多 6 个）；标识、名称、代码、时间/期间列不采用，本地文件和 `row.local` 不会因为“自动”而被隐式读取。`method=auto` 会据此在 K-Means 与 Gower＋K-Medoids 间选择；显式 `kmeans` 仍只接受数值特征。自动采用和忽略都会写入 `warnings`/`features`。
- 新增专题的数值指标也可作为 `mcp_topics` 特征，但必须按字段原义使用：对外投资累计总数不是本期间新增；推广竞品/链接数不能生成“推广花费”或“销售额”目标；官网标记数和法律/经营异常记录数不能当作授信结论或信用评分。没有来源字段支持的花费、销售额、转化率与信用风险目标一律不构造。

### 4.4 本地目标：独立定义、单位、时间

```json
{
  "target": {
    "source": "local_column",
    "authorized": true,
    "kind": "numeric",
    "column": "2025年已核实销售额",
    "definition": "2025-01-01至2025-12-31财务确认的含税销售额，不含未确认订单",
    "unit": "万元",
    "time": {"kind": "column", "column": "结果年度"},
    "known_at": {"kind": "column", "column": "数据取得日"},
    "valid_range": [0, 100000000]
  }
}
```

- `definition`、`unit`、`time` 三者缺一不可；时间可写 `{"kind":"fixed","value":"2025-12-31"}` 或 `{"kind":"column","column":"结果期"}`。
- `time` 支持 `YYYY`、`YYYY-MM`、`YYYY-MM-DD`；时间列缺失的主体目标未知。
- `kind="categorical"` 时 `unit` 可写“类别”，配 `positive_label` 便于二元指标。
- `known_at` 可选；若存在，记录每主体的结果取得时点。
- 文件目标：`"source":"file_column"`，加 `"file":"crm"`；特征用同一 `files` 配置。
- 目标列不得同时作为特征（包括改名后的同一源列）；发现即 `未运行`。

### 4.5 MCP 可比店铺历史目标（固定店铺、向前月份）

```json
{
  "target": {
    "source": "mcp_estore_sales",
    "authorized": true,
    "kind": "numeric",
    "definition": "冻结店铺集合的次月店铺销售额合计（仅接口覆盖的可比店铺）",
    "unit": "万元",
    "feature_month": "2025-04",
    "target_month": "2025-05",
    "coverage_month": "2025-04",
    "feature_as_of": "2025-05-01T00:00:00Z",
    "product_id": "684ad781d4819127431f9ff8",
    "shop_list_product_id": "684ad781d4819127431fa004",
    "sales_field": "shopSalesAmountSumMth",
    "yoy_field": "shopSalesAmountSumMthYoy",
    "platform_field": "platform",
    "shop_id_field": "shopId",
    "min_shops_per_subject": 1
  }
}
```

语义（代码逐条执行）：

1. `coverage_month` 必须等于 `feature_month`。店铺集合只从该月**企业店铺明细**证据冻结；不用目标月或当前店铺补集。
2. 特征只取 `feature_month` 的店铺销售，且每条证据 `acquired_at ≤ feature_as_of`。`feature_as_of` 必须不早于特征月结束、且不晚于目标月开始；晚取得的历史快照不能当作当时已知特征。
3. 目标只取 `target_month` 的同一冻结店铺。目标记录必须在目标月结束后取得；目标月缺报的店铺使该主体目标未知，绝不用当前月或相邻月替代、也不把缺报填 0。
4. 冻结店铺中任一店缺特征月或目标月可判读销售 → 该主体目标未知（`target_shop_month_missing` / `feature_shop_month_missing`）。
5. `target_month` 必须是已结束的历史月份且严格晚于 `feature_month`；否则 `未运行`。
6. 单位固定“万元”，不做静默换算；单位缺失的销售记录不参与。
7. 自动特征（均来自 `feature_month`）：`sales_current_month`、`shop_count`、`avg_shop_sales`、`max_shop_sales`、`platform_count`、`sales_yoy_mean`、`sales_concentration`。也可叠加经授权的本地/证据特征，但必须写 `features.as_of` 并早于目标月开始。
8. `kind="binary_increase"` 时标签为 `目标月合计 > 特征月合计`（严格大于）；相等算未增长。
9. 该目标只描述**接口覆盖的可比店铺**，不是企业总营收、市场转化率或客户向用户采购额。

报告中的 `target` 摘要会保留 `feature_month/target_month/coverage_month/feature_as_of/store_coverage/point_in_time/coverage`，便于复核。

### 4.6 切分

```json
{
  "split": {
    "mode": "auto",
    "test_fraction": 0.25,
    "group_source": "none",
    "group_column": null,
    "group_verified_org": false
  }
}
```

- `mode="auto"`：有≥2个结果期 → 向前时间切分（训练期严格早于留出期）；否则按独立主体固定种子切分。
- `mode="time"`：只按结果期向前切分；不满足门槛 → `未运行`。
- `mode="group"`：仅当 `group_source="local_column"`、`group_verified_org=true` 且 `group_column` 已由用户明确声明为可核实组织字段时，才按组织留出。报告画像里的 `profile.group_id`、`user_group/rule_group`、营销客群和重叠自定义群**不会**当作组织集团 ID。
- `mode="random"`：固定种子按独立主体切分；类别任务分层。不能替代按组织留出的泛化检验，`limits` 会写明。
- `test_fraction` 只是起点；分类会先保证训练每类≥30/留出每类≥10，回归至少留出40。自动模式会记录每次尝试的 `gate_attempts`；没有切分同时达门槛 → `未运行`。
- 缺少结果期的主体不能进入向前时间切分；不会把它们塞进训练或测试来凑数。

### 4.7 其他控制

```json
{
  "validation": {
    "max_subject_missing_ratio": 0.5,
    "min_gain_balanced_accuracy": 0.05,
    "min_roc_auc": 0.55,
    "min_gain_mae_relative": 0.05,
    "head_fraction": 0.05,
    "C_grid": [0.03, 0.1, 0.3, 1.0, 3.0],
    "alpha_grid": [0.01, 0.1, 1.0, 10.0, 100.0]
  },
  "cluster": {
    "max_clusters": 8,
    "min_cluster_size": 20,
    "stability_bootstraps": 20,
    "max_distance_subjects": 2000,
    "max_subject_missing_ratio": 0.6,
    "max_feature_missing_ratio": 0.5,
    "weights": {"annual_sales": 1.0, "channel": 0.8}
  },
  "association": {
    "min_support_ratio": 0.05,
    "min_support_count": 10,
    "min_confidence": 0.5,
    "min_lift": 1.2,
    "max_items": 3,
    "max_group_share": 0.8,
    "exclude_pairs": [["industry=制造业", "industry=制造业-通用设备"]]
  },
  "baseline": {
    "persistence_feature": "sales_current_month",
    "rule": {"feature": "annual_sales", "operator": ">=", "threshold": 3000, "positive_label": "增长"}
  }
}
```

隐藏阈值不能放宽设计门槛：关联支持度最多只能收紧（≥10 家且≥5%）；聚类 k 不能超过 min(8,N//20)。

## 5. 特征、目标和泄漏防护

- 目标列、身份列（row_id、subject_id、企业名称、信用代码、group_id 等）不得作为特征；本地特征别名指向目标源列也会被拦。
- 历史监督必须有可审计特征时点：本地目标要求 `features.as_of` 或 `features.as_of_column`；MCP 证据特征要求 `as_of`；MCP 目标使用 `feature_as_of` 过滤 `acquired_at`。
- 同一结果期或更晚的“特征”、目标月目标字段、直接由目标生成的列，均视为泄漏；检测到配置泄漏返回 `未运行`，不拟合。
- 训练折上再做保守的单特征泄漏筛查：二元分类单特征 AUC≥0.999/≤0.001、类别值一一对应目标、回归单特征 |r|≥0.999，返回 `未运行`（疑似目标泄漏）。
- 目标缺失不填补；特征缺失用训练折中位数/众数/稀有类别归并，不使用“是否缺失”本身作为特征，避免模型只学资料完整度。
- 分类/回归预处理管线每次都只在训练折 `fit`，再 `transform` 留出；参数选择在训练折交叉验证内完成，最终留出只评一次。
- 聚类无监督的全样本标准化不属于监督留出泄漏；重采样稳定性检验会在每次重采样重新拟合。

## 6. 基线、指标与判定

| 任务 | 指标 | 简单基线 |
|---|---|---|
| 分类 | 平衡准确率（主）、准确率、宏平均 F1、各类 precision/recall/F1/support、混淆矩阵；二元另报 ROC-AUC、PR-AUC；多类报 OVR 宏 AUC | 多数类；可选单特征阈值业务规则 |
| 回归 | 原单位 MAE、RMSE、R²、平均偏差；主要用 MAE | 训练目标中位数；可选上期/持续值（配置 `persistence_feature`，MCP 目标自动可用 `sales_current_month`）；另报剔除头部 5% 后的 MAE 改善 |
| 聚类 | 轮廓系数、每次 k、重采样两两 ARI、群规模、代表企业、群特征差异、与既有行业标签的描述性 ARI | 不适用；聚类永不 `通过验证` |
| 关联 | 支持家数/占比、置信度、提升度、条件占比、保留半样本复核、单一集团支撑占比 | 不适用；共现不是成交率 |

监督状态规则再说明：

- 分类：留出平衡准确率未超过较好基线 0.05，或 AUC<0.55 → `不采用`；通过但训练折 CV 增益<0.02/波动>0.2 → `仅探索`；否则 `通过验证`。
- 回归：留出 MAE 未改善较好基线 5% → `不采用`；整体改善但剔除头部大客户后不足 5% → `仅探索`；否则 `通过验证`。
- `通过验证` 只说明在本次样本、期间、特征值域和口径内优于简单基线，不是因果结论，也不外推到未覆盖规模段。

## 7. 输出条目

每个方法返回一个扁平 dict（JSON 安全；无时间戳，固定种子可复现）：

| 键 | 说明 |
|---|---|
| `status/task/task_label/method/method_label/seed` | 状态与任务标识 |
| `reason` | 中文可解释原因（不足、未通过、通过或拒绝原因） |
| `target` | 定义、单位、来源、期间、缺失原因、MCP 固定店铺/时点信息 |
| `sample` | 输入行、独立主体、目标已知/缺失、特征可用、排除原因、切分计数（部分在 `validation.split`） |
| `gates` | `{name, required, observed, passed, note?}` 发布前/验证门槛 |
| `validation` | `split`、`cv`、`holdout`（指标/基线/增益/混淆/子组误差）、`leakage_check`、`feature_effects`、`k_selection`/`stability`/`distance` 等 |
| `limits` | 业务和统计限制，必须随结果展示 |
| `warnings` | 数据缺口、切分回退、缺失处理等 |
| `features` | `{name,kind,unit,source,valid_count,missing_count,used,unused_reason?}` |
| `stable/stability` | 聚类重采样稳定性：稳定布尔与 ARI 详情；不稳定/无法评估不会输出 `assignments` |
| `clusters` | 每个模型群：规模、占比、代表企业、群特征差异 |
| `representatives` | 聚类代表企业；关联规则前几个示例主体 |
| `assignments` | 仅在稳定、`adoptable:true`、每群≥20 的聚类结果出现：`[{subject_id, cluster_id}]`；无用户身份/购买角色/价值标签；噪声点不分配 |
| `assignment_scope` | `count/unassigned_count/cluster_size_min/stability_ari/note` |
| `rules` | 关联规则：前置、后置、支持度、置信度、提升度、保留半样本复核、示例 |
| `excluded_rules` | 被排除的原因（支持不足、集团驱动、未复现等） |

聚类 `clusters[*].representatives` 只含 `subject_id/enterprise_name/industry/size/province/city/distance`（非敏感画像字段）；不返回原始客户备注、联系人、金额明细。

## 8. CLI 与确定性自检

```bash
python3 scripts/modeling.py \
  --settings settings.json \
  --report standard_report.json \
  --rows rows.json \
  --output models.json
# 使用外部 CSV/XLSX 时，每个路径都需显式允许：
# --allow-file /absolute/authorized/customers.xlsx
```

输出是模型条目列表；`--output` 原子写 JSON。CLI 只返回 0 表示执行完成，**不代表模型通过**；必须检查每个 `status`/`gates`/`reason`。

固定合成自检（不读客户数据、不联网、不读 `.env`）：

```bash
python3 scripts/modeling.py --self-check
python3 scripts/modeling.py --self-check --output /tmp/models_selfcheck.json
```

自检用固定 `seed=20250601` 生成 240 个合成主体：两个结果年度（用于向前时间切分）、3 个潜类、数值/类别/多值特征、数值和二元目标。八个方法各跑一次，输出一行方法/状态/原因，并在 JSON 中 `synthetic:true`。当前环境（sklearn 1.7.2）预期：

- `kmeans/gower_kmedoids/hdbscan` → `仅探索`，重采样 ARI 1.00，稳定群带 `assignments`；
- `fp_growth` → `仅探索`，有规则；
- `logistic/gradient_boosting` → `通过验证`，留出平衡准确率>0.5 且 AUC>0.55；
- `ridge/random_forest` → `通过验证`，留出 MAE 比持续值基线改善>5%。

自检门槛与真实数据完全一致；若换成不达标样本，应看到 `未运行` 而不是伪造拟合。若环境缺 sklearn/scipy/numpy，自检退出仍可能为 0 但每项显示 `未运行`，以状态为准。

## 9. 依赖与边界

- Python 3.10+；`scikit-learn==1.7.x`（提供 HDBSCAN）、`scipy`、`numpy`。
- 本地 XLSX 读取需要 `openpyxl`；CSV 用标准库。
- FP-Growth、Gower、K-Medoids 在本 Skill 内实现；不依赖 `mlxtend`、`sklearn_extra`。
- 不访问 MCP/上游、不读凭证、不读取 `.env`；MCP 证据只来自调用方传入的 `report`。所有中间产物和模型 JSON 由调用方写入 `output/<run>/`。
- 用户自定义重叠营销群不能当组织集团 ID，也不在模型结果中改写；`assignments` 只是模型簇编号，必须单列展示，不能与用户身份、购买角色或“高价值”混排。
