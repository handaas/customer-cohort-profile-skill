# 存量客户群体画像

把现有客户名单和贵公司实际提供的产品或服务放在一起研究：先看名单里反复出现的经营活动，再查哪些是同类业务、哪些只是相关环节。默认交付 **HTML 交互看板 + Word 专报（`.docx`）+ 冻结结构化数据（`report.json`）**，保留企业、家数与可核验依据，不能用来预测谁会买。

## 一句话安装

### 给智能体的一句话安装指引（旷湖 SKILL 平台）

将下方整段复制给你的 AI 智能体，仅替换最后一行的 Token 即可完成安装、配置并在确认业务后执行正式查询：

```text
请帮我安装并配置 customer-cohort-profile-skill：
1. 阅读并遵循本 Skill 的 SKILL.md 与 README.md，仓库地址按网络环境二选一：
   国外环境：https://github.com/handaas/customer-cohort-profile-skill
   国内环境：https://gitee.com/handaas/customer-cohort-profile-skill
   按当前环境规范安装到实际包含 SKILL.md 的目录；保留已有配置，不默认全局注册。
2. 使用旷湖 SKILL 平台在线 MCP：配置本 Skill 专属的 CUSTOMER_COHORT_PROFILE_MCP_URL（以平台返回地址为准）；不部署本地 MCP，不索要 INTEGRATOR_ID / SECRET_ID / SECRET_KEY。
3. 将下方提供的完整 CUSTOMER_COHORT_PROFILE_MCP_TOKEN 仅作为本 Skill 专属环境变量 CUSTOMER_COHORT_PROFILE_MCP_TOKEN 注入运行 Python 的进程，不要配置或复用其他共享或跨 Skill 令牌变量；原样保留逗号等字符，不拆分、不解码、不放进 URL、不手动加 Bearer，不写入仓库、README、SKILL.md、示例配置、报告或终端历史，也不回显 Token 或原始鉴权错误。
4. 安装依赖后在 Skill 目录运行 scripts/install_charts.py 校验离线 ECharts（隔离网络可用 --from-dir 指定本地资源目录），先运行 scripts/mcp_client.py ping 核对 44 个查询工具，确认公司主营业务后使用 compose_report.py --live 正式执行真实查询并交付离线 HTML 看板、机构级 Word 专报与 report.json。
5. 仅返回脱敏结果：安装目录、服务连接与工具数状态、查询范围与交付路径；缺少地址或 Token 时明确指出缺失项。

CUSTOMER_COHORT_PROFILE_MCP_TOKEN：<在此粘贴本人在旷湖 SKILL 平台获取的 customer-cohort-profile-skill 专属完整 Token>
```

### 命令行手动安装

```sh
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt && python scripts/install_charts.py
```

配置本 Skill 专属的 `CUSTOMER_COHORT_PROFILE_MCP_URL` 与 `CUSTOMER_COHORT_PROFILE_MCP_TOKEN`（至少 32 位随机字符，只放在客户端密钥设置或受控环境变量中，不写入 URL、仓库、日志或聊天；泄露后立即轮换）。先运行 `python scripts/mcp_client.py ping` 核对 44 个查询工具，确认公司主营业务后直接加 `--live` 一次完成基础确权与通用十板块全量取数并输出完整多维分析报告；`--dry-run` 只做本地预检，`--live` 才会发起可能计费的单项查询（若仅需轻量工商基础画像可显式加 `--base-only`）。令牌由你保管，请勿泄露。

## 运行环境

