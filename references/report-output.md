# 报告发布规范（V3）：HTML 交互看板 / 机构级 Word（`.docx`）/ 冻结 JSON

本文说明 `scripts/render_report.py` 与 `scripts/portfolio_docx.py` 如何从**一份冻结报告（`report.json`）**默认交付 **V3 三件套**：**HTML 交互看板（`.html`）+ 机构级精装 Word 专报（`.docx`）+ 冻结结构化数据（`report.json`）**。渲染器不重新取数、不重做分析；完整深查稿由 `portfolio_report.build_portfolio(...)` 从同一快照编写正文并冻结统计、客群、成员与图据。基础稿与早期冻结稿沿用原数据字段兼容渲染。

> V3 规范下默认不再输出独立 `.xlsx`、`.md` 与 `.pdf`；全量原始字段、分母对账与逐行证据统一留存在同目录冻结 `report.json` 中，核心分析矩阵同步呈现于 HTML 看板与 Word 专报。

## 1. 公共 API

```python
from render_report import publish

paths = publish(
    report,
    html_path=None,
    docx_path=None,
)
```

- 只生成传入的格式；未传任何目标路径时抛出 `SkillError`，不写任何文件。
- 所有输出必须在 `customer-cohort-profile-skill/output/` 内。绝对路径也必须位于该目录；相对路径在程序化调用时按 `output/` 解析。越界路径会被 `common.output_path` 拒绝。
- 同一批次由调用方通过 `--out-dir output/<run>` 默认生成 **HTML 看板（`.html`）+ 机构级 Word 专报（`.docx`）**；`publish` 同时保留兼容参数（`md_path` / `xlsx_path` / `pdf_path`），默认均为 `None`、不产出已退役格式。
- 返回 `{"html": path|None, "docx": path|None, "markdown": None, "xlsx": None, "pdf": None}`。
- `publish` 是同步函数。若从 asyncio 事件循环调用，使用 `asyncio.to_thread(publish, ...)`，不要把 `sync_playwright` 放到事件循环线程里。

## 2. 命令行

```bash
# V3 默认：一次生成 HTML 看板 + 机构级 Word 专报 (.docx)
python3 scripts/render_report.py report.json --out-dir output/run-01

# 分别指定 HTML 与 Word 输出路径（最终必须位于 output/ 内）
python3 scripts/render_report.py report.json \
    --html output/run-01/report.html \
    --docx output/run-01/report.docx
```

- 报告路径也可用 `--input report.json` 或 `-` 从 stdin 读取。
- CLI 成功时向 stdout 输出生成路径的 JSON；路径越界、缺少依赖、渲染失败或 Word 质量检查未通过时向 stderr 输出可读原因并返回码 `2`。
- `--out-dir` 的输出文件名默认取报告文件名的主干（如 `report.json` → `report.html` / `report.docx`）；`compose_report.py` 同时提供中文业务命名交付件 `存量客户多维画像报告_<批次>.html` / `.docx` 与 `report.json`。

**重编不是重渲染。** `python scripts/compose_report.py --from-report "output/批次/历史/report.json" --out-dir 新目录` 从既有基础稿重新选题，或从既有深查稿编制正式组合报告，在同批次的新目录默认写入 V3 三件套（`report.json` + `.html` + `.docx`）。只读原件，不调用外部数据服务，不读取外部训练文件。`data_source.source_file_sha256` 是输入字节的摘要；`analysis_mode=offline` 与原取数 `mode` 分列。已成稿的 JSON 用 `render_report.py` 原样重渲染。

## 3. 依赖与运行环境

| 能力 | 需要 | 缺失时行为 |
|---|---|---|
| HTML（有图表） | 本地 `assets/vendor/echarts.min.js` + Node.js（`static_charts.py` 做 SVG 预渲染） | 明确失败，不发布空图 |
| HTML（无图表） | Python 标准库 | 不启动 Node，也不内联 ECharts 库 |
| Word 专报（`.docx`） | `python-docx` + Node.js/本地 ECharts + Playwright Chromium（高清 2x 图谱光栅化；封面插图使用 Pillow） | 明确报错并中止落盘，不输出残缺或未通过检查的 `.docx` |
| 离线轻量纯文本校验 | 仅 Python 标准库（`--markdown-only` 兼容模式） | 不启动 Node、不启动浏览器 |

