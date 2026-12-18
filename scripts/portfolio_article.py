"""Write the manuscript from the frozen analytical cells."""
from __future__ import annotations

from collections.abc import Mapping

_FIGURE_CAPTIONS = {
    'common-organization': '按企业去重的嵌套计数。后两项属于前项，不把条形相加。',
    'common-organization-rank': '横轴为对外投资数量名次，纵轴为分支数量名次。名次值越大，对应的记录数量越多。',
    'common-hiring': '格内为企业数。“未见”只指已保存的公告没有列出。',
    'business-shared-directions': '条长为有对应记录的企业数；同一家企业可出现在多项。',
    'board-coverage-overview': '条长为各数据板块有明确观测记录的企业数；同一家企业可覆盖多个板块。',
    'board-cohort-segments': '条长为各多维客群包含的独立企业数。',
    'cohort-consensus-traits': '按各共性特征的可判企业数统计符合人数与比例。',
    'cohort-target-archetypes': '按实证经营角色与核心业务方向互斥归并，各层企业数之和等于总主体数。',
    'board-industry-size': '格内为同时属于该二级行业与规模档的企业数；空白组合不按 0 计。',
    'board-cohort-size': '以各组有规模记录的企业为分母；百分比为约数，具体家数见明细。',
    'board-cohort-radar': '每轴为该客群在该板块可判企业中的覆盖率，分母不同；各轴独立，不是综合评分。',
    'conclusion-overview': '仅含行业已识别的企业；行业未知单列，未入图。',
    'conclusion-size': '按规模可判企业计数；未知规模未入图。',
    'conclusion-cohorts': '按目标客群原型或业务模式客群计企业数；同一企业只归一类。',
    'conclusion-business': '条长为有对应记录的企业数；同一企业可出现在多项。',
    'compliance-risk-dual-overview': '按风险时效状态互斥分层（当前高危预警 / 近12月一般涉诉观察 / 仅存历史已结 / 全周期清洁），合计等于有效核查主体数。',
}

_BUSINESS_CHAPTERS = ('cohort-discovery', 'business-identification', 'business-similarity', 'board-modeling')
_PRIOR_CHAPTERS = ('compliance-risk-dual', 'organization-pattern', 'hiring-pattern', 'direct-links', 'history', 'validation')


def _sample(report, business=False):
    subject, core, source = (report[k] for k in ('subject', 'core_analysis', 'data_source'))
    rows = len(core['mappings'])
    count = subject['enterprise_count']
    intake = (f'原名单 {rows} 行，纳入 {count} 家已确认企业。每个结论按企业去重；'
              '企业有多条公告、专利或机构记录，也只算一家。')
    as_of = subject.get('as_of') or source.get('as_of')
    period = core['confirmed_scope'].get('period') or {}
    start, end = period.get('start_month'), period.get('end_month')
    timing = f'资料截至 {as_of}。' if as_of else ''
    if start and end:
        timing += f'有日期的公告仅在 {start} 至 {end} 的确认范围内比较。'
    if business:
        timing += '投资、分支和专利用累计记录；招聘和中标按各自公告日期核对。'
    else:
        timing += '投资、分支和专利类型使用累计记录，不当作同一期间的新增。'
    method = ('先把不同记录对到同一家企业，只在资料口径一致时比较数量。'
              '只查到部分企业的记录时，只写能确认的最少家数，不把其余记成零。'
              '登记行业用来检查共性是否集中在同一行业，不按规模或地区预先分组。')
    return dict(key='sample', title='研究对象与核对口径', subsections=[
        dict(title='名单与资料期', paragraphs=[intake, timing]),
        dict(title='核对方法', paragraphs=[method],
             refs=['operations-scope', 'field-coverage']),
    ])


def _archetype_tier(title: str) -> str:
    if '核心主力客群' in title or '核心制造一梯队' in title or '核心制造二梯队' in title:
        return 'core'
    if '核心细分客群' in title:
        return 'companion' if '其他配套' in title else 'core'
    if '垂直协同客群' in title or '核心制造三梯队' in title:
        return 'companion'
    if '延伸/长尾客群' in title:
        return 'tail'
    if '待清洗/外围噪声' in title:
        return 'noise'
    return 'coverage'


