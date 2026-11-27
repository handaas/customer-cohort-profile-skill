"""Compose a six-part study, using the same auditable cells in every format."""
from __future__ import annotations

from materials_research import (
    BUSINESS_TAGS, INTRODUCTION, MFG, PRODUCT_TAGS, REGISTRY, ROLES, SALE,
    MaterialsStudy, _combine, _join,
)
from portfolio_business_terms import (
    ENGINEERING_PLASTIC, INJECTION_MOLDING, MODIFIED_PLASTIC, PLASTIC_PROCESSING,
)
from portfolio_visuals import plan_visual

TITLE = '改性塑料供应｜客户业务共性研究'
EDITION = 'cohort-materials-research-v1'
_POSITIVE = '只计已有正记录。同一企业可以进入多项；未见记录不等于没有。'


def _table(title, columns, rows):
    return dict(title=title, columns=columns, rows=rows)


def _block(panel, *, chart='', table=None, paragraphs=None):
    block = dict(title=panel['title'], refs=[panel['key']],
                 paragraphs=paragraphs or [panel['finding'], panel['limit']])
    if chart and plan_visual(panel | {'cohort_key': '', 'value_label': ''}):
        block['figure'] = dict(panel=panel['key'], title=panel['title'], caption=chart)
    if table:
        block['table'] = table
    return block


def _section(key, title, blocks):
    return dict(key=key, title=title, subsections=blocks)


def _sources(study, outcomes):
    coverage = (
        ('工商经营范围', study.coverage(REGISTRY), '能核对登记文字，不能确认实际在做。'),
        ('业务标签（未标截断）', study.coverage(BUSINESS_TAGS), '可比较明确写出的材料、产品或工艺。'),
        ('业务标签（截断）', study.coverage(BUSINESS_TAGS, 'truncated'), '不参与材料系列提取，不作未出现的反证。'),
        ('产品标签', study.coverage(PRODUCT_TAGS), '可补充已返回的词；不是完整产品目录。'),
        ('企业简介', study.coverage(INTRODUCTION), '只记录资料覆盖，不用篇数代替独立佐证。'),
    )
    lines = [study.row(label, group, note=note, coverage=True) for label, group, note in coverage]
    resolved = study.ctx.N
    sent = len(study.ctx.report['core_analysis']['mappings'])
    differences = '、'.join(f'{outcomes[key]} 行{label}' for key, label in (
        ('ambiguous', '有歧义'), ('unmatched', '未匹配'), ('duplicate_row', '为重复主体'),
        ('excluded', '已排除'), ('not_queried', '未查证'),
    ) if outcomes.get(key))
    finding = f'送查名单 {sent} 行，确认 {resolved} 家独立企业。'
    if differences:
        finding += f'{differences}，不另计入主体统计。'
    note = '下表是本次拿到的字段，不是企业一定公开了什么。不同来源可能复用同一工商文字，不能当作独立验证。'
    p = study.panel('materials-coverage', '样本与可用资料', finding, lines, limit=note)
    table = _table('已确认主体的字段覆盖', ['资料', '有记录（家）', '如何使用'],
                   [[label, len(group), note] for label, group, note in coverage])
    return p, _block(p, table=table)


