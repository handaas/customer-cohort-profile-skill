# 企业多板块数据调研与多维度 B2B 客户画像建模规范

本文档定义 `customer-cohort-profile-skill` 面向**全行业 B2B 用户**的多板块数据特征工程、业务识别、客群分群、特征重要性排序与客户相似度建模规范。无论是制造业（如改性塑料、机械设备、电子元器件）、企业服务（如 SaaS 软件、人力资源、营销广告）、金融与对公服务（如对公存款、供应链金融）、跨境物流与外贸，还是医药医疗、工程建筑、快消零售，统一遵循本规范从已确权名单与冻结证据快照构建多维度客户画像与建模报告。

---

## 一、企业相关数据板块全景调研（10 大核心板块）

旷湖（HandaaS）数据目录共包含 25 个二级数据要素板块、361 个原始数据产品。围绕 **B2B 存量客户画像与潜客建模**，本 Skill 将企业相关数据划分为 **10 大核心板块**，并严格区分：
- **已接入画像路由（44 项）**：已列入 [`assets/product-routes.json`](../assets/product-routes.json)，可通过 `customer-cohort-profile-mcp-server` 按确权主体、确认范围与观察窗口直接规划取数；
- **目录扩展产品（原始合同已核实）**：上游目录 `handaas-mcp-catalog/docs/products/<product_id>.md` 已有完整请求/响应 Schema。若快照或本地归档已含对应字段，分析与建模管线直接识别并提取特征；未取数时在板块覆盖表中如实标记为“未查询/未归档”，绝不伪造零值。

### 1.1 十板块产品、核心字段与时间口径矩阵