def _block(panel, panels):
    paragraphs = [panel[k] for k in ('finding', 'interpretation', 'limit') if panel.get(k)]
    key = panel['key']
    if key == 'common-hiring':
        examples = panels.get('common-hiring-proof', {}).get('rows') or ()
        if examples:
            example = min(examples, key=lambda row: (len(row['note']), row['label']))
            paragraphs.insert(-1, f"例如，{example['label']}的两条记录为：{example['note']}。")
    result = dict(title=panel['title'], paragraphs=paragraphs, refs=[key])
    if key == 'common-hiring' and 'common-hiring-proof' in panels:
        result['refs'].append('common-hiring-proof')
    if panel.get('display') in ('bar', 'matrix', 'scatter', 'composition', 'pie', 'line', 'radar') and key in _FIGURE_CAPTIONS:
        result['figure'] = dict(panel=key, title=panel['title'], caption=_FIGURE_CAPTIONS[key])
    if isinstance(panel.get('risk_dual_summary'), dict):
        result['risk_dual_summary'] = panel['risk_dual_summary']
    if table := panel.get('proof_table'):
        result['table'] = table
        if key == 'cohort-target-archetypes':
            result['archetype_cards'] = [
                dict(
                    title=row[0],
                    count_share=row[1],
                    profile=row[2],
                    business=row[3],
                    action=row[4],
                    rep=row[5] if len(row) > 5 else '',
                    tier=_archetype_tier(row[0]),
                )
                for row in table.get('rows', ())
                if len(row) >= 5
            ]
    return result


def _build_kpi_strip(report, panels, count, similarity, has_similarity):
    core = report['core_analysis']
    row_count = len(core.get('mappings') or ())
    strip = [dict(
        label='已确认独立主体',
        value=f'{count} 家',
        note=f'原名单 {row_count} 行去重确权' if row_count else '按主体一企一行去重',
        tier='navy',
    )]
    archetypes = panels.get('cohort-target-archetypes') or {}
    arch_rows = archetypes.get('rows') or ()
    core_row = next((r for r in arch_rows if '核心主力客群' in r.get('label', '')), None)
    comp_row = next((r for r in arch_rows if '垂直协同客群' in r.get('label', '')), None)
    noise_row = next((r for r in arch_rows if '待清洗/外围噪声' in r.get('label', '')), None)
    if core_row and comp_row and count:
        target_cnt = core_row['H'] + comp_row['H']
        strip.append(dict(
            label='核心+协同目标客群',
            value=f'{target_cnt} 家',
            note=f'占 {100 * target_cnt / count:.1f}%（核心 {core_row["H"]} · 协同 {comp_row["H"]}）',
            tier='teal',
        ))
    elif core_row and count:
        strip.append(dict(
            label='主赛道核心客群',
            value=f'{core_row["H"]} 家',
            note=f'占总名单 {100 * core_row["H"] / count:.1f}%',
            tier='teal',
        ))

    consensus = panels.get('cohort-consensus-traits') or {}
    cons_rows = (consensus.get('proof_table') or {}).get('rows') or ()
    top_cons = next(
        (r for r in cons_rows if r[0] in ('主赛道聚集度', '成立年限', '注册资本')),
        cons_rows[0] if cons_rows else None,
    )
    if top_cons:
        strip.append(dict(
            label=f'高共识基线 · {top_cons[0]}',
            value=top_cons[4],
            note=f'{top_cons[1]}（{top_cons[2]}/{top_cons[3]}）',
            tier='blue',
        ))

    if noise_row and count:
        strip.append(dict(
            label='外围与待清洗边界',
            value=f'{noise_row["H"]} 家',
            note=f'占 {100 * noise_row["H"] / count:.1f}%（运输保障或缺线索）',
            tier='amber',
        ))
    elif has_similarity and count:
        profiled = (similarity.get('counts') or {}).get('profiled_count', 0)
        strip.append(dict(
            label='识别具体业务主体',
            value=f'{profiled} 家',
            note=f'占 {100 * profiled / count:.1f}% 可用于业务对齐',
            tier='blue',
        ))
    risk_panel = panels.get('compliance-risk-dual-overview') or {}
    if isinstance(risk_panel.get('risk_dual_summary'), dict):
        rd = risk_panel['risk_dual_summary']
        rd_tiers = {t['tier_code']: t for t in (rd.get('tiers') or []) if isinstance(t, dict)}
        high_cnt = int((rd_tiers.get('current_high') or {}).get('count') or 0)
        eval_cnt = int(rd.get('evaluated_subjects') or 0)
        hist_cnt = int((rd_tiers.get('historical_only') or {}).get('count') or 0)
        if eval_cnt > 0:
            strip.append(dict(
                label='当前高危回款预警',
                value=f'{high_cnt} 家',
                note=f'已核查 {eval_cnt} 家（仅存历史已结 {hist_cnt} 家）',
                tier='risk' if high_cnt > 0 else 'teal',
            ))
    return strip[:4]


def _ordered_chapters(chapters):
    by_key = {chapter['key']: chapter for chapter in chapters}
    ordered = [by_key[key] for key in _BUSINESS_CHAPTERS if key in by_key]
    ordered.extend(chapter for chapter in chapters if chapter['key'] in _PRIOR_CHAPTERS)
    seen: set[str] = set()
    result = []
    for chapter in ordered:
        if chapter['key'] not in seen:
            seen.add(chapter['key'])
            result.append(chapter)
    return result