def _roles(study):
    rows = [study.row(role, study.roles[role]) for role in ROLES if study.roles[role]]
    by_size = sorted(rows, key=lambda row: (-row['H'], row['label']))
    pair = _join(study.roles[MFG], study.roles[SALE])
    parts = '，'.join(f"{r['label']}见于 {r['H']} 家" for r in by_size if r['label'] in (MFG, SALE))
    finding = f'{parts}。' if parts else '基础资料中未见可直接绑定到塑料原料的生产或销售用语。'
    if pair:
        finding += f'其中 {len(pair)} 家同见生产或加工与销售或批发，两个环节不是互斥的客户类型。'
    limit = '原料生产和销售须有明确连用的材料名和动作，不用行业或“销售型”标签代替。' + _POSITIVE
    figure = study.panel('materials-roles', '同一份名单里，材料生产、流通和加工并存', finding,
                         by_size, limit=limit, display='bar')
    both = [study.row('材料生产或加工与销售或批发同见', pair)] if pair else []
    modified = study.offer_rows.get(MODIFIED_PLASTIC, {})
    engineering = study.offer_rows.get(ENGINEERING_PLASTIC, {})
    injection = study.roles[INJECTION_MOLDING]
    close = _join(modified, study.roles[PLASTIC_PROCESSING])
    direct = _join(modified, injection)
    for label, group in (('明确改性塑料', modified), ('工程塑料、未指明改性', engineering),
                         ('改性塑料与一般制品加工同见', close), ('改性塑料与明确注塑同见', direct)):
        if group:
            both.append(study.row(label, group))
    a = f'有 {len(modified)} 家的记录写到改性塑料。' if modified else '现有资料未找到明确的改性塑料用词。'
    if engineering:
        a += f'另有 {len(engineering)} 家写到工程塑料，但没有指明是否改性。'
    b = (f'改性塑料与一般制品加工同时出现在 {len(close)} 家的记录里。' if close
         else '尚未在同一企业的记录里看到改性塑料与一般制品加工。')
    if direct:
        b += f'改性塑料与明确注塑同见于 {len(direct)} 家。'
    if not injection:
        b += '现有资料未找到明确写出注塑的记录。'
    refs = {eid for item in injection.values() for eid in item}
    if refs and all(study.records[eid]['source_field'] in {'businessTags', 'tagNames'} for eid in refs):
        b += '本批注塑线索都来自标签，没有工厂工序资料佐证。'
    rule = '塑料制品既可能是注塑，也可能来自其他工艺；即使在同一企业并列，也不能认定用该材料注塑或向外采购。'
    detail = study.panel('materials-offer-fit', '哪些记录最接近注塑供货场景', a + b, both, limit=rule)
    table = None
    if 0 < len(injection) <= 4:
        named = sorted(injection, key=study.name)
        cited = [(study.name(sid), '、'.join(study.injection_quotes(sid))) for sid in named]
        cited = [[name, quote, '企业或产品标签'] for name, quote in cited if quote]
        if cited:
            table = _table('名单中明确写到注塑的标签', ['企业', '注塑原词', '出处'], cited)
    block = _block(figure, chart='横轴为企业家数；同一家可进入多项，不宜加总。')
    return [figure, detail], [block, _block(detail, table=table, paragraphs=[a, b, rule])]


def _material_cross(study):
    groups = sorted(study.families, key=lambda key: (-len(study.families[key]), key))
    union = set(study.atoms_by_subject)
    multi = {sid for sid in union if sum(sid in study.families[g] for g in groups) >= 2}
    cases = study.cross_cells()
    short = {MFG: '材料生产', SALE: '材料销售', PLASTIC_PROCESSING: '制品制造'}
    rows = [study.row(group, cases[group, role], column=short[role])
            for group in groups for role in ROLES[:3] if (group, role) in cases]
    # The matrix omits proof-only rows (no column).
    rows.extend(study.row(f'材料系列合计：{group}', study.families[group]) for group in groups)
    if union:
        refs = _combine(*study.families.values())
        rows.append(study.row('至少一类材料', refs))
        if multi:
            rows.append(study.row('至少两类材料', {sid: refs[sid] for sid in multi}))
    summary = f'{len(union)} 家有可识别的具体材料词，其中 {len(multi)} 家至少出现两类。'
    strongest = ''
    if cases:
        peak = max(map(len, cases.values()))
        leaders = [(group, role) for (group, role), hits in cases.items() if len(hits) == peak]
        if len({role for _, role in leaders}) == 1:
            names = '、'.join(f'“{group}”' for group, _ in leaders)
            each = '各 ' if len(leaders) > 1 else ''
            strongest = f'与{leaders[0][1]}同见最多的是{names}，{each}{peak} 家。'
        else:
            group, role = leaders[0]
            strongest = f'“{group}”与“{role}”同见于 {peak} 家，在图中并列最多。'
    note = ('图里把同一企业的材料词与经营动作对齐，不要求两者出现在同一句，也不据此判断该企业生产、销售或使用了某个具体牌号。'
            '色母、填料和助剂不当作基体树脂；空格不作零。')
    p = study.panel('materials-cross', '具体材料系列 × 企业记录中的经营环节', summary + strongest,
                    rows, limit=note, display='matrix', row_label='材料系列', column_label='经营环节')
    return p, _block(p, chart='格内是同一企业同时出现两类记录的家数；不表示该材料的销量或用量。',
                     paragraphs=[summary + strongest, note]), summary