| 板块名称 | 对应数据要素命名空间 | 已接入画像路由产品（Product ID） | 目录已核实扩展产品（Product ID） | 核心响应字段与画像信息 | 时间口径与清洗边界 |
|---|---|---|---|---|---|
| **1. 工商照面与主体组织** | `handaas.enterprise` | 工商照面 `66dbccbec7a7e3460f5e613f`<br>企业标签 `669e531ce1fd7bff82321d8d`<br>关键词查询企业 `675cea1f0e009a9ea37edaa1`<br>企业行业（国标）`669fabd89dc832f54db93e56`<br>企业产品标签 `66c33eff3c0917a9a02feb6f`<br>企业简介 `6682b0b370f56cb7d77701e0`<br>分支机构 `669fa757c629692bdb8d80b7`<br>企业所属总公司 `66bf124bf134a4c21b4fc2eb`<br>对外投资 `669e5ee54efb02e6f96c7c9c` | 股东信息（工商公示）`669fa403e8264a06d32331e1`<br>实际控制人 `669fa54f750987876317b308`<br>企业共同股东查询 `6a4f7d6e9cf78c8672bc552a`<br>工商变更 `669f9b99b2974bd62c0955e3` | `operStatus`（营业状态）、`enterpriseType`（企业类型）、`foundTime`（成立日期）、`industry.firstIndustry~fourthIndustry`（国标四级行业）、`addressValue.province/city/district`（注册省市区）、`regCapital.value/coinType`（注册资本）、`payAmountCount.amount/coinType`（实缴资本）、`business`（经营范围）、`businessTags`（业务标签）、`enterpriseClassification`（生产型/销售型等角色）、`tagNames`（产品标签）、`desc`（简介）、分支 `total/addressValue/socialCreditCode`、投资 `total/scCode/ratio/subscriptionAmount` | 当前登记/累计快照。不同币种注册资本不直接混排；分支与投资 `total` 为累计值，不作当期新增；持股比例保留接口原始精度，不推算间接持股。 |
| **2. 企业实力与规模用工** | `handaas.enterprise` | 企业指标 `67f395f086f49583db6a7939`<br>企业经营规模 `67189489ae286373219cdd32`<br>经营实力 `66a0f4dc5107227d28e4d15f`<br>工商年报 `66a0dfa111b5da4a2495bc91`<br>社保信息 `66a25a5fc9953b6f556f310c`<br>融资信息 `66a0f56efc5601eba12cc2e3`<br>上市公司主营构成 `66f509f628fcc6f71008a41a` | 企业实力评级 `685be88e51beb1bd228dc11a`<br>创新能力评级 `685be85551beb1bd228dc105`<br>上市公司财务指标/利润/现金流/资产负债详情 `66f509f428fcc6f710089f3a` 等 | `enterpriseSize`（大/中/小/微四档）、`isAboveScale*`（规上/限上标识）、`isHighTechEnterprise`/`isSpecializedAndNew`/`isSpecializedAndNewGiant`/`isGazelleEnterprise`/`isUnicornEnterprise`、`annualTurnover`（年营业额区间）、`enterpriseScale`/`calEnterpriseScale`（人员规模区间）、`incomeList`/`profitList`/`taxList`（年度营收/利润/纳税区间与 `growth_rate`）、`arYear/arEmployeesNum`（年报人数）、`year/oldAgeInsuranceNum`（单险种参保人数）、`fpFinancingList`（融资轮次/时间）、上市 `itemName/mainBusinessIncome` | 规模四档与营收/人员区间为快照；年报、社保、经营实力带统计年份 `year/arYear`，仅在同年度同口径下比较；区间不取中点求和；单险种社保不等于员工总数。 |
| **3. 招聘与人才数据** | `handaas.recruitment` | 招聘明细 `66b338e274bf098447db7f09` | 招聘统计 `66b338e274bf098447db7f1b` | 明细：`resultList.recruitingName`（岗位名称）、`recruitingCity`（招聘城市）、`recruitingPublishedTime`（发布时间）、`recruitingDesc`（职位描述/职责）、`recruitingEducation`（学历）、`recruitingExperience`（经验）、`recruitingSource`（渠道）、`total`。<br>统计：`recruitingCurrentCount`、`recruitingLastThreeMonthNo`、`recruitingAvgWorkingSalary`、`recruitingBusinessKeyWords`、`recruitingCities` | 按 `(企业, 岗位名, 城市, 发布日期)` 去重，仅在确认的观察期内比较；从 `recruitingDesc` 截取“岗位职责”段提取具体业务活动，剔除“任职要求/福利”通用词；岗位条数不等于在岗人数或净增员。 |
| **4. 专利与知识产权** | `handaas.patent` | 专利统计 `66d5b7df537c3f61d646c230`<br>软著明细 `66b338e274bf098447db7ed0`<br>行业标准信息 `66bf124bf134a4c21b4fc38f` | 专利明细 `675ce2520e009a9ea37eda0e`<br>知识产权统计 `66a0e1e7983134b5bb828503`<br>著作权明细 `66b338e274bf098447db7f2a` | 专利统计：`patentTypeStat`（发明申请 `inventionAppPatentCount`、发明授权 `inventionLicPatentCount`、实用新型 `utilityModelPatentCount`、外观设计 `appearanceDesignPatentCount`）、`patentTypeAppTimeStat`/`patentTypePubTimeStat`（年度趋势）。<br>专利明细：`patentCount`、`patentList.patentName`、`patentList.patentIPC`、`patentList.patentAbstract`、`patentList.calPatentLegalStatus`。<br>软著：`srSoftwareName`、`srRegisterDate`。标准：`stdTitle`、`stdStandardType`、`stdDraftUnit`。 | 专利统计提供研发类型结构与年度趋势；有专利明细、软著名称或标准标题时提取技术/软件/工艺主题；仅有专利类型数量时进入多维画像与客群分群，不冒充具体产品文本。 |
| **5. 商标与品牌数据** | `handaas.trademark`<br>`handaas.enterprise` | 商标统计 `66d5b7df537c3f61d646c2dc`<br>商标概况 `671357d127ab3417e1f3f21b`<br>商标明细 `6713537822fc5904b878fbcc`<br>渠道品牌 `66b71b498dd25dbfbe8b0a90` (`productBrandList`)<br>网店品牌 `66d5b7df537c3f61d646c327` (`domesticEshopBrandList`/`foreignEshopBrandList`)<br>工厂代工品牌 `66aa4eac4bb1f40b86c46ebd` (`agentBrandInfo`) / `6725e5b9ba65854594baebd2` (`serviceBrandCount`)<br>餐饮品牌 `66f3d8bf64bd2be52d68a0e9` (`storeList.brandName`) | 企业品牌概况 `66c33eff3c0917a9a02feb80`<br>企业品牌明细 `66c33eff3c0917a9a02feb73` | 商标统计：`tmTypeStats`（尼斯类别与数量）、`tmAppTimeStat`/`tmRegTimeStat`（申请/注册年度）、`tmStatusStat`。<br>商标概况：`tmCount`、`tmValidNumber`、`tmNumberThisYear`、`tmTypeList`。<br>商标明细：`resultList.tmName`、`tmInternationalClass`、`tmStatus`、`tmServiceContents.detail`。<br>企业品牌：`brandProductList`、`brandIndustryList`、`brandCradleList` 及渠道/网店/门店/代工品牌列表。 | 区分注册商标数量、有效商标、尼斯国际分类与业务品牌列表；有 `tmServiceContents.detail` 或 `brandProductList` 时提取商品/服务词；区分自有品牌与代工/经销品牌。 |
| **6. 官网与线上触达** | `handaas.website`<br>`handaas.application` | 企业官网信息 `66bf124bf134a4c21b4fc2cb`<br>域名信息 `66a0f258ce3408eb23b56706`<br>推广情况 `66c33eff3c0917a9a02febdd` | 官网技术指标 `66c33eff3c0917a9a02febd4`<br>官网SEO指标 `66c33eff3c0917a9a02febc6`<br>独立站查询/详情 `6707813f7427e966078e3aff` / `670781407427e966078e3b28`<br>推广链接 `66c33eff3c0917a9a02febe4`<br>企业APP概况 `66c702b725f04ab44cd24c78` | 域名：`resultList.domainName`、`isHomePage`（明确官网标识）、`websiteRecord`（备案号）。<br>官网模块（布尔）：`domainSolution`（解决方案）、`domainCustomerCase`（客户案例）、`domainMerchant`（招商加盟）、`domainApplyTrial`（产品/试用）、`domainEnglishVersion`（英文版/海外站点）、`domainAppDownload`、`domainJoinUs`、`domainLogin`、`domainHttps`。<br>推广：`prmtSources`（推广渠道）、`prmtLinksNumber`（推广链接数）、`lastPrmtTime`、`prmtKeys`。 | 关联域名不等于官网（需核对 `isHomePage`）；官网模块中 `false` 为明确无该模块，缺失不等于 `false`；推广链接数与渠道不推算广告花费或转化率；官网模块与 APP 是对外展示/产品窗口，不代表企业内部 ERP/CRM 技术栈。 |
| **7. 招投标与供应链项目** | `handaas.bidding`<br>`handaas.construction` | 企业招投标信息 `66bf124bf134a4c21b4fc2fa`<br>企业经营关系图谱 `66bf124bf134a4c21b4fc30b`<br>建筑工程项目明细 `66aba795520b164ce252e5e7`<br>建筑业项目合同信息 `66aba795520b164ce252e60d` | 企业中标统计 `6707813f7427e966078e391d`<br>企业招标统计 `6707813f7427e966078e392f`<br>企业采购统计 `6725e5b9ba65854594baebbc`<br>企业采购明细 `6725e5b9ba65854594baeba9` | 标讯：`resultList.biddingId`、`title`、`infoType`、`role`（招标/中标/候选）、`publishDate`、`projectAmount`、`subjectMatterList`（标的物）、`purchasingArea`。<br>关系图谱：`biddingCustomers`（招采客户）、`biddingSuppliers`（招采供应商）。<br>建筑：项目 `_id`、`projectType`、`region`、`totalInvestment` → 合同 `contractId/contractAmount/signingDate`。<br>中标/采购统计：`winbidStatList`、`purchasingProductStatList`。 | 按 `biddingId` 或建筑项目 `_id` 去重；明确区分“中标供货标的”（企业对外提供什么）与“招标采购标的”（企业对外采购什么）；公告金额不等于企业实际回款或全年营收。 |
| **8. 进出口与跨境外贸** | `handaas.customs` | 企业外贸数据明细 `66c9a953268e9d7292c1a928`<br>企业外贸订单地区 `66aa4eac4bb1f40b86c46ea0`<br>企业外贸出口趋势 `66aa4eac4bb1f40b86c46eab` | 企业外贸详情 `66a0f2dd99487dc935c43946`<br>企业外贸经营备案 `66c9a953268e9d7292c1a941`<br>企业进出口信用 `66b0a51fce5e524754b84fe3`<br>企业海外认证 `66c9a953268e9d7292c1a96e` | 外贸明细：`resultList.tradeTime`、`productName`（商品）、`hsCode`/`hsCodeName`（海关编码）、`buyerName`（买方）、`destCountry`/`origCountry`、`destPort`/`origPort`、`transType`（运输方式）、`incoterm`（贸易条款）。<br>订单地区：`resultList.destCountry`、`count`、`amount`（美元）、`weight`（千克）。<br>出口趋势：`exportTrend.year`、`count`、`amount`（美元）。<br>扩展：`tradeProductsList`、`mainDestCountriesList`、`ecrBusinessType`/`ecrCreditType`。 | 外贸明细含贸易日期但无单笔金额；订单地区为累计聚合、无年份过滤，不冒充指定单年数据；出口趋势按实际有值年份比较，缺年不补零；海关备案或英文站不等于实际报关出货。 |
| **9. 制造工厂、渠道与电商** | `handaas.factory`<br>`handaas.goods`<br>`handaas.store` | 工厂信息 `66aa4eac4bb1f40b86c46ebd`<br>工厂产品统计 `6725e5b9ba65854594baebd2`<br>企业渠道信息 `66b71b498dd25dbfbe8b0a90`<br>企业国内外网店概况 `66d5b7df537c3f61d646c327`<br>企业旗下餐饮品牌门店 `66f3d8bf64bd2be52d68a0e9`<br>餐饮品牌门店统计 `66f3d8c064bd2be52d68a159` | 工厂实力 `66aa4eac4bb1f40b86c46ee6`<br>工厂产品明细 `6725e5b9ba65854594baebc7`<br>企业电商商品概况/明细 `66c33eff3c0917a9a02feba8` / `66c33eff3c0917a9a02feb9d`<br>企业参展信息 `66a26918ff3066996ecc6471` | 工厂：`factoryTypeList`、`companyTechnicList`（工艺）、`factoryControlOemMode`（代工模式）、`isSupportProofing`（打样）、`mainDeviceList`（设备）、`productCategoriesStatInfo`。<br>渠道：`productList`、`channelTypeList`、`tradeModelList`、`domesticMainMarketList`、`foreignMainMarketList`。<br>网店：`domesticEshopPlatformList`（1688/淘宝/天猫/京东/抖音等）、`foreignEshopPlatformList`（Alibaba/Made-in-China/AliExpress/Amazon等）、`domesticEshopProductList`、`foreignEshopProductList`。 | 工厂档案与只有销售标签分开；餐饮品牌门店按 `brandId` 去重，品牌总店数不等于单一法人自营店数。 |
| **10. 资质、空间与合规风险** | `handaas.qualification`<br>`handaas.property`<br>`handaas.enterprise` | 资质证书明细 `66a2515d95054069ad854d06`<br>办公地址统计 `6786528b1677add9f934359d`<br>办公地址明细 `6786528b1677add9f934358f`<br>法律诉讼风险概况 `66bb1aa834d3cd3e43928163`<br>经营异常 `66a248f381d41651f2689d95` | 资质证书概况 `66a24df68912d491d34ab0a1`<br>排污许可 `669fb43c20af1f9f069fd234`<br>行政许可 `669fb610a32fff27615b0c03`<br>税务信用 `66a0fdd717bd5e388bd18485` | 资质：`resultList.certType`（如 ISO9001 质量管理、环境管理体系、排污许可、对外贸易备案、3C、行业许可）、`certStatus`、`certExpireTime`。<br>办公空间：`cityCount`、`officeCityStats.city/count`、`officeAddress/officeSourceType`。<br>司法与异常：`caTotal`/`caLianTotal`/`caKaitingTotal`/`jdTotal`/`enforcementTotal`/`edTotal`/`limitedTotal`（七类独立累计数）、`anomalyCount` 与列入/移出记录、税务评级 `year/grade`。 | 办公地址按来源（工商/年报/招聘/工厂）分层，同城多条地址只计 1 家企业；七类法律记录各自独立、不相加成总案件数或信用分；经营异常含历史已移出记录，仅作合规复核提示。 |

