"""Universal multi-board portrait synthesis, cohort segmentation, feature importance, and similarity scoring."""
from __future__ import annotations

import copy
import math
from collections import Counter, defaultdict

from common import ROUTES, now
from portfolio_business_similarity import build_business_similarity
from portfolio_brief import build_brief
from portfolio_cohort_discovery import (build_cohort_discovery,
                                        classify_industry_flags,
                                        has_manufacturing_evidence,
                                        observed_factory_subjects)


def _sorted_counts(counter, limit=None):
    items = sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0])))
    return items[:limit] if limit is not None else items
from portfolio_facts import FACE, INDUSTRY, PRODUCT, SIZE, TAGS, PortfolioFacts, panel
from portfolio_operations import (ANOMALY, CERT, CHANNEL, ESTORE_OVERVIEW,
                                  FACTORY,
                                  FACTORY_PRODUCTS, HIRING, LEGAL, PATENT,
                                  PROJECTS, PROMOTION, SITE, SOCIAL, SOFTWARE,
                                  STANDARD, TRADE_DETAIL, TRADE_REGION,
                                  TRADE_TREND)
from portfolio_structure import ANNUAL, BRANCH, INVESTMENT, OFFICE_STATS, WORKFORCE, structure

INTRO = '6682b0b370f56cb7d77701e0'
DOMAIN = '66a0f258ce3408eb23b56706'
FINANCING = '66a0f56efc5601eba12cc2e3'
STRENGTH = '66a0f4dc5107227d28e4d15f'
HEAD_OFFICE = '66bf124bf134a4c21b4fc2eb'
REL_GRAPH = '66bf124bf134a4c21b4fc30b'
BUILD_PROJ = '66aba795520b164ce252e5e7'
BUILD_CONTRACT = '66aba795520b164ce252e60d'
FOOD_STORE = '66f3d8bf64bd2be52d68a0e9'
FOOD_STATS = '66f3d8c064bd2be52d68a159'
LISTED_MAIN = '66f509f628fcc6f71008a41a'
PATENT_DETAIL = '675ce2520e009a9ea37eda0e'
TRADEMARK_STATS = '66d5b7df537c3f61d646c2dc'
TRADEMARK_OVERVIEW = '671357d127ab3417e1f3f21b'
TRADEMARK_LIST = '6713537822fc5904b878fbcc'
BRAND_OVERVIEW = '66c33eff3c0917a9a02feb80'
TRADE_OVERVIEW = '66a0f2dd99487dc935c43946'

TENURE_BANDS = ('7年以上', '5–7年', '3–5年', '3年以内')
SIZE_BANDS = ('大型企业', '中型企业', '小型企业', '微型企业')
CAPITAL_BANDS = ('5000万以上', '1000–5000万', '500–1000万', '100–500万', '100万以下')


def _tenure_band(age):
    if age is None or not isinstance(age, (int, float)):
        return ''
    if age >= 7:
        return '7年以上'
    if age >= 5:
        return '5–7年'
    if age >= 3:
        return '3–5年'
    return '3年以内'


def _rmb_capital_map(ctx):
    """Return {sid: (value_in_yuan, band_label)} for unambiguous RMB registered capital."""
    coins = defaultdict(set)
    vals = defaultdict(set)
    for sid, records in ctx.field(FACE, 'regCapital.coinType').items():
        for r in records:
            if r.get('status') == 'observed' and isinstance(r.get('raw_value'), str) and r['raw_value'].strip():
                coins[sid].add(r['raw_value'].strip())
    for sid, records in ctx.field(FACE, 'regCapital.value').items():
        for r in records:
            raw = r.get('raw_value')
            if r.get('status') in ('observed', 'zero') and isinstance(raw, (int, float)) and not isinstance(raw, bool):
                if math.isfinite(float(raw)) and float(raw) >= 0:
                    vals[sid].add(float(raw))
    result = {}
    non_rmb = set()
    for sid, num_set in vals.items():
        if len(num_set) != 1:
            continue
        coin_set = coins.get(sid)
        if coin_set and coin_set != {'人民币'}:
            non_rmb.add(sid)
            continue
        if not coin_set:
            continue
        amount = next(iter(num_set))
        if amount >= 50_000_000:
            band = '5000万以上'
        elif amount >= 10_000_000:
            band = '1000–5000万'
        elif amount >= 5_000_000:
            band = '500–1000万'
        elif amount >= 1_000_000:
            band = '100–500万'
        else:
            band = '100万以下'
        result[sid] = (amount, band)
    return result, non_rmb


def _positive_num_subjects(ctx, pid, field):
    hits, known = set(), set()
    for sid, records in ctx.field(pid, field).items():
        for r in records:
            raw = r.get('raw_value')
            if r.get('status') in ('observed', 'zero') and isinstance(raw, (int, float)) and not isinstance(raw, bool):
                known.add(sid)
                if raw > 0:
                    hits.add(sid)
    return hits, known


def _any_observed_subjects(ctx, pairs):
    hits = set()
    used_sources = []
    for pid, field in pairs:
        field_map = ctx.field(pid, field)
        found = False
        for sid, records in field_map.items():
            for r in records:
                raw = r.get('raw_value')
                if r.get('status') != 'observed' or raw is None:
                    continue
                if isinstance(raw, bool) and not raw:
                    continue
                if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw <= 0:
                    continue
                if isinstance(raw, (str, list, dict)) and not raw:
                    continue
                hits.add(sid)
                found = True
        if found:
            used_sources.append((pid, field))
    return hits, used_sources


def _patent_subjects(ctx):
    hits, inv_hits = set(), set()
    for sid, records in ctx.field(PATENT, 'patentTypeStat').items():
        for r in records:
            raw = r.get('raw_value')
            if r.get('status') == 'observed' and isinstance(raw, dict):
                vals = [v for v in raw.values() if isinstance(v, int) and not isinstance(v, bool)]
                if any(v > 0 for v in vals):
                    hits.add(sid)
                if (raw.get('inventionLicPatentCount') or 0) > 0 or (raw.get('inventionAppPatentCount') or 0) > 0:
                    inv_hits.add(sid)
    extra, _ = _any_observed_subjects(ctx, ((SOFTWARE, 'resultList.srSoftwareName'),
                                            (STANDARD, 'resultList.stdTitle'),
                                            (PATENT_DETAIL, 'patentList.patentName')))
    return hits | extra, inv_hits


def _trademark_brand_subjects(ctx):
    return _any_observed_subjects(ctx, (
        (TRADEMARK_STATS, 'tmTypeStats'),
        (TRADEMARK_OVERVIEW, 'tmCount'),
        (TRADEMARK_OVERVIEW, 'tmValidNumber'),
        (TRADEMARK_OVERVIEW, 'tmTypeList'),
        (TRADEMARK_LIST, 'resultList.tmName'),
        (BRAND_OVERVIEW, 'brandProductList'),
        (CHANNEL, 'productBrandList'),
        (ESTORE_OVERVIEW, 'domesticEshopBrandList'),
        (ESTORE_OVERVIEW, 'foreignEshopBrandList'),
        (FOOD_STORE, 'storeList.brandName'),
    ))


def _website_promo_subjects(ctx):
    site_fields = ('domainSolution', 'domainCustomerCase', 'domainMerchant',
                   'domainApplyTrial', 'domainEnglishVersion', 'domainAppDownload',
                   'domainJoinUs', 'domainLogin', 'domainHttps')
    site_hits = set()
    used = []
    for f in site_fields:
        for sid, records in ctx.field(SITE, f).items():
            if any(r.get('status') == 'observed' and r.get('raw_value') is True for r in records):
                site_hits.add(sid)
                if (SITE, f) not in used:
                    used.append((SITE, f))
    dom_hits, dom_src = _any_observed_subjects(ctx, ((DOMAIN, 'resultList.isHomePage'),
                                                     (DOMAIN, 'resultList.websiteRecord'),
                                                     (DOMAIN, 'total')))
    prmt_hits, _ = _positive_num_subjects(ctx, PROMOTION, 'prmtLinksNumber')
    if prmt_hits:
        used.append((PROMOTION, 'prmtLinksNumber'))
    for s in dom_src:
        if s not in used:
            used.append(s)
    return site_hits | dom_hits | prmt_hits, site_hits, prmt_hits, used


