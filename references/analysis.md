# `analysis.py`：本地群体画像计算口径

`analysis.build_report(rows, views, meta)` 是纯函数：只读取名单行、已封存的证据与覆盖视图和调用方元数据，不访问 MCP、不训练模型、不写文件、
不渲染报告。HTML / Markdown / Excel / PDF 都由 `render_report.publish` 从同一份
返回值生成。

## 1. 输入

### `rows`

```python
{
  "row_id": "row_2",                 # 必填；缺失时按位置补 row_N
  "source_row_number": 2,            # 原表行号，保留
  "enterprise_name": "原表名称",      # 名称/信用代码至少一项
  "social_credit_code": "18位代码",
  "local": {"客户分组": "A"}          # 仅 intake 显式允许的本地列；可为空
}
```

`local` 不进入 profiles、客群、专题、Excel 或任何 API 事实字段。它只保留在
`core_analysis.local_labels`（渲染器会隐藏该键），供建模层读取；建模层也可直接
使用其传入的 `rows`。

### `views`

```python
{
  "identities": [...],   # 原名单行去向
  "candidates": [...],   # 候选，不等于确认主体
  "subjects": [...],     # 去重后的主体
  "evidence": [...],     # 已封存的证据行
  "coverage": [...]      # 已封存的覆盖行
}
```

通常使用列表；兼容历史分页对象时读取其 `records`。基础计划未执行
时五个键都为空列表，不伪造企业、行业、规模或覆盖。

### `meta`

```python
{
  "run_key": "...", "business": "...", "goal": "...",
  "mode": "dry-run" | "live",
  "stage": "overview" | "review" | "final",
  "snapshot_id": None | "snap_...",
  "generated_at": "RFC3339",
  "period": {"start_month":"2025-04","end_month":"2025-05",
             "observation_cutoff":"2025-06-30","max_months_per_entity":2},
  "selections": [{"topic":"estore","cohort_key":"电商经营客群",
                  "subject_ids":["subj_..."],"product_ids":["684ad..."]}],
  "complete": true,
  "run_history": [ ... ],
  "user_groups": [{"cohort_key":"战略客户","subject_ids":["subj_..."]}],
  "models": {"task":"none"}
}
```

`selections` 是用户已确认的深查范围；未出现在 `selections` 的产品不会被推断成
付费查询。`user_groups` 是用户提供的成员关系，原文保留，不与规则分群混写。

## 2. 输出骨架

顶层固定包含：

`report_type`（`customer_cohort_profile_analysis`）、`title`、`subject`、`abstract`、
`summary`、`executive_summary`、`metrics`、`caliber`、`core_analysis`、`insights`、
`data_source`。

- `subject` 是 dict，描述名单和业务，不捏造一家代表企业；包含
  `type=customer_cohort`、`enterprise_count=N`、`row_count`、`business`、`goal`、
  `cohort_count`、`as_of`、`snapshot_id`、`mode`、`stage`。
- `abstract` / `summary` 是字符串；`executive_summary` 是字符串列表。
- `core_analysis.models` 本模块写空列表；建模层写入评估结果后由 `compose_report`
  覆盖。
- `stage=overview` 是独立的描述统计。`core_analysis.base_portrait` 依次给出 `who`、`features`、`where` 三个回答，各自有 `title`、`summary`、对应的 `dimensions` 及 `cross_dimensions`。企业按名单内已确权主体去重；标签允许一企多值，交叉从同一主体实际计算。未知不记为“否”；注册地不是经营活动发生地。此模式不执行分群、业务推荐、专题分析或建模，不使用供应商业务信息。

### 哪些维度值得分析

选维度先看**业务问题、可观察字段和对照对象**，不按“接口字段有多少”排序。网页用于研究分析方法，不是企业数据源。以下是本 Skill 对 B2B 场景的应用；不能把企业公开行为当成它对供应商的购买行为。

