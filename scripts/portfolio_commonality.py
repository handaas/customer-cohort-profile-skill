"""Test repeated, company-level combinations against a single confirmed freeze."""
from __future__ import annotations

import re
from collections import defaultdict
from itertools import groupby
from math import sqrt

from portfolio_facts import panel
from portfolio_hiring_commonality import hiring_commonality
from portfolio_operations import PATENT
from portfolio_structure import BRANCH, INVESTMENT

_ORGANIZATION = ((INVESTMENT, 'total'), (BRANCH, 'total'))
_PATENTS = (PATENT, 'patentTypeStat')
_PATENT_TYPES = {'inventionLicPatentCount', 'inventionAppPatentCount',
                 'utilityModelPatentCount', 'appearanceDesignPatentCount'}
_LINKS = ((INVESTMENT, 'resultList.scCode'), (BRANCH, 'resultList.socialCreditCode'))
_CREDIT_CODE = re.compile(r'[0-9ABCDEFGHJKLMNPQRTUWXY]{18}')


def _positive_values(ctx, source):
    result = {}
    for sid, rows in ctx.field(*source).items():
        values = {row['raw_value'] for row in rows if row.get('status') in ('observed', 'zero')
                  and type(row.get('raw_value')) is int and row['raw_value'] >= 0}
        if values and 0 not in values:
            result[sid] = values
    return result


def _patent_types(ctx):
    result = {}
    for sid, rows in ctx.field(*_PATENTS).items():
        types = {key for row in rows if row.get('status') == 'observed'
                 and isinstance(row.get('raw_value'), dict)
                 for key, value in row['raw_value'].items()
                 if key in _PATENT_TYPES and type(value) is int and value > 0}
        if types:
            result[sid] = types
    return result


def _ranks(values):
    """Ascending average ranks for ties, one returned rank per distinct value."""
    ranks = {}
    count = 0
    for value, equal in groupby(sorted(values)):
        size = sum(1 for _ in equal)
        ranks[value] = count + (size + 1) / 2
        count += size
    return ranks


def _shape_panel(ctx, investments, branches):
    pairs = {sid: (next(iter(investments[sid])), next(iter(branches[sid])))
             for sid in investments.keys() & branches
             if len(investments[sid]) == len(branches[sid]) == 1}
    if len(pairs) < 8:
        return None
    xr = _ranks(x for x, _ in pairs.values())
    yr = _ranks(y for _, y in pairs.values())
    if len(xr) < 2 or len(yr) < 2:
        return None
    center = (len(pairs) + 1) / 2
    xs = [xr[x] - center for x, _ in pairs.values()]
    ys = [yr[y] - center for _, y in pairs.values()]
    rho = (sum(a * b for a, b in zip(xs, ys)) /
           sqrt(sum(a * a for a in xs) * sum(b * b for b in ys)))
    if abs(rho) < .3:
        observation = '在这批可比企业中没有看到明显的同向或反向排序。两项记录同时出现，不等于两项数量同步。'
    else:
        direction = '同向' if rho > 0 else '反向'
        observation = f'在这批可比企业中，两项数量的排序呈{direction}变化；这不是因果或完整名单的结论。'
    rows = [ctx.row(ctx.profiles[sid]['enterprise_name'] or sid, (sid,),
                    known=(sid,), scope=(sid,), note=f'对外投资 {x} 家；分支机构 {y} 家。')
            | {'value': {'investment_count': x, 'branch_count': y,
                         'investment_rank': xr[x], 'branch_rank': yr[y]}}
            for sid, (x, y) in sorted(pairs.items())]
    contradictory = max(((x, y) for x, y in pairs.values()
                         if xr[x] <= center / 2 and yr[y] >= center * 1.5),
                        key=lambda pair: (pair[1], -pair[0]), default=None)
    if contradictory and abs(rho) < .3:
        observation += f'例如，名单里有企业只记录 {contradictory[0]} 家对外投资，却有 {contradictory[1]} 家分支机构。'
    return panel('common-organization-rank', '对外投资与分支机构数量的排序关系',
                 f'对两项数量均有明确且一致记录的 {len(pairs)} 家比较名次，Spearman 秩相关约为 {rho:.3f}。',
                 rows=rows, sources=_ORGANIZATION, period=ctx.as_of, interpretation=observation,
                 limit='一企一点，按数量由少到多排序，数值相同取平均名次。只用两项均为正且各自没有冲突的累计值，'
                       '不把未返回填 0；这是名单内的描述，不判断总体或因果。', display='scatter')