---

## 二、跨行业普适的多维特征工程体系（Feature Engineering）

为确保任意行业的种子客户名单都能生成高质量的 B2B 客户画像与建模报告，特征工程将上述 10 大板块规整为**一企一行（截面）或一企一期（时序）**的四类标准特征集：

### 2.1 四维业务词库与证据分级提取（文本特征提取）

不同于仅针对单一行业的硬编码词表，本 Skill 采用**“跨行业规则词库 + 多板块开放业务词自适应提取”**双层机制：

1. **四类语义槽位（Semantic Slots）**：
   - **业务赛道与方向（Business Domain）**：企业所处的具体业务领域（如国际货运代理、工业自动化与机器人、医疗器械生产与经销、跨境电商运营、企业管理与财税服务、工程建设与总承包、塑料与化工新材料、专用软件与信息安全等，并支持从任意行业的二级行业与高频主营标签自动生成开放赛道）。
   - **核心产品与服务标的（Products & Offerings）**：从 `businessTags`、`tagNames`、渠道 `productList`、工厂 `productCategoriesStatInfo`、网店 `domesticEshopProductList`/`foreignEshopProductList`、招投标中标 `subjectMatterList`、外贸 `productName`/`hsCodeName`、软著 `srSoftwareName`、商标 `tmServiceContents.detail`/`brandProductList`、上市主营 `itemName` 中提取的具体产品或服务名称。
   - **生产工艺与技术能力（Processes & Technologies）**：从工厂 `companyTechnicList`/`mainDeviceList`、专利 `patentName`/`patentIPC`、标准 `stdTitle`、资质 `certType`、招聘技术岗位职责中提取的工艺、工序或技术体系。
   - **经营角色与商业模式（Operating Roles & Models）**：从 `enterpriseClassification`（生产型、销售型、生产销售型）、工厂 `factoryControlOemMode`（OEM/ODM/自产）、渠道 `channelTypeList`/`tradeModelList`（B2B、B2C、进出口、批发分销、品牌连锁）、招投标 `role`（中标供应方、招标采购方）中提取的产业链位置。