必需依赖由部署方按 `requirements.txt` 安装，不在本 Skill 内复制第三方库。Node.js 仅在生成含图表的 HTML / Word 时使用。

## 4. 冻结报告字段与分母口径

渲染器读取的顶层字段（缺失即不展示，不用推断补全）：

```
report_type, title, subject, abstract, summary, executive_summary,
metrics, caliber, core_analysis, insights, data_source
```

- `subject` 是 dict：可使用 `type`, `enterprise_count`, `business`, `goal`, `cohort_count`, `run_key`, `mode`, `as_of`, `snapshot_id`, `period`, `list_label`。
- `abstract` / `summary` 是字符串；`executive_summary` 是字符串列表。
- `metrics` 是 `{label, value, unit?, note?, denominator?}` 列表。
- 基础版的 `core_analysis.overview_questions` 按正文顺序引用 `portrait_panels`。`offer_roster` 用本次确认的用户业务选择可核对的同类业务、相关经营环节或客户类型记录；它不改变事实、不追加取数。每行引用确权主体与字段证据，只有正记录时不给命中率。没有可核对记录时说明资料不足，不补空图。旧冻结报告仍按原结构渲染。
- 业务对照不把宽泛产品类别当作具体材料，不把制品制造当作注塑工艺。改性材料、普通工程塑料用词、明确注塑和一般制品加工分别核对；交集须落在同一主体名下；逐企对照项及原始证据留存在冻结 `report.json` 与正文核查矩阵中，可复算名单内家数。
- `portrait_panels` 保留正文与备查面板，冻结发现、统计单位、来源、限制和作图数据。可比规模组至少有 5 家档位已知、覆盖本组至少 75%，差别不足 25 个百分点不升为主问题；跨行业业务词只计已观察的正记录，不拿未见词作反例。新增专题、销售行动和预测不进入基础画像。
- 组合版由 `core_analysis.portfolio_chapters` 识别，各章包含 `key/title/panels`，可附 `question`；各分析点冻结发现、来源产品/确切字段、时点、限制和单元格。`row.subject_ids`、`known_ids`、`scope_ids` 可复算 `H/K/A`；省略 `scope_ids` 代表整份名单，`K=null` 不推命中率。跨章引用跳到同一判断和明细，不为缺项补零。`cohorts/members` 仅表示入选的可复核群与成员，`confirmed_scope` 单独记取数范围。无同口径多期或独立结果验证时不加相应专题。完整受理规则见 [内容蓝图](report-blueprint.md)。
- **核心分母对账公式（全链路统一）**：
  - `N` = 已确权独立主体数，`A` = 适用数，`K` = 可判数，`H` = 命中数（有数值时恒满足 `H ≤ K ≤ A ≤ N`）；
  - 覆盖率 = `K/A`、已知命中率 = `H/K`、全名单已证实占比 = `H/N`，三者严禁互换；
  - 仅在分母存在且 `> 0` 时计算百分比，零分母显示 `—`；严格区分 `未披露`、`不适用（N/A）`、`未查`、`错误` 与 `真实零（0）`，查询失败的主体绝不从适用分母 `A` 中消失。