def _performance(study):
    if not study.properties:
        return None
    groups = [(k, g) for k, g in sorted(study.properties.items(), key=lambda item: (-len(item[1]), item[0]))]
    rows = [study.row(family, group, column=prop) for (family, prop), group in groups]
    count = len(_combine(*study.properties.values()))
    text = f'仅 {count} 家能在同一条标签里看到具体材料和性能词。'
    note = '这些词可用来区分描述方向，不代表检验合格、实际牌号、UL 等级或注塑厂的配方要求。'
    p = study.panel('materials-properties', '标签里的阻燃、加纤与耐热', text, rows, limit=note)
    table = _table('同一标签里的材料和性能（举例）', ['材料系列', '性能词', '企业数', '标签原词例子'], [
        [family, prop, len(group), min((quote for refs in group.values() for quote in refs.values()), key=lambda s: (len(s), s))]
        for (family, prop), group in groups[:5]
    ])
    return p, _block(p, table=table)


def _cases(study):
    if not (cases := study.cases()):
        return None
    (a, b, role), sectors, group, named, contrast = cases
    signature = f'{a}、{b}和{role}'
    both = _join(study.atoms[a], study.atoms[b])
    finding = f'有 {len(group)} 家同时出现 {signature} 的记录，分布在 {sectors} 个登记行业。'
    rows = [study.row(f'两种材料都出现：{a}、{b}', both),
            study.row('跨登记行业：' + signature, group)]
    left = named[0][0]
    table_rows = [['跨行业共性', study.name(sid), study.sector(sid), text] for sid, text in named]
    paragraphs = [f'{a} 与 {b} 同见于 {len(both)} 家。' + finding]
    if contrast:
        _, right, atom, other_role, proof = contrast
        table_rows.append(['同业反例', study.name(right), study.sector(right),
                           f'{next(iter(study.atoms[atom][right].values()))}、{other_role}'])
        rows.append(study.row('同一登记行业：不同材料组合', proof))
        paragraphs.append(f'{study.name(right)}与{study.name(left)}登记行业相同。'
                          f'前者的现有记录能核到 {atom} 和“{other_role}”，却没出现同样的材料组合。')
    note = ('这里只比两种具体材料的名称和一个经营动作是否重合，不算综合相似度。'
            '登记行业只用来做对照；两家公司都有一项材料业务，不等于产品规格或用途相同。')
    p = study.panel('materials-cases', '跨行业的共同组合与同行业反例', finding, rows, limit=note)
    table = _table('相同业务词与同业差异', ['对照', '企业', '登记二级行业', '已有记录'], table_rows)
    return p, _block(p, table=table, paragraphs=[*paragraphs, note]), finding