def _credential_subjects(ctx):
    flag_fields = ('isHighTechEnterprise', 'isSpecializedAndNew', 'isSpecializedAndNewGiant',
                   'isGazelleEnterprise', 'isUnicornEnterprise', 'hasStock')
    scale_fields = ('isAboveScaleIndustry', 'isAboveScaleService',
                    'isAboveScaleWholesaleRetail', 'isAboveScaleAccommodationCatering')
    hits, high_tech, spec_new, above_scale = set(), set(), set(), set()
    used = []
    for f in flag_fields:
        for sid, records in ctx.field(TAGS, f).items():
            for r in records:
                val = r.get('raw_value')
                if r.get('status') == 'observed' and (val is True or val in ('是', 1, '1', 'true', 'True')):
                    hits.add(sid)
                    if f == 'isHighTechEnterprise':
                        high_tech.add(sid)
                    elif f in ('isSpecializedAndNew', 'isSpecializedAndNewGiant'):
                        spec_new.add(sid)
                    if (TAGS, f) not in used:
                        used.append((TAGS, f))
    for f in scale_fields:
        for sid, records in ctx.field(SIZE, f).items():
            for r in records:
                val = r.get('raw_value')
                if r.get('status') == 'observed' and (val is True or val in ('是', 1, '1', 'true', 'True')):
                    hits.add(sid)
                    above_scale.add(sid)
                    if (SIZE, f) not in used:
                        used.append((SIZE, f))
    cert_hits, cert_src = _any_observed_subjects(ctx, ((CERT, 'resultList.certType'),))
    hits |= cert_hits
    used.extend(s for s in cert_src if s not in used)
    return hits, high_tech, spec_new, above_scale, cert_hits, used


def _board_coverage_panel(ctx):
    """Panel 1: 10-board data survey and coverage matrix."""
    ic_hits, ic_src = _any_observed_subjects(ctx, (
        (FACE, 'industry.secondIndustry'), (FACE, 'business'), (FACE, 'foundTime'),
        (TAGS, 'businessTags'), (PRODUCT, 'tagNames'), (INTRO, 'desc'),
    ))
    cap_map, _ = _rmb_capital_map(ctx)
    cred_hits, _, _, _, _, cred_src = _credential_subjects(ctx)
    size_ids = {sid for sid, p in ctx.profiles.items() if p.get('size') or p.get('headcount_band')}
    fin_hits, fin_src = _any_observed_subjects(ctx, (
        (WORKFORCE, 'annualTurnover'), (STRENGTH, 'incomeList'),
        (ANNUAL, 'annualReportList.arEmployeesNum'), (SOCIAL, 'oldAgeInsuranceNum'),
        (FINANCING, 'fpFinancingCount'), (LISTED_MAIN, 'resultList.reportMainBusinessAnalysis.itemName'),
    ))
    strength_hits = size_ids | set(cap_map) | cred_hits | fin_hits
    strength_src = []
    for pair in ((SIZE, 'enterpriseSize'), (FACE, 'calEnterpriseScale'), (FACE, 'regCapital.value')):
        if ctx.field(*pair):
            strength_src.append(pair)
    for pair in (*cred_src, *fin_src):
        if pair not in strength_src:
            strength_src.append(pair)

    inv_hits, _ = _positive_num_subjects(ctx, INVESTMENT, 'total')
    br_hits, _ = _positive_num_subjects(ctx, BRANCH, 'total')
    hq_hits, hq_src = _any_observed_subjects(ctx, ((HEAD_OFFICE, 'entDetail.parentEnterpriseName'),))
    org_hits = inv_hits | br_hits | hq_hits
    org_src = [pair for pair in ((INVESTMENT, 'total'), (BRANCH, 'total'), *hq_src) if ctx.field(*pair)]

    hire_detail_hits, hire_src = _any_observed_subjects(ctx, (
        (HIRING, 'resultList.recruitingName'),
    ))
    hire_total_hits, _ = _positive_num_subjects(ctx, HIRING, 'total')
    hire_hits = hire_detail_hits | hire_total_hits
    pat_hits, _ = _patent_subjects(ctx)
    pat_src = [pair for pair in ((PATENT, 'patentTypeStat'), (SOFTWARE, 'resultList.srSoftwareName'),
                                 (STANDARD, 'resultList.stdTitle')) if ctx.field(*pair)]
    tm_hits, tm_src = _trademark_brand_subjects(ctx)
    web_hits, _, _, web_src = _website_promo_subjects(ctx)
    bid_hits, bid_src = _any_observed_subjects(ctx, (
        (PROJECTS, 'resultList.role'), (PROJECTS, 'total'),
        (REL_GRAPH, 'biddingCustomers.customId'), (REL_GRAPH, 'biddingSuppliers.nameId'),
        (BUILD_PROJ, 'resultList._id'), (BUILD_CONTRACT, 'resultList.contractId'),
    ))
    trade_hits, trade_src = _any_observed_subjects(ctx, (
        (TRADE_DETAIL, 'resultList.productName'), (TRADE_REGION, 'resultList.destCountry'),
        (TRADE_TREND, 'exportTrend.year'), (TRADE_OVERVIEW, 'tradeProductsList'),
    ))
    mfg_hits, mfg_src = _any_observed_subjects(ctx, (
        (FACTORY, 'companyTechnicList'), (FACTORY, 'factoryTypeList'),
        (FACTORY_PRODUCTS, 'productCategoriesStatInfo'), (CHANNEL, 'channelTypeList'),
        (CHANNEL, 'productList'), (ESTORE_OVERVIEW, 'domesticEshopPlatformList'),
        (ESTORE_OVERVIEW, 'foreignEshopPlatformList'), (FOOD_STORE, 'storeList.brandId'),
        (OFFICE_STATS, 'cityCount'),
    ))

    board_specs = (
        ('工商照面与主体信息', ic_hits, ic_src, '行业层级、成立年限、注册省市区、经营范围、主营业务标签',
         (FACE, TAGS, PRODUCT, INTRO, INDUSTRY)),
        ('企业实力与资质规模', strength_hits, strength_src, '规模四档、人员规模、注册资本、营收/社保/融资、科技与规上资质',
         (SIZE, WORKFORCE, ANNUAL, SOCIAL, FINANCING, STRENGTH, LISTED_MAIN)),
        ('组织网络与对外投资', org_hits, org_src, '分支机构、对外投资组合、总分关联与跨城多主体布局',
         (INVESTMENT, BRANCH, HEAD_OFFICE)),
        ('招聘与人才需求数据', hire_hits, hire_src, '招聘岗位总量与活跃度；岗位明细、城市与职责仅在返回时提取',
         (HIRING,)),
        ('专利与技术研发数据', pat_hits, pat_src, '发明授权/发明申请/实用新型/外观设计结构、软著与行业标准',
         (PATENT, SOFTWARE, STANDARD)),
        ('商标与品牌资产数据', tm_hits, tm_src, '商标统计/国际分类、渠道品牌、网店品牌与连锁门店品牌',
         (TRADEMARK_STATS, TRADEMARK_OVERVIEW, TRADEMARK_LIST, BRAND_OVERVIEW,
          CHANNEL, ESTORE_OVERVIEW, FOOD_STORE)),
        ('官网、域名与推广触达', web_hits, web_src, '备案域名、官网解决方案/案例/招商/英文模块、线上推广渠道与链接',
         (SITE, DOMAIN, PROMOTION)),
        ('招投标与项目供应链', bid_hits, bid_src, '中标/招标角色、项目标的物、公开上下游客户与供应商关系',
         (PROJECTS, REL_GRAPH, BUILD_PROJ, BUILD_CONTRACT)),
        ('进出口与跨境外贸数据', trade_hits, trade_src, '海关外贸商品明细、目的国/订单地区、历年出口趋势',
         (TRADE_DETAIL, TRADE_REGION, TRADE_TREND, TRADE_OVERVIEW)),
        ('制造、渠道与电商空间', mfg_hits, mfg_src, '工厂工艺与设备、销售渠道类型、国内外电商平台与办公空间',
         (FACTORY, FACTORY_PRODUCTS, CHANNEL, ESTORE_OVERVIEW, FOOD_STORE, OFFICE_STATS)),
    )

    rows = []
    table_rows = []
    all_sources = []
    active_boards = 0
    for name, hits, srcs, features_desc, pids in board_specs:
        for s in srcs:
            if s not in all_sources:
                all_sources.append(s)
        queried = set()
        for pid in pids:
            queried.update(ctx.queried(pid))
        queried &= set(ctx.ids)
        known = queried | set(hits)
        if hits or queried:
            active_boards += bool(hits)
            note = (f'已查询 {len(queried)} 家，其中 {len(hits)} 家有可用记录；'
                    f'建模维度：{features_desc}。')
            rows.append(ctx.row(name, hits, known=known if known else None, note=note))
            if name == '招聘与人才需求数据' and hire_total_hits and not hire_detail_hits:
                status = f'已查询 {len(queried)} 家，{len(hire_total_hits)} 家有总量（明细未返回）'
            elif not hits:
                status = f'已查询 {len(queried)} 家，暂无记录'
            elif len(queried) * 10 >= ctx.N * 9:
                status = f'全量查询，{len(hits)} 家有记录'
            else:
                status = f'专项查询（{len(queried)} 家），{len(hits)} 家有记录'
            table_rows.append([name, status, f'{len(queried)} / {ctx.N} 家',
                               f'{len(hits)} / {ctx.N} 家', features_desc])
        else:
            table_rows.append([name, '本快照未归档', f'0 / {ctx.N} 家', f'0 / {ctx.N} 家',
                               f'待按需补查（{features_desc}），未取数不填零'])

    top_summary = '、'.join(f'{r["label"]}（{r["H"]} 家）' for r in rows[:5])
    finding = (f'对 {ctx.N} 家确权企业核对 10 大企业数据板块，本快照在 {active_boards} 个板块有可用特征记录：'
               f'其中 {top_summary}。未查询或未归档的板块在建模矩阵中保持未知，不作零值填充。')
    result = panel(
        'board-coverage-overview',
        '十板块数据选型与特征覆盖全景',
        finding,
        rows=rows,
        sources=all_sources,
        period=ctx.as_of,
        interpretation='多维度B2B客户画像建模先对齐各板块的覆盖边界：全量基础板块用于构建全体客户基线，专项深查板块用于刻画研发、组织、招聘、线上触达与招采外贸特征。',
        limit='不同板块的查询范围（A）与可判企业数（K）不同；仅在各板块已知记录内提炼特征，不把未查询板块当作企业没有该项经营活动。',
        display='bar' if len(rows) > 1 else 'table',
    )
    result['proof_table'] = dict(
        title='企业十板块数据覆盖与建模特征矩阵',
        columns=['数据板块', '本批覆盖状态', '已查询企业数', '有记录企业数', '提取的画像与建模特征维度'],
        rows=table_rows,
    )
    return result