- 深查离线重编从同批已确认的证据找共性。分支、投资与专利按主体取正记录交集；排序比较只用两项总数都为正且各自一致的企业。招聘标题与日期通过同一主体及来源记录键连接，同年岗位组合要求两条不同公告。同企业的记录共现与不同企业的直接关系分别发布；后者只用已返回的目标信用代码精确匹配，按来源企业与目标去重。
- `core_analysis.portfolio_article` 保存正式稿的封面元数据、引言和编号章节。每节使用几段连续的说明文字，图取自 `portfolio_chapters` 原统计，证据链接使用原面板标识；它不会替换或改变统计台账。没有此字段的旧组合稿仍用原章节布局。
- `core_analysis.portfolio_brief` 保存结论与建议：`conclusions` 每项含 `title`、`finding`、`ref`；`recommendations` 每项含 `title`、`basis`、`action`、`verify`、`refs`。正式稿按“数据洞察 → 主要结论 → 多维分析 → 建议与验证路径”组织；结论数字必须来自冻结面板，建议只写可由访谈或内部记录核实的问题。
- `board-modeling` 可含 `board-industry-size`（二级行业 × 企业规模热力图）与 `board-cohort-size`（前两类客群规模构成）。热力图格内为同时满足两项条件的企业数；构成图以各组有规模记录的企业为分母；两者仍按 `ctx.row` 的 `H/K/A` 对账。
- `conclusion-overview` 是一级行业的互斥构成，供报告开头的环形图使用；只有 `exclusive=true` 时才画饼，行业未知单列且不入图。
- 结论图表还可含 `conclusion-size`（企业规模条形）、`conclusion-cohorts`（业务模式客群或业务赛道条形）、`conclusion-business`（反复出现的业务项条形）。对应的分析面板改用表格，避免同一数据在结论与分析中重复画图。
- `board-cohort-radar` 是客群多维特征覆盖率雷达：每轴为该客群在该板块可判企业中的占比，分母不同，各轴独立，不作能力分或综合评分。仅在至少 3 个轴、2 个客群且每个客群每轴至少 3 家可判时生成。
- 基础或深查快照通过 `--from-report` 重编时，跨行业通用生成《存量客户多维度B2B画像与客群建模报告》（包含 `board-modeling` 章节的十板块特征覆盖矩阵、企业实力与生命周期画像、多板块特征重要度排序、按业务模式划分的多维客群及业务识别召回率与客群相似度验证；详见 [多板块数据与建模规范](board-data-modeling.md)）。当确认为改性塑料供货研究稿时，另从已有业务对照的基础快照生成 `materials_profiles` 专项材料与工序交叉，不覆盖 `profiles`。
- `core_analysis.business_similarity` 保留一企一行的 `profiles`、有共同业务项的 `pairs`、名单与计数 `counts` 及按主体的可用来源 `source_coverage`。逐企线索引用原证据 ID；同一术语的工商和标签不算两份独立证据。优先采用主体一致的自述或列品、工厂/外贸/网店商品、软著/专利/商标服务明细、已确认中标，及在非招聘资料中也出现的具体岗位业务项；支持跨行业开放业务词回退提取，不从任职要求抽主题。若简介明示的企业与确权企业不符，排除简介及同记录列品。专利或商标仅含类型/类别统计而无具体产品技术主题时，计入多板块客群画像与特征重要度评估，不单独进入业务项相似度打分。
- 业务相似度是 `两企业共有的不同业务项数 / 两家记录中的不同业务项总数`。名称、登记行业、体量、地区、专利数量不参与计算。两边各有具体业务项才计为可比较；有重合的企业对留全量，未见重合和不足以比较分开计数。一个业务项暗示可对照，不用单项高分代替多项重合。保留双方的独有记录与非登记线索，分数不代表已确认主营、交易关系、采购流程或价值。
- 深查只保留名单内相似度，不再附贵公司业务对照；名称预检猜测不会入表、改变相似度或成为客户需求依据。基础和深查 `processing_notes` 记录名单去重与待核实状态、截断、缺项和可比较范围；不从样本外补行业基准。
- 历史通用版 `core_analysis` 包含：`mappings`, `candidates`, `profiles`, `members`, `cohorts`, `distributions`, `crosses`, `topics`, `evidence`, `coverage`, `models`, `recommendations`。
- `core_analysis.dimension_discovery`（可选）：`patterns` 是有来源的共现，`questions` 是业务口径待补项；两者都与尚未执行的 `recommendations` 分开展示。
- `insights` 是 `{title, finding, interpretation, cohort_key?, claim_type?, evidence_ids[], counterexample?, limitation?}` 列表。
- `data_source` 可包含 `mcp_server`, `tools`, `products`, `snapshot_id`, `run_key`, `period`, `generated_at`, `mode`, `complete`, `quality_report`, `sources`。
- `models` 条目可由 `modeling.evaluate` 产生，渲染器额外消费：
  - `validation`：算法验证详情（留出、稳定性、门槛、行业一致度等），在 HTML、Word 与冻结 JSON 均可见；
  - `warnings` / `limits` / `gates`：警示与适用限制；
  - `assignments: [{subject_id, cluster_id}]`：仅在模型状态为“仅探索/通过验证”且未显式标记 `stable=false` 时，独立展示“模型分群”表，不改写用户分组/规则分群。