def build_materials_research(report):
    """Extend a validated base freeze without changing its facts or claiming deeper collection."""
    study = MaterialsStudy(report)
    core, source = report['core_analysis'], report['data_source']
    scope, scope_block = _sources(study, source['quality_report'].get('outcome_counts', {}))
    roles, role_blocks = _roles(study)
    cross, cross_block, material_lead = _material_cross(study)
    context = dict(title='不是在名单中找所有“塑料厂”', paragraphs=[
        '本次从给注塑厂供应改性塑料出发。先区分材料生产、材料流通和制品加工，再问哪些企业在具体树脂和经营环节上相近。'
        '两家处在相邻环节，不能据此认定它们已经发生交易。',
    ])
    chapters = [dict(key='scope', title='样本和资料', panels=[scope]),
                dict(key='roles', title='经营环节与本业务对照', panels=roles),
                dict(key='materials', title='材料系列和性能', panels=[cross])]
    blocks = [cross_block]
    findings = [roles[0]['finding'], material_lead]
    if performance := _performance(study):
        p, block = performance
        chapters[-1]['panels'].append(p)
        blocks.append(block)
    sections = [_section('context', '研究问题', [context]),
                _section('scope', '样本和资料覆盖', [scope_block]),
                _section('roles', '经营环节与本业务对照', role_blocks),
                _section('materials', '从材料系列看到的共同点', blocks)]
    if comparison := _cases(study):
        p, block, lead = comparison
        chapters.append(dict(key='examples', title='相似案例与反例', panels=[p]))
        sections.append(_section('examples', '相似案例与反例', [block]))
        findings.append(lead)
    if study.roles[INJECTION_MOLDING]:
        findings.append(f'{len(study.roles[INJECTION_MOLDING])} 家的资料明确写到“注塑”。'
                        '一般的塑料制品加工不并入注塑。')
    conclusion = dict(title='可以对照材料和工序，不能判断实际采购', paragraphs=[
        '同类材料记录适合放在一起比较；看供货对象时，仍需把“有材料业务”“做制品”“明确提到注塑”分开。'
        '现有资料不能确认哪一家把某种树脂用于哪条产线，更不能据此断定买过、会买或采购多少。',
        '工商范围、企业标签和少量简介是这次的资料上限。没有工厂工艺、招聘、专利主题、商标、历史采购或客户订单明细；'
        '不对这批企业做采购需求排名。',
    ], refs=['materials-offer-fit'])
    sections.append(_section('limits', '结论及适用范围', [conclusion]))
    processing = dict(title='字段对齐、词项归并与比较规则', paragraphs=[
        '只读一个已保存的基础快照，原名单、主体、原始字段和覆盖状态不改。空值、未查和截断各自保留；不以 0 填空。',
        '按企业去重。材料缩写与中文同义词归到同一记录口径（例如 PA 和尼龙）；PC/ABS 共混标签单列，不拆成两条树脂证据。'
        '材料系列用未标截断的标签；不把含助剂或填料的标签计成基体树脂。',
        '同一企业出现材料和经营动作才进交叉图。性能须在同一条标签内明示；案例比较要求两种具体材料及经营动作都重合，'
        '并用实际登记行业对照。图据保留主体和原始证据，正记录不计算命中率。',
        'Excel「企业画像」按企业列出材料、经营动作和改性线索。空白表示没有可核对的词，不表示没有这项业务。',
        '分析顺序参考 data-analysis-skills：先核对数据质量，再做可比分析；结论放在前面，每张图注明范围和读法。'
        '没有市场基准、历史序列或结果标签，不推断趋势、因果或成交。',
    ])
    sections.append(_section('processing', '附录｜数据处理和证据', [processing]))
    article = dict(subtitle='材料组合、经营环节和企业间的共性',
                   cover_facts=[['本方业务', '给注塑厂供应改性塑料'],
                                ['已确认企业', f'{study.ctx.N} 家'],
                                ['资料截至', study.ctx.as_of or '未标注'],
                                ['资料范围', '同一基础快照 · 离线复算']],
                   intro=[dict(title='核心发现', paragraphs=findings)], sections=sections)
    core.update(portfolio_chapters=chapters, portfolio_article=article,
                materials_profiles=study.company_rows())
    source['analysis_edition'] = EDITION
    quality = source['quality_report']
    quality.update(total_sections=len(chapters), populated_sections=len(chapters),
                   empty_sections=0, coverage_pct=100, section_fill_rate=1.0)
    report.update(title=TITLE, abstract=''.join(findings[:2]),
                  summary=''.join(findings), executive_summary=findings)
    return report