def _strength_profile_panel(ctx):
    """Panel 2: Enterprise strength, lifecycle tenure, registered capital, scale & credentials."""
    tenure_groups = defaultdict(set)
    tenure_known = set()
    for sid, p in ctx.profiles.items():
        band = _tenure_band(p.get('age_years'))
        if band:
            tenure_known.add(sid)
            tenure_groups[band].add(sid)

    size_groups = defaultdict(set)
    size_known = set()
    for sid, p in ctx.profiles.items():
        sz = p.get('size')
        if sz in SIZE_BANDS:
            size_known.add(sid)
            size_groups[sz].add(sid)

    cap_map, non_rmb_ids = _rmb_capital_map(ctx)
    cap_groups = defaultdict(set)
    for sid, (_, band) in cap_map.items():
        cap_groups[band].add(sid)
    cap_known = set(cap_map)

    role_prod, role_sale = set(), set()
    role_known = set()
    for sid, p in ctx.profiles.items():
        cls = p.get('enterprise_classification') or ''
        if cls:
            role_known.add(sid)
            if '生产型' in cls:
                role_prod.add(sid)
            if '销售型' in cls or '贸易型' in cls:
                role_sale.add(sid)

    cred_hits, high_tech, spec_new, above_scale, cert_hits, cred_src = _credential_subjects(ctx)

    rows = []
    table_rows = []
    for band in TENURE_BANDS:
        ids = tenure_groups.get(band, set())
        if ids:
            rows.append(ctx.row(f'成立年限：{band}', ids, known=tenure_known,
                                note=f'按成立日期至 {ctx.as_of or "资料截点"} 满年计算。'))
            table_rows.append(['公司年限', band, f'{len(ids)} 家', f'{len(tenure_known)} 家',
                               f'{100 * len(ids) / len(tenure_known):.1f}%'])
    for sz in SIZE_BANDS:
        ids = size_groups.get(sz, set())
        if ids:
            rows.append(ctx.row(f'规模档位：{sz}', ids, known=size_known,
                                note='企业指标标准四档规模，不以人数区间折算。'))
            table_rows.append(['企业规模四档', sz, f'{len(ids)} 家', f'{len(size_known)} 家',
                               f'{100 * len(ids) / len(size_known):.1f}%'])
    for band in CAPITAL_BANDS:
        ids = cap_groups.get(band, set())
        if ids:
            note = '仅统计币种明确为人民币的注册资本' + (f'（另 {len(non_rmb_ids)} 家为外币未混排）。' if non_rmb_ids else '。')
            rows.append(ctx.row(f'注册资本（人民币）：{band}', ids, known=cap_known, note=note))
            table_rows.append(['注册资本（人民币）', band, f'{len(ids)} 家', f'{len(cap_known)} 家',
                               f'{100 * len(ids) / len(cap_known):.1f}%'])
    if role_prod:
        rows.append(ctx.row('经营模式：生产型记录', role_prod, known=role_known,
                            note='来源角色含生产型；同一企业可兼有生产与销售角色。'))
        table_rows.append(['经营模式角色', '含生产型', f'{len(role_prod)} 家', f'{len(role_known)} 家',
                           f'{100 * len(role_prod) / len(role_known):.1f}%'])
    if role_sale:
        rows.append(ctx.row('经营模式：销售/贸易型记录', role_sale, known=role_known,
                            note='来源角色含销售型或贸易型。'))
        table_rows.append(['经营模式角色', '含销售/贸易型', f'{len(role_sale)} 家', f'{len(role_known)} 家',
                           f'{100 * len(role_sale) / len(role_known):.1f}%'])
    if high_tech:
        rows.append(ctx.row('科技资质：高新技术企业', high_tech,
                            note='企业标签明确标记为高新技术企业。'))
        table_rows.append(['企业实力与资质', '高新技术企业', f'{len(high_tech)} 家', f'{ctx.N} 家（全体核查）',
                           f'{100 * len(high_tech) / ctx.N:.1f}%'])
    if spec_new:
        rows.append(ctx.row('科技资质：专精特新/小巨人', spec_new,
                            note='企业标签明确标记为专精特新或专精特新小巨人。'))
        table_rows.append(['企业实力与资质', '专精特新/小巨人', f'{len(spec_new)} 家', f'{ctx.N} 家（全体核查）',
                           f'{100 * len(spec_new) / ctx.N:.1f}%'])
    if above_scale:
        rows.append(ctx.row('实力标识：规模以上/限额以上', above_scale,
                            note='企业指标标记为规上工业、规上服务业或限上批零住餐。'))
        table_rows.append(['企业实力与资质', '规上/限上企业', f'{len(above_scale)} 家', f'{ctx.N} 家（全体核查）',
                           f'{100 * len(above_scale) / ctx.N:.1f}%'])

    sources = [pair for pair in ((FACE, 'foundTime'), (SIZE, 'enterpriseSize'),
                                 (FACE, 'regCapital.value'), (FACE, 'regCapital.coinType'),
                                 (TAGS, 'enterpriseClassification'), *cred_src)
               if ctx.field(*pair)]
    parts = []
    if tenure_known:
        mature = len(tenure_groups.get('7年以上', ()))
        parts.append(f'年限可判 {len(tenure_known)} 家中，7 年以上成熟型企业 {mature} 家')
    if size_known:
        top_sz, top_sz_ids = max(size_groups.items(), key=lambda kv: (len(kv[1]), kv[0]))
        parts.append(f'规模四档可判 {len(size_known)} 家中，{top_sz}最多（{len(top_sz_ids)} 家）')
    if cap_known:
        over_10m = len(cap_groups.get('1000–5000万', ())) + len(cap_groups.get('5000万以上', ()))
        parts.append(f'人民币注册资本可判 {len(cap_known)} 家中，1000 万及以上 {over_10m} 家')
    if cred_hits:
        parts.append(f'至少 {len(cred_hits)} 家具有高新、专精特新、规上或资质证书记录')
    finding = '；'.join(parts) + '。' if parts else '已完成基础属性与企业实力字段对齐。'
    result = panel(
        'board-enterprise-strength',
        '企业实力、规模与生命周期多维画像',
        finding,
        rows=rows,
        sources=sources,
        period=ctx.as_of,
        interpretation='结合成立年限、规模四档、人民币注册资本、经营角色与科技/规上资质，区分成熟规模企业、技术成长型企业与商贸小微企业。',
        limit='不同维度的有效可判分母（K）不同；外币注册资本不按估计汇率折算混排，注册资本亦不代表实缴资金或当前现金流。',
        display='table',
    )
    if table_rows:
        result['proof_table'] = dict(
            title='企业基础属性与实力维度分布',
            columns=['画像维度', '分档/特征', '命中企业数 (H)', '可判分母 (K)', '已知占比 (H/K)'],
            rows=table_rows,
        )
    return result


