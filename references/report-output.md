# 报告发布：HTML / Markdown / Excel / 可选 PDF

本文说明 `scripts/render_report.py` 如何从**一份冻结报告**交付 HTML、Markdown、Excel 和可选 PDF。渲染器不重新取数、不重做分析。完整深查稿由 `portfolio_report.build_portfolio(...)` 从同一快照编写正文并冻结统计、客群、成员与图据。基础稿与早期冻结稿沿用原布局。

## 1. 公共 API

```python
from render_report import publish

paths = publish(
    report,
    html_path=None,
    md_path=None,
    xlsx_path=None,
    pdf_path=None,
)
```

- 只生成传入的格式；四个参数都为 `None` 时抛出 `SkillError`，不写任何文件。
- 所有输出必须在 `customer-cohort-profile-skill/output/` 内。绝对路径也必须位于该目录；
  相对路径在程序化调用时按 `output/` 解析。越界路径会被 `common.output_path` 拒绝。
- 同一批次可由调用方使用 `--out-dir output/<run>` 生成 HTML、Markdown、Excel；
  PDF 只在显式传入 `--pdf`/`pdf_path` 时生成。
- 返回 `{"html": path|None, "markdown": path|None, "xlsx": path|None, "pdf": path|None}`。
- `publish` 是同步函数。若从 asyncio 事件循环调用，使用 `asyncio.to_thread(publish, ...)`，
  不要把 `sync_playwright` 放到事件循环线程里。

## 2. 命令行

```bash
# 一次生成 HTML + Markdown + Excel（默认不生成 PDF）
python3 scripts/render_report.py report.json --out-dir output/run-01

# 加 PDF；路径必须位于 output/ 内
python3 scripts/render_report.py report.json --out-dir output/run-01 \
    --pdf output/run-01/report.pdf

# 只生成 Markdown：不读取 ECharts，不启动 Node，不启动浏览器
python3 scripts/render_report.py report.json --markdown-only --out-dir output/run-01

# 分别指定路径；相对路径按当前工作目录解析，但最终必须位于 output/ 内
python3 scripts/render_report.py report.json \
    --html output/run-01/report.html \
    --markdown output/run-01/report.md \
    --xlsx output/run-01/report.xlsx \
    --pdf output/run-01/report.pdf
```

- 报告路径也可用 `--input report.json` 或 `-` 从 stdin 读取。
- `--markdown-only` 与其他格式参数互斥；没有输出路径时，需给 `--markdown` 或 `--out-dir`。
- CLI 成功时向 stdout 输出生成路径的 JSON；路径越界、缺少依赖或渲染失败时向 stderr
  输出可读原因并返回码 `2`。
- `--out-dir` 的 HTML/Markdown/Excel 文件名取报告文件名的主干（如
  `report.json` → `report.html` / `report.md` / `report.xlsx`）。

**重编不是重渲染。** `python scripts/compose_report.py --from-report "output/批次/历史/report.json" --out-dir 新目录 --pdf` 从既有基础稿重新选题，或从既有深查稿编制正式组合报告。在同批次的新目录写 `report.json/.html/.md/.xlsx/.pdf`；不需 PDF 就省略 `--pdf`。只读原件，不调用 MCP，不读取外部训练文件。`data_source.source_file_sha256` 是输入字节的摘要；`analysis_mode=offline` 与原取数 `mode` 分列。已成稿的 JSON 用 `render_report.py` 原样重渲染。

## 3. 依赖与运行环境

| 能力 | 需要 | 缺失时行为 |
|---|---|---|
| Markdown | 仅 Python 标准库（`report_model.py` + `common.py`） | 正常生成 |
| Excel | Python `xlsxwriter` | `SkillError`，提示安装 `xlsxwriter` |
| HTML（有图表） | 本地 `assets/vendor/echarts.min.js` + Node.js（`static_charts.py` 做 SVG 预渲染） | 明确失败，不发布空图；可改用 `--markdown-only` |
| HTML（无图表） | 本地标准库 | 不启动 Node，也不内联 ECharts 库 |
| PDF | Playwright（可执行路径可用本机 Chrome）或系统 Chrome/Chromium | 明确失败，提示先生成 HTML 或改 Markdown |

