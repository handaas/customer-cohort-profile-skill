"""Build a conclusions-first brief and evidence-bound recommendations from frozen panels."""
from __future__ import annotations

from collections import Counter

SIZE_ORDER = ('大型企业', '中型企业', '小型企业', '微型企业')


def _panel(chapters, key):
    for chapter in chapters:
        panels = chapter.get('panels', []) if isinstance(chapter, dict) else chapter[2]
        for panel in panels:
            if isinstance(panel, dict) and panel.get('key') == key:
                return panel
    return {}


def _sorted_counts(counter, limit=None):
    items = sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0])))
    return items[:limit] if limit is not None else items


def _top(counter, limit=3):
    return '、'.join(f'{name} {count} 家' for name, count in _sorted_counts(counter, limit) if count)


def _coverage(chapters):
    panel = _panel(chapters, 'board-coverage-overview')
    rows = (panel.get('proof_table') or {}).get('rows') or []
    unarchived = [row[0] for row in rows if len(row) > 1 and row[1] == '本快照未归档']
    queried = [row for row in rows if len(row) > 1
               and row[1].startswith(('全量查询', '专项查询', '已查询'))]
    return rows, unarchived, queried


def _compact_basis(row):
    """Build a crisp single-line summary for action cards from archetype proof_table rows."""
    count_part = row[1]
    profile_segs = [s.strip() for s in row[2].split('；') if s.strip()]
    biz_segs = [s.strip() for s in row[3].split('；') if s.strip()]
    picked = [count_part]
    if profile_segs:
        picked.append(profile_segs[0])
    if biz_segs:
        picked.append(biz_segs[0])
    if len(biz_segs) > 1 and ('持证' in biz_segs[-1] or '有记录' in biz_segs[-1]):
        picked.append(biz_segs[-1])
    return ' ｜ '.join(picked) + '。'