def _extract_feature_matrix(ctx, similarity=None):
    """Build a per-subject multi-board categorical feature dictionary and dimension metadata."""
    cap_map, _ = _rmb_capital_map(ctx)
    cred_hits, high_tech, spec_new, above_scale, cert_hits, cred_src = _credential_subjects(ctx)
    inv_hits, _ = _positive_num_subjects(ctx, INVESTMENT, 'total')
    br_hits, _ = _positive_num_subjects(ctx, BRANCH, 'total')
    pat_hits, inv_pat = _patent_subjects(ctx)
    tm_hits, tm_src = _trademark_brand_subjects(ctx)
    web_hits, site_mod_hits, prmt_hits, web_src = _website_promo_subjects(ctx)
    hire_hits, _ = _any_observed_subjects(ctx, ((HIRING, 'resultList.recruitingName'), (HIRING, 'total')))
    bid_hits, _ = _any_observed_subjects(ctx, ((PROJECTS, 'resultList.role'), (PROJECTS, 'total')))
    trade_hits, _ = _any_observed_subjects(ctx, (
        (TRADE_DETAIL, 'resultList.productName'), (TRADE_REGION, 'resultList.destCountry'),
        (TRADE_TREND, 'exportTrend.year'), (TRADE_OVERVIEW, 'tradeProductsList'),
    ))
    chan_hits, _ = _any_observed_subjects(ctx, (
        (CHANNEL, 'channelTypeList'), (CHANNEL, 'productList'),
        (ESTORE_OVERVIEW, 'domesticEshopPlatformList'), (ESTORE_OVERVIEW, 'foreignEshopPlatformList'),
        (FACTORY, 'companyTechnicList'), (FACTORY, 'factoryTypeList'),
    ))

    sim_by_sid = {}
    if isinstance(similarity, dict):
        for p in similarity.get('profiles', ()):
            sim_by_sid[p['subject_id']] = p

    matrix = {}
    for sid, p in ctx.profiles.items():
        tenure = _tenure_band(p.get('age_years'))
        ind_l1 = p.get('industry_l1') or ''
        ind_l2 = p.get('industry_l2') or ''
        size = p.get('size') or ''
        headcount = p.get('headcount_band') or ''
        cap_band = cap_map[sid][1] if sid in cap_map else ''
        cls = p.get('enterprise_classification') or ''
        if '生产型' in cls and ('销售型' in cls or '贸易型' in cls):
            role = '生产销售复合型'
        elif '生产型' in cls:
            role = '生产制造型'
        elif '销售型' in cls or '贸易型' in cls:
            role = '销售贸易型'
        elif cls:
            role = cls
        else:
            role = ''

        cred_state = ('高新/专精特新' if (sid in high_tech or sid in spec_new) else
                      '规上或持证' if (sid in above_scale or sid in cert_hits) else '未见科技/规上标记')
        org_state = ('分支+投资双布局' if (sid in inv_hits and sid in br_hits) else
                     '仅对外投资' if sid in inv_hits else
                     '仅分支机构' if sid in br_hits else '单一主体/未见分支投资')
        ip_state = ('发明专利持有' if sid in inv_pat else
                    '其他专利/软著/标准' if sid in pat_hits else '未见专利记录')
        web_state = ('官网模块+推广双活跃' if (sid in site_mod_hits and sid in prmt_hits) else
                     '有官网或推广记录' if sid in web_hits else '未见官网/推广记录')
        hire_state = '有近期招聘记录' if sid in hire_hits else '未见招聘记录'
        market_state = ('有招采/外贸/渠道实证' if (sid in bid_hits or sid in trade_hits or sid in chan_hits)
                        else '未见专项市场记录')
        sim_prof = sim_by_sid.get(sid)
        biz_dir = sim_prof['directions'][0] if (sim_prof and sim_prof.get('directions')) else ''

        matrix[sid] = {
            'tenure': tenure,
            'industry_l1': ind_l1,
            'industry_l2': ind_l2,
            'size': size,
            'headcount': headcount,
            'capital': cap_band,
            'role': role,
            'credential': cred_state,
            'organization': org_state,
            'ip': ip_state,
            'digital': web_state,
            'hiring': hire_state,
            'market': market_state,
            'business_dir': biz_dir,
        }

    dimensions = [
        ('industry_l1', '一级行业分类', '工商照面',
         {sid for sid, m in matrix.items() if m['industry_l1']},
         {sid for sid, m in matrix.items() if m['industry_l1']},
         ((FACE, 'industry.firstIndustry'), (INDUSTRY, 'firstIndustry'))),
        ('industry_l2', '二级行业分类', '工商照面',
         {sid for sid, m in matrix.items() if m['industry_l2']},
         {sid for sid, m in matrix.items() if m['industry_l2']},
         ((FACE, 'industry.secondIndustry'), (INDUSTRY, 'secondIndustry'))),
        ('size', '企业规模四档', '企业实力信息',
         {sid for sid, m in matrix.items() if m['size']},
         {sid for sid, m in matrix.items() if m['size']},
         ((SIZE, 'enterpriseSize'),)),
        ('headcount', '人员规模区间', '企业实力信息',
         {sid for sid, m in matrix.items() if m['headcount']},
         {sid for sid, m in matrix.items() if m['headcount']},
         ((FACE, 'calEnterpriseScale'), (TAGS, 'enterpriseScaleAlgValue'))),
        ('tenure', '公司成立年限', '工商照面',
         {sid for sid, m in matrix.items() if m['tenure']},
         {sid for sid, m in matrix.items() if m['tenure']},
         ((FACE, 'foundTime'),)),
        ('capital', '注册资本区间（人民币）', '工商照面/企业实力',
         set(cap_map), set(cap_map),
         ((FACE, 'regCapital.value'), (FACE, 'regCapital.coinType'))),
        ('credential', '科技与规上资质', '企业实力/资质',
         cred_hits, set(ctx.ids), tuple(cred_src) or ((TAGS, 'isHighTechEnterprise'),)),
        ('role', '经营模式（生产/销售型）', '工商/企业标签',
         {sid for sid, m in matrix.items() if m['role']},
         {sid for sid, m in matrix.items() if m['role']},
         ((TAGS, 'enterpriseClassification'),)),
        ('organization', '分支与对外投资网络', '组织与投资板块',
         inv_hits | br_hits, set(ctx.ids),
         ((INVESTMENT, 'total'), (BRANCH, 'total'))),
        ('ip', '专利与技术研发记录', '专利与知产板块',
         pat_hits, set(ctx.ids),
         ((PATENT, 'patentTypeStat'), (SOFTWARE, 'resultList.srSoftwareName'))),
        ('digital', '官网模块与推广触达', '官网与推广板块',
         web_hits, set(ctx.ids), tuple(web_src) or ((SITE, 'domainSolution'),)),
        ('hiring', '招聘岗位活跃度', '招聘数据板块',
         hire_hits, set(ctx.ids),
         ((HIRING, 'resultList.recruitingName'), (HIRING, 'total'))),
        ('market', '招投标、外贸与渠道记录', '招投标/进出口/渠道',
         bid_hits | trade_hits | chan_hits, set(ctx.ids),
         ((PROJECTS, 'resultList.role'), (CHANNEL, 'channelTypeList'), (TRADE_DETAIL, 'resultList.productName'))),
    ]
    if tm_hits:
        dimensions.append((
            'trademark', '商标与品牌布局', '商标数据板块',
            tm_hits, set(ctx.ids), tuple(tm_src),
        ))
        for sid in matrix:
            matrix[sid]['trademark'] = '有商标/品牌记录' if sid in tm_hits else '未见商标记录'
    return matrix, dimensions


def _segment_cohorts(ctx, matrix, similarity=None):
    """Partition by observed business model: production, trade, tech service, other."""
    prof_by_sid = {
        p['subject_id']: p for p in (similarity or {}).get('profiles', [])
    } if similarity else {}
    factory_hits = observed_factory_subjects(ctx)
    cohort_a, cohort_b, cohort_c, cohort_d = set(), set(), set(), set()
    for sid, m in sorted(matrix.items()):
        ind1, ind2 = m['industry_l1'], m['industry_l2']
        role = m['role']
        is_mfg_ind, is_trade_ind, is_tech_ind, _ = classify_industry_flags(ind1, ind2)
        produces = '生产' in role
        sells = '销售' in role or '贸易' in role
        features = prof_by_sid.get(sid, {}).get('features', ())
        mfg_ev = has_manufacturing_evidence(ctx, sid, factory_hits, features)
        if is_mfg_ind or (produces and not is_tech_ind and (not is_trade_ind or mfg_ev)):
            cohort_a.add(sid)
        elif is_trade_ind or sells:
            cohort_b.add(sid)
        elif is_tech_ind:
            cohort_c.add(sid)
        else:
            cohort_d.add(sid)
    groups = [
        ('A类', 'A类：生产制造与工贸一体', cohort_a),
        ('B类', 'B类：贸易流通与供应链', cohort_b),
        ('C类', 'C类：技术研发与专业服务', cohort_c),
        ('D类', 'D类：综合与其他（小样本）', cohort_d),
    ]
    return [group for group in groups if group[2]]