2. **三级证据置信度（Evidence Tiers）**：
   - **Tier 3（实绩与经营活动印证）**：除工商登记/标签外，还获得企业简介/渠道列品、期内招聘职责、中标标的、工厂产品/工艺、外贸商品、网店商品、软著/专利/商标明细中至少一项非登记证据的交叉支持。
   - **Tier 2（多源登记与标签一致）**：工商经营范围与企业业务标签/产品标签相互印证。
   - **Tier 1（单一登记或标签线索）**：仅单一登记来源出现，且排除过宽经营范围（$\ge 16$ 个分句且无其他佐证）及截断标签。对宽泛登记名单，纯登记条款不单独作为主营方向；有标签、自述、招聘职责或中标标的等非登记证据的方向优先。

### 2.2 标签编码、数值分档与组合特征（结构化特征构建）

| 特征维度 | 原始板块来源 | 标准化分档 / 编码规则 | 组合衍生特征与建模用途 |
|---|---|---|---|
| **公司年限（Tenure）** | 工商照面 `foundTime` vs 资料截点 | `3年以内`、`3–5年`、`5–7年`、`7年以上`（及连续年龄数值） | 区分初创/新兴成长型企业（$<5$年）与成熟存量企业（$\ge 7$年） |
| **注册资本（RegCapital）** | 工商照面 `regCapital.value/coinType` | 同币种（人民币）分档：`50万以下`、`50–100万`、`100–500万`、`500–1000万`、`1000–5000万`、`5000万–1亿`、`1亿以上` | 衡量资本准入门槛；外币单列，不跨币种混算 |
| **年营业额（Turnover）** | 企业经营规模 `annualTurnover` / 经营实力 `incomeList` | `100万以下`、`100万–1000万`、`1000万–1亿`、`1亿–10亿`、`10亿以上` | 衡量营收体量档位；保留原始区间，不用中点捏造精确营收 |
| **人员规模（Headcount）** | 企业指标 `enterpriseSize` + 规模区间 + 年报/社保 | 四档：`大型企业`、`中型企业`、`小型企业`、`微型企业`；人数区间：`50人以下`、`50–100人`、`100–300人`、`300–500人`、`500–1000人`、`1000人以上` | 四档规模与人数区间、年报人数、单险种参保人数分列互不覆盖 |
| **资质与创新层级（Credentials）** | 企业标签 + 资质证书 + 专利 + 软著 + 标准 | 科技资质（高新/专精特新/小巨人/瞪羚）、体系认证（ISO9001/环境/排污/外贸备案/行业许可）、知识产权持有（发明授权/实用新型/外观/软著/参编标准） | 构建“研发与合规密集度”特征（有发明专利、有体系认证、有科技认定） |
| **组织与空间覆盖度（Footprint）** | 分支机构 + 对外投资 + 办公地址 + 招聘城市 + 招投标区域 | 有无分支、有无对外投资、分支+投资双布局、跨城分支/异地办公/异地招聘标记 | 构建“多主体组织网络”与“跨区域经营覆盖度”组合特征 |
| **市场与渠道活跃度（Market Activity）** | 官网 + 推广 + 网店 + 渠道 + 外贸 + 招投标 + 招聘 | 官网功能模块（解决方案/案例/招商/英文海外站）、推广活跃、电商/跨境平台商品发布、海关报关/外贸地区、招投标中标/采购、近期招聘活跃 | 构建“线上数字化获客”“跨境外贸参与度”“公开项目招采活跃度”组合特征 |

