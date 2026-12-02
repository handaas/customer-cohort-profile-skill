"""Choose the base report's questions from one confirmed roster, not a fixed outline."""
from __future__ import annotations

from collections import Counter, defaultdict
from fractions import Fraction
from typing import Any

from common import ROUTES
from evidence_preparation import processing_notes
from portrait_panels import build_portrait_panels

TITLE = "存量客户基础画像报告"
_SIZE_CLASSES = ("大型企业", "中型企业", "小型企业", "微型企业")
_INDUSTRY_FIELD = "industry.secondIndustry"
_FOCUS = {
    "business": ("业务词", "关键词", "产品", "主营", "行业", "同业", "跨行", "细分", "共性", "客群", "客户群体", "目标客户", "核心客户"),
    "scale": ("规模", "体量", "大中小微", "客户分层", "画像", "门槛"),
    "registration": ("地区", "地域", "注册", "城市", "区县", "属地"),
    "roles": ("经营角色", "生产型", "销售型"),
    "tenure": ("成立", "年限"),
    "credentials": ("资质", "高新", "专精特新"),
    "identity": ("法定形式", "登记类型"),
}
_FALLBACK = (
    ("business", "登记行业构成如何？", "who_industry_l2_structure"),
    ("scale", "已有记录的企业规模如何分布？", "features_size_structure"),
    ("registration", "名单在注册城市上有多集中？", "where_city_structure"),
    ("roles", "记录中出现哪些经营角色？", "who_source_business_roles"),
    ("tenure", "现有客户分别在哪些年份成立？", "features_founding_cumulative"),
    ("credentials", "哪些资质有足够记录可描述？", "features_qualification_rates"),
    ("identity", "名单有哪些登记组织形式？", "who_legal_form"),
)


def _focus(business, goal):
    # A stated interest only prioritizes supported questions; it never supplies a fact.
    return list(dict.fromkeys(
        key for text in (goal, business) for key, words in _FOCUS.items()
        if any(word in text for word in words)
    ))


def _industry_source(profiles, evidence):
    values = {p['subject_id']: p.get('industry_l2') for p in profiles}
    sources = set()
    for row in evidence:
        if row.get('status') != 'observed' or row.get('source_field') not in {_INDUSTRY_FIELD, 'secondIndustry'}:
            continue
        value = row.get('raw_value')
        subject = row.get('subject_id') or row.get('entity_id')
        route = ROUTES.get(row.get('product_id'))
        if route and isinstance(value, str) and value.strip() == values.get(subject):
            sources.add(f"{route['name']}.{row['source_field']}")
    return '、'.join(sorted(sources)) or '画像中的登记二级行业'


def _usable(known, total):
    return known >= min(3, total) > 0 and 2 * known >= total


def _cross_business_terms(profiles, total, industry_source, *, patterns=()):
    by_term = defaultdict(Counter)
    members = defaultdict(set)
    sources = set()
    sectors = {p.get('industry_l2') for p in profiles if p.get('industry_l2')}
    generic = sectors | {s.removesuffix('业') for s in sectors}
    known = truncated = 0
    from portfolio_business_profiles import _OPEN_BOILERPLATE

    for profile in profiles:
        sector, words, fields = (profile.get(k) for k in ('industry_l2', 'keywords', 'keyword_sources'))
        if not (sector and words and fields) or (patterns and profile.get('keywords_truncated')):
            continue
        known += 1
        truncated += bool(profile.get('keywords_truncated'))
        sources.update(fields)
        for word in set(words):
            if (len(word) >= 4 and word not in generic
                    and (patterns or word not in _OPEN_BOILERPLATE)
                    and (not patterns or any(p.search(word) for p in patterns))):
                by_term[word][sector] += 1
                members[word].add(profile['subject_id'])
    if not _usable(known, total):
        return None
    candidates = [word for word, counts in by_term.items() if len(counts) >= 2
                  and len(members[word]) >= 3 and 4 * max(counts.values()) <= 3 * len(members[word])]
    shown = []
    for word in sorted(candidates, key=lambda w: (-len(by_term[w]), -len(members[w]), -len(w), w)):
        if any(5 * len(members[word] & members[other]) >= 3 * min(len(members[word]), len(members[other]))
               for other in shown):
            continue
        shown.append(word)
        if len(shown) == 3:
            break
    if not shown:
        return None
    examples = '；'.join(f'“{word}”见于 {len(members[word])} 家，分布在 {len(by_term[word])} 个登记行业'
                        for word in shown[:2])
    rows = [dict(label=sector, column=word, value=count)
            for word in shown for sector, count in sorted(by_term[word].items())]
    basis = '非截断标签' if patterns else '业务词'
    limit = f'{known} 家同时有登记行业和{basis}；同一企业同一词只计一次。'
    if truncated:
        limit += f'其中 {truncated} 家词表截断。'
    limit += '只计观察到的词，空格不代表没有这项业务；登记和标签不能替代交易或需求记录。'
    return dict(key='base-business-cross', section='who', relation='matrix',
                title='相同材料词分布在哪些登记行业' if patterns else '可在多个登记行业找到的业务词',
                summary=examples + '。按登记行业划分会拆开这些有共同业务描述的企业。',
                source=industry_source + ' × ' + '、'.join(sorted(sources)), limit=limit,
                known=known, total=total, rows=rows, row_label='登记二级行业', column_label='业务词',
                max_rows=8, max_columns=3, positive_only=True)