def _gini_impurity(counts, total):
    if total <= 0:
        return 0.0
    return 1.0 - sum((c / total) ** 2 for c in counts.values() if c > 0)


def _compute_feature_importance(ctx, matrix, dimensions, segments):
    """Compute normalized impurity-reduction feature importance across multi-board dimensions."""
    seg_of = {}
    for code, _, members in segments:
        for sid in members:
            seg_of[sid] = code

    raw_scores = []
    for dim_key, label, board_name, hits, known, srcs in dimensions:
        if not hits or len(known) < 3:
            continue
        val_groups = defaultdict(Counter)
        overall = Counter()
        valid_total = 0
        for sid in sorted(known):
            val = matrix[sid].get(dim_key) or ''
            if not val:
                continue
            seg = seg_of.get(sid, '')
            if not seg:
                continue
            val_groups[val][seg] += 1
            overall[seg] += 1
            valid_total += 1
        if valid_total < 3 or len(val_groups) < 2:
            continue
        base_gini = _gini_impurity(overall, valid_total)
        cond_gini = sum(
            (sum(c.values()) / valid_total) * _gini_impurity(c, sum(c.values()))
            for c in val_groups.values()
        )
        gain = max(0.002, (base_gini - cond_gini) * (valid_total / ctx.N))
        used_srcs = [s for s in srcs if ctx.field(*s)]
        if not used_srcs:
            continue
        raw_scores.append(dict(
            key=dim_key, label=label, board=board_name, hits=hits, known=known,
            sources=used_srcs, raw_gain=gain, val_groups=val_groups,
        ))

    total_gain = sum(item['raw_gain'] for item in raw_scores) or 1.0
    for item in raw_scores:
        item['importance_pct'] = 100.0 * item['raw_gain'] / total_gain
    raw_scores.sort(key=lambda x: (-x['importance_pct'], -len(x['hits']), x['label']))
    return raw_scores


def _dominant_value(matrix, members, key, fallback='未见显著集中'):
    counts = Counter(matrix[sid].get(key) for sid in sorted(members) if matrix[sid].get(key))
    if not counts:
        return fallback
    top_val, top_cnt = _sorted_counts(counts, 1)[0]
    return f'{top_val}（{top_cnt}/{len(members)} 家）'


def _feature_importance_panel(ctx, matrix, ranked_features, segments):
    """Panel 3: Multi-board feature importance ranking."""
    rows = []
    table_rows = []
    all_sources = []
    for rank, item in enumerate(ranked_features, 1):
        for s in item['sources']:
            if s not in all_sources:
                all_sources.append(s)
        imp = item['importance_pct']
        dim_key = item['key']
        seg_summaries = []
        for code, _, members in segments:
            if members:
                dom = _dominant_value(matrix, members, dim_key, fallback='-')
                seg_summaries.append(f'{code[:2]}:{dom}')
        contrast_text = '；'.join(seg_summaries)
        note = f'重要度权重 {imp:.2f}%（所属板块：{item["board"]}）；跨群表现：{contrast_text}。'
        rows.append(ctx.row(
            f'{item["label"]}（权重 {imp:.1f}%）',
            item['hits'],
            known=item['known'] if len(item['known']) < ctx.N else None,
            note=note,
        ))
        table_rows.append([
            f'第 {rank} 位',
            item['label'],
            item['board'],
            f'{imp:.2f}%',
            f'{len(item["hits"])} / {len(item["known"])} 家',
            contrast_text,
        ])

    defining = {'industry_l1', 'industry_l2', 'role'}
    non_defining = [item for item in ranked_features if item['key'] not in defining]
    top3 = '、'.join(f'{item["label"]}（{item["importance_pct"]:.2f}%）' for item in ranked_features[:3])
    finding = (f'对 {len(ranked_features)} 个有效多板块特征维度进行客群区分度（Gini 降低不纯度）评估，'
               f'对客群分类贡献度排名前三的维度依次为：{top3}。')
    if non_defining:
        indep2 = '、'.join(f'{item["label"]}（{item["importance_pct"]:.2f}%）' for item in non_defining[:2])
        finding += f'剔除行业与经营角色等先验分组维度后，真正产生独立结构分化的运营特征为：{indep2}。'
    result = panel(
        'board-feature-importance',
        '多板块特征重要度排序与区分度分析',
        finding,
        rows=rows,
        sources=all_sources,
        period=ctx.as_of,
        interpretation='特征重要度衡量各板块维度在区分 A/B/C 三类客群时的降低不纯度贡献（归一化合计 100%）；除行业与角色先验字段外，非定义运营特征的独立分化度是跨行业筛选同类客群的关键权重依据。',
        limit='仅在各维度已知可判样本上评估区分度；未查询的板块不参与权重分配，特征重要度反映客群结构差异而非因果关系。',
        display='table',
    )
    result['proof_table'] = dict(
        title='多板块特征重要度排序与跨客群分布对照',
        columns=['排序', '特征维度', '数据板块', '权重', '有效/可判', '客群主导特征对比'],
        rows=table_rows,
    )
    return result


def _cohort_modeling_panel(ctx, matrix, ranked_features, segments, similarity=None):
    """Panel 4: A/B/C cohort multi-dimensional comparison, similarity scoring & business recall verification."""
    weights = {item['key']: item['importance_pct'] / 100.0 for item in ranked_features}
    profiled_ids = set()
    if isinstance(similarity, dict):
        profiled_ids = {p['subject_id'] for p in similarity.get('profiles', ()) if p.get('features')}

    # Precompute modal distribution per (segment, dim_key) for weighted similarity scoring
    seg_value_probs = {}
    for code, _, members in segments:
        seg_value_probs[code] = {}
        for dim_key in weights:
            counts = Counter(matrix[sid].get(dim_key) for sid in sorted(members) if matrix[sid].get(dim_key))
            known_n = sum(counts.values())
            max_c = max(counts.values(), default=1)
            seg_value_probs[code][dim_key] = {
                val: 0.4 + 0.6 * (cnt / max_c) for val, cnt in counts.items()
            } if known_n else {}

    rows = []
    table_rows = []
    total_recalled = len(profiled_ids)
    overall_recall = 100.0 * total_recalled / ctx.N if ctx.N else 0.0

    for code, full_title, members in segments:
        if not members:
            continue
        scores = {}
        for sid in sorted(members):
            num, den = 0.0, 0.0
            for dim_key, w in weights.items():
                val = matrix[sid].get(dim_key)
                if not val:
                    continue
                den += w
                num += w * seg_value_probs[code][dim_key].get(val, 0.4)
            scores[sid] = 100.0 * num / den if den > 0 else 60.0

        avg_score = sum(scores.values()) / len(scores) if scores else 0.0
        high_sim_cnt = sum(1 for sc in scores.values() if sc >= 75.0)
        recalled_in_seg = len(members & profiled_ids) if profiled_ids else len(members)
        recall_pct = 100.0 * recalled_in_seg / len(members)

        # Pick true medoid/representative company with highest similarity score
        rep_sid = max(members, key=lambda s: (scores.get(s, 0.0), s in profiled_ids, s))
        rep_name = ctx.profiles[rep_sid].get('enterprise_name') or rep_sid

        dom_ind = _dominant_value(matrix, members, 'industry_l2')
        dom_tenure = _dominant_value(matrix, members, 'tenure')
        dom_size = _dominant_value(matrix, members, 'size')
        dom_cap = _dominant_value(matrix, members, 'capital')
        board_highlights = []
        for dim_key, tag_label in (('organization', '组织'), ('ip', '研发'),
                                   ('digital', '线上'), ('hiring', '招聘')):
            dom_v = _dominant_value(matrix, members, dim_key, fallback='')
            if dom_v and not dom_v.startswith('未见') and not dom_v.startswith('单一'):
                board_highlights.append(f'{tag_label}:{dom_v}')
        highlight_str = '；'.join(board_highlights[:2]) or _dominant_value(matrix, members, 'role', fallback='基础登记为主')

        note = (f'占比 {100 * len(members) / ctx.N:.1f}%；业务识别召回率 {recall_pct:.1f}%（{recalled_in_seg}/{len(members)} 家）；'
                f'客群平均相似度 {avg_score:.1f} 分（≥75 分高相似区 {high_sim_cnt} 家）；代表企业：{rep_name}。')
        rows.append(ctx.row(full_title, members, known=ctx.ids, note=note))
        table_rows.append([
            full_title,
            f'{len(members)} 家（{100 * len(members) / ctx.N:.1f}%）',
            dom_ind,
            f'年限:{dom_tenure}；规模:{dom_size}；资本:{dom_cap}',
            highlight_str,
            f'{recall_pct:.2f}%（{recalled_in_seg}/{len(members)}）',
            f'均分 {avg_score:.1f}（高相似 {high_sim_cnt} 家）',
            rep_name,
        ])

    sources = []
    for item in ranked_features[:8]:
        for s in item['sources']:
            if s not in sources:
                sources.append(s)

    seg_summary = '；'.join(f'{title} {len(m)} 家' for _, title, m in segments if m)
    small = [title for _, title, members in segments
             if len(members) < max(5, round(0.05 * ctx.N))]
    finding = (f'基于多板块特征矩阵将 {ctx.N} 家企业按业务模式划分为 {len(segments)} 类客群：{seg_summary}。'
               + (f'其中 {"、".join(small)} 样本较小，仅作观察，不作典型客群。' if small else '')
               + f'将业务识别模型与多维相似度评分应用于种子客户，整体业务识别召回率为 {overall_recall:.2f}%（{total_recalled}/{ctx.N} 家）；各客群的企业数与相似度得分见下表。')
    result = panel(
        'board-cohort-segments',
        '多维客群划分画像、相似度评分与模型验证',
        finding,
        rows=rows,
        sources=sources,
        period=ctx.as_of,
        interpretation=(
            '客群相似度计算公式：Score_c(i) = [Σ_{d ∈ Known(i)} w_d · s_{c,d}(x_{i,d}) / Σ_{d ∈ Known(i)} w_d] × 100，'
            '其中 w_d 为各板块特征重要度权重，仅在企业已观测到的有效维度上加权对账。'
        ),
        limit='客群划分与相似度评分仅衡量企业与本批种子客群公开多板块特征的匹配程度；未查字段不扣分，得分不代表客户成交概率、信用等级或实际采购金额。',
        display='table',
    )
    result['proof_table'] = dict(
        title='多维客群画像对比与业务识别召回/相似度验证表',
        columns=['客群类别', '企业数与占比', '主导二级行业', '年限/规模/注册资本特征', '突出板块特征', '业务识别召回率', '客群相似度得分', '中心代表企业'],
        rows=table_rows,
    )
    return result


