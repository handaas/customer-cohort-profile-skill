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
    'board-industry-size': '格内为同时属于该二级行业与规模档的企业数；空白组合不按 0 计。',
    'board-cohort-size': '以各组有规模记录的企业为分母；百分比为约数，具体家数见明细。',
    'board-cohort-radar': '每轴为该客群在该板块可判企业中的覆盖率，分母不同；各轴独立，不是综合评分。',
    'conclusion-overview': '仅含行业已识别的企业；行业未知单列，未入图。',
    'conclusion-size': '按规模可判企业计数；未知规模未入图。',
    'conclusion-cohorts': '按业务模式客群或业务赛道计企业数；同一企业只归一类。',
    'conclusion-business': '条长为有对应记录的企业数；同一企业可出现在多项。',
}

_BUSINESS_CHAPTERS = ('business-identification', 'business-similarity', 'board-modeling')
_PRIOR_CHAPTERS = ('organization-pattern', 'hiring-pattern', 'direct-links', 'history', 'validation')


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
    if panel.get('proof_table'):
        result['table'] = panel['proof_table']
    return result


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
        f'这份名单有 {count} 家已确认企业。报告依次核对以下四个问题：',
        '1. 客户组合：名单由哪些业务模式、规模与生命周期组成？哪些结构差异会改变服务方式？',
        '2. 业务实质：同一登记行业内是否在做同一件事？哪些具体产品、服务或工艺跨行业重复，哪些只是登记范围或标签？',
        '3. 可复用差异：哪些差异能支持不同的案例、材料或访谈提纲？哪些只是规模、地区或资料完整度造成的表象？',
        '4. 证据边界：哪些判断有非登记经营记录支持，哪些只能停留在登记/标签层面？还需要补查或访谈什么？',
    ])]
    sections = [_sample(report, business=has_similarity)]
    if conclusions:
        figure_for = {
            'structure': 'conclusion-overview',
            'size': 'conclusion-size',
            'cohorts': 'conclusion-cohorts',
            'business': 'conclusion-business',
        }
        subsections = []
        for item in conclusions:
            subsection = dict(title=item['title'], paragraphs=[item['finding']],
                              refs=[item['ref']])
            chart_key = figure_for.get(item['key'])
            if chart_key and chart_key in panels:
                subsection['figure'] = dict(
                    panel=chart_key, title=panels[chart_key]['title'],
                    caption=_FIGURE_CAPTIONS[chart_key],
                )
            subsections.append(subsection)
        sections.append(dict(key='conclusions', title='主要结论', subsections=subsections))
    for chapter in _ordered_chapters(chapters):
        subsections = [_block(p, panels) for p in chapter['panels']
                       if p['key'] not in ('common-hiring-proof', 'business-source-coverage')
                       and (p.get('finding') or p.get('proof_table'))]
        if subsections:
            sections.append(dict(key=chapter['key'], title=chapter['title'],
                                subsections=subsections))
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
    if recommendations:
        sections.append(dict(
            key='recommendations', title='建议与验证路径',
            subsections=[dict(
                title=item['title'],
                paragraphs=[f"依据：{item['basis']}", f"建议：{item['action']}", f"需核实：{item['verify']}"],
                refs=item.get('refs', []),
            ) for item in recommendations],
        ))
    if notes := core.get('processing_notes'):
        sections.append(dict(key='processing', title='附录｜数据处理说明',
                             subsections=[dict(title='名单、字段和比较口径', paragraphs=notes)]))
    story = dict(subtitle='基于已保存的企业、机构与公开经营记录',
                 cover_facts=cover, intro=intro[::-1], sections=sections)
    if has_similarity:
        story.update(business_similarity=True, business_subject_count=count)
    return story