def _scale_by_industry(profiles, total, industry_source, size_source):
    sectors = Counter(p['industry_l2'] for p in profiles if p.get('industry_l2'))
    by_sector = defaultdict(Counter)
    for profile in profiles:
        sector, size = profile.get('industry_l2'), profile.get('size')
        if sector and size in _SIZE_CLASSES:
            by_sector[sector][size] += 1
    groups = {sector: sum(counts.values()) for sector, counts in by_sector.items()}
    eligible = {sector: count for sector, count in groups.items()
                if count >= 5 and 4 * count >= 3 * sectors[sector]}
    covered = sum(eligible.values())
    if len(eligible) < 2 or not _usable(covered, total):
        return None

    def ratio(sector, size):
        return Fraction(by_sector[sector][size], eligible[sector])

    def spread(size, pool):
        shares = [ratio(sector, size) for sector in pool]
        return max(shares) - min(shares)

    major_pool = sorted(eligible, key=lambda name: (-eligible[name], name))[:6]
    if len(major_pool) >= 2 and max(spread(sz, major_pool) for sz in _SIZE_CLASSES) >= Fraction(1, 4):
        focus_pool = major_pool
    else:
        focus_pool = list(eligible)

    size = max(_SIZE_CLASSES, key=lambda sz: spread(sz, focus_pool))
    if spread(size, focus_pool) < Fraction(1, 4):
        return None
    ordered = sorted(focus_pool, key=lambda name: (-ratio(name, size), -eligible[name], name))
    high = ordered[0]
    low = min(focus_pool, key=lambda name: (ratio(name, size), -eligible[name], name))
    shown = sorted({*ordered[:5], low}, key=ordered.index)
    rows = [dict(label=name, value=by_sector[name][size], denom=eligible[name]) for name in shown]
    compare = '；'.join(f'“{name}”有 {eligible[name]} 家规模可判，其中 {by_sector[name][size]} 家为{size}'
                       for name in (high, low))
    limit = (f'{covered} 家属于规模已知至少 5 家、且规模覆盖达 75% 的登记行业。'
             f'图中比较 {len(shown)} 个行业，每个行业只用本行业规模已知企业作分母；'
             '员工人数区间不折算档位，规模未知不进分母；只描述本名单。')
    return dict(key='base-industry-scale', section='features', relation='rates',
                title=f'各登记行业的{size}占比', summary=compare + '。',
                source=f'{industry_source} × {size_source}', limit=limit,
                known=covered, total=total, rows=rows, x_label=f'{size}占规模已知客户的比例（%）', top_n=6)


def _question(key, title, *panels):
    return dict(key=key, title=title, panels=[panel['key'] for panel in panels if panel])


def _choose(panels, total, focus):
    if not total:
        return []
    questions = {}
    cross = panels.get('base-business-cross')
    within = panels.get('industry-vocabulary')
    if cross:
        questions['business'] = _question('business', '哪些具体产品/服务业务词跨登记行业重复出现？', cross, within)
    elif within and _usable(within['known'], total):
        questions['business'] = _question('business', '登记行业之外，实际共同业务集中在哪里？', within)
    if panel := panels.get('base-industry-scale'):
        questions['scale'] = _question('scale', '同一份名单里，核心行业与配套行业的体量门槛差多少？', panel)
    if panel := (panels.get('where_district_industry_cross') or panels.get('where_city_industry_cross')):
        if _usable(panel['known'], total):
            city = panel.get('city')
            title = f'{city}内部，客户群体集中在哪些区县与行业？' if city else '不同注册城市的客户集群与行业构成有何差别？'
            questions['registration'] = _question('registration', title, panel)
    if panel := panels.get('who_source_business_roles'):
        if len(panel['rows']) > 1 and _usable(panel['known'], total):
            questions['roles'] = _question('roles', '既有经营角色线索揭示了哪些客户群体分工？', panel)
    # One supported baseline description can stand on its own when cross-comparisons are too thin.
    fallbacks = {}
    for key, title, panel_key in _FALLBACK:
        panel = panels.get(panel_key)
        if panel and _usable(panel['known'], total):
            if key == 'credentials' and not any(
                _usable(row['denom'], total) for row in panel['rows']
            ):
                continue
            fallbacks[key] = _question(key, title, panel)
    if not questions and fallbacks:
        best = next((key for key in focus if key in fallbacks), next(iter(fallbacks)))
        questions[best] = fallbacks[best]
    for key in focus:
        if key in fallbacks:
            questions.setdefault(key, fallbacks[key])
    return [questions[key] for key in dict.fromkeys([*focus, *questions]) if key in questions]