---

## 三、多维度 B2B 客户画像建模与评分方法

**覆盖口径**：每个板块同时报告 `已查询企业数` 与 `有记录企业数`。全量查询后只有部分企业有正记录时，写作“全量查询，N 家有记录”，不写成“局部覆盖”；只有未查询或未路由的板块才写“本快照未归档”。未返回、空列表与真实零分别保留，不补零。

参考业界成熟的 B2B 种子客户建模范式（如多板块特征选型 → 客群聚类划分 → 随机森林特征重要性评估 → 业务模式客群多维画像对比 → 业务识别与客群相似度评分模型），本 Skill 在分析与建模层提供以下核心能力：

### 3.1 客群定位与划分模型（Cohort Discovery & Segmentation）

1. **客户共性提炼与目标客群定位（首选主线）**：
   - **高共识基线特征与套话剥离（`cohort-consensus-traits`）**：按可判样本统计成立年限、企业体量、人民币注册资本、省域聚集、核心二级行业及主赛道方向的高共识门槛，并显式对比剔除“技术进出口/货物进出口/技术服务/国内贸易代理”等工商登记泛化套话，避免误把通用条款当作目标客户共性。
   - **目标客群层级原型（`cohort-target-archetypes`）**：按“实证经营角色 × 核心实质业务方向”将全部确权企业互斥归并为：
     - **核心主力客群｜实体制造与生产加工**：制造业登记主体或具备工厂工艺/生产加工实证；
     - **垂直协同客群｜同赛道商贸与技术研发配套**：虽登记为批发零售或科技服务，但实际经营方向聚焦名单主赛道；
     - **延伸/长尾客群｜跨界下游应用与独立细分**：具有明确非核心业务线索的非物流主体；
     - **待清洗/外围噪声｜物流保障及缺实证主体**：运输仓储等外围履约服务或无具体产品线索的主体，用于扩样前清洗隔离。
