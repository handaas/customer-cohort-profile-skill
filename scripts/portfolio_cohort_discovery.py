"""Cohort commonality discovery and target customer archetype synthesis."""
from __future__ import annotations

import re
from collections import Counter, defaultdict

from portfolio_business_profiles import _OPEN_BOILERPLATE
from portfolio_facts import FACE, INDUSTRY, PRODUCT, SIZE, TAGS, panel
from portfolio_operations import (CERT, FACTORY, FACTORY_PRODUCTS, HIRING, PATENT,
                                  PROMOTION, SITE, SOFTWARE, STANDARD)
from portfolio_structure import BRANCH, INVESTMENT

_MFG_L2_KEYS = (
    '橡胶和塑料', '化学原料', '化学纤维', '金属制品', '专用设备', '通用设备',
    '电气机械', '汽车制造', '计算机、通信', '仪器仪表', '其他制造', '非金属矿物', '造纸', '纺织',
)
_TRADE_L2_KEYS = ('批发', '零售', '贸易', '供应链')
_TECH_L2_KEYS = ('软件', '科技推广', '研究', '专业技术服务', '信息技术')
_PERIPHERAL_L1 = (
    '交通运输、仓储和邮政业', '租赁和商务服务业', '水利、环境和公共设施管理业',
    '住宿和餐饮业', '居民服务、修理和其他服务业',
)
_PERIPHERAL_L2 = (
    '道路运输', '水上运输', '航空运输', '多式联运', '装卸搬运', '仓储', '邮政',
    '餐饮', '酒店', '物业', '人力资源', '广告', '会计', '法律', '会议及展览',
)
_GENERIC_DIRECTIONS = frozenset({
    '批发业', '零售业', '道路运输业', '货运代理与履约', '仓储物流', '商务服务', '商业服务', '其他',
})
_MFG_FEATURE_HINTS = (
    '注塑', '挤出', '吹塑', '压铸', '冲压', '模具制造', '产线', '工厂', '代工', '组装', '装配',
    '机加工', '钣金加工', '造粒', '纺丝',
)


def _sorted_counts(counter: Counter, limit: int | None = None) -> list[tuple[str, int]]:
    items = sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0])))
    return items[:limit] if limit is not None else items


def classify_industry_flags(ind1: str, ind2: str) -> tuple[bool, bool, bool, bool]:
    """Return `(is_mfg_ind, is_trade_ind, is_tech_ind, is_peripheral_ind)` from standard industry names."""
    is_mfg = ind1 == '制造业' or '制造' in ind1 or any(k in ind2 for k in _MFG_L2_KEYS)
    is_trade = ind1 == '批发和零售业' or any(k in ind2 for k in _TRADE_L2_KEYS)
    is_tech = ind1 in ('信息传输、软件和信息技术服务业', '科学研究和技术服务业') or any(
        k in ind2 for k in _TECH_L2_KEYS
    )
    is_peripheral = ind1 in _PERIPHERAL_L1 or any(k in ind2 for k in _PERIPHERAL_L2)
    return is_mfg, is_trade, is_tech, is_peripheral


def observed_factory_subjects(ctx) -> set[str]:
    """Return subject IDs with observed manufacturing/factory operational records."""
    hits = set()
    for pid, field in (
        (FACTORY, 'companyTechnicList'),
        (FACTORY, 'factoryTypeList'),
        (FACTORY_PRODUCTS, 'productCategoriesStatInfo'),
    ):
        for sid, records in ctx.field(pid, field).items():
            if any(r.get('status') == 'observed' for r in records):
                hits.add(sid)
    return hits


def has_manufacturing_evidence(ctx, sid: str, factory_hits: set[str], features: tuple[str, ...] | list[str]) -> bool:
    """Return True when non-tag factory or specific production-process clues support manufacturing."""
    if sid in factory_hits:
        return True
    cleaned = ' '.join(re.sub(r'（[^）]*）', '', f) for f in (features or ()))
    return any(hint in cleaned for hint in _MFG_FEATURE_HINTS)