原始本地字段（`local`、`local_labels`、联系人、金额、凭证等）始终不进入交付物。`profiles` / `mappings` / `members` 使用显式白名单列；证据区只展示冻结的产品证据及其来源字段，不将未授权 CRM 列投影到任何交付物中。

### 文案与图表

- 正式稿先交代研究问题、样本与时间，再写重复出现的特征、可比对照和适用范围。若已覆盖直接关系，将它与共性分节。不用行业、规模、地区的排行代替共性分析，不从公开记录写销售行动或业务流程。图表有编号、标题和口径，每个判断只用一种最清楚的表达。
- 用短标题说明主题。每个分析点先写一至两句：涉及谁、观察到什么、多少家；有对照时同时写两边的范围。正文挑最能解释结果的数字，明细承接完整分布。封面和摘要不照抄正文，能用短句或链接说明的，不再列一次。
- 不写“赋能”“精准触达”“洞察闭环”“高潜客群”等套话。不用“显著”“主导”“更值得营销”等字眼替代结果；没有检验或授权结果，就不作这样的判断。不改写企业名称、原始业务词和来源字段。
- 限制紧跟对应数字。只看到正记录就写“至少”；区分没查、没返回、不适用和明确为零。避免“可判”“命中”“阴性”出现在叙述中；`H/K/A/N`、产品 ID、字段名和完整口径留在附录或冻结 `report.json`。招聘交集按已存公告描述；预期交集由两类岗位各自出现的企业数计算，可按保存的公告条数分组复算，不作总体显著性检验。
- 嵌套交集用各项保存的企业数作条形图，不相加、不转成比例；同时有两项可比数量的企业可画一企一点的秩散点，数量相同用平均名次。交叉矩阵只画实际提供的格子，空白不填 0；规模结构只有同组选项互斥且分母可核时才用百分比条。静态图和可交互图使用同一配置；窄屏必要时图内滚动，不压扁字号。

### 4.1 空态与试运行

- `mode=dry-run` 时封面和正文明确“试运行，不是已取数报告”；没有数据时不生成示例企业、空图或虚构统计。
- 实时查询全库 0 命中时遵循无数据早退约定，直接中止交付并输出 `status="no_data"`（退出码 `2`），不生成空壳 HTML / Word / JSON。
- 未经确认的客群/专题不进专题表；没有 `profiles` 时不生成企业画像表。

## 5. HTML 交互看板设计（`*.html`）

- A4 双态版式（`@page size:A4`，浏览器交互看板 + `@media print` 出版级打印排版），涵盖封面、顶部「数据洞察」、业务摘要、名单与确认、企业画像、客群与差异、基础分布、交叉、专题、洞察、建模、建议、证据与文末的两个附录；只渲染有数据的章节。
- **图表静态优先**：`static_charts.py` 用本 Skill 自带的本地 ECharts 预渲染静态 SVG；浏览器成功初始化后才用交互 canvas 覆盖；JS 失败、ECharts 缺失或打印时保留静态 SVG。零外部 CDN 依赖；静态 SVG 位于 `.chart-frame > .chart-static > svg`。
- **数字表与分母对账**：`N/A/K/H` 同时展示；`K/A`、`H/K`、`H/N` 只在分母存在且 `> 0` 时给百分比，零分母显示 `—`；`未披露`、`不适用（N/A）`、`未查`、`错误`、`真实零` 分开。
- **主叙事优先与锚点联动**：完整名单映射、企业画像、客群成员、交叉、证据/覆盖和模型分群放在 `<details>` 次级折叠区，被锚点命中时自动展开；`报告内容摘要`（报告 JSON 的 `sha256`）可在 HTML 与冻结 JSON 中复核。
- **选图纪律**：按数据关系选图（参考英国 ONS / Government Analysis Function 选图原则）：行业或可多选经营角色用横条；少量、互斥且覆盖完整用环图；资质逐项比较用各自分母的点图；行业聚合双数值用散点；地域 × 行业实际交集用热力图。小样本注明“小样本计数，不作主导性结论”；无有效计数不生成空图。
- **隐私边界**：页面不包含未授权的本地 CRM 列、联系人/金额/备注/凭证。