PDF 浏览器查找顺序：

1. `PORTRAIT_CHROMIUM_PATH`（推荐显式指定；也支持 `PORTRAIT_CHROME_PATH`）；
2. `CHROME_PATH` / `CHROMIUM_PATH` / `GOOGLE_CHROME_PATH`；
3. PATH 中的 `chromium`、`google-chrome`、`microsoft-edge` 等；
4. macOS/Windows/Linux 常见 Chrome/Chromium 安装路径。

先尝试 Playwright；若本机有本机浏览器路径，会以 `executable_path` 启动该浏览器。
Playwright 不可用或启动失败时，回退到 `--headless=new` 的
`--print-to-pdf`。两条路径都不可用时返回明确错误，不产生占位 PDF。

PDF 临时 HTML（系统 Chrome 回退路径）写在目标 PDF 的同一目录内（即 `output/` 下的
临时目录，权限 700），打印完成后删除；不会把客户 HTML 落到系统临时目录。
Playwright 路径使用内存中的 `set_content`，不落临时 HTML。

必需依赖（由部署方安装，不在本 Skill 内复制）：`xlsxwriter`；可选 `playwright`。
Node 只在 HTML/PDF 需要图表时使用。

## 4. 冻结报告字段

渲染器读取的顶层字段（缺失即不展示，不用推断补全）：

```
report_type, title, subject, abstract, summary, executive_summary,
metrics, caliber, core_analysis, insights, data_source
```

- `subject` 是 dict：可使用 `type`, `enterprise_count`, `business`, `goal`,
  `cohort_count`, `run_key`, `mode`, `as_of`, `snapshot_id`, `period`, `list_label`。