2. **多板块可解释规则客群（Rule-Based Explainable Cohorts）**：
   - 自动识别名单中具有统计显著性与业务解释力的多板块特征组合（如“多主体组织与技术研发型”“生产制造与资质认证型”“跨境贸易与海外站点型”“多岗位协同扩张型”及具体业务赛道客群）。
   - 每张客群卡必须经过**非定义性维度交叉检验**：用未参与定义该群的独立板块维度（如行业分布、企业规模、年限、资本、专利、官网、招聘等）与同口径其余可判企业对照。
   - **同质性守卫（Homogeneity Guard）**：当企业规模、成立年限、注册资本、科技/规上资质等 4 个以上维度的主导档位占比均 $\ge 85\%$（或 6 个以上维度 $\ge 75\%$）时，名单在多板块特征上高度同质；不强行划分 A/B/C 客群，改为输出《多板块特征同质性与分群适用性》及可用的业务赛道差异。分群需要成员之间存在可区分、可复用的差异，任意切分只会制造标签。
3. **业务模式客群划分（辅助对照）**：按一企一行的经营模式与实证角色，将客户分为生产制造与工贸一体（制造业登记，或具备生产角色且有工厂/工艺/生产特征实证，不因批发企业仅带算法标签`'生产型'`而误归生产制造群）、贸易流通与供应链（批发零售/销售贸易型/供应链）、技术研发与专业服务（软件、科技推广、研究、专业技术服务）、综合与其他（无法归入前三者，小样本单列）。该划分只使用已观察字段，不按公司名称或规模强行凑数；小样本组只作观察，不称典型客群。若名单在规模、年限、资本与资质上高度同质，则先触发同质性守卫，不强行分群。
4. **多维无监督聚类分群（C1 K-Means / C2 Gower+K-Medoids / C3 HDBSCAN）**：
   - 对经过缺失与量纲标准化的一企一行多板块特征矩阵进行聚类，探索分成 $K \in \{3, 4, 5, 6\}$ 类时的簇分布、轮廓系数（Silhouette）与重采样稳定性（ARI），选出最优客群划分（如典型三类客群）并给出每类的真实中心代表企业与成员清单。