| 想区分什么 | 证据和适用层级 | 读出什么，不能读出什么 |
|---|---|---|
| 同一登记行业里实际有哪些业务线索？ | 基础：国标行业大类 × 企业/产品来源标签，以主体去重；再看来源明确的经营角色 | 看标签是否反复出现在该行业、是否也常出现在其他行业；行业名和通用词本身不是有区分力的业务。生产型、销售型可兼有，不是主营收入分成。 |
| 名单更集中于哪种组织与经营阶段？ | 基础：法定形式、成立年份、明确规模档位；在同一行业内同时有规模和成立年限的企业上比较 | 中位成立年限与大中型占比可以揭示结构差异；成立时点不是成为客户的时间，不能据此称在增长、续费或流失。 |
| 技术及资质对多少企业有证据？ | 基础：逐项区分明确是、明确否和未披露；深查：专利、软著、标准、资质证书的历史记录 | 看到已披露能力的分布；单个认证不代表预算，证书数不等于竞争力。不同标记不能共用一个分母。 |
| 集中在一个城市的是哪类客户？ | 基础：同一主体的登记城市、区县与行业；深查：办公地址、生产场地、门店或订单目的地 | 区别名单的注册集中与实际经营布局；不能把市场规模、销售区域、集团采购地写成登记地址。 |
| 客户怎么生产、交付和触达市场？ | 按业务确认后深查：设备看工厂及产品；渠道服务看网店/渠道/推广及官网；工程看招投标和项目角色，外贸看已披露订单地区/时期 | 能区分“有生产证据”“有分销渠道”“有历史项目”等实际经营方式。不把官网配置叫技术栈，不从推广次数推成交或需求。 |
| 采购按项目还是持续复购、谁使用谁审批？ | 深查可见历史招投标或合同角色；需求、采购周期和决策链要由用户的成交复盘或访谈补全 | 总分公司关联不是集中采购证明。询问职能和流程，不搜集个人联系方式，也不从一个中标公告倒推所有采购。 |
| 客户为什么买、谁值得优先投入？ | 需用户授权的本地事实：购买用途／访谈；或同一客户键、观察期、订单日期、金额，必要时补毛利、回款或留存 | 分清规模、活跃、营收贡献与盈利。注册资本、融资、投资或诉讼均不是向用户采购的金额。缺交易或结果标签，停止在描述画像，不给优质名单。 |