_HOMOGENEITY_DIMS = (
    ('size', '企业规模四档', '企业实力信息'),
    ('tenure', '公司成立年限', '工商照面'),
    ('capital', '注册资本区间', '工商照面'),
    ('credential', '科技与规上资质', '企业实力与资质'),
    ('role', '经营模式', '企业标签'),
    ('organization', '分支与投资网络', '组织与投资'),
    ('ip', '专利与研发记录', '专利与知产'),
    ('digital', '官网与推广', '官网与推广'),
    ('industry_l1', '一级行业', '工商照面'),
)


def _homogeneity_profile(ctx, matrix):
    """Detect rosters whose multi-board firmographics are too uniform for meaningful cohort cuts."""
    shares = []
    for key, label, board in _HOMOGENEITY_DIMS:
        values = [m.get(key) for m in matrix.values() if m.get(key)]
        if len(values) < max(3, (len(matrix) + 1) // 2):
            continue
        counts = Counter(values)
        top_value, top_count = _sorted_counts(counts, 1)[0]
        shares.append((key, label, board, top_value, top_count, len(values),
                       top_count / len(values)))
    strong = [item for item in shares if item[6] >= 0.85]
    medium = [item for item in shares if item[6] >= 0.75]
    return len(strong) >= 4 or len(medium) >= 6, shares


def _homogeneity_panel(ctx, shares):
    """State that a homogeneous roster is not split into arbitrary A/B/C cohorts."""
    strong = sorted((item for item in shares if item[6] >= 0.85),
                    key=lambda item: (-item[6], -item[4], item[0]))
    description = '、'.join(
        f'{label}为“{value}”{count}/{known} 家（{share:.0%}）'
        for _, label, _, value, count, known, share in strong[:4]
    )
    finding = (
        f'本批 {ctx.N} 家在 {description} 等维度高度同质；'
        '多板块特征不足以支持稳定、可复用的客群细分。本次不强行划分 A/B/C 客群，'
        '保留全体画像与可用的业务赛道差异。'
    )
    sources = [pair for pair in (
        (SIZE, 'enterpriseSize'), (FACE, 'foundTime'), (FACE, 'regCapital.value'),
        (TAGS, 'isHighTechEnterprise'), (TAGS, 'enterpriseClassification'),
        (PATENT, 'patentTypeStat'), (SITE, 'domainSolution'),
    ) if ctx.field(*pair)]
    result = panel(
        'board-homogeneity',
        '多板块特征同质性与分群适用性',
        finding,
        rows=[ctx.row(
            '全体客户（未强行细分）', ctx.ids,
            note='规模、年限、资本与资质等维度高度同质；不按任意切分制造客群标签。',
        )],
        sources=sources,
        period=ctx.as_of,
        interpretation=(
            '客群细分需要成员之间存在可区分、可复用的多板块差异；'
            '当多数企业落在同一规模、年限、资本与资质档位时，聚类只会按任意切分造出标签。'
        ),
        limit=(
            '同质不等于所有企业完全相同；仍可从业务赛道、产品或具体经营记录观察差异。'
            '未查询的板块保持未知，不因为未归档而记为阴性。'
        ),
        display='table',
    )
    result['proof_table'] = dict(
        title='高度同质的多板块维度与占比',
        columns=['画像维度', '主导特征', '命中企业数', '可判企业数', '占比'],
        rows=[[label, value, f'{count} 家', f'{known} 家', f'{share:.1%}']
              for _, label, _, value, count, known, share in strong],
    )
    return result


def _track_panel(ctx, matrix):
    """Show the remaining usable differentiation by registered industry / business track."""
    groups = defaultdict(list)
    for sid, m in matrix.items():
        track = m.get('industry_l2') or m.get('business_dir') or ''
        if track:
            groups[track].append(sid)
    ordered = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))
    shown = [(track, ids) for track, ids in ordered[:6] if len(ids) >= 2]
    if len(shown) < 2:
        return None
    covered = {sid for _, ids in shown for sid in ids}
    rest = set(matrix) - covered
    if rest:
        shown.append(('其他行业（合计）', sorted(rest)))
    rows, table = [], []
    for track, ids in shown:
        members = set(ids)
        representative = max(
            members,
            key=lambda sid: (len(matrix[sid].get('industry_l2') or ''),
                             ctx.profiles[sid].get('enterprise_name') or '', sid),
        )
        name = ctx.profiles[representative].get('enterprise_name') or representative
        note = (
            f'主导规模：{_dominant_value(matrix, members, "size")}；'
            f'研发：{_dominant_value(matrix, members, "ip")}；'
            f'线上：{_dominant_value(matrix, members, "digital")}；'
            f'组织：{_dominant_value(matrix, members, "organization")}。'
        )
        rows.append(ctx.row(f'{track}（{len(members)} 家）', members, known=ctx.ids, note=note))
        table.append([
            track,
            f'{len(members)} 家',
            _dominant_value(matrix, members, 'size'),
            _dominant_value(matrix, members, 'ip'),
            _dominant_value(matrix, members, 'digital'),
            _dominant_value(matrix, members, 'organization'),
            name,
        ])
    top = '、'.join(f'{track}（{len(ids)} 家）' for track, ids in shown[:3])
    sources = [pair for pair in (
        (FACE, 'industry.secondIndustry'), (INDUSTRY, 'secondIndustry'),
        (PATENT, 'patentTypeStat'), (FACTORY, 'companyTechnicList'),
        (SITE, 'domainSolution'), (TRADE_DETAIL, 'resultList.productName'),
    ) if ctx.field(*pair)]
    result = panel(
        'board-tracks',
        '同质名单中仍可用的业务赛道差异',
        f'在规模、年限与资质高度同质的名单中，登记行业与业务记录仍显示可用差异：{top}。'
        '这些是业务赛道与经营记录的组合，不是客户价值分层。',
        rows=rows,
        sources=sources,
        period=ctx.as_of,
        interpretation=(
            '同一批成熟大型企业中，不同业务赛道在研发记录、官网展示、组织布局与工厂记录上可能不同；'
            '可用于准备赛道化的案例与访谈材料，但不能据此判断采购预算或成交概率。'
        ),
        limit='按二级行业与业务记录分组，同一企业只归一个主赛道；未列入的行业并成“其他行业（合计）”，不表示这些企业没有业务。',
        display='table',
    )
    result['proof_table'] = dict(
        title='业务赛道与可观察的多板块差异',
        columns=['业务赛道 / 二级行业', '企业数', '主导规模', '专利与研发', '官网与推广', '组织网络', '代表企业'],
        rows=table,
    )
    return result