def build_article(report):
    """Use the same findings, figures and proof keys in HTML, PDF and Markdown."""
    core, subject = (report[k] for k in ('core_analysis', 'subject'))
    chapters = core['portfolio_chapters']
    panels = {p['key']: p for chapter in chapters for p in chapter['panels']}
    brief = core.get('portfolio_brief') or {}
    conclusions = brief.get('conclusions') or []
    recommendations = brief.get('recommendations') or []
    similarity = core.get('business_similarity')
    has_similarity = isinstance(similarity, Mapping)
    count = subject['enterprise_count']
    cover = [['名单规模', f'{count} 家企业']]
    if as_of := (subject.get('as_of') or report['data_source'].get('as_of')):
        cover.append(['资料截至', as_of])
    if subject.get('list_label'):
        cover.append(['名单性质', subject['list_label']])
    intro = [dict(title='研究问题', paragraphs=[
        f'这份名单有 {count} 家已确认企业。报告围绕“从客户名单提炼共性、锁定目标客群”依次回答以下四个问题：',
        '1. 高共识基线：这批客户整体共有哪些高频共同特征（年限、体量、资本、地域与主赛道）？哪些只是工商登记套话？',
        '2. 目标客群结构：名单中实体制造主力有多少？批发贸易与科技服务企业是同一主赛道配套，还是无关样本？',
        '3. 可复用筛选口径：哪些独立于行业分类的业务或运营特征（实证方向、资质、研发、线上触达）能用来扩展同类客群？',
        '4. 外围边界与补查：哪些运输保障或缺少业务线索的企业应从种子客群中剔除或隔离，避免污染客群画像？',
    ])]
    sections = []
    if conclusions:
        figure_for = {
            'structure': 'conclusion-overview',
            'size': 'conclusion-size',
            'cohorts': 'conclusion-cohorts',
            'target_cohorts': 'conclusion-cohorts',
            'business': 'conclusion-business',
        }
        subsections = []
        for item in conclusions:
            subsection = dict(title=item['title'], paragraphs=[item['finding']],
                              refs=[item['ref']])
            if item.get('tone'):
                subsection['tone'] = item['tone']
            chart_key = figure_for.get(item['key'])
            if chart_key and chart_key in panels:
                subsection['figure'] = dict(
                    panel=chart_key, title=panels[chart_key]['title'],
                    caption=_FIGURE_CAPTIONS[chart_key],
                )
            subsections.append(subsection)
        sections.append(dict(key='conclusions', title='核心结论与关键发现', subsections=subsections))
    if recommendations:
        sections.append(dict(
            key='recommendations', title='客群筛选口径与行动建议',
            subsections=[dict(
                title=item['title'],
                paragraphs=[f"依据：{item['basis']}", f"建议：{item['action']}", f"需核实：{item['verify']}"],
                refs=item.get('refs', []),
                tier=item.get('tier', 'core'),
            ) for item in recommendations],
        ))
    for chapter in _ordered_chapters(chapters):
        subsections = [_block(p, panels) for p in chapter['panels']
                       if p['key'] not in ('common-hiring-proof', 'business-source-coverage')
                       and (p.get('finding') or p.get('proof_table'))]
        if subsections:
            sections.append(dict(key=chapter['key'], title=chapter['title'],
                                subsections=subsections))
    sections.append(_sample(report, business=has_similarity))
    groups = core['cohorts']
    notes = []
    if len(groups) == 2:
        left, right = (set(group['subject_ids']) for group in groups)
        notes.append(f'两项共性合起来有 {len(left | right)} 家符合，{len(left & right)} 家两项都符合。'
                     '未列入的企业可能资料不足，不能当作对照组。')
    notes.append('共同特征可以用来比较企业，不能用来认定它们彼此交易、合作或采用同一种采购流程。')
    if has_similarity:
        notes.append('业务相似度只描述已观察业务方向与特征的重合关系，'
                     '不是需求、交易、价值或成交概率的判断；'
                     '没有记录的企业不参与比较，也不能当作反例。')
    sections.append(dict(key='conclusion', title='结论的适用范围',
                         subsections=[dict(title='怎样理解这些共性', paragraphs=notes)]))
    if notes := core.get('processing_notes'):
        sections.append(dict(key='processing', title='附录｜数据处理说明',
                             subsections=[dict(title='名单、字段和比较口径', paragraphs=notes)]))
    kpi_strip = _build_kpi_strip(report, panels, count, similarity, has_similarity)
    cover_takeaway = (
        (conclusions[0]['finding'] if conclusions else '')
        or (panels.get('cohort-target-archetypes') or {}).get('finding')
        or report.get('abstract')
        or ''
    )
    story = dict(subtitle='基于已保存的企业、机构与公开经营记录',
                 cover_facts=cover, cover_takeaway=cover_takeaway,
                 kpi_strip=kpi_strip, intro=intro[::-1], sections=sections)
    if has_similarity:
        story.update(business_similarity=True, business_subject_count=count)
    return story