研究依据：[OpenStax《Principles of Marketing》§5.2：B2B 市场细分](https://openstax.org/books/principles-marketing/pages/5-2-segmentation-of-b2b-markets)、[IBM SPSS：交易型 RFM 的数据要求](https://www.ibm.com/docs/en/spss-statistics/30.0.0?topic=analysis-rfm-scores-from-transaction-data)。不是将教材分类直接套作旷湖标签。

### `core_analysis` 表键

全部是扁平 dict 列表；渲染器和 Excel 按行消费。

#### `mappings`

每一条输入名单行恰好一行。常用键：

`row_id, source_row_number, enterprise_name, social_credit_code, outcome,
mapping_status, subject_id, match_basis, reason, candidate_ids[], evidence_ids[],
duplicate_of_subject, counted_in_N`

`outcome` 固定为 `matched | duplicate_row | ambiguous | unmatched | excluded |
not_queried`。同一主体有多行时，只有一行 `counted_in_N=true`；`duplicate_row`
仍保留 `subject_id` 但不重复计入 N。`not_queried` 表示试运行/无身份视图/未查询，
不写成“未匹配企业”。

#### `candidates`

`candidate_id, candidate_name, enterprise_name, row_id, name_id, credit_code,
social_credit_code, match_basis, match_reason, status, evidence_ids[]`

`status` 为 `selected | unresolved | rejected_unknown`；候选本身不进入 N。

#### `profiles`

每个已确认主体一行（`resolution_status` 不是 `unresolved`，去重后）。

`subject_id, enterprise_name, social_credit_code, industry, industry_l1/l2/l3/l4,
industry_code, size, size_source, province, city, district, registered_address,
keywords[], keyword_sources[], keywords_complete, keywords_truncated, group_id,
group_ids[], user_group, rule_group, user_groups[], rule_groups[], source_row_ids[],
resolution_status, duplicate_row_count, evidence_ids[], evidence_count, as_of,
found_time, found_year, age_years, enterprise_type, oper_status,
enterprise_classification, flags{}`

`industry` 优先二级行业。历史通用专题稿的 `size` 曾以辅助值补缺；七章组合稿只接受企业指标 `enterpriseSize` 的明确四档，工商 `calEnterpriseScale` 保留为独立的 `headcount_band`。不得把“有来源人数区间”计为“规模档位可判”。`profiles` 不含原始 CRM 列；组合稿的分群只指有定义和成员证据的群，不继承取数范围名称。

| 基础维度 | 如何形成可比较的展示项 |
|---|---|
| 登记行业、组织形式 | 行业门类和大类分列，不重复相加。组织形式只按登记类型归类，分公司不归入总公司；保留完整登记类型，不据此推断所有制。 |
| 规模与人数 | `size` 仅接受明确的大、中、小、微档。`headcount_band` 独立取来源人数区间，统一数字和区间写法，不改边界、不取中点、不将重叠来源区间拼成新的分档。同一企业两项都可能已知，分别报分母。 |
| 地域 | 省级简称按明确全称合并；城市简称仅在本省有明确对应时合并。区县按所在城市区分，`市辖区` 等占位不当作已定位到区县。保留原注册地址，不推断营业地点。 |
| 状态、关键词、日期 | 归并明确同义的在营状态，吊销与注销不混同；关键词只规整字宽、空白等写法，一企同词只计一次，不将近义服务合并。成立日期按来源精度展示，不将只有年份的记录写成元旦。 |

规整只作用于当前基础画像派生行。`profiles[].source_values` 保留被规整的原文，完整 API 记录在 `core_analysis.evidence`；无法归类的原值可以复核，不作为某个确定类别。报告、工作簿和 JSON 复用同一批统计行。

#### `members`

`cohort_key, subject_id, source, cohort_source_label, evidence_ids[]`

`source` 只有 `user_group`（用户确认分组）和 `rule`（规则/确认单选出的范围）。
成员是“客群键 + 主体”关系，一企可属多群；规则不能扩展确认主体。

#### `distributions` / `crosses`

每行：

`dimension, value, N, A, K, H, unknown_count, rate_known, rate_all, period,
cohort_key?, source_fields[], note`

- `N` 已确认独立主体数；基础分布的 `A=N`。
- `K` 能判断该值的主体数；`H` 该值的主体数；`H <= K <= A <= N`。
- 无法判断的单列 `value="未知"`，`K=None,H=None`，`unknown_count>0`；不按 0 计。
- 多标签（keywords / group）逐值计，合计可以大于 N。
- `crosses` 的 `dimension` 形如 `industry_l2×size`，`value` 形如
  `制造业 / 中型`；是实际交集计数，不是两个排行榜拼接。带 `cohort_key` 的行是
  客群内同口径分布，单独出现在客群章节。

#### `cohorts`

`cohort_key, title, source, rule, description, subject_ids[], N, differences[],
counterexamples[{subject_id,enterprise_name,why}], questions[], coverage_note,
representative_subject_ids[], evidence_ids[], evidence_ids_truncated,
ignored_subject_ids[]`

- `source="user_group"`：`meta.user_groups` 原文；成员只保留已确认主体，
  未确认主体另列 `ignored_subject_ids`，不扩群。
- `source="rule"`：确认单选出的范围或可解释规则。规则可以一企多群，不能超过已确认
  主体。
- 自动客群来源：本次业务主题词、跨行业共同标签、企业标签角色、已确认专题中有资料、
  行业门类/大类、规模、注册省份、高新技术标记。至少 2 家才成规则群；不按企业名称
  匹配；不强制凑群。
- `differences` 给本群与其余已确认主体的同口径计数/分母；`counterexamples` 给
  “同特征但不在本群”或“本群但没有该专题记录”的实际主体。`questions` 是下一次
  访谈/核实问题，不是销售机会。

#### `topics`

`row_kind` 三种：

- `summary`（整体或客群）：`cohort_key, topic, subject_id="", product_id,
  product_name, metric, value, unit, period, N, A, K, H, unknown_count,
  rate_known, rate_all, denominator, source_field, evidence_ids[],
  evidence_ids_truncated, note, scope_subject_count, selected_topic`
- `subject`（企业级明细）：同上，`subject_id` 有值，`N=A=K=1`，`H=1/0`，
  `denominator="该主体该指标；1=有该值"`。
- `product` 保留给渲染层的产品级扩展；本模块当前使用 `summary` + `subject`。

**A 的口径：** 显式选择产品的 A 是确认范围中的已确认主体，只排除 coverage
明确 `not_applicable` 的主体。查询错误、未查询、未返回页面、未披露都仍计入 A，
但**不计 K**、不当零。未选择的可选补充产品只统计实际有覆盖/证据的主体，不扩成
全名单。`scope_subject_count` 显示确认范围家数；`A=0` 时明确“不计算比例”。

**K/H：** K 是有 `observed`/`zero` 证据或 coverage `empty` 且可判断的**独立主体
数**；H 是有正/已观测记录的独立主体数，`H<=K`。多条记录不会把 H 撑高；记录条数
在单独 `metric="记录条数"` 行。`H=None` 表示没有可计算命中/未查询；真实零是
`H=0` 且 `K>0`。

字段状态严格区分：`observed`、`zero`、`not_disclosed`、`not_returned`、
`not_applicable`、`not_queried`、`truncated`、`error`。`truncated` 只用于
“已观察但不完整”的候选，不能充当完整计数或“无该项”反例。

覆盖产品：46 个产品中实际被选择或有证据/覆盖的产品；`PRODUCT_SPECS` 为每个有
业务意义的产品定义 1–18 个指标，按产品名匹配（见下文清单）。没有 spec 的产品
仍至少有 `专题覆盖` 与 `记录条数` 行，不会消失。

#### `evidence` / `coverage`

`evidence` 逐条保留冻结证据行，并补 `subject_id=entity_id`、`enterprise_name`
别名；不覆盖 `raw_value`、`display_value`、`unit`、`business_time`、`status`、
`quality_flags`。`coverage` 保留原覆盖行。两者都可通过 `evidence_id`、
`subject_id + product_id` 与 topics/profiles 连接。

#### `dimension_discovery` 与 `recommendations`

二者用途不同，不能把候选建议当作已验证的企业特征：

- `dimension_discovery.patterns[]` 是本地快照中的探索性共现：`title, finding, question, limit, H, K, N, subject_ids[], evidence_ids[]`。H 是所述范围内两项均有证据命中的独立主体数，K 是该范围内证据足以判断的独立主体数，N 是全名单已确权主体数。取一个特征子群作对照时，K 不是全名单的已知数；只有阳性记录时不能用 H/K 声称覆盖率或区分能力。不把未知填成零。
- `dimension_discovery.questions[]` 是邀请用户补全业务或判断口径的问题。在确认单的业务或目标处补充后先重新分析，不提交旧的深查选择。
- `recommendations[]` 只含下一步需要补证的 `cohort_key, topic, subject_ids[], product_ids[], question, reason`。每条对应名单内有相关信号的实际成员和一个具体产品；已查询（包括空结果和失败）的企业不因下一轮自动推荐而重查。清单可以为空，不削弱已经交付的基础画像。
- 行业、规模、注册地域、成立年份、企业类型和来源关键词等基础维度独立计算，不因没有专题、用户不确认或没有足够信号而消失。行业/地理嵌套等重复描述不算新增经营发现。历史冻结 JSON 没有该扩展块仍可原样渲染。
- 默认最多突出三条互不重复的经营共性、另提最多三项待补证范围，不为凑足数量降低门槛。名单达到 50 家时，至少要有 5 家直接命中才进入经营共性短名单。不同专题组合的两侧都须与业务相关，且期间可比；只有正面记录时只报已观察家数，不作“高于其余客户”的比较。备案、HTTPS、英文版等细节在有相应的明确问题时才进入候选；原始专题表不删减。

#### `local_labels`

`row_id, subject_id, labels{...}`。只保存 intake 明确允许的本地列，供建模层使用；
渲染器/工作簿不投影。

### `insights`

`title, finding, interpretation, cohort_key?, claim_type, evidence_ids[],
counterexample?, limitation?`。`claim_type` 使用
`observed | user_input | rule | hypothesis` 等，渲染器映射为接口事实/用户自报/
规则判断/待核假设。每条 finding 带分母或明确空白；不预测成交、不写“高价值”排名。

### `data_source`

`mcp_server, tools[], products[], snapshot_id, run_key, period, generated_at,
mode, stage, complete, as_of, sources[], quality_report`

`products` 区分 `used`（有实际调用覆盖或证据）与 `selected`（是否经确认）。
Skill 为未选产品标记的 `not_queried` 占位仅保存在覆盖账本，不算使用、适用主体或专题发现。
`topics_with_evidence` 只计算已确认且至少一项产品 `K>0` 的专题：真实零可判断，未查询、
错误或未披露不可判断。`quality_report` 至少包含：

`input_rows, mapped_rows, counted_rows, unique_subjects, profile_count,
unresolved_rows, ambiguous_rows, unmatched_rows, excluded_rows, duplicate_rows,
candidate_records, evidence_records, coverage_records, outcome_counts,
coverage_state_counts, evidence_status_counts, quality_flag_counts,
topics_selected, topics_with_evidence, topic_coverage, mixed_period_products,
base_field_known (含 keywords_truncated_subjects), core_field_coverage_pct,
denominator_checks, warnings, data_gaps, complete, mode, stage, snapshot_id,
as_of, period, dry_run, section_fill_rate`

`denominator_checks` 验证 `N == profiles == counted_in_N` 且成员去重主体不超 N。
比例一律用未舍入计数计算；零分母不出现百分比。

`refresh_quality(report)` 是公开函数，按固定 12 个 `core_analysis` 表键刷新
`total_sections`、`populated_sections`、`empty_sections`、`coverage_pct`、
`section_fill_rate`；`build_report` 返回前调用。主控制器在建模层填入
`core_analysis.models` 后再调用一次即可，函数会原地更新 `data_source.quality_report`，
不改动任何企业、证据或模型结果。`coverage_pct` 只表示“有内容的表键占比”，
不是数据准确率、字段覆盖率或通过率。

## 3. 专题产品与指标覆盖

按 `assets/product-routes.json` 的 46 个产品名定义：

- 基础：工商照面、企业标签、企业指标、关键词查询企业、企业行业（国标）、
  企业产品标签、企业简介
- 经营：工厂信息、工厂产品统计、企业渠道信息、企业招投标信息、
  企业经营关系图谱、建筑工程项目明细、建筑业项目合同信息、企业外贸数据明细、
  企业外贸订单地区、企业外贸出口趋势、企业旗下餐饮品牌门店、餐饮品牌门店统计、
  企业国内外网店概况、企业店铺明细、店铺月销售情况、软著明细、专利统计、
  行业标准信息、资质证书明细
- 横向：办公地址统计、办公地址明细、企业所属总公司查询、分支机构、
  企业经营规模、工商年报、社保信息、招聘明细、经营实力、融资信息、
  上市公司主营构成分析表详情
- 投资、推广、官网与风险：对外投资、推广情况、域名信息、企业官网信息、
  法律诉讼风险概况、经营异常

新增专题指标口径：

- `对外投资`：分别保留接口累计总数 `total`、已披露被投企业名称/数量、来源持股
  比例值、认缴金额（按来源币种分组）、被投企业经营状态、上市标记与成立日期。
  累计总数不按确认期间截断；认缴金额不是实缴、估值或投资收益；占股比例单位未在
  合同声明，不换算为百分比、不可相加。
- `推广情况`：只展示最后推广时间、推广渠道、推广竞品数量和推广链接数量。接口没有
  推广花费、曝光、点击、转化或销售字段；这些值一律不推断。
- `域名信息`：分别展示累计域名总数、已披露域名/网址、官网标记域名数与未标记域名数、
  备案号、审核日期范围，以及 `isHomePage` 官网标记。关联域名不等于官网；未标记不等于
  不属于该企业；有备案号或官网标记不等于归属已核验。
- `企业官网信息`：只把来源布尔模块（HTTPS、产品/试用、解决方案、客户案例、招商
  加盟、App、英文版、登录）作为已观察配置；在线客服和 400 电话不进入报告。
- `法律诉讼风险概况`：法院公告、立案公告、开庭公告、裁判文书、被执行人、失信被
  执行人、限制高消费七类分别统计累计总数与已取得记录数，并各自保留事件日期范围；
  七类不可相加，不生成“综合风险分”或授信结论。
- `经营异常`：接口累计数量（含历史已移出记录）、列入/移出原因、决定机关与日期分别
  展示；不等于当前仍在异常名录，也不推断信用风险。真实 `0` 与未查询/未披露保持不同状态。

关键边界：店铺销售只汇总接口覆盖的可比店铺（万元），不是企业总营收；外贸
金额为美元、重量为千克；专利/软著数量不等于竞争力；招聘不等于净增员；融资不等于
采购预算；上市主营拆分不能相加；注册/办公/销售/项目地不混用；工商快照不能还原
任意历史时点。对外投资累计总数和认缴金额不是本期间新增、实缴或收益；推广接口
没有花费与销售字段；关联域名不等于官网；法律与经营异常各类别独立，均不构成
信用风险评分或授信建议。

### 指标期间必须来自该指标自己的证据

- 每个专题指标的 `period` 只由**该指标实际使用的 evidence** 推导：年度序列字段
  用其 `business_time.year`，月度用 `statsMonth`，事件用事件日期。
- 累计/快照容器（例如 `patentTypeStat`、`patentDivAppLegalStat`，以及无业务时间的
  基础字段）不能借用同产品另一字段的首个年份，也不能用确认单期间兜底。写法为
  `资料快照（取得日 YYYY-MM-DD，非该年度计数）`。
- `专利统计` 必须分开：`patentTypeStat`/`patentDivAppLegalStat` 是累计快照；
  `patentTypeAppTimeStat.*` 与 `patentTypePubTimeStat.*` 的年度申请/公开按类型
  分别展示，**不把不同类型相加**。只有这些字段自身带年份时才可作年度数字。
- 同一产品同时含快照和年度字段时，产品级 coverage/记录数行的 `period` 为
  `混合口径：…`，`quality_report.mixed_period_products` 也会列出；具体指标行仍按
  自身证据的期间读取。
- 对外投资/域名/经营异常的根累计总数行只用根字段自身证据，期间为资料快照；法律
  诉讼风险概况的七类总数行也只看各自根字段，不借用窗口内明细的日期。窗口筛选后的
  记录数行另列，二者不能互相覆盖或相加。
- 不使用“以 X 为主/主导/最高”这类排序结论。摘要、洞察和客群差异一律列实际
  取值与 `H/K` 家数（并列时并列列出），不因排序第一就称主导。

## 4. 截断 JSON 标签（真实基础数据遇到的形态）

上游可能返回：

```json
{
  "source_field": "businessTags",
  "status": "truncated",
  "raw_value": null,
  "display_value": "[\"电商\",\"消费电子\",\"家"
}
```

处理规则：

1. 先尝试把整个 `display_value` 当 JSON 数组解析；成功才把完整列表当真。
2. 失败时只提取**带闭合引号**的 JSON 字符串项（`"电商"`、`"消费电子"`），
   用 `json.loads` 反转义；未闭合的尾巴（`"家`）不猜。
3. 绝不把 `[`、`"`、逗号或整段 JSON 当一个关键词；绝不把截断串拆成词。
4. 这些完整项可作为“已观察、非完整词表”的候选/证据，出现在
   `keywords`、`keyword_sources`、`keywords_truncated=true` 及客群 caveat 中。
5. 不能据此声称词表完整，也不能把它当作“无相关标签”的反例；纯不足保持未知。
6. 主题计数/`count_distinct` 遇到截断或 `page_limited` 时不提供完整计数；明细行
   只列可解析的完整候选并注明不完整。

## 5. 最小验收夹具（8 行 / 6 行映射 / N=5 / A=3 / K=2 / H=1）

下面可直接作为 `build_report` 的入参骨架。所有名称/代码/ID 均为虚构；证据 ID
只需满足本地字符串标识，不调用 MCP。

```python
ROWS = [
    {"row_id": "row_1", "source_row_number": 2, "enterprise_name": "甲企业", "social_credit_code": "91110000AAAAAAAAAA", "local": {"客户等级": "A"}},
    {"row_id": "row_2", "source_row_number": 3, "enterprise_name": "甲企业", "social_credit_code": "91110000AAAAAAAAAA"},
    {"row_id": "row_3", "source_row_number": 4, "enterprise_name": "乙企业", "social_credit_code": "91110000BBBBBBBBBB"},
    {"row_id": "row_4", "source_row_number": 5, "enterprise_name": "丙企业", "social_credit_code": "91110000CCCCCCCCCC"},
    {"row_id": "row_5", "source_row_number": 6, "enterprise_name": "丁企业", "social_credit_code": "91110000DDDDDDDDDD"},
    {"row_id": "row_6", "source_row_number": 7, "enterprise_name": "戊企业", "social_credit_code": "91110000EEEEEEEEEE"},
    {"row_id": "row_7", "source_row_number": 8, "enterprise_name": "待核商号"},
    {"row_id": "row_8", "source_row_number": 9, "enterprise_name": "未匹配商号"},
]
IDENTITIES = [
    {"row_id": "row_1", "mapping_status": "matched", "candidate_count": 0, "subject_id": "subj_a", "enterprise_name": "甲企业"},
    {"row_id": "row_2", "mapping_status": "matched", "candidate_count": 0, "subject_id": "subj_a", "enterprise_name": "甲企业"},
    {"row_id": "row_3", "mapping_status": "matched", "candidate_count": 0, "subject_id": "subj_b", "enterprise_name": "乙企业"},
    {"row_id": "row_4", "mapping_status": "matched", "candidate_count": 0, "subject_id": "subj_c", "enterprise_name": "丙企业"},
    {"row_id": "row_5", "mapping_status": "matched", "candidate_count": 0, "subject_id": "subj_d", "enterprise_name": "丁企业"},
    {"row_id": "row_6", "mapping_status": "matched", "candidate_count": 0, "subject_id": "subj_e", "enterprise_name": "戊企业"},
    {"row_id": "row_7", "mapping_status": "ambiguous", "candidate_count": 1},
    {"row_id": "row_8", "mapping_status": "unmatched", "candidate_count": 0},
]
SUBJECTS = [
    {"subject_id": "subj_a", "enterprise_name": "甲企业", "resolution_status": "deduplicated", "source_row_ids": ["row_1", "row_2"], "duplicate_row_count": 1, "cohort_keys": []},
    {"subject_id": "subj_b", "enterprise_name": "乙企业", "resolution_status": "confirmed", "source_row_ids": ["row_3"], "duplicate_row_count": 0, "cohort_keys": []},
    {"subject_id": "subj_c", "enterprise_name": "丙企业", "resolution_status": "confirmed", "source_row_ids": ["row_4"], "duplicate_row_count": 0, "cohort_keys": []},
    {"subject_id": "subj_d", "enterprise_name": "丁企业", "resolution_status": "confirmed", "source_row_ids": ["row_5"], "duplicate_row_count": 0, "cohort_keys": []},
    {"subject_id": "subj_e", "enterprise_name": "戊企业", "resolution_status": "confirmed", "source_row_ids": ["row_6"], "duplicate_row_count": 0, "cohort_keys": []},
]
CANDIDATES = [
    {"candidate_id": "cand_1", "row_id": "row_7", "name_id": "name_1", "enterprise_name": "待核商号有限公司", "match_reason": "keyword_match"},
]
```

基础证据（每个主体都有；`topic="base"`、`product_id` 为工商照面/企业指标/企业标签）：

```python
BASE_PID = "66dbccbec7a7e3460f5e613f"  # 工商照面
SIZE_PID = "67f395f086f49583db6a7939"  # 企业指标
TAG_PID = "669e531ce1fd7bff82321d8d"   # 企业标签
def base_evidence(sid, province, city, industry, size):
    return [
        {"evidence_id": f"ev_{sid}_prov", "entity_id": sid, "subject_id": sid, "product_id": BASE_PID, "topic": "base",
         "source_field": "addressValue.province", "source_record_id": f"root:{sid}", "display_value": province,
         "raw_value": province, "unit": "none", "business_time": {"granularity": "unknown"}, "acquired_at": "2026-07-20T00:00:00Z", "status": "observed"},
        {"evidence_id": f"ev_{sid}_city", "entity_id": sid, "subject_id": sid, "product_id": BASE_PID, "topic": "base",
         "source_field": "addressValue.city", "source_record_id": f"root:{sid}", "display_value": city,
         "raw_value": city, "unit": "none", "business_time": {"granularity": "unknown"}, "acquired_at": "2026-07-20T00:00:00Z", "status": "observed"},
        {"evidence_id": f"ev_{sid}_ind", "entity_id": sid, "subject_id": sid, "product_id": BASE_PID, "topic": "base",
         "source_field": "industry.secondIndustry", "source_record_id": f"root:{sid}", "display_value": industry,
         "raw_value": industry, "unit": "none", "business_time": {"granularity": "unknown"}, "acquired_at": "2026-07-20T00:00:00Z", "status": "observed"},
        {"evidence_id": f"ev_{sid}_size", "entity_id": sid, "subject_id": sid, "product_id": SIZE_PID, "topic": "base",
         "source_field": "enterpriseSize", "source_record_id": f"root:{sid}", "display_value": size,
         "raw_value": size, "unit": "none", "business_time": {"granularity": "unknown"}, "acquired_at": "2026-07-20T00:00:00Z", "status": "observed"},
    ]
EVIDENCE = []
EVIDENCE += base_evidence("subj_a", "广东省", "深圳市", "制造业", "中型")
EVIDENCE += base_evidence("subj_b", "广东省", "广州市", "制造业", "小型")
EVIDENCE += base_evidence("subj_c", "广东省", "东莞市", "制造业", "中型")
EVIDENCE += base_evidence("subj_d", "江苏省", "苏州市", "制造业", "小型")
EVIDENCE += base_evidence("subj_e", "上海市", "上海市", "批发和零售业", "微型")
# 真实基础数据中的截断标签：只取闭合的完整项；不把整段 JSON 当词。
EVIDENCE += [
    {"evidence_id": "ev_a_tags", "entity_id": "subj_a", "subject_id": "subj_a", "product_id": TAG_PID, "topic": "base",
     "source_field": "businessTags", "source_record_id": "root:subj_a", "display_value": '["电商","消费电子","家',
     "unit": "none", "business_time": {"granularity": "unknown"}, "acquired_at": "2026-07-20T00:00:00Z", "status": "truncated"},
    {"evidence_id": "ev_b_tags", "entity_id": "subj_b", "subject_id": "subj_b", "product_id": TAG_PID, "topic": "base",
     "source_field": "businessTags", "source_record_id": "root:subj_b", "display_value": "电商", "raw_value": ["电商"],
     "unit": "none", "business_time": {"granularity": "unknown"}, "acquired_at": "2026-07-20T00:00:00Z", "status": "observed"},
]
```

主题选择与证据/覆盖。这里是 `A=3, K=2, H=1` 的关键：

```python
SHOP_PID = "684ad781d4819127431f9ff8"   # 店铺月销售情况
LIST_PID = "684ad781d4819127431fa004"   # 企业店铺明细
META = {
    "run_key": "fixture", "business": "电商代运营服务", "goal": "识别可复用的店铺运营客群",
    "mode": "live", "stage": "final", "snapshot_id": "snap_fixture",
    "generated_at": "2026-07-20T00:00:00Z",
    "period": {"start_month": "2025-04", "end_month": "2025-04", "observation_cutoff": "2025-06-30", "max_months_per_entity": 1},
    "selections": [{"topic": "estore", "cohort_key": "电商经营客群",
                    "subject_ids": ["subj_a", "subj_b", "subj_c"],
                    "product_ids": [LIST_PID, SHOP_PID]}],
    "user_groups": [], "complete": True, "run_history": [], "models": {"task": "none"},
}
EVIDENCE += [
    {"evidence_id": "ev_a_sales", "entity_id": "subj_a", "subject_id": "subj_a", "product_id": SHOP_PID, "topic": "estore",
     "source_field": "shopSalesAmountSumMth", "source_record_id": "shop_1:2025-04", "display_value": "12.5",
     "raw_value": 12.5, "numeric_value": 12.5, "unit": "万元", "business_time": {"granularity": "month", "value": "2025-04"},
     "acquired_at": "2026-07-20T00:00:00Z", "status": "observed"},
    {"evidence_id": "ev_b_sales", "entity_id": "subj_b", "subject_id": "subj_b", "product_id": SHOP_PID, "topic": "estore",
     "source_field": "shopSalesAmountSumMth", "source_record_id": "shop_2:2025-04", "display_value": "0",
     "raw_value": 0, "numeric_value": 0, "unit": "万元", "business_time": {"granularity": "month", "value": "2025-04"},
     "acquired_at": "2026-07-20T00:00:00Z", "status": "zero"},
]
COVERAGE = [
    {"coverage_id": "cov_a_sales", "subject_id": "subj_a", "product_id": SHOP_PID, "topic": "estore", "state": "covered", "record_count": 1, "denominator_eligible": True},
    {"coverage_id": "cov_b_sales", "subject_id": "subj_b", "product_id": SHOP_PID, "topic": "estore", "state": "covered", "record_count": 1, "denominator_eligible": True},
    # 第三家明确选择、查询 error、无 evidence：仍留在 A；不进 K，也不当零。
    {"coverage_id": "cov_c_sales", "subject_id": "subj_c", "product_id": SHOP_PID, "topic": "estore", "state": "error", "record_count": 0, "denominator_eligible": False,
     "reason": "fixture upstream_error"},
]
VIEWS = {"identities": IDENTITIES, "candidates": CANDIDATES, "subjects": SUBJECTS, "evidence": EVIDENCE, "coverage": COVERAGE}
```

期望（可直接作为断言）：

```python
report = build_report(ROWS, VIEWS, META)
core = report["core_analysis"]

assert len(core["mappings"]) == 8
assert sum(1 for m in core["mappings"] if m["counted_in_N"]) == 5
assert sum(1 for m in core["mappings"] if m["outcome"] == "duplicate_row") == 1
assert len(core["profiles"]) == 5

industry = next(r for r in core["distributions"]
                if r["dimension"] == "industry_l2" and r["value"] == "制造业")
assert (industry["N"], industry["A"], industry["K"], industry["H"]) == (5, 5, 5, 4)

topic = next(r for r in core["topics"]
             if r["row_kind"] == "summary" and r["product_id"] == SHOP_PID
             and r["cohort_key"] == "" and r["metric"] == "专题覆盖")
assert (topic["N"], topic["A"], topic["K"], topic["H"]) == (5, 3, 2, 1)
# 渲染器/Excel 由这些计数复算：K/A=2/3, H/K=1/2, H/N=1/5。
# subj_c 在 coverage 里是 error，仍计入 A，但不在 K；不是零。
assert any(e["source_field"] == "shopSalesAmountSumMth" and e["status"] == "observed"
           for e in core["evidence"])
assert any(e["source_field"] == "shopSalesAmountSumMth" and e["status"] == "zero"
           for e in core["evidence"])
```

同一夹具还用于核对：

- `mappings`: 8 行；`matched=5`、`duplicate_row=1`、`ambiguous=1`、
  `unmatched=1`；`counted_in_N=5`。
- `distributions`: `keywords` 多标签；`subj_a` 的截断 JSON 只产生 `电商`、
  `消费电子` 两个候选，并把 `keywords_truncated` 置真；不得出现整段 JSON 或
  `"家`。
- `topics`: `专题覆盖` 行 `N=5,A=3,K=2,H=1`，`H` 是独立主体数；记录条数是
  另一行，不能用来替代 H。
- `recommendations` 若有，只能引用有业务、名单证据且尚未查询该产品的主体；`SHOP_PID` 的已查询成功/零/失败成员均不应该再次因推荐而被选中。已批准范围保留在 `confirmed_scope` 和专题覆盖账本，不复制成新的查询建议。

## 6. 空数据、dry-run 与 stage

- `mode="dry-run"` 或 `selections=[]` 且无证据：不生成行业/规模/地域分布、
  不生成客群、不生成专题命中；`abstract` 明确“试运行，未查询”。
  名单行仍各有一条 `outcome="not_queried"` 的映射。
- `views.subjects=[]`：N=0；不把 identity 的 matched 行或候选当企业。
- `stage="base"`：只做基础画像；没有专题证据就不写专题结果。
- `stage="resolution"`：基础字段可能缺失；分布未知单列，不补零。
- 部分覆盖/截断：质量报告记录 `page_limited`/`truncated`/`not_queried`/`error`；
  比例只用有分母的计数。`H=None` 不等于 0。