- `abstract` / `summary` 是字符串；`executive_summary` 是字符串列表。
- `metrics` 是 `{label, value, unit?, note?, denominator?}` 列表。
- 基础版的 `core_analysis.overview_questions` 按正文顺序引用 `portrait_panels`。`offer_roster` 用本次确认的用户业务选择可核对的同类业务、相关经营环节或客户类型记录；它不改变事实、不追加取数。每行引用确权主体与字段证据，只有正记录时不给命中率。没有可核对记录时说明资料不足，不补空图。旧冻结报告仍按原结构渲染。
- 业务对照不把宽泛产品类别当作具体材料，不把制品制造当作注塑工艺。改性材料、普通工程塑料用词、明确注塑和一般制品加工分别核对；交集须落在同一主体名下。基础稿 Excel「业务对照明细」按对照项挂接主体和原始证据，可复算名单内家数。
- `portrait_panels` 保留正文与备查面板，冻结发现、统计单位、来源、限制和作图数据。可比规模组至少有 5 家档位已知、覆盖本组至少 75%，差别不足 25 个百分点不升为主问题；跨行业业务词只计已观察的正记录，不拿未见词作反例。新增专题、销售行动和预测不进入基础画像。
- 组合版由 `core_analysis.portfolio_chapters` 识别，各章包含 `key/title/panels`，可附 `question`；各分析点冻结发现、来源产品/确切字段、时点、限制和单元格。`row.subject_ids`、`known_ids`、`scope_ids` 可复算 `H/K/A`；省略 `scope_ids` 代表整份名单，`K=null` 不推命中率。跨章引用跳到同一判断和明细，不为缺项补零。`cohorts/members` 仅表示入选的可复核群与成员，`confirmed_scope` 单独记取数范围。无同口径多期或独立结果验证时不加相应专题。完整受理规则见[内容蓝图](report-blueprint.md)。
- 深查离线重编从同批已确认的证据找共性。分支、投资与专利按主体取正记录交集；排序比较只用两项总数都为正且各自一致的企业。招聘标题与日期通过同一主体及来源记录键连接，同年岗位组合要求两条不同公告。同企业的记录共现与不同企业的直接关系分别发布；后者只用已返回的目标信用代码精确匹配，按来源企业与目标去重。
- `core_analysis.portfolio_article` 保存正式稿的封面元数据、引言和编号章节。每节使用几段连续的说明文字，图取自 `portfolio_chapters` 原统计，证据链接使用原面板标识；它不会替换或改变统计台账。没有此字段的旧组合稿仍用原章节布局。
- `core_analysis.portfolio_brief` 保存结论与建议：`conclusions` 每项含 `title`、`finding`、`ref`；`recommendations` 每项含 `title`、`basis`、`action`、`verify`、`refs`。正式稿按“主要结论 → 分析 → 建议与验证路径”组织；结论数字必须来自冻结面板，建议只写可由访谈或内部记录核实的问题。
- `board-modeling` 可含 `board-industry-size`（二级行业 × 企业规模热力图）与 `board-cohort-size`（前两类客群规模构成）。热力图格内为同时满足两项条件的企业数；构成图以各组有规模记录的企业为分母；两者仍按 `ctx.row` 的 H/K/A 对账。
- `conclusion-overview` 是一级行业的互斥构成，供报告开头的环形图使用；只有 `exclusive=true` 时才画饼，行业未知单列且不入图。
- 结论图表还可含 `conclusion-size`（企业规模条形）、`conclusion-cohorts`（业务模式客群或业务赛道条形）、`conclusion-business`（反复出现的业务项条形）。对应的分析面板改用表格，避免同一数据在结论与分析中重复画图。
- `board-cohort-radar` 是客群多维特征覆盖率雷达：每轴为该客群在该板块可判企业中的占比，分母不同，各轴独立，不作能力分或综合评分。仅在至少 3 个轴、2 个客群且每个客群每轴至少 3 家可判时生成。
- 基础或深查快照通过 `--from-report` 重编时，跨行业通用生成《多维度B2B客户画像与建模报告》（包含 `board-modeling` 章节的十板块特征覆盖矩阵、企业实力与生命周期画像、多板块特征重要度排序、按业务模式划分的多维客群及业务识别召回率与客群相似度验证；详见 [多板块数据与建模规范](board-data-modeling.md)）。当确认为改性塑料供货研究稿时，另从已有业务对照的基础快照生成 `materials_profiles` 专项材料与工序交叉，不覆盖 `profiles`。Excel「图据成员」优先使用该行的 `evidence_ids`，不以同字段中不相干的证据替代。
- `core_analysis.business_similarity` 保留一企一行的 `profiles`、有共同业务项的 `pairs`、名单与计数 `counts` 及按主体的可用来源 `source_coverage`。逐企线索引用原证据 ID；同一术语的工商和标签不算两份独立证据。优先采用主体一致的自述或列品、工厂/外贸/网店商品、软著/专利/商标服务明细、已确认中标，及在非招聘资料中也出现的具体岗位业务项；支持跨行业开放业务词回退提取，不从任职要求抽主题。若简介明示的企业与确权企业不符，排除简介及同记录列品。专利或商标仅含类型/类别统计而无具体产品技术主题时，计入多板块客群画像与特征重要度评估，不单独进入业务项相似度打分。
- 业务相似度是两企业共有的不同业务项数 / 两家记录中的不同业务项总数。名称、登记行业、体量、地区、专利数量不参与计算。两边各有具体业务项才计为可比较；有重合的企业对留全量，未见重合和不足以比较分开计数。一个业务项暗示可对照，不用单项高分代替多项重合。保留双方的独有记录与非登记线索，分数不代表已确认主营、交易关系、采购流程或价值。
- 深查只保留名单内相似度，不再附贵公司业务对照；名称预检猜测不会入表、改变相似度或成为客户需求依据。基础和深查 `processing_notes` 记录名单去重与待核实状态、截断、缺项和可比较范围；不从样本外补行业基准。
- 历史通用版 `core_analysis` 包含：
  `mappings`, `candidates`, `profiles`, `members`, `cohorts`, `distributions`,
  `crosses`, `topics`, `evidence`, `coverage`, `models`, `recommendations`。
- `core_analysis.dimension_discovery`（可选）：`patterns` 是有来源的共现，`questions` 是业务口径待补项；两者都与尚未执行的 `recommendations` 分开展示。即使没有任何待查询接口，已发现的组合仍要能在报告和工作簿中复核。
- `insights` 是 `{title, finding, interpretation, cohort_key?, claim_type?,
  evidence_ids[], counterexample?, limitation?}` 列表。