def build_brief(ctx, similarity, chapters):
    """Return conclusions and recommendations; every number comes from frozen panels."""
    core = ctx.report.get('core_analysis') or {}
    mappings = core.get('mappings') or []
    outcomes = Counter(m.get('outcome') for m in mappings)
    duplicates = outcomes.get('duplicate_row', 0)
    excluded = outcomes.get('excluded', 0) + outcomes.get('user_excluded', 0)
    unmatched = outcomes.get('unmatched', 0)

    coverage_rows, unarchived, queried_boards = _coverage(chapters)
    l1 = Counter(p.get('industry_l1') for p in ctx.profiles.values() if p.get('industry_l1'))
    l2 = Counter(p.get('industry_l2') for p in ctx.profiles.values() if p.get('industry_l2'))
    city = Counter(p.get('city') for p in ctx.profiles.values() if p.get('city'))
    sizes = Counter(p.get('size') for p in ctx.profiles.values() if p.get('size') in SIZE_ORDER)
    size_total = sum(sizes.values())
    size_text = ''
    if sizes:
        top_size, top_count = _sorted_counts(sizes, 1)[0]
        size_text = f'规模以{top_size}为主（{top_count}/{size_total} 家，{100 * top_count / size_total:.1f}%）。'

    structure_parts = []
    if l1:
        structure_parts.append(f'一级行业以{_top(l1)}为主')
    if l2:
        structure_parts.append(f'二级行业以{_top(l2)}为主')
    if city:
        structure_parts.append(f'注册城市以{_top(city)}为主')
    structure_text = '；'.join(structure_parts) + '。' if structure_parts else ''
    structure_ref = ('conclusion-overview' if _panel(chapters, 'conclusion-overview')
                     else 'board-enterprise-strength')
    structure_card = dict(
        key='structure',
        title='行业与地域结构',
        finding=structure_text,
        ref=structure_ref,
    ) if structure_text else None

    quality_card = dict(
        key='quality',
        title='名单核对与板块覆盖',
        finding=(
            f'原名单 {len(mappings)} 行，确认 {ctx.N} 家独立企业；'
            f'{duplicates} 行重复、{excluded} 行排除、{unmatched} 行未匹配。'
            f'十板块中 {len(queried_boards)} 个已查询、{len(unarchived)} 个未归档'
            + (f'（{"、".join(unarchived)}）' if unarchived else '') + '。'
        ),
        ref='board-coverage-overview',
        tone='boundary',
    )

    consensus_card = None
    if consensus := _panel(chapters, 'cohort-consensus-traits'):
        consensus_card = dict(
            key='consensus',
            title='高共识共性基线',
            finding=consensus['finding'],
            ref='cohort-consensus-traits',
        )

    size_card = None
    if size_text:
        size_ref = ('conclusion-size' if _panel(chapters, 'conclusion-size')
                    else 'board-enterprise-strength')
        size_card = dict(key='size', title='企业规模构成', finding=size_text, ref=size_ref)

    cohorts_card = None
    archetypes_panel = _panel(chapters, 'cohort-target-archetypes')
    segment_panel = _panel(chapters, 'board-cohort-segments')
    cohort_chart = bool(_panel(chapters, 'conclusion-cohorts'))
    if archetypes_panel.get('proof_table'):
        cohorts_card = dict(
            key='cohorts',
            title='目标客群定位层级',
            finding=archetypes_panel['finding'],
            ref='conclusion-cohorts' if cohort_chart else 'cohort-target-archetypes',
        )
    elif segment_panel.get('proof_table'):
        rows = segment_panel['proof_table']['rows']
        finding = '按业务模式分为：' + '；'.join(f'{row[0]} {row[1]}' for row in rows) + '。'
        if any('小样本' in row[0] for row in rows):
            finding += '小样本组只作观察，不称典型客群。'
        cohorts_card = dict(
            key='cohorts', title='业务模式客群', finding=finding,
            ref='conclusion-cohorts' if cohort_chart else 'board-cohort-segments',
        )
    elif _panel(chapters, 'board-homogeneity'):
        homogeneity = _panel(chapters, 'board-homogeneity')
        cohorts_card = dict(
            key='cohorts', title='同质性与分群边界',
            finding=homogeneity['finding'],
            ref='conclusion-cohorts' if cohort_chart else 'board-homogeneity',
        )
    elif _panel(chapters, 'board-tracks'):
        tracks = _panel(chapters, 'board-tracks')
        cohorts_card = dict(
            key='cohorts', title='业务赛道差异',
            finding=tracks['finding'],
            ref='conclusion-cohorts' if cohort_chart else 'board-tracks',
        )

    drivers_card = None
    drivers = _panel(chapters, 'board-feature-importance')
    if drivers.get('proof_table'):
        defining_labels = {'一级行业分类', '二级行业分类', '经营模式（生产/销售型）'}
        all_rows = drivers['proof_table']['rows']
        parts = [f'{row[1]} {row[3]}' for row in all_rows[:3]]
        indep = [f'{row[1]} {row[3]}' for row in all_rows if row[1] not in defining_labels][:2]
        finding_drv = '区分本批客户的主要维度：' + '、'.join(parts) + '。'
        if indep:
            finding_drv += '剔除先验行业/角色后，独立产生结构分化的运营特征为：' + '、'.join(indep) + '。'
        drivers_card = dict(
            key='drivers', title='主要区分维度与独立运营因子',
            finding=finding_drv,
            ref='board-feature-importance',
        )
    elif _panel(chapters, 'board-tracks'):
        drivers_card = dict(
            key='drivers', title='主要区分维度',
            finding='名单在多板块特征上高度同质，未做特征区分度排序；可用的差异见业务赛道。',
            ref='board-tracks',
        )

    shared = _panel(chapters, 'business-shared-directions')
    shared_parts = [f'{row["label"]} {row["H"]} 家' for row in shared.get('rows', [])[:3]]
    business_card = dict(
        key='business', title='高频实质业务交集',
        finding=('反复出现的业务项：' + '、'.join(shared_parts) + '。')
        if shared_parts else '现有业务文本不足以形成跨企业共性。',
        ref=('conclusion-business' if _panel(chapters, 'conclusion-business')
             else 'business-shared-directions'),
    )

    profiled = (similarity.get('counts') or {}).get('profiled_count', 0)
    limit_parts = []
    if unarchived:
        limit_parts.append('未归档板块：' + '、'.join(unarchived))
    limit_parts.append(f'{profiled}/{ctx.N} 家可定位具体产品、服务或经营环节；未识别不等于没有业务')
    limits_card = dict(
        key='limits', title='不能判断的边界',
        finding='；'.join(limit_parts) + '。各板块的正记录数见覆盖表，未查询或未返回字段不填零。',
        ref='board-coverage-overview',
        tone='boundary',
    )

    # Conclusions-first pyramid: core business answers first, coverage & limitations last
    conclusions = [
        card for card in (
            cohorts_card,
            consensus_card,
            structure_card,
            size_card,
            business_card,
            drivers_card,
            quality_card,
            limits_card,
        ) if card
    ]

    recommendations = []

    if archetypes_panel.get('proof_table'):
        for row in archetypes_panel['proof_table']['rows']:
            title = row[0]
            basis = _compact_basis(row)
            if '核心主力客群' in title:
                recommendations.append(dict(
                    title=f'{title}：提炼标杆筛选口径并优先扩样',
                    basis=basis,
                    action=row[4],
                    verify='自产工艺等级、产品技术参数与高新/专利持证门槛。',
                    refs=['cohort-target-archetypes', 'cohort-consensus-traits'],
                    tier='core',
                ))
            elif '垂直协同客群' in title:
                recommendations.append(dict(
                    title=f'{title}：区分渠道分销与配方技术服务定位',
                    basis=basis,
                    action=row[4],
                    verify='所属企业是主赛道原料经销代理，还是研发测试与改性配合服务方。',
                    refs=['cohort-target-archetypes', 'business-shared-directions'],
                    tier='companion',
                ))
            elif '延伸/长尾客群' in title:
                recommendations.append(dict(
                    title=f'{title}：单列跨界长尾方向，不混入主客群池',
                    basis=basis,
                    action=row[4],
                    verify='跨界下游场景是否独立成群，避免拉偏主流客群画像。',
                    refs=['cohort-target-archetypes'],
                    tier='tail',
                ))
            elif '待清洗/外围噪声' in title:
                recommendations.append(dict(
                    title=f'{title}：先清洗外围物流与缺线索名单再建模型',
                    basis=basis,
                    action=row[4],
                    verify='是否确为合作物流承运方、关联保障主体或需补抓主营词的遗漏客户。',
                    refs=['cohort-target-archetypes', 'board-coverage-overview'],
                    tier='noise',
                ))
    elif segment_panel.get('proof_table'):
        for row in segment_panel['proof_table']['rows']:
            title = row[0]
            basis = f'{row[1]} ｜ 主导行业 {row[2]} ｜ {row[3]}。'
            if '生产制造' in title:
                recommendations.append(dict(
                    title=f'{title}：先核实工艺，再选择案例',
                    basis=basis,
                    action='优先准备与生产/加工场景相关的案例；先问清工艺、产品与自产/代工，再决定演示内容。',
                    verify='实际工艺、产品类型、自产或代工、采购专用产品或通用产品。',
                    refs=['board-cohort-segments'],
                    tier='core',
                ))
            elif '贸易流通' in title:
                recommendations.append(dict(
                    title=f'{title}：用货源、规格与交期材料',
                    basis=basis,
                    action='准备货源、产品覆盖、交期与供货稳定性材料；不用产线改造案例。',
                    verify='下游客户类型、是否指定品牌或规格、是否只做分销。',
                    refs=['board-cohort-segments'],
                    tier='companion',
                ))
            elif '技术研发' in title:
                recommendations.append(dict(
                    title=f'{title}：用联合开发与检测认证材料',
                    basis=basis,
                    action='准备联合开发、检测认证或应用验证材料；先了解其研发方向与对外合作方式。',
                    verify='研发主题、是否对外提供技术服务、是否有中试或量产需求。',
                    refs=['board-cohort-segments'],
                    tier='tail',
                ))
    else:
        homogeneity = _panel(chapters, 'board-homogeneity')
        if homogeneity:
            refs = [key for key in ('board-homogeneity', 'board-tracks')
                    if _panel(chapters, key)]
            recommendations.append(dict(
                title='同质名单：按业务赛道准备材料，不强行分层',
                basis=homogeneity['finding'],
                action='按业务赛道整理案例与访谈提纲；不把同质客户强行分成高/中/低价值。',
                verify='业务赛道、产品与工艺或使用场景。',
                refs=refs,
                tier='core',
            ))

    if unarchived:
        recommendations.append(dict(
            title='补齐未归档板块后再判断组织、品牌与项目能力',
            basis='未归档板块：' + '、'.join(unarchived) + '。',
            action='按需补查上述板块；补查前不评价组织活跃度、品牌影响或项目能力。',
            verify='补查范围、期间与可判企业数。',
            refs=['board-coverage-overview'],
            tier='coverage',
        ))

    return dict(conclusions=conclusions, recommendations=recommendations[:5])