def _industry_size_panel(ctx, matrix):
    """Heatmap of registered secondary industry by enterprise-size tier."""
    known = defaultdict(set)
    by_tier = defaultdict(lambda: defaultdict(set))
    for sid, m in matrix.items():
        industry, size = m.get('industry_l2'), m.get('size')
        if not industry or size not in SIZE_BANDS:
            continue
        known[industry].add(sid)
        by_tier[industry][size].add(sid)
    eligible = [(industry, ids) for industry, ids in known.items() if len(ids) >= 3]
    if len(eligible) < 2:
        return None
    eligible.sort(key=lambda item: (-len(item[1]), item[0]))
    shown = eligible[:8]
    rows = []
    for industry, ids in shown:
        for tier in SIZE_BANDS:
            rows.append(ctx.row(
                industry, by_tier[industry].get(tier, set()), known=ids, column=tier,
                note=f'{industry} 中规模可判 {len(ids)} 家。',
            ))
    top_industry, top_ids = shown[0]
    dominant_tier = max(SIZE_BANDS, key=lambda tier: len(by_tier[top_industry].get(tier, ())))
    dominant_count = len(by_tier[top_industry].get(dominant_tier, ()))
    total_known = sum(len(ids) for ids in known.values())
    finding = (f'规模可判 {total_known} 家中，{top_industry} 最多（{len(top_ids)} 家），'
               f'其中{dominant_tier} {dominant_count} 家；图中列前 {len(shown)} 个二级行业。')
    result = panel(
        'board-industry-size',
        '二级行业与企业规模的客户分布',
        finding,
        rows=rows,
        sources=((SIZE, 'enterpriseSize'), (FACE, 'industry.secondIndustry'),
                 (INDUSTRY, 'secondIndustry')),
        period=ctx.as_of,
        interpretation='同一行业内的规模分化，以及不同行业间的规模差异，用于判断应按行业还是按体量组织材料。',
        limit='只展示规模可判的企业；空白组合不表示没有该行业或该规模，未列出的行业见明细。',
        display='matrix',
    )
    result['row_label'] = '二级行业'
    result['column_label'] = '企业规模'
    result['value_label'] = '企业数'
    return result


def _cohort_size_panel(ctx, matrix, segments):
    """100% size composition of the two most comparable business-model cohorts."""
    if len(segments) < 2:
        return None
    by_code = {code: (title, members) for code, title, members in segments}
    chosen = []
    for code in ('A类', 'B类'):
        group = by_code.get(code)
        if group and len(group[1]) >= 5:
            chosen.append((code, *group))
    if len(chosen) < 2:
        chosen = list(sorted(segments, key=lambda group: (-len(group[2]), group[0]))[:2])
    if len(chosen) < 2:
        return None
    rows, group_known = [], []
    for code, title, members in chosen:
        known = {sid for sid in members if matrix[sid].get('size') in SIZE_BANDS}
        if len(known) < 3:
            return None
        group_known.append((title, known))
        for tier in SIZE_BANDS:
            hits = {sid for sid in known if matrix[sid].get('size') == tier}
            rows.append(ctx.row(
                title, hits, known=known, column=tier,
                note=f'{title} 中规模可判 {len(known)} 家。',
            ))
    parts = []
    for title, known in group_known:
        counts = Counter(matrix[sid]['size'] for sid in sorted(known))
        top_tier, top_count = _sorted_counts(counts, 1)[0]
        parts.append(f'{title}：{top_tier} {top_count}/{len(known)} 家（{100 * top_count / len(known):.1f}%）')
    finding = '；'.join(parts) + '。'
    result = panel(
        'board-cohort-size',
        '前两类客群的规模构成',
        finding,
        rows=rows,
        sources=((SIZE, 'enterpriseSize'),),
        period=ctx.as_of,
        interpretation='同一业务模式下，规模构成是否不同；用于判断是否需要按体量拆分服务方式。',
        limit='以各组有规模记录的企业为分母；百分比为约数，具体家数见明细；未列出的规模档不补零。',
        display='matrix',
    )
    result['cohort_key'] = 'board-cohort-size'
    result['row_label'] = '客群'
    result['column_label'] = '企业规模'
    result['value_label'] = '企业数'
    return result


def build_conclusion_overview(ctx):
    """An opening donut of the one exclusive classification: registered first-level industry."""
    groups, unknown = defaultdict(set), set()
    for sid, profile in ctx.profiles.items():
        industry = profile.get('industry_l1')
        if industry:
            groups[industry].add(sid)
        else:
            unknown.add(sid)
    if len(groups) < 2:
        return None
    ordered = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))
    rows = [ctx.row(name, ids, known=ctx.ids) for name, ids in ordered]
    covered = sum(len(ids) for _, ids in ordered)
    top = '、'.join(f'{name} {len(ids)} 家' for name, ids in ordered[:5])
    finding = f'{ctx.N} 家中 {covered} 家行业可判：{top}。'
    if unknown:
        finding += f'另有 {len(unknown)} 家行业未识别，未入图。'
    result = panel(
        'conclusion-overview',
        '客户行业构成总览',
        finding,
        rows=rows,
        sources=((FACE, 'industry.firstIndustry'), (INDUSTRY, 'firstIndustry')),
        period=ctx.as_of,
        interpretation='用一级行业展示客户组合的主结构；饼图只用于互斥且完整的分类。',
        limit='仅含行业已识别的企业；行业未知单列，未入图；登记行业不代表实际主营。',
        display='pie',
    )
    result['exclusive'] = True
    return result


def _find_chapter_panel(chapters, key):
    for chapter in chapters:
        panels = chapter.get('panels', []) if isinstance(chapter, dict) else chapter[2]
        for panel_item in panels:
            if isinstance(panel_item, dict) and panel_item.get('key') == key:
                return panel_item
    return {}


def build_conclusion_panels(ctx, chapters):
    """Charts that belong to the conclusions section, not the analysis chapters."""
    panels = []
    if overview := build_conclusion_overview(ctx):
        panels.append(overview)

    sizes = Counter(p.get('size') for p in ctx.profiles.values() if p.get('size') in SIZE_BANDS)
    size_known = {sid for sid, p in ctx.profiles.items() if p.get('size') in SIZE_BANDS}
    if sizes and size_known:
        rows = [ctx.row(tier, {sid for sid in size_known if ctx.profiles[sid].get('size') == tier},
                        known=size_known) for tier in SIZE_BANDS]
        top_tier, top_count = _sorted_counts(sizes, 1)[0]
        panels.append(panel(
            'conclusion-size', '企业规模构成',
            f'规模可判 {len(size_known)} 家中，{top_tier} {top_count} 家（{100 * top_count / len(size_known):.1f}%）。',
            rows=rows, sources=((SIZE, 'enterpriseSize'),), period=ctx.as_of,
            interpretation='按大中小微四档看客户体量结构；未知规模未入图。',
            limit='只含规模可判企业；四档为来源快照，不用人数区间折算。',
            display='bar',
        ))

    segment = _find_chapter_panel(chapters, 'cohort-target-archetypes')
    if not segment.get('rows'):
        segment = _find_chapter_panel(chapters, 'board-cohort-segments')
    if not segment.get('rows'):
        segment = _find_chapter_panel(chapters, 'board-tracks')
    if segment and segment.get('rows'):
        if segment.get('key') == 'cohort-target-archetypes':
            title = '目标客群定位层级构成'
        elif segment.get('key') == 'board-cohort-segments':
            title = '业务模式客群构成'
        else:
            title = '业务赛道构成'
        panels.append(panel(
            'conclusion-cohorts', title, segment['finding'],
            rows=segment['rows'],
            sources=tuple((s['product_id'], s['source_field']) for s in segment.get('sources', [])),
            period=ctx.as_of, limit=segment.get('limit', ''), display='bar',
        ))

    shared = _find_chapter_panel(chapters, 'business-shared-directions')
    if shared and shared.get('rows'):
        panels.append(panel(
            'conclusion-business', '反复出现的具体业务项', shared['finding'],
            rows=shared['rows'],
            sources=tuple((s['product_id'], s['source_field']) for s in shared.get('sources', [])),
            period=ctx.as_of, limit=shared.get('limit', ''), display='bar',
        ))
    return panels