### 3.2 特征重要性与独立运营分化分析（Feature Importance & Discriminative Ranking）

为回答“除了行业与角色先验分类外，哪些板块维度对区分不同客户群体影响最大”（如公司年限、企业规模、人员规模、注册资金、年营业额、资质证书、对外投资、分支机构、专利结构、官网/海外站点、进出口记录、商品发布、招聘职能等）：

- **随机森林特征重要度 / 归一化信息增益（RF Impurity Importance / Normalized Mutual Information）**：
  - 当名单存在 $\ge 2$ 个有效客群（聚类簇、多维规则主客群或用户授权标签）时，在已知特征子集上计算各板块维度对客群分类的降低不纯度贡献（Gini Importance / 互信息占比，归一化为 $100\%$），输出**《多板块特征重要度排序》**，并单列剔除先验行业/角色维度后排名靠前的**独立运营分化特征**，避免同义标签主导判断。
  - 同时生成**各客群在关键维度上的对比分布**（如生产制造、贸易流通、技术研发等客群在公司年限、行业、规模/人员、注册资本/营业额、专利/资质、组织网络、线上/跨境/招采行为上的占比与已知分母 $H/K$）。

### 3.3 业务识别模型与客户相似度评分（Business Identification & Similarity Scoring）

1. **逐企业务识别与两两业务相似度（Pairwise Business Similarity）**：
   - 对任意两家已识别出具体业务特征的企业 $(i, j)$，计算业务特征集合 $(F_i, F_j)$ 的重合度：
     $$\text{Similarity}(i, j) = \frac{|F_i \cap F_j|}{|F_i \cup F_j|} \times 100\%$$
   - 分别统计**同登记行业**与**跨登记行业**的可比企业对、单项重合对、多项重合对（$|F_i \cap F_j| \ge 2$）及双方均有非登记实证（Tier 3）支持的高置信相似对，并自动提取跨行业业务相同案例与同行业业务不重合反例。
2. **典型客群画像相似度评分与召回核验（Cohort Profile Similarity & Recall）**：
   - 对每个已确立的典型客群 $c \in \{A, B, C, \dots\}$，以各板块维度的特征重要度 $w_d$ 与该客群在维度 $d$ 上的分布概率/匹配度 $p_{c,d}(x_{i,d})$，构建可复算的多维客群相似度评分：
     $$\text{Score}_c(i) = \frac{\sum_{d \in \mathcal{D}_{\text{known}}(i)} w_d \cdot s_{c,d}(x_{i,d})}{\sum_{d \in \mathcal{D}_{\text{known}}(i)} w_d} \times 100$$
   - 在已确权种子客户上核验业务识别模型覆盖率（Recall）与各客群相似度得分分布；所有得分均绑定具体命中的板块字段与 `evidence_id`。
   - **严格铁律**：未查询或缺失的字段不填零、不扣分（仅在已知维度或显式标明覆盖度的维度上对账）；外部相似度得分仅衡量企业与种子客群公开特征的接近程度，**绝不宣称成交概率、采购预算或信用评级**。