def _core_substantive_directions(profiles: list[dict], N: int) -> list[str]:
    primary_counts = Counter()
    all_counts = Counter()
    profiled_n = 0
    for prof in profiles:
        if not prof.get('features'):
            continue
        profiled_n += 1
        dirs = [d for d in prof.get('directions', []) if d and d not in _GENERIC_DIRECTIONS]
        if dirs:
            primary_counts[dirs[0]] += 1
            for d in sorted(set(dirs)):
                all_counts[d] += 1
    if not primary_counts:
        return []
    threshold = max(3, round(0.05 * max(profiled_n, N)))
    ranked_primary = _sorted_counts(primary_counts)
    selected = [d for d, cnt in ranked_primary if cnt >= threshold][:3]
    if not selected:
        selected = [d for d, cnt in ranked_primary[:2] if cnt >= 2]
    if not selected:
        selected = [ranked_primary[0][0]]
    return selected


def _dominant_top(values: list[str], limit: int = 2) -> str:
    counts = Counter(v for v in values if v)
    if not counts:
        return '暂无足够记录'
    return '、'.join(f'{k}（{cnt} 家）' for k, cnt in _sorted_counts(counts, limit))


def _consensus_panel(ctx, matrix: dict, similarity: dict, core_dirs: list[str]):
    prof_by_sid = {p['subject_id']: p for p in similarity.get('profiles', [])}
    candidates = []
    used_sources = []

    def _add_sources(pairs):
        for pid, field in pairs:
            if ctx.field(pid, field) and (pid, field) not in used_sources:
                used_sources.append((pid, field))

    # 1. Tenure
    tenure_known = {sid for sid, m in matrix.items() if m.get('tenure')}
    if tenure_known:
        mature = {sid for sid in tenure_known if matrix[sid]['tenure'] == '7年以上'}
        est_3plus = {sid for sid in tenure_known if matrix[sid]['tenure'] in ('7年以上', '5–7年', '3–5年')}
        if len(mature) * 2 >= len(tenure_known):
            hits = mature
            label = '成立满 7 年以上成熟存续企业'
            dim_name = '成立年限'
        else:
            hits = est_3plus or mature
            label = '成立 3 年以上持续经营主体'
            dim_name = '成立年限'
        if hits:
            note = f'7年以上 {len(mature)} 家，3–7年 {len(est_3plus - mature)} 家；适合筛选稳定存续客户，过滤新设空壳。'
            candidates.append((dim_name, label, hits, tenure_known, note, ((FACE, 'foundTime'),)))

    # 2. Scale
    size_known = {sid for sid, m in matrix.items() if m.get('size')}
    if size_known:
        small_micro = {sid for sid in size_known if matrix[sid]['size'] in ('小型企业', '微型企业')}
        mid_large = {sid for sid in size_known if matrix[sid]['size'] in ('中型企业', '大型企业')}
        counts = Counter(matrix[sid]['size'] for sid in size_known)
        breakdown = '、'.join(f'{k} {counts[k]} 家' for k in ('大型企业', '中型企业', '小型企业', '微型企业') if counts[k])
        if len(small_micro) >= len(mid_large):
            candidates.append((
                '企业体量', '小型及微型企业为主体基线', small_micro, size_known,
                f'四档明细：{breakdown}。', ((SIZE, 'enterpriseSize'),),
            ))
        else:
            candidates.append((
                '企业体量', '中大型骨干企业为主体基线', mid_large, size_known,
                f'四档明细：{breakdown}。', ((SIZE, 'enterpriseSize'),),
            ))

    # 3. Registered capital
    cap_known = {sid for sid, m in matrix.items() if m.get('capital')}
    if cap_known:
        ge_500 = {sid for sid in cap_known if matrix[sid]['capital'] in ('5000万以上', '1000–5000万', '500–1000万')}
        ge_100 = ge_500 | {sid for sid in cap_known if matrix[sid]['capital'] == '100–500万'}
        if len(ge_500) * 2 >= len(cap_known):
            hits, label = ge_500, '注册资本 500 万以上（人民币口径）'
        elif len(ge_100) * 2 >= len(cap_known):
            hits, label = ge_100, '注册资本 100 万以上（人民币口径）'
        else:
            top_band, _ = _sorted_counts(Counter(matrix[sid]['capital'] for sid in sorted(cap_known)), 1)[0]
            hits = {sid for sid in cap_known if matrix[sid]['capital'] == top_band}
            label = f'注册资本集中在 {top_band}（人民币口径）'
        candidates.append((
            '注册资本', label, hits, cap_known,
            f'仅统计币种明确为人民币的主体；500 万以上占 {len(ge_500)}/{len(cap_known)} 家。',
            ((FACE, 'regCapital.value'), (FACE, 'regCapital.coinType')),
        ))

    # 4. Geographic concentration
    prov_known = {sid for sid, p in ctx.profiles.items() if p.get('province')}
    if prov_known:
        prov_counts = Counter(ctx.profiles[sid]['province'] for sid in sorted(prov_known))
        top1_name, top1_cnt = _sorted_counts(prov_counts, 1)[0]
        top3 = _sorted_counts(prov_counts, 3)
        top3_names = {k for k, _ in top3}
        top3_hits = {sid for sid in prov_known if ctx.profiles[sid]['province'] in top3_names}
        if top1_cnt * 10 >= len(prov_known) * 3:
            candidates.append((
                '地域聚集', f'核心省域集中：{top1_name}（首位）',
                {sid for sid in prov_known if ctx.profiles[sid]['province'] == top1_name}, prov_known,
                '前三大省份：' + '、'.join(f'{k}({v}家)' for k, v in top3) + '。',
                ((FACE, 'addressValue.province'),),
            ))
        elif len(top3_hits) * 10 >= len(prov_known) * 4:
            candidates.append((
                '地域聚集', '前三省域呈区域集聚：' + '、'.join(k for k, _ in top3),
                top3_hits, prov_known,
                '前三大省份明细：' + '、'.join(f'{k}({v}家)' for k, v in top3) + '。',
                ((FACE, 'addressValue.province'),),
            ))

    # 5. Core registered industries (Top 3 L2)
    ind_known = {sid for sid, m in matrix.items() if m.get('industry_l2')}
    if ind_known:
        ind_counts = Counter(matrix[sid]['industry_l2'] for sid in sorted(ind_known))
        top3_ind = _sorted_counts(ind_counts, 3)
        top3_set = {k for k, _ in top3_ind}
        top3_hits = {sid for sid in ind_known if matrix[sid]['industry_l2'] in top3_set}
        if top3_hits:
            candidates.append((
                '行业集中度', '登记行业高度聚焦 Top3 二级门类', top3_hits, ind_known,
                'Top3 二级行业：' + '、'.join(f'{k}({v}家)' for k, v in top3_ind) + '（含渠道/科研配套）。',
                ((FACE, 'industry.secondIndustry'), (INDUSTRY, 'secondIndustry')),
            ))

    # 6. Substantive business & core domain directions
    profiled = {sid for sid, p in prof_by_sid.items() if p.get('features')}
    corroborated = {sid for sid, p in prof_by_sid.items() if p.get('corroborated_features')}
    if profiled:
        corrob_note = (
            f'其中 {len(corroborated)} 家同时有专利/产品/招聘/官网等非登记实证支撑。'
            if corroborated else
            '本批快照仅归档基础照面与业务标签；专利/工厂/招聘/官网等非登记实证板块尚未查询，未记作零。'
        )
        candidates.append((
            '可识别业务特征', '具备具体产品、工艺或服务线索（非空泛登记）', profiled, ctx.ids,
            corrob_note,
            ((TAGS, 'businessTags'), (PRODUCT, 'tagNames'), (FACE, 'business')),
        ))
    if core_dirs:
        core_dir_set = set(core_dirs)
        core_dir_hits = {
            sid for sid in profiled
            if any(d in core_dir_set for d in prof_by_sid[sid].get('directions', []))
        }
        if core_dir_hits:
            candidates.append((
                '主赛道聚集度', f'实际业务围绕“{" / ".join(core_dirs[:2])}”展开',
                core_dir_hits, ctx.ids,
                '跨制造业、批发贸易与科技服务业共享同一核心产品/技术赛道，是找同类客群的主索引。',
                ((TAGS, 'businessTags'), (PRODUCT, 'tagNames')),
            ))

    # 7. High-consensus multi-board signals (>= 30% of known subjects, when queried)
    for dim_key, positive_vals, dim_title, trait_title, note_text, src_pairs, board_pids in (
        ('digital', ('官网模块+推广双活跃', '有官网或推广记录'), '线上触达', '具备官网或推广触达记录',
         '可在公开线上渠道验证产品与客户案例。', ((SITE, 'domainSolution'), (PROMOTION, 'prmtLinksNumber')),
         (SITE, '66a0f258ce3408eb23b56706', PROMOTION)),
        ('ip', ('发明专利持有', '其他专利/软著/标准'), '研发投入', '持有专利、软著或标准研发记录',
         '可用于区分技术驱动型客户与纯贸易渠道。', ((PATENT, 'patentTypeStat'), (SOFTWARE, 'resultList.srSoftwareName'), (STANDARD, 'resultList.stdTitle')),
         (PATENT, SOFTWARE, STANDARD)),
        ('credential', ('高新/专精特新', '规上或持证'), '科技与实力资质', '具备高新/专精特新或规上/持证标识',
         '通常对应研发与生产规模较高的高质量客户门槛。', ((TAGS, 'isHighTechEnterprise'), (TAGS, 'isSpecializedAndNew'), (SIZE, 'isAboveScaleIndustry'), (CERT, 'resultList.certType')),
         (TAGS, SIZE, CERT)),
        ('hiring', ('有近期招聘记录',), '人才扩张', '存在近期公开招聘记录',
         '体现业务仍处于招人扩编或持续用工状态。', ((HIRING, 'resultList.recruitingName'), (HIRING, 'total')),
         (HIRING,)),
        ('organization', ('分支+投资双布局', '仅对外投资', '仅分支机构'), '组织网络', '具备对外投资或分支机构延伸',
         '多见于中大型实体或区域分销网络客户。', ((INVESTMENT, 'total'), (BRANCH, 'total')),
         (INVESTMENT, BRANCH)),
    ):
        queried = set().union(*(ctx.queried(pid) for pid in board_pids)) & set(ctx.ids)
        hits = {sid for sid in ctx.ids if matrix[sid].get(dim_key) in positive_vals}
        known = queried | hits
        if known and hits and len(known) * 2 >= ctx.N and len(hits) * 10 >= len(known) * 3:
            note_full = note_text + (f'（仅限已查 {len(known)}/{ctx.N} 家子集）' if len(known) < ctx.N else '')
            candidates.append((dim_title, trait_title, hits, known, note_full, src_pairs))

    # Sort descending by consensus ratio (H/K) then count (H)
    candidates.sort(key=lambda item: (-len(item[2]) / max(1, len(item[3])), -len(item[2]), item[0], item[1]))

    rows = []
    table_rows = []
    for dim_name, label, hits, known, note, src_pairs in candidates[:10]:
        _add_sources(src_pairs)
        known_arg = None if known == ctx.ids else known
        denom = len(known)
        pct = 100.0 * len(hits) / denom if denom else 0.0
        rows.append(ctx.row(f'{dim_name}：{label}', hits, known=known_arg, note=note))
        table_rows.append([
            dim_name,
            label,
            f'{len(hits)} 家',
            f'{denom} 家',
            f'{pct:.1f}%',
            note,
        ])

    # Boilerplate noise comparison (for finding / interpretation)
    boilerplate_counts = Counter()
    boilerplate_subjects = set()
    for sid in sorted(ctx.profiles):
        p = ctx.profiles[sid]
        words = set(p.get('keywords', []))
        hits = words & _OPEN_BOILERPLATE
        if hits:
            boilerplate_subjects.add(sid)
            for w in sorted(hits):
                boilerplate_counts[w] += 1
    top_bp = '、'.join(f'{w}({c}家)' for w, c in _sorted_counts(boilerplate_counts, 3))

    top_traits = [
        f'{r["label"]}（{r["H"]}/{r["K"] if r["K"] is not None else ctx.N} 家，'
        f'{100.0 * r["H"] / (r["K"] if r["K"] is not None else ctx.N):.1f}%）'
        for r in rows[:3]
    ]
    if top_traits:
        finding = (
            f'从 {ctx.N} 家确权客户提炼出 {len(rows)} 项高共识基线特征，排名前三的共性包括：'
            + '；'.join(top_traits) + '。'
        )
    else:
        finding = f'本批 {ctx.N} 家暂缺可跨企业对比的共性基线特征。'
    if top_bp:
        finding += f'同时已自动剥离“{top_bp}”等共有 {len(boilerplate_subjects)} 家命中的泛化登记套话，避免将工商通用条款误判为核心客群共同点。'

    result = panel(
        'cohort-consensus-traits',
        '高共识客户共性特征基线与套话剥离',
        finding,
        rows=rows,
        sources=used_sources,
        period=ctx.as_of,
        interpretation=(
            '共性基线回答“这批现有客户普遍长什么样”：高占比硬指标（成立年限、注册资本、主导赛道、规模档位）可直接沉淀为存量客户复刻的筛选初筛门槛；'
            '仅出现在工商经营范围/标签中的泛化行政或进出口套话已被剥离，不计入业务共性定义。'
        ),
        limit='各共性项按各自可判样本（K）统计占比，未覆盖或未查询板块不填零，不作为排除依据。',
        display='table',
    )
    result['proof_table'] = dict(
        title='客户名单高共识共性特征基线汇总表',
        columns=['共性维度', '客户名单共性特征', '符合家数', '可判样本', '占可判比例', '筛选口径作用'],
        rows=table_rows,
    )
    return result