def _radar_panel(ctx, matrix, segments):
    """Independent observed-feature coverage rates by cohort; not a composite score."""
    if len(segments) < 2:
        return None
    patent_hits, _ = _patent_subjects(ctx)
    patent_known = set()
    for pid in (PATENT, SOFTWARE, STANDARD):
        patent_known.update(ctx.queried(pid))
    web_hits, _, _, _ = _website_promo_subjects(ctx)
    web_known = set()
    for pid in (SITE, PROMOTION, DOMAIN):
        web_known.update(ctx.queried(pid))
    trade_hits, _ = _any_observed_subjects(ctx, ((TRADE_DETAIL, 'resultList.productName'),))
    trade_known = set(ctx.queried(TRADE_DETAIL))
    inv_hits, _ = _positive_num_subjects(ctx, INVESTMENT, 'total')
    branch_hits, _ = _positive_num_subjects(ctx, BRANCH, 'total')
    org_hits, org_known = inv_hits | branch_hits, set()
    for pid in (INVESTMENT, BRANCH):
        org_known.update(ctx.queried(pid))
    cred_hits, _, _, _, _, _ = _credential_subjects(ctx)
    cred_known = set()
    for pid in (TAGS, SIZE, CERT):
        cred_known.update(ctx.queried(pid))
    axes = (
        ('专利/研发', patent_hits, patent_known),
        ('官网/推广', web_hits, web_known),
        ('外贸记录', trade_hits, trade_known),
        ('分支/投资', org_hits, org_known),
        ('科技/规上资质', cred_hits, cred_known),
    )
    valid, rows, series = [], [], []
    for label, hits, known in axes:
        if all(len(members & known) >= 3 for _, _, members in segments):
            valid.append((label, hits, known))
    if len(valid) < 3:
        return None
    for code, title, members in segments:
        values = []
        for label, hits, known in valid:
            known_ids = members & known
            hit_ids = members & hits & known_ids
            values.append(100 * len(hit_ids) / len(known_ids))
            rows.append(ctx.row(title, hit_ids, known=known_ids, column=label,
                                note=f'{len(hit_ids)}/{len(known_ids)} 家'))
        series.append(dict(name=title, values=values))
    ranges = []
    for index, (label, _, _) in enumerate(valid):
        column = [item['values'][index] for item in series]
        ranges.append((max(column) - min(column), label, min(column), max(column)))
    ranges.sort(key=lambda r: (-r[0], r[1]))
    top = '、'.join(f'{label}（{low:.0f}–{high:.0f}%）'
                    for _, label, low, high in ranges[:2])
    finding = (f'各客群在{top}上的观察覆盖率差异最大；每轴为该客群在该板块可判企业中的占比，'
               '不是能力分或综合评分。')
    result = panel(
        'board-cohort-radar',
        '客群多维特征轮廓（独立占比）',
        finding,
        rows=rows,
        sources=tuple((pid, field) for pid, field in (
            (PATENT, 'patentTypeStat'), (SITE, 'domainSolution'),
            (PROMOTION, 'prmtLinksNumber'), (TRADE_DETAIL, 'resultList.productName'),
            (INVESTMENT, 'total'), (BRANCH, 'total'),
            (TAGS, 'isHighTechEnterprise'), (CERT, 'resultList.certType'),
        ) if ctx.field(pid, field)),
        period=ctx.as_of,
        interpretation='同一客群在各轴上的覆盖率，用于发现业务模式与经营活动的形状差异；各轴独立，不能相加。',
        limit='每轴分母为该客群在该板块可判企业数，分母不同；覆盖率只描述已观察记录，不代表能力、需求或客户价值。',
        display='radar',
    )
    result['axes'] = [{'name': label} for label, _, _ in valid]
    result['series'] = series
    return result


def build_board_modeling(ctx, similarity=None):
    """Build universal multi-board portrait & modeling panels when N >= 5."""
    if ctx.N < 5:
        return []
    coverage_panel = _board_coverage_panel(ctx)
    strength_panel = _strength_profile_panel(ctx)
    matrix, dimensions = _extract_feature_matrix(ctx, similarity=similarity)
    homogeneous, shares = _homogeneity_profile(ctx, matrix)
    panels = [coverage_panel, strength_panel]
    if industry_size := _industry_size_panel(ctx, matrix):
        panels.append(industry_size)
    if homogeneous:
        panels.append(_homogeneity_panel(ctx, shares))
        if track_panel := _track_panel(ctx, matrix):
            panels.append(track_panel)
    else:
        segments = _segment_cohorts(ctx, matrix, similarity=similarity)
        ranked_features = (_compute_feature_importance(ctx, matrix, dimensions, segments)
                           if len(segments) >= 2 else [])
        if ranked_features:
            panels.append(_feature_importance_panel(ctx, matrix, ranked_features, segments))
            panels.append(_cohort_modeling_panel(ctx, matrix, ranked_features, segments,
                                                 similarity=similarity))
            if radar := _radar_panel(ctx, matrix, segments):
                panels.append(radar)
            if cohort_size := _cohort_size_panel(ctx, matrix, segments):
                panels.append(cohort_size)
    return [('board-modeling', '多板块数据画像与客群建模', panels)]


def build_universal_overview_research(report):
    """Compile any industry's overview report into a formal multi-dimensional B2B research manuscript."""
    from analysis import refresh_quality
    from common import OVERVIEW_EDITION
    from portfolio_article import build_article

    frozen = copy.deepcopy(report)
    core = frozen['core_analysis']
    frozen_profiles = copy.deepcopy(core['profiles'])
    frozen_mappings = copy.deepcopy(core['mappings'])
    frozen_evidence = copy.deepcopy(core['evidence'])
    frozen_coverage = copy.deepcopy(core['coverage'])

    ctx = PortfolioFacts(frozen, include_archived=True)
    business_chapters, similarity = build_business_similarity(ctx)
    cohort_chapters = build_cohort_discovery(ctx, similarity)
    board_chapters = build_board_modeling(ctx, similarity=similarity)
    business_panels, org_panels, geo_panels = structure(ctx)

    def _ch(key, title, panels, kind='企业业务研究'):
        return dict(key=key, title=title, panels=[{**p, 'kind': p.get('kind', kind)} for p in panels if p])

    chapters = [_ch(key, title, blocks, '目标客群与共性提炼') for key, title, blocks in cohort_chapters]
    chapters.extend(_ch(key, title, blocks, '企业业务研究') for key, title, blocks in business_chapters)
    for key, title, blocks in board_chapters:
        chapters.append(_ch(key, title, blocks, '多维画像与建模'))
    chapters.extend([
        _ch('business', '登记行业与业务词备查', business_panels, '名单统计'),
        _ch('organization', '企业规模、人员与组织备查', org_panels, '名单统计'),
        _ch('geography', '注册地与空间分布备查', geo_panels, '名单统计'),
    ])
    if conclusion_panels := build_conclusion_panels(ctx, chapters):
        chapters.append(_ch('conclusion-charts', '结论图表', conclusion_panels, '结论总览'))
    brief = build_brief(ctx, similarity, chapters)

    main_panels = [c['panels'][0] for c in chapters if c['panels'] and c['key'] in (
        'cohort-discovery', 'business-identification', 'business-similarity', 'board-modeling'
    )]
    summary = [p['finding'] for p in main_panels]
    stats = similarity['counts']
    archetypes = next((p for _, _, ps in cohort_chapters for p in ps if p.get('key') == 'cohort-target-archetypes'), None)
    consensus = next((p for _, _, ps in cohort_chapters for p in ps if p.get('key') == 'cohort-consensus-traits'), None)
    if archetypes:
        abstract = archetypes['finding'] + (f' {consensus["finding"]}' if consensus else '')
    else:
        abstract = (f'核对 {ctx.N} 家企业，{stats["profiled_count"]} 家识别出具体业务线索；'
                    f'有 {stats["multi_match_pairs"]} 对企业重合至少两项业务特征。')
        if board_chapters and board_chapters[0][2]:
            abstract += board_chapters[0][2][-1]['finding']

    core.update(
        portfolio_chapters=chapters,
        business_similarity=similarity,
        portfolio_brief=brief,
        cohorts=core.get('cohorts', []),
        members=core.get('members', []),
        profiles=frozen_profiles,
        mappings=frozen_mappings,
        evidence=frozen_evidence,
        coverage=frozen_coverage,
    )
    title_prefix = ctx.business.strip().rstrip('。') if ctx.business else '存量客户'
    if len(title_prefix) > 18:
        title_prefix = title_prefix[:18]
    frozen['title'] = f'{title_prefix}｜多维度B2B客户画像与建模报告'
    frozen['abstract'] = abstract
    frozen['summary'] = ' '.join(summary)
    frozen['executive_summary'] = [c['finding'] for c in brief['conclusions']] or summary
    frozen['data_source']['analysis_edition'] = OVERVIEW_EDITION
    frozen['data_source']['generated_at'] = now()
    core['portfolio_article'] = build_article(frozen)
    return refresh_quality(frozen)