## 6. 机构级精装 Word 专报设计（`*.docx`）与交付检查

Word 专报由 `scripts/portfolio_docx.py`（`build_cohort_docx`）从同一份冻结 `report.json` 直接编译，严格遵循 V3 精装标准并在落盘前通过内置交付检查：

- **独立 A4 封面**：第 1 页场景封面（含场景插图），并通过 `different_first_page_header_footer = True` 隐藏封面页眉页脚，首页不混入冗余执行摘要。
- **全包中文排版规范**：强制统一整包文档、`styles.xml`、`theme`、`fontTable`、页眉页脚及所有 run 为 `微软雅黑` 与 `w:lang eastAsia="zh-CN"`，杜绝字体回退与标点错位。
- **正文结构**：第 2 页顶部以原生 `RGBColor` 呈现「数据洞察」（`依据 → 结论` 高亮语义段落），随后依次呈现多维核心发现、2x Retina 高清内嵌图谱、十板块覆盖与客群层级矩阵、逐企业务识别与相似度对账表、成员企业全景名录及风险时效双轨台账（若启用 `risk` 专题）。
- **文末的两个附录**：固定仅保留「附录一：口径与边界」（数据范围、覆盖率与参考依据、使用边界与缺口说明）与「附录二：指标口径与专业术语注释」，不混入过程性清洗流水账。
- **内置 `audit_docx_quality` 交付检查**：`portfolio_docx.py` 每次生成临时 `.docx` 后立即调用 `report_layout_flow.audit_docx_quality(tmp_path, has_xlsx=False, has_html=True)` 逐项核验 A4 场景封面、封面无页眉页脚、全包 `微软雅黑` + `zh-CN`、内嵌高清媒体数量、「数据洞察」、无冗余执行摘要、连续中文编号章节、文末的两个附录、零空值占位/原始键值/HTML 残片/工程术语与零已退役格式引用；任一检查不通过立即报错中止，绝不覆盖或交付不合格文件。

## 7. 已退役历史格式说明（`.xlsx` / `.md` / `.pdf`）

- V3 终版已正式退役默认 `.xlsx` 工作簿、`.md` 简报与独立 `.pdf` 导出：
  - 原 Excel 工作簿承载的全部逐企字段、名单映射、分母复算（`覆盖 K/A`、`已知命中 H/K`、`全体已证实 H/N`，含真实零与未知分离）与证据索引均完整冻结在同目录 `report.json` 中，核心分析矩阵同步内置于 HTML 交互看板与 Word 专报；
  - 打印/归档场景可直接使用可编辑 Word 专报（`.docx`）或 HTML 看板内置 `@media print` A4 打印版式；
  - 历史上已交付的旧批次 `.xlsx` / `.md` / `.pdf` 文件仍可本地只读留存，不再随新批次默认产出。

## 8. 渲染前检查

调用方应确保：

1. `analysis.build_report` 返回的冻结报告已完成，且 `models` / `recommendations` 已填入。
2. 输出目录是新的 `output/<run>/`，不覆盖其他批次；本渲染器只在指定路径内原子写入。
3. 生成 HTML 看板与 Word 专报时本机已安装 Node.js、经校验的 `assets/vendor/echarts.min.js`、`python-docx` 与 Playwright Chromium。
4. 不把本地 CRM 原料、凭证或示例数据放进报告；本渲染器不会自动脱敏报告外的内容。