Python 3.10+；生成含图表的 HTML 看板需要 Node.js，生成含高清嵌入图表的 Word 专报（`.docx`）需 `python-docx`、`Pillow`（本地生成 A4 场景封面插图）与 Playwright Chromium（或本机 Chrome / Edge）。打开已生成的 HTML/Word 报告或使用离线轻量 `--markdown-only` 校验不需要 Node.js。脚本均以本目录为准：

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python scripts/install_charts.py                # 安装阶段；锁定资源 + SHA-256 校验
# 隔离网络：python scripts/install_charts.py --from-dir /path/to/verified/echarts-assets
python scripts/validate_config.py --allow-placeholders
```

报告生成和查看不访问 CDN。图形依赖缺失时报错，不生成空白图表；生成含高清图表嵌入的 Word 专报需安装 Chromium：`python -m playwright install chromium`。

## MCP：只负责查数，凭证留在服务进程

本 Skill 连接「企业客户画像洞察 MCP」，提供 44 个 `portrait_query_*` 查询工具，每次查一个数据产品的一页；名单、确权计划、进度、证据和报告均由 Skill 在本机管理。客户端 `scripts/mcp_client.py` 已针对 Streamable HTTP SSE 分帧与 Unicode 行分隔符（U+2028/U+2029）做安全解析加固，分页默认按接口上限取每页 50 条，中小型客群（≤50 家）默认支持 2 页深度采集、大型客群（>50 家）自动限制为 1 页防止调用量激增。

专用 Streamable HTTP 配置：`CUSTOMER_COHORT_PROFILE_MCP_URL`、`CUSTOMER_COHORT_PROFILE_MCP_TOKEN`。不要将令牌写进 URL，也不复用其他服务的令牌。

本地 stdio 联调时，相邻仓库应有 `customer-cohort-profile-mcp-server/server/mcp_server.py`。以下在本 Skill 目录中执行，**直接引用已有 `.env` 的路径，不复制、不 source、不显示任何值**。解释器须具备该服务的依赖。为不同账户使用不同批次，不混用连接配置或本地账本。

```sh
export HANDAAS_MCP_SERVER_ROOT="$(cd ../../handaas-mcp-server && pwd)"
export HANDAAS_UNIFIED_ENV="$HANDAAS_MCP_SERVER_ROOT/customer-cohort-profile-mcp-server/.env"
export CUSTOMER_COHORT_PROFILE_MCP_PYTHON="$HANDAAS_MCP_SERVER_ROOT/customer-cohort-profile-mcp-server/mcp_env/bin/python"
PORTRAIT_LIVE=0 python scripts/mcp_client.py ping  # 仅验证工具清单，不访问旷湖
# 服务缺省开启真实上游查询（仅显式设 PORTRAIT_LIVE=0 时禁用）；实际执行仍须提交确认单并加 --live
# unset PORTRAIT_LIVE
```

`HANDAAS_UNIFIED_ENV` 由服务包装器在子进程内读取；它必须是一整组与目标对接器匹配的配置。使用非默认对接器时，将 `HANDAAS_INTEGRATOR_ID` 设为对应的对接器 ID。私密环境不要共享 `output/`、数据库、确认单或快照。每次查询可能计费；`--live` 允许在已确认的企业、专题和期间范围内访问旷湖（调用量仅统计提示，不做硬性拦截）。服务缺省允许真实查询；若 `.env` 或进程环境显式设置了 `PORTRAIT_LIVE=0`，须删除该设置或设为 `1`。先以合成数据离线验证，不能把 `ping` 当成已验证接口授权或有数据。

## 从名单到交付

先离线看企业名称，有明显线索就说明从哪里看出来，再请用户用一句话介绍自己公司的产品或服务；没有线索不硬猜。名称只用于提问，不用于确认企业主营。业务确认后执行 `--live` **默认一次完成基础确权（工商照面/企业标签/企业指标及简介行业补全）并自动衔接通用 B2B 十板块全量专题取数（14 专题 30 项产品）**，直接交付结论先行的完整多维客户画像与业务相似度报告，无需二次手动勾选专题；默认跳过 `construction`（建筑合同）、`food_chain`（餐饮连锁）、`listed`（上市业务构成）、`risk`（法律与经营风险）四个冷门专项，需要时可通过 `--include-topics` 或附带表单追加。

报告比较具体业务词有哪些跨登记行业、各行业的规模构成与实力差异、核心客群原型与外围噪声边界、多板块运营分化与逐企业务相似度。有可比的行业和分母才写差异，标签截断不当作没有该词，未查询板块明确标注“本快照未归档”不补零；注册地不等于经营地。图表按问题选，完整计数与逐行证据留存在冻结 `report.json` 中，核心分析矩阵同步呈现于 HTML 看板与 Word 专报。

```sh
# 情况 A：尚未说明业务 → 本地查看名称线索、异常行与预计调用统计，直接提醒用户，不发送名单
python scripts/compose_report.py --input 客户.xlsx --sheet 客户 --run 客户结构
# 用户在对话中确认业务后，直接一步完成基础确权 + 通用十板块全量取数并交付完整报告（无需下载确认单 JSON）
python scripts/compose_report.py --run 客户结构 --business '生产改性塑料，供应注塑与家电制造企业' --live