- `data_source` 可包含 `mcp_server`, `tools`, `products`, `snapshot_id`,
  `run_key`, `period`, `generated_at`, `mode`, `complete`, `quality_report`,
  `sources`。
- `models` 条目可由 `modeling.evaluate` 产生，渲染器额外消费：
  - `validation`：算法验证详情（留出、稳定性、门槛、行业一致度等），在 HTML/MD/Excel
    均可见；
  - `warnings` / `limits` / `gates`：警示与适用限制；
  - `assignments: [{subject_id, cluster_id}]`：仅在模型状态为“仅探索/通过验证”且
    未显式标记 `stable=false` 时，显示为独立的“模型分群”页/表。

原始本地字段（`local`、`local_labels`、联系人、金额、凭证等）始终不进入交付物。
`profiles` / `mappings` / `members` 使用显式白名单列；证据页只展示冻结的产品证据及
其来源字段，不把未授权 CRM 列投影到工作簿。

### 文案与图表

- 正式稿先交代研究问题、样本与时间，再写重复出现的特征、可比对照和适用范围。若已覆盖直接关系，将它与共性分节。不用行业、规模、地区的排行代替共性分析，不从公开记录写销售行动或业务流程。图表有编号、标题和口径，每个判断只用一种最清楚的表达。
- 用短标题说明主题。每个分析点先写一至两句：涉及谁、观察到什么、多少家；有对照时同时写两边的范围。正文挑最能解释结果的数字，明细承接完整分布。封面和摘要不照抄正文，能用短句或链接说明的，不再列一次。
- 不写“赋能”“精准触达”“洞察闭环”“高潜客群”等套话。不用“显著”“主导”“更值得营销”等字眼替代结果；没有检验或授权结果，就不作这样的判断。不改写企业名称、原始业务词和来源字段。
- 限制紧跟对应数字。只看到正记录就写“至少”；区分没查、没返回、不适用和明确为零。避免“可判”“命中”“阴性”出现在叙述中；H/K/A/N、产品 ID、字段名和完整口径留在附录或 Excel。招聘交集按已存公告描述；预期交集由两类岗位各自出现的企业数计算，可按保存的公告条数分组复算，不作总体显著性检验。
- 嵌套交集用各项保存的企业数作条形图，不相加、不转成比例；同时有两项可比数量的企业可画一企一点的秩散点，数量相同用平均名次。交叉矩阵只画实际提供的格子，空白不填 0；规模结构只有同组选项互斥且分母可核时才用百分比条。静态图和可交互图使用同一配置；窄屏必要时图内滚动，不压扁字号。

### 4.1 空态与试运行

- `mode=dry-run` 时封面和正文明确“试运行，不是已取数报告”；没有数据时不生成示例企业、
  空图或虚构统计。
- 报告完全为空（或只有 scope 元数据）时仍生成可读封面、空态说明和来源/摘要；
  Excel 只保留“说明”页，不创建空数据表。
- 未经确认的客群/专题不进专题表；没有 `profiles` 时不生成企业画像表。

## 5. HTML 设计

- A4 版式（`@page size:A4`），封面、业务摘要、名单与确认、企业画像、客群与差异、
  基础分布、交叉、专题、洞察、建模、建议、证据、来源/口径；只渲染有数据的章节。
- 封面：标题、一句话画像、范围、指标、核心发现、报告结构索引；打印时封面单独一页。
- 图表：静态优先。`static_charts.py` 用本 Skill 自带的 ECharts 将同一份 option 规格
  预渲染为 SVG；浏览器成功初始化后才用交互 canvas 覆盖；JS 失败、ECharts 缺失或打印时
  保留静态 SVG。没有图表时不内联 ECharts，HTML 不含网络依赖。
- 数字表：N/A/K/H 同时展示；K/A、H/K、H/N 只在分母存在且 > 0 时给百分比，零分母显示
  `—`；`未披露`、`不适用（N/A）`、`未查`、`错误`、`真实零` 分开。