def _organization(ctx):
    investments, branches = (_positive_values(ctx, source) for source in _ORGANIZATION)
    joint = investments.keys() & branches.keys()
    if not joint:
        return [], None
    patents = _patent_types(ctx)
    triple = joint & patents.keys()
    row_specs = [('同时有对外投资和分支记录', joint)]
    named = f'至少 {len(joint)} 家同时有对外投资和分支机构记录。'
    sources = list(_ORGANIZATION)
    group = None
    observations = ''
    if triple:
        sources.append(_PATENTS)
        row_specs.append(('同时还有专利记录', triple))
        named += f'再与专利统计逐企核对，至少 {len(triple)} 家三项都有记录。'
        distinct_patents = triple & {sid for sid, types in patents.items()
                                     if {'inventionLicPatentCount', 'utilityModelPatentCount'} <= types}
        if distinct_patents:
            row_specs.append(('三项都有且见发明授权及实用新型', distinct_patents))
            observations = f'其中 {len(distinct_patents)} 家同时有发明授权和实用新型记录。'
        sectors = {ctx.profiles[s].get('industry_l2') for s in triple} - {None, ''}
        registered = sum(bool(ctx.profiles[s].get('industry_l2')) for s in triple)
        if len(sectors) > 1:
            observations += f'三项都有记录的企业中，{registered} 家登记行业已知，分布在 {len(sectors)} 个二级行业。'
        if len(triple) >= 3:
            group = dict(key='organization-and-patents',
                         title='同时有分支、对外投资和专利记录', ids=triple,
                         sources=sources, rule='同一确权企业：分支和对外投资总数均为正，且至少有一项专利类型为正。',
                         note='来自累计登记和专利资料；未披露不算没有，不判断产能、控制权或客户价值。')
    blocks = [panel('common-organization', '分支、投资和专利记录的交集', named,
                    rows=[ctx.row(label, ids) for label, ids in row_specs], sources=sources, period=ctx.as_of,
                    interpretation=observations,
                    limit='没有查到三项，不代表企业缺少其中一项。专利记录不能用来判断研发能力强弱，'
                          '分支和投资也不能证明客户属于同一集团。',
                    display='bar' if len(row_specs) > 1 else 'text') | {'spotlight': True}]
    rank = _shape_panel(ctx, investments, branches)
    if rank:
        blocks.append(rank)
    return blocks, group


def _code(value):
    text = value.strip().upper() if isinstance(value, str) else ''
    return text if _CREDIT_CODE.fullmatch(text) else ''


def _relationship_check(ctx):
    roster = defaultdict(set)
    for sid, profile in ctx.profiles.items():
        if code := _code(profile.get('social_credit_code')):
            roster[code].add(sid)
    comparable = {code: next(iter(ids)) for code, ids in roster.items() if len(ids) == 1}
    if not comparable:
        return []
    rows, tab, used = [], [], []
    for label, source in zip(('对外投资', '分支机构'), _LINKS):
        sources_by_code = defaultdict(set)
        population = set()
        edges = set()
        for sid, items in ctx.field(*source).items():
            for item in items:
                code = _code(item.get('raw_value')) if item.get('status') == 'observed' else ''
                if not code or sid in roster.get(code, ()):
                    continue
                population.add(sid)
                sources_by_code[code].add(sid)
                if target := comparable.get(code):
                    edges.add((sid, target))
        if not population:
            continue
        used.append(source)
        shared = {code: ids for code, ids in sources_by_code.items() if len(ids) > 1}
        donors = {sid for sid, _ in edges}
        rows.append(ctx.row('指向另一家名单企业', donors, known=population, scope=population,
                            column=label, note=f'方向不合并；共 {len(edges)} 条不同来源企业到目标企业的链接。'))
        if label == '对外投资':
            shared_firms = set().union(*shared.values()) if shared else set()
            rows.append(ctx.row('与名单内其他企业投资同一标的', shared_firms, known=population, scope=population,
                                column=label, note=f'有 {len(shared)} 个标的被至少两家名单企业的投资记录指向。'))
        tab.append([label, str(len(population)), str(len(sources_by_code)), str(len(edges)),
                    str(len(shared)) if label == '对外投资' else '不比较'])
    if not rows:
        return []
    any_links = any(row['H'] for row in rows)
    finding = ('在已取得编码的记录中找到下表所列匹配。' if any_links
               else '在已取得编码的记录中，没有找到名单企业之间的直接投资或分支链接，也没有找到共同投资标的。'
                    if len(used) == 2 else '在已取得编码的记录中，没有找到下表所列关系。')
    roster_size = len(comparable)
    checked = panel('common-direct-links', '按信用代码核对名单内部关系', finding,
                    rows=rows, sources=used, period=ctx.as_of,
                    interpretation=f'名单中有 {roster_size} 家能用唯一的统一社会信用代码比对。',
                    limit='只比对已返回且格式可匹配的编码，按来源企业和目标编码去重，排除企业自身。'
                          '没有匹配不等于没有交易、合作或其他联系。')
    checked['proof_table'] = dict(title='直连与共同标的核对', rows=tab,
                                  columns=['已核对的记录', '有目标编码的企业', '不同目标编码', '名单内直连（条）', '共同标的（个）'])
    return [checked]


def _group(report_panels, spec):
    proof = next((p for p in report_panels if p['key'].endswith('-proof')), report_panels[0])
    ids = sorted(spec['ids'])
    proof['cohort_key'] = spec['key']
    return dict(cohort_key=spec['key'], title=spec['title'], N=len(ids), source='rule_group',
                subject_ids=ids, rule=spec['rule'], description=report_panels[0]['finding'],
                coverage_note=spec['note'], member_evidence=spec.get('member_evidence', {}),
                sources=[dict(product_id=pid, source_field=field) for pid, field in spec['sources']])


def commonalities(ctx):
    """Return published themes and their re-checkable sets of firms."""
    chapters, groups = [], []
    for key, title, (panels, spec) in (
        ('organization-pattern', '分支、投资与专利', _organization(ctx)),
        ('hiring-pattern', '招聘公告中的岗位组合', hiring_commonality(ctx)),
        ('direct-links', '名单内的直接关联核查', (_relationship_check(ctx), None)),
    ):
        if panels:
            chapters.append((key, title, panels))
        if spec:
            groups.append(_group(panels, spec))
    return chapters, groups