# 情况 B：已明确业务 → 直接提示预计调用量并在确认后一步执行全量分析
python scripts/compose_report.py --input 客户.xlsx --sheet 客户 --run 客户结构 --business '生产改性塑料' --live
# 按需追加冷门专项（如风险、上市、建筑、餐饮或 all）
python scripts/compose_report.py --run 客户结构 --include-topics risk,listed --live

# 可选：仅跑基础确权与轻量基础画像（不自动拉取十板块专题）
python scripts/compose_report.py --input 客户.xlsx --sheet 客户 --run 客户结构 --business '生产改性塑料' --live --base-only
# 离线再次领取基础画像；有快照不发新请求
python scripts/compose_report.py --run 客户结构 --overview
# 已有快照：按当前产品目录离线重算范围与调用统计预览，不访问上游、不新增查询
python scripts/compose_report.py --run 客户结构 --review-snapshot snap_...
# 补页后给全名单交付：合并该快照链同期间已查证的企业和产品，不再次调用 MCP
python scripts/compose_report.py --run 客户结构 --publish-snapshot snap_...
# 已有同批基础或深查 report.json：离线重编交付包（HTML + Word .docx + report.json）
python scripts/compose_report.py --from-report "output/客户结构/deliveries/<快照>/report.json" --out-dir 组合洞察
```

`--review-snapshot` 按当前分析规则重开确认单：保留原主体、证据和已提交的确认记录；分析规则或产品目录变更时不覆盖旧表单。只复算共性及待补事项，不自动请求接口。
`--publish-snapshot` 对基础快照按可证实的发现选题；对专题快照只读取本批归档及已确认范围。最后一次只给一家企业补页不会把整批分母缩成 1；不同截点、统计期或另一分支不合并。

深查与离线重编交付“以找共性、定客群为核心”的多维度 B2B 客户画像与业务识别报告。跨行业整合十板块企业数据（工商照面、企业实力与资质规模、组织与对外投资、招聘与人才、专利与知识产权、商标与品牌、官网与推广触达、招投标与供应链、进出口外贸、制造工厂与渠道电商）：
- **客户共性提炼与目标客群定位**：自动总结客户名单的高共识基线门槛（年限、体量、注册资本、地域与主赛道），剥离“技术进出口/技术服务”等泛化登记套话，并将名单互斥划分为“实体制造主力 / 同赛道商贸与技术研发协同 / 跨界长尾 / 外围物流与待清洗噪声”四层客群原型，给出可落地的筛客与清洗边界；当实体制造主体占比达到 85% 及以上且不少于 8 家（或构成唯一非空客群）时，进一步按规模、注册资本、研发资质与工厂工艺实证细分为互斥的纯制造三梯队（`核心制造一梯队｜大中型骨干制造企业`、`核心制造二梯队｜专精高新与研发型制造企业`、`核心制造三梯队｜区域中小配套制造企业`），同时保持各层企业数之和严格等于名单总数；
- **逐企业务识别与两两相似度**：整合工商、标签、简介、渠道/网店/外贸/工厂产品、软著/专利/商标明细、招聘职责与中标标的，支持跨行业词库与开放业务词提取，识别跨登记行业的同赛道业务实体；
- **多板块画像与客群建模**：输出十板块特征覆盖全景、企业实力与生命周期画像（成立年限、规模四档、人员规模、人民币注册资本、经营角色与科技/规上资质）、多板块特征重要度排序（Gini 区分度权重并单独指出行业/角色之外的独立运营分化因子）、实证校准的业务模式客群（无工厂/工艺实证的纯批发企业不误归生产制造群）及业务识别召回率与客群相似度得分验证；当名单高度同质时，不强行分群，改为输出同质性说明与业务赛道差异。报告按“主要结论 → 分析 → 建议与验证路径”组织；图表按问题选用横向条形、热力图、构成图、环形图、雷达图或散点图，同一数据不重复画。详见 [企业多板块数据调研与多维度B2B客户画像建模规范](references/board-data-modeling.md)。
- **存量客群风险时效双轨分层（追加 `--include-topics risk` 或 `all` 时自动呈现）**：整合 `portrait_query_enterprise_litigation`（被执行立案日期、裁判文书/法院公告发布日期、开庭案号年份与失信/限高红线）和 `portrait_query_enterprise_operating_anomalies`（列入日期与是否移出），通过 `scripts/risk_time_split.py` 将**当前存续/近 12 个月新增风险**与**12 个月前/已移出历史记录**严格隔离，在 HTML 看板与 Word 专报中呈现四层客群预警与逐企风险双轨台账：**当前高危/恶化回款预警（优先介入）**、**近 12 月一般涉诉观察**、**当前清洁 · 仅存历史已结记录**、**全周期低风险清洁**（未核查或异常企业严格排除在有效分母外，不误判为清洁）。

分析流程参考 [data-analysis-skills](https://github.com/cabbage2000-lab/data-analysis-skills) 的先看数据质量、再做可比分析、结论先行和处理可追溯。沿用本 Skill 的离线 HTML、原证据及字段权限；不安装参考项目，不引入 CDN 或未经授权的基准。

`--from-report` 只读一份已归档的基础或深查 JSON，校验批次和范围。同一冻结材料的主体、取数时间、证据与覆盖不变，不拼接其他文件。完整生成后才出现新目录，已有目录不覆盖；`--markdown-only` 只写 JSON 和 Markdown。若只是重排已经冻结的结论，用 `render_report.py`，不要重编。

任意行业的基础或深查报告均可通过 `--from-report` 生成正式研究稿（当业务为“给注塑厂供应改性塑料”且有材料与工艺对照时，还会额外展开材料系列与经营环节专项交叉）。Word 专报由 `scripts/portfolio_docx.py` 编排，遵循机构级精装标准：独立 A4 场景封面（含场景插图，首页隐藏页眉页脚）、全包 `微软雅黑` + `zh-CN` 排版并内置跨平台无衬线字体回退链、次页顶部「数据洞察」、高清 2x 嵌入式图表、逐企业务与相似度矩阵、成员企业全景名录及文末两个附录（「附录一：口径与边界」「附录二：指标口径与专业术语注释」），并在写出前内置执行 **`audit_docx_quality` 检查项**（含封面、图文一致、零截断与括号闭合校验）；全量原始字段与证据留存在同目录冻结 `report.json` 中。不改写原快照，不追加取数。
也可首轮提供 `--business '为制造企业提供工业视觉质检设备'`，用 `--dry-run` 输出无上游数据的交付框架。`--name-column`、`--credit-column` 可指定表头；多工作表必须指定 `--sheet`。`--local-column '渠道来源'` 等选项可重复，只将所选列留在本机，未选列不会进入工作数据。用户显式授权额外建模文件时，确认单 `files` 中的每个路径还必须通过 `--allow-model-file <实际文件>` 授权。

表单可以逐行消歧、保留未知、跳过专题、自定义客群、只在已有快照上建模。若修改了业务线或目标，先返回与新口径绑定的表单，不直接执行旧的深查选择。分类/回归没有独立、可核实的历史目标时不运行；不从企业观测到的共同特征推出购买意向。

## 文件与恢复

完整客群画像的离线 HTML 采用深蓝研究封面，打开即可查阅名单规模、资料日期和主要发现，并跳到客户分组或相似企业。有实际风险核查结果时，采用暖灰复核封面，集中展示已核查家数、近期与历史结果及时间范围。风险比例按本批已核查企业计算。缺少资料的企业保留在名单或附录中，标明未核查。

用原批次 `report.json` 重渲染后，可按三处核对交付。先看封面统计与正文、附录是否一致，再检查目录和重点章节链接，最后查看窄屏及 A4 打印预览。离线或关闭 JavaScript 时应能阅读正文、静态图和来源说明。

以下路径均为本机批次目录；远端仓库不包含 `output/`，不作为远端可访问链接。

- `output/<批次>/forms/<快照>/review.html`：离线范围与预计调用统计查看页（无需下载确认单 JSON，直接提醒确认后继续执行）。
- `output/<批次>/deliveries/<快照>/` 与 `output/<批次>/` 默认同步交付标准三件套：`存量客户多维画像报告_<批次>.html` / `report.html`（离线交互看板，关闭 JavaScript 仍有静态图）、`存量客户多维画像报告_<批次>.docx` / `report.docx`（机构级可编辑 Word 专报，内置独立 A4 场景封面与插图、全包 `微软雅黑` + `zh-CN`、「数据洞察」、高清图表与文末两个附录，并经 `portfolio_docx.py` `audit_docx_quality` 交付检查）、`report.json`（冻结结构化数据与逐行证据）；默认不再生成 `.md`、`.pdf` 与 `.xlsx`。
- **新批次**：保留 `output/<批次>/.state/` 整目录，其中有名单、冻结计划、进度、结果及 Skill 私有查询账本 `portrait-queries.sqlite3`。账本和连接配置及产品目录绑定；不匹配时禁止续查，之前的归档仍可离线使用。同一提交已交付时直接读原交付；单条查询若因超时或断连无法确认计费状态，会标记为 `billing_unknown` 并隔离保留，不阻断同批其余企业查询，且同一账本范围内不重发该条派单。可使用 `--publish-partial` 离线导出已确认结果，或使用 `--skip-uncertain --live` 跳过未知状态派单继续完成其余查询；不要换批次、换连接或删账本来绕过未知计费。
- **旧批次**：原报表可打开、离线查看或从 `report.json` 重编；旧任务、快照与服务端账本不迁移，不继续补查。新建分析任务请直接使用新批次。文件损坏时可从已归档 JSON 用 `python scripts/render_report.py --help` 所示独立命令重渲染，不要重新取数恢复页面。
- `--output`、`--report-output` 可指定本批次内的自定义路径，不覆盖已有其他交付。默认按快照目录归档，不能将报告写到 `/tmp`。
- `seed_operating_brief.py` 仅用于离线复算 **2024-01 至 2025-12 的对公存款全正样本固定对照**：`python scripts/seed_operating_brief.py --input output/<批次>/deliveries/<快照>/report.json --output-dir output/<批次>/经营简报 --positive-seeds`。需用户确认，且三条固定对照规则都满足拆分复核门槛才会导出。正常的新名单分析**不调用**该脚本，不继承其规则、行业或年份。

### 快速查看示例交付物

全部业务场景示例成品已整理在 [examples/README.md](examples/README.md)，点击下方链接可直接快速查看：

| 示例场景 | 模式 | 快速查看 |
| --- | --- | --- |
| 标杆客群风险时效分层实测 · 存量客户业务识别与相似度报告 | `contract_cohort` | [HTML](examples/cohort_risk_dual_track/存量客户多维画像报告_标杆客群风险时效分层实测.html) · [Word](examples/cohort_risk_dual_track/存量客户多维画像报告_标杆客群风险时效分层实测.docx) · [JSON](examples/cohort_risk_dual_track/report.json) · [说明](examples/cohort_risk_dual_track/README.md) |
| 工业自动化客户多维画像 · 存量客户多维度B2B画像与客群建模报告 | `contract_cohort` | [HTML](examples/cohort_auto_manufacturing/存量客户多维画像报告_工业自动化客户多维画像.html) · [Word](examples/cohort_auto_manufacturing/存量客户多维画像报告_工业自动化客户多维画像.docx) · [JSON](examples/cohort_auto_manufacturing/report.json) · [说明](examples/cohort_auto_manufacturing/README.md) |

## 源码仓库自测（不访问旷湖）

以下测试与 `tests/` 仅在本机源码仓库运行，不随 Skill 远端发布；示例命令中的 `output/` 路径也仅本地可用。

```sh
python -m unittest discover -s tests -v
python scripts/modeling.py --self-check         # 固定种子的合成数据，不是客户模型
```

分母回归用 8 行合成名单，6 行映射到 5 家独立企业；专题确认 3 家，1 家有记录、1 家真实为零、1 家查询失败。冻结结构化报告（`report.json`）与渲染交付物须能分别复算 **覆盖 2/3、已知命中 1/2、全名单已证实 1/5**。失败的企业不能从适用分母消失。`quality_report.coverage_pct` 是报告章节填充率，不是客户数据覆盖率或模型准确率。

新增专题回归见 `tests/test_new_topic_metrics.py`：覆盖 4 个专题、6 个产品、官网/关联域名拆分、七类法律记录独立、真实零与未知分离，以及累计总数不借用确认期间。

[使用流程](SKILL.md) · [十板块数据与多维建模](references/board-data-modeling.md) · [报告结构与内容蓝图](references/report-blueprint.md) · [接口与专题](references/api_reference.md) · [画像口径](references/analysis.md) · [模型与验证](references/models.md) · [报告输出规范](references/report-output.md) · [商标路由部署记录](references/trademark-route-deployment.md)

## 延伸阅读

- [产品介绍与业务场景说明（PRODUCT_README.md）](PRODUCT_README.md)
- [业务场景示例交付物总览（examples/README.md）](examples/README.md)