def _target_archetypes_panel(ctx, matrix: dict, similarity: dict, core_dirs: list[str]):
    prof_by_sid = {p['subject_id']: p for p in similarity.get('profiles', [])}
    factory_hits = observed_factory_subjects(ctx)

    core_mfg, vertical_comp, cross_tail, peripheral_noise = set(), set(), set(), set()
    for sid in sorted(ctx.ids):
        m = matrix[sid]
        ind1, ind2 = m.get('industry_l1', ''), m.get('industry_l2', '')
        is_mfg, is_trade, is_tech, is_peripheral = classify_industry_flags(ind1, ind2)
        prof = prof_by_sid.get(sid) or {}
        features = prof.get('features', [])
        dirs = [d for d in prof.get('directions', []) if d and d not in _GENERIC_DIRECTIONS]
        in_core_dir = any(d in core_dirs for d in dirs) if core_dirs else False
        mfg_ev = has_manufacturing_evidence(ctx, sid, factory_hits, features)

        if is_mfg or mfg_ev:
            core_mfg.add(sid)
        elif in_core_dir or (not core_dirs and bool(features) and (is_trade or is_tech)):
            vertical_comp.add(sid)
        elif features and not is_peripheral:
            cross_tail.add(sid)
        else:
            peripheral_noise.add(sid)

    core_dir_label = ' / '.join(core_dirs[:2]) if core_dirs else '主要细分业务方向'
    vertical_spec = (
        (
            '垂直协同客群｜同赛道商贸与技术研发配套',
            vertical_comp,
            f'虽登记为批发零售或科技服务，但实际经营方向聚焦“{core_dir_label}”，构成渠道分销、贸易及配方研发协同层。',
            '纳入同赛道渠道与技术研发延伸客群池；按具体产品词区分材料贸易商与工艺配方服务方。',
        )
        if core_mfg else
        (
            '核心主力客群｜主赛道垂直经营主体',
            vertical_comp,
            f'实际经营方向聚焦“{core_dir_label}”，构成当前客户名单的主赛道核心客群。',
            '用主赛道业务词与高共识体量/年限门槛作 Lookalike 主筛选种子，优先核验细分场景。',
        )
    )
    archetype_specs = [
        (
            '核心主力客群｜实体制造与生产加工',
            core_mfg,
            '制造业登记主体或具备工厂工艺/生产加工实证；可直接作为终端制造标杆客群。',
            '用登记制造业/工厂实证 + 主赛道关键词作 Lookalike 主筛选种子，优先核验技术指标与认证资质。',
        ),
        vertical_spec,
        (
            '延伸/长尾客群｜跨界下游应用与独立细分',
            cross_tail,
            '具有明确业务线索，但不属于实体制造且未落在主赛道方向，属跨界延伸或独立长尾领域。',
            '单列观察与分流测试，避免与主客群混同建立通用画像。',
        ),
        (
            '待清洗/外围噪声｜物流保障及缺实证主体',
            peripheral_noise,
            '道路运输/仓储货代/生活服务等外围保障机构，或本轮公开信息中尚无具体产品业务线索的主体。',
            '建议在客户扩展与样本建模前先人工复核或剔除，避免干扰目标客群权重。',
        ),
    ]

    rows = []
    table_rows = []
    non_empty_specs = [(title, members, summary_desc, action_desc)
                       for title, members, summary_desc, action_desc in archetype_specs if members]

    # When virtually all enterprises collapse into a single manufacturing bucket (e.g. >=85% & N>=8),
    # further sub-stratify core_mfg into mutually exclusive empirical scale/capability sub-tiers
    # so cohort modeling preserves differentiation while strictly maintaining sum(counts) == ctx.N.
    sub_stratified = False
    if core_mfg and len(core_mfg) >= 8 and (len(non_empty_specs) == 1 or len(core_mfg) / max(1, ctx.N) >= 0.85):
        tier_lead, tier_growth, tier_base = set(), set(), set()
        for sid in sorted(core_mfg):
            m = matrix[sid]
            sz = str(m.get('size') or '')
            ip_v = str(m.get('ip') or '')
            cred_v = str(m.get('credential') or '')
            cap_v = str(m.get('capital') or '')
            is_large_mid = any(k in sz for k in ('大型', '中型'))
            has_hi_cap = any(k in cap_v for k in ('5000万', '1亿', '亿元'))
            has_rd = ip_v == '发明专利持有' or cred_v == '高新/专精特新'
            if is_large_mid or (has_hi_cap and has_rd):
                tier_lead.add(sid)
            elif has_rd or sid in factory_hits or cred_v == '规上或持证':
                tier_growth.add(sid)
            else:
                tier_base.add(sid)
        sub_candidates = [
            (
                '核心制造一梯队｜大中型骨干制造企业',
                tier_lead,
                '规模达大中型或具备高注册资本与发明专利/高新资质的骨干实体制造客户，决策链条规范、产线体量较大。',
                '按大客户直客标准配置技术方案与商务团队，优先核验多基地扩产与年度集采需求。',
            ),
            (
                '核心制造二梯队｜专精高新与研发型制造企业',
                tier_growth,
                '持有发明专利、高新/专精特新资质或明确工厂工艺实证的成长型制造主体，技术迭代需求清晰。',
                '围绕细分工艺升级与单机/产线改造切入，作为重点批量拓展的标准化样板客群。',
            ),
            (
                '核心制造三梯队｜区域中小配套制造企业',
                tier_base,
                '中小规模及常规配套加工制造主体，公开研发资质较少，采购更关注交付周期与性价比。',
                '通过区域渠道伙伴或标准化产品包低成本触达，按实盘需求择优转化。',
            ),
        ]
        valid_subs = [spec for spec in sub_candidates if spec[1]]
        if len(valid_subs) < 2:
            # When scale & capability are uniform across core_mfg (e.g. all large high-tech enterprises),
            # sub-stratify cleanly by empirical secondary industry tracks (top 3 + remaining).
            ind_groups: dict[str, set[str]] = {}
            for sid in sorted(core_mfg):
                ind2 = str(matrix[sid].get('industry_l2') or '').strip() or '其他细分行业'
                ind_groups.setdefault(ind2, set()).add(sid)
            ranked_inds = sorted(ind_groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
            if len(ranked_inds) >= 2:
                ind_specs = []
                used_sids: set[str] = set()
                for idx_i, (ind_nm, sids) in enumerate(ranked_inds[:3], 1):
                    if len(sids) < 2:
                        continue
                    used_sids |= sids
                    ind_specs.append((
                        f'核心细分客群{idx_i}｜{ind_nm}',
                        sids,
                        f'同属核心实体制造基线，工商主营聚焦「{ind_nm}」细分赛道，适合按工艺场景独立设计方案。',
                        f'以「{ind_nm}」典型应用案例与技术规格切入，单独提炼该赛道拓展话术与标杆客户清单。',
                    ))
                rest_sids = core_mfg - used_sids
                if rest_sids:
                    ind_specs.append((
                        f'核心细分客群{len(ind_specs) + 1}｜其他配套制造与技术服务',
                        rest_sids,
                        '分布于其余多个长尾细分行业的实体制造及研发配套主体，需求场景相对多元。',
                        '按具体业务关键词二次分流跟进，优先评估与核心赛道工艺相近的配套主体。',
                    ))
                if len(ind_specs) >= 2:
                    valid_subs = ind_specs
        if len(valid_subs) >= 2:
            sub_stratified = True
            non_empty_specs = valid_subs + [
                spec for spec in non_empty_specs if spec[1] is not core_mfg
            ]

    for title, members, summary_desc, action_desc in non_empty_specs:
        ordered_members = sorted(members)
        ind_top = _dominant_top([matrix[s].get('industry_l2', '') for s in ordered_members], 2)
        size_top = _dominant_top([matrix[s].get('size', '') for s in ordered_members], 1)
        tenure_top = _dominant_top([matrix[s].get('tenure', '') for s in ordered_members], 1)
        cap_top = _dominant_top([matrix[s].get('capital', '') for s in ordered_members], 1)

        dir_counter = Counter()
        feat_counter = Counter()
        for s in ordered_members:
            p = prof_by_sid.get(s) or {}
            for d in sorted(set(p.get('directions', []))):
                if d:
                    dir_counter[d] += 1
            for f in sorted(set(p.get('features', []))):
                feat_counter[f] += 1
        top_dirs_str = '、'.join(f'{k}({v}家)' for k, v in _sorted_counts(dir_counter, 2)) or '暂无具体业务方向'
        top_feats_str = '、'.join(f'{k}' for k, _ in _sorted_counts(feat_counter, 4)) or '暂缺具体业务词'

        ip_cnt = sum(1 for s in ordered_members if matrix[s].get('ip') in ('发明专利持有', '其他专利/软著/标准'))
        cred_cnt = sum(1 for s in ordered_members if matrix[s].get('credential') in ('高新/专精特新', '规上或持证'))
        clue_bits = []
        if ip_cnt:
            clue_bits.append(f'专利研发有记录 {ip_cnt} 家')
        if cred_cnt:
            clue_bits.append(f'高新/规上持证 {cred_cnt} 家')
        board_str = ('；' + '，'.join(clue_bits)) if clue_bits else ''

        # Representative enterprise ordered by evidence richness deterministically
        rep_sid = max(
            ordered_members,
            key=lambda s: (
                len((prof_by_sid.get(s) or {}).get('corroborated_features', ())),
                len((prof_by_sid.get(s) or {}).get('features', ())),
                s in factory_hits,
                matrix[s].get('ip') == '发明专利持有',
                ctx.profiles[s].get('enterprise_name') or '',
                s,
            ),
        )
        rep_name = ctx.profiles[rep_sid].get('enterprise_name') or rep_sid

        pct = 100.0 * len(members) / ctx.N
        note = f'占比 {pct:.1f}%（{len(members)}/{ctx.N} 家）；{summary_desc} 代表：{rep_name}。'
        rows.append(ctx.row(title, members, known=ctx.ids, note=note))
        table_rows.append([
            title,
            f'{len(members)} 家（{pct:.1f}%）',
            f'行业：{ind_top}；规模：{size_top}；年限：{tenure_top}；资本：{cap_top}',
            f'业务方向：{top_dirs_str}；高频特征：{top_feats_str}{board_str}',
            action_desc,
            rep_name,
        ])

    sources = [
        (pid, field) for pid, field in (
            (FACE, 'industry.secondIndustry'),
            (INDUSTRY, 'secondIndustry'),
            (TAGS, 'businessTags'),
            (PRODUCT, 'tagNames'),
            (SIZE, 'enterpriseSize'),
            (FACTORY, 'companyTechnicList'),
        ) if ctx.field(pid, field)
    ]

    primary_count = len(core_mfg) + len(vertical_comp)
    primary_pct = 100.0 * primary_count / ctx.N if ctx.N else 0.0
    if sub_stratified:
        sub_desc = '、'.join(f'{t.split("｜")[-1]} {len(m)} 家' for t, m, _, _ in non_empty_specs)
        finding = (
            f'按“实证经营角色 × 企业体量与研发资质”将 {ctx.N} 家客户互斥细分为 {len(non_empty_specs)} 类目标客群梯队'
            f'（各层级企业数之和严格等于 {ctx.N} 家）：{sub_desc}；其中实体制造主体合计 {len(core_mfg)} 家（占 {100.0 * len(core_mfg) / ctx.N:.1f}%）。'
        )
    elif core_mfg:
        finding = (
            f'按“实证经营角色 × 核心业务方向”将 {ctx.N} 家客户互斥归并为 {len(non_empty_specs)} 类目标客群层级'
            f'（各层级企业数之和严格等于 {ctx.N} 家）：其中核心实体制造 {len(core_mfg)} 家、'
            f'同类产品贸易与技术服务企业 {len(vertical_comp)} 家，两类核心及协同目标客群合计 {primary_count} 家（占 {primary_pct:.1f}%）；'
            f'其余为跨界长尾 {len(cross_tail)} 家与外围非核心长尾 {len(peripheral_noise)} 家。'
        )
    else:
        finding = (
            f'按“实证经营角色 × 核心业务方向”将 {ctx.N} 家客户互斥归并为 {len(non_empty_specs)} 类目标客群层级'
            f'（各层级企业数之和严格等于 {ctx.N} 家）：其中主赛道垂直核心客群 {len(vertical_comp)} 家（占 {primary_pct:.1f}%）；'
            f'其余为跨界长尾 {len(cross_tail)} 家与外围非核心长尾 {len(peripheral_noise)} 家。'
        )
    result = panel(
        'cohort-target-archetypes',
        '目标客群层级原型与外围噪声边界',
        finding,
        rows=rows,
        sources=sources,
        period=ctx.as_of,
        interpretation=(
            '区分“核心实体制造”与“同赛道垂直商贸/研发配套”可避免把主赛道上的渠道贸易或配方研发客户误排除，'
            '同时把纯批发套话及道路运输、货代仓储等外围保障机构隔离到清洗边界之外，形成可直接落地的客户筛选标准。'
        ),
        limit='客群归属仅基于本轮已抓取的登记行业、非登记业务实证及具体产品词，互斥分类不代表成交优先级或采购潜力预测。',
        display='table',
    )
    result['proof_table'] = dict(
        title='目标客群原型定位、共同特征与筛选边界表',
        columns=['客群定位层级', '企业数与占比', '核心基础特征基线', '高频业务方向与实证特征', '客群筛选与动作边界', '典型代表企业'],
        rows=table_rows,
    )
    return result


def build_cohort_discovery(ctx, similarity: dict, matrix: dict | None = None):
    """Build cohort commonality & target archetype discovery chapter when N >= 3."""
    if ctx.N < 3:
        return []
    if matrix is None:
        from portfolio_board_modeling import _extract_feature_matrix
        matrix, _ = _extract_feature_matrix(ctx, similarity=similarity)
    profiles = similarity.get('profiles', [])
    core_dirs = _core_substantive_directions(profiles, ctx.N)
    panels = [
        _consensus_panel(ctx, matrix, similarity, core_dirs),
        _target_archetypes_panel(ctx, matrix, similarity, core_dirs),
    ]
    return [('cohort-discovery', '客户共性提炼与目标客群定位', panels)]