- 主叙事优先：完整名单映射、企业画像、客群成员、交叉、证据/覆盖和模型分群放在
  `<details>` 次级折叠区；首屏只留业务摘要、关键客群、关键分布、专题观察和模型状态。
- 表格链接：图表可点击到对应分布表；洞察/客群/专题的 evidence ID 链接到证据索引；
  折叠区被锚点命中时会自动展开；Excel 有内部超链接；`报告内容摘要`（报告 JSON 的
  sha256）在 HTML/Markdown/Excel 均可复核。
- 若同批次且同目录生成 Excel，HTML 主叙事附近会出现相对链接
  `打开 / 下载《客户画像明细与分群依据》Excel`（文件名 URL 编码）。单独重渲染
  HTML 时不会生成失效链接。
- 新基础画像按数据关系选图，而不规定每份报告必须凑齐图形：行业或可多选经营角色做家数排行；少量、互斥且覆盖完整的构成可用环图；资质逐项比较用各自分母的点图；行业聚合后的两个数值用散点；地域与行业的实际交集用热力图。年份可比且连续时，用线展示固定名单中截至该年已成立的家数，不连接未知期、不外推。单值、分母太小或长期限不可比时退回文字。表格用来查数，不承担首页讲解。
- 选图依据：[英国国家统计局 ONS：按要表达的关系选图](https://service-manual.ons.gov.uk/data-visualisation/chart-types/choosing-a-chart-type)、[英国 Government Analysis Function：选图、替代文本、来源与可下载图据](https://analysisfunction.civilservice.gov.uk/policy-store/data-visualisation-charts/)。图外保留结论与口径，使不加载交互或不依靠颜色的读者也能阅读。
- 图表使用实际 H 计数；小样本允许“两行业各 1 家”的计数条形图，但标题/来源明确
  “小样本计数，不作主导性结论”，不把并列首项写成主导。高基数关键词分布保留在表中，
  不为 40 个等高新词硬造图。无有效计数/所有为 0 时不生成空图。
- 静态 SVG 在 DOM 中位于
  `.chart-frame > .chart-static > svg`；JS 失败或打印时该层可见。若
  `.chart-frame svg` 为 0，先检查 `document.querySelectorAll('.chart-canvas').length`
  是否也为 0：没有生成的图表不会被占位。
- 隐私：页面不包含未授权的本地 CRM 列、联系人/金额/备注/凭证。
- 编辑版正文（`core_analysis.portfolio_article`）用研究报告版式：封面为深色眉题区、铜金细线、衬线标题和
  三栏事实，PDF 首页用 `@page:first` 无边距铺满且不编号；章节号作眉标、标题下加短线。6 列及以上的表用紧凑字号；表内数字与单位、百分号不拆行；
  手机上宽表横向滚动，不逐字换行；`w_d`、`Σ_{d ∈ Known(i)}` 这类下标记法排成真正的下标。
  只改 HTML 与 PDF 的呈现，Markdown、Excel 和报告 JSON 保持原文。

## 6. Markdown 设计

- 不启动 Node、不启动浏览器、不生成图表图片。基础新版按本批选定的问题给出文字结论与分母，不在 Markdown 堆排行或复制工作簿；历史版本保持其原口径。
- 章节编号与 HTML 一致；企业画像、证据索引使用显式锚点，表内主体/证据链接可跳转。
- 空态与试运行提示与 HTML 一致；不生成空表。
- 只有同批次确实生成 Excel 时，Markdown 才写“配套工作簿”；单独 Markdown 不声称存在
  Excel 文件。

## 7. Excel 设计

工作表（按数据条件生成，不写空表）：

| 工作表 | 内容 |
|---|---|
| `画像要点`、`画像图据` | 基础新版的正文和核对页。按题目保留选入正文的发现，完整切面的行值仍可筛选；仅有正记录的业务词矩阵不算命中率。历史交付的 `客户三问` 页保持原名。 |
| `基础分布与交叉` | 基础版的完整统计，不受首页选图和图上的排名截取影响。 |
| `说明` | 范围、业务摘要、工作簿索引（内部链接）、N/A/K/H 与空值口径、来源与质量、隐私边界 |
| `原名单映射` | 每行名单一个去向、原表行号、原文名称/信用代码、主体、计入 N、原因、证据 |
| `候选核实` | 候选与核实状态（有候选时） |
| `企业画像` | 一企一行；行业、规模、注册地、关键词、用户/规则分组、证据数 |
| `逐企业务`、`业务证据`、`业务相似对` | 深查新增：全部企业及其识别状态、参与评分与未参与的证据、可筛选的非零业务相似度及双方差异 |
| `客群定义` | 已存用户分组与可复核规则分组分列；共性条件、分母与来源 |
| `客群成员` | 客群键 + 主体；分群来源 |
| `分布与交叉` | 分布和交叉统一表；N/A/K/H 及 K/A、H/K、H/N；带缓存的公式 |
| `专题证据` | 专题汇总行 + 企业明细；N/A/K/H 及三个比例列 |
| `证据索引` | MCP evidence 原文与额外字段、状态、时间、质量标记；主体内部链接 |
| `口径与覆盖` | 逐主体 coverage 状态 + 报告口径（有覆盖或口径时） |
| `模型验证` | 仅在启动建模时；validation、留出、稳定性、警示、门槛、理由 |
| `模型分群` | 仅在稳定探索/验证聚类有 assignments 时；独立可筛选，不覆盖用户/规则 |
| `建议范围` | 预填客群/专题/主体/产品与业务问题（不代表报价或已执行） |

- **文本安全**：所有不可信文本用 `write_string` 写入；以 `=`, `+`, `-`, `@` 开头的
  文本也不会变成公式。只有由本行 N/A/K/H 复算的比例列是公式。
- **公式与缓存**：`覆盖 K/A = K/A`、`已知命中 H/K = H/K`、`全体已证实 H/N = H/N`
  使用 `IFERROR` 公式并写入缓存数值；分母为 0 写 `—`，不写百分比。
- **对账**：原名单每行一行；企业画像每个已确权主体一行；比例可由同行 N/A/K/H 直接复算。
- **索引**：`说明` 的工作表索引是真实内部超链接；主体/证据列可跳到对应明细行。
- **模型分群**：只消费状态为 `仅探索`/`通过验证`、且未标 `stable=false` 的
  `assignments`；单列工作表，不改写 `用户分组`/`规则分群`，未归群不补值。
- 不把“未披露”或“不适用”写成 0；真实零保留为数值 0。

## 8. PDF

- 由同一份 HTML（包含静态 SVG 图表和 A4 打印样式）打印，不重新拼数。
- 需要显式请求；默认不生成。失败时给出缺少浏览器的可操作提示，建议先生成 HTML 或
  使用 `--markdown-only`。
- 封面、引言与目录各占一页，正文各章连续排版；图表、建议卡片和 7 行以内的表格不跨页，
  长表跨页时重复表头，表题、表头与前 3 行不拆开。图表打印使用静态 SVG；不依赖网络字体或在线脚本。
- 正式组合版打印封面、引言与目录、完整分析正文、编号图表及应用安排；逐项字段和企业清单留在 HTML 附录、Excel 和 JSON，不打印整个证据库。
- 基础稿和早期组合稿仍打印业务简报：封面、业务摘要/名单对账、基础分布（最多 2 张图 +
  每维度前 3 项摘要）、有效客群卡、专题关键汇总（最多 8 行）、洞察（最多 6 条）、
  模型状态、来源摘要。完整名单映射、企业画像、客群成员、交叉、企业级专题、证据索引、
  逐行覆盖、模型 validation 明细和建议清单不打印，或只给少量示例并在末页指向工作簿。
  小样本报告通常 3–8 页；大量明细留在 Excel/JSON。

## 9. 渲染前检查

调用方应确保：

1. `analysis.build_report` 返回的冻结报告已完成，且 `models`/`recommendations` 已填入。
2. 输出目录是新的 `output/<run>/`，不覆盖其他批次；本渲染器只在指定路径内原子写入。
3. 需要 HTML 图表时本机有 Node 和 `assets/vendor/echarts.min.js`；需要 PDF 时浏览器可用。
4. 不把本地 CRM 原料、凭证或示例数据放进报告；本渲染器不会自动脱敏报告外的内容。