def write_overview(report: dict[str, Any], *, business: str = '', goal: str = '') -> dict[str, Any]:
    """Freeze questions over the report's base profiles, leaving all source rows intact."""
    core, subject, caliber = (report[k] for k in ('core_analysis', 'subject', 'caliber'))
    profiles, total = core['profiles'], subject['enterprise_count']
    dry = subject.get('mode') in {'dry-run', 'dry_run'}
    focus = (_focus(business or subject.get('business') or '', goal or subject.get('goal') or '')
             or [key for key in caliber.get('overview_focus', ()) if key in _FOCUS])
    candidate_list = build_portrait_panels(profiles, total=total) if total and not dry else []
    panels = {panel['key']: panel for panel in candidate_list}
    industry_source = _industry_source(profiles, core['evidence']) if total and not dry else ''
    if panels:
        size_sources = {p['size_source'] for p in profiles
                        if p.get('size') in _SIZE_CLASSES and p.get('size_source')}
        size_source = '、'.join(sorted(size_sources)) or '画像中的规模档位'
        for panel in panels.values():
            panel['source'] = panel['source'].replace('企业行业（国标）.industry.secondIndustry', industry_source)
            panel['source'] = panel['source'].replace('行业大类 industry.secondIndustry', industry_source)
            panel['source'] = panel['source'].replace('企业指标.enterpriseSize', size_source)
        for panel in (_cross_business_terms(profiles, total, industry_source),
                      _scale_by_industry(profiles, total, industry_source, size_source)):
            if panel:
                panels[panel['key']] = panel
    questions = _choose(panels, total, focus)
    links = core.get('offer_roster')
    if business and total and not dry:
        # Keep the stated offer as an analytical input, not a fact about a listed enterprise.
        from portfolio_business_profiles import resolve_businesses
        from portfolio_facts import PortfolioFacts
        from portfolio_offer import compare_offer

        facts = PortfolioFacts(report)
        links = compare_offer(facts, resolve_businesses(facts)[0], business)
    if links and total and not dry:
        from portfolio_offer import overview_panel

        core['offer_roster'] = links
        if links['rows']:
            link_panel = overview_panel(links, total)
            panels[link_panel['key']] = link_panel
            if links.get('study_title'):
                from portfolio_business_terms import CUE_BY_LABEL

                patterns = tuple(CUE_BY_LABEL[key].pattern for key in links['focus_features'])
                scoped = _cross_business_terms(profiles, total, industry_source, patterns=patterns)
                questions = [_question('offer-roster', '名单里的材料和工艺记录', link_panel)]
                if scoped:
                    # Keep the unfiltered cross for audit; it is not a finding about this offer.
                    scoped['key'] = 'offer-business-cross'
                    panels[scoped['key']] = scoped
                    questions.append(_question('business', '哪些材料词跨登记行业出现？', scoped))
            else:
                questions.insert(0, _question('offer-roster', '哪些记录和贵公司的产品或服务有关？', link_panel))
    core.pop('base_portrait', None)
    core.update(portrait_panels=list(panels.values()), overview_questions=questions)
    if not dry:
        core['processing_notes'] = processing_notes(report)
        if links and links.get('study_title'):
            core['processing_notes'].append(
                '本批只用工商、标签和基础范围返回的简介；没有取招聘、工厂工艺、专利主题、商标或采购明细。'
                '普通制品生产不推出注塑，材料与工艺同时出现也不验证采购。'
            )
    caliber['overview_focus'] = focus
    scope = f"原名单 {subject['row_count']} 行，纳入 {total} 家已确认企业。"
    if total and not dry and subject.get('as_of'):
        scope += f"资料截至 {subject['as_of']}。"
    if dry:
        findings = ['本次为试运行，未取得可用于画像的企业资料。']
    elif not total:
        findings = ['本批名单尚未确认可统计的企业主体。']
    elif questions:
        findings = [panels[q['panels'][0]]['summary'].split('。', 1)[0] + '。' for q in questions]
    else:
        findings = ['当前资料不足以支持正文比较；已观察记录保留在明细。']
    if links and not links['rows'] and total and not dry:
        findings.append(links['finding'])
    study_title = (links or {}).get('study_title')
    if study_title and links['rows']:
        findings[0] += '塑料制品制造或加工并不等于注塑。'
    report.update(title=study_title or TITLE, abstract=scope + findings[0],
                  summary=scope + ''.join(findings), executive_summary=findings)
    return report
