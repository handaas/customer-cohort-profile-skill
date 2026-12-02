"""Portfolio structure panels for blueprint chapters 2--4.

The functions here only read the frozen roster and its public evidence.  Every
row keeps its member ids so the report can follow a number back to the company
and the product field that produced it.  Missing records are never turned into
zeros or negative membership.
"""
from __future__ import annotations

import math
import statistics
from collections import Counter, defaultdict
from datetime import date

from portfolio_facts import FACE, INDUSTRY, PRODUCT, SIZE, TAGS, panel

INVESTMENT = '669e5ee54efb02e6f96c7c9c'
BRANCH = '669fa757c629692bdb8d80b7'
PROJECT = '66bf124bf134a4c21b4fc2fa'
OFFICE_STATS = '6786528b1677add9f934359d'
WORKFORCE = '67189489ae286373219cdd32'
ANNUAL = '66a0dfa111b5da4a2495bc91'
SOCIAL = '66a25a5fc9953b6f556f310c'

INDUSTRY_FIELDS = {
    FACE: 'industry.secondIndustry',
    INDUSTRY: 'secondIndustry',
}

SIZE_ORDER = ('大型企业', '中型企业', '小型企业', '微型企业')


def structure(ctx):
    """Return the ordered panel lists for chapters 2, 3 and 4."""
    return _business_panels(ctx), _organization_panels(ctx), _geography_panels(ctx)


# ---------------------------------------------------------------------------
# small readers


def _pget(profile, key, default=None):
    if isinstance(profile, dict):
        return profile.get(key, default)
    return getattr(profile, key, default)


def _profiles(ctx):
    return ctx.profiles if isinstance(ctx.profiles, dict) else {}


def _ids(ctx):
    return set(ctx.ids)


def _rows(ctx, pid, field):
    return ctx.field(pid, field) or {}


def _has_field(ctx, pid, field):
    for records in _rows(ctx, pid, field).values():
        if any(record.get('status') in ('observed', 'zero', 'truncated') for record in records):
            return True
    return False


def _has_labels(ctx, pid, field):
    for records in _rows(ctx, pid, field).values():
        for record in records:
            if record.get('status') in ('observed', 'zero', 'truncated') and _labels(record.get('raw_value')):
                return True
    return False


def _labels(raw):
    """Original labels from a list/string field, preserving the source text."""
    if isinstance(raw, (list, tuple, set)):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, dict):
        for key in ('value', 'name', 'label'):
            if raw.get(key):
                return [str(raw[key]).strip()]
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    return []


def _numeric(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(float(value)))


def _number(value):
    if _numeric(value):
        return float(value)
    if isinstance(value, str):
        text = value.strip().replace(',', '')
        try:
            number = float(text)
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def _single_number(records):
    values = {number for record in records
              if record.get('status') in ('observed', 'zero')
              and (number := _number(record.get('raw_value'))) is not None}
    return values.pop() if len(values) == 1 else None


def _total_map(ctx, pid):
    result = {}
    for sid, records in _rows(ctx, pid, 'total').items():
        value = _single_number(records)
        if value is not None:
            result[sid] = value
    return result


def _scope(ctx, pid):
    return set(ctx.scope(pid)) & _ids(ctx)


def _industry_sources(ctx):
    """Product/field provenance for the normalised industry label, per subject."""
    found = Counter()
    for profile in _profiles(ctx).values():
        if not _pget(profile, 'industry_l2'):
            continue
        pid = _pget(profile, 'industry_l2_source') or ''
        if pid:
            found[pid] += 1
    sources = []
    for pid in sorted(found):
        field = INDUSTRY_FIELDS.get(pid)
        if field and _has_field(ctx, pid, field):
            sources.append((pid, field))
    if not sources:
        # Older / smaller rosters may not have written industry_l2_source.
        # Only use a single unambiguous observed field; never guess between products.
        candidates = [(pid, field) for pid, field in sorted(INDUSTRY_FIELDS.items())
                      if _has_field(ctx, pid, field)]
        if len(candidates) == 1:
            sources.extend(candidates)
    return sources


def _keyword_sources(ctx):
    sources = []
    if _has_labels(ctx, TAGS, 'businessTags'):
        sources.append((TAGS, 'businessTags'))
    if _has_labels(ctx, PRODUCT, 'tagNames'):
        sources.append((PRODUCT, 'tagNames'))
    return sources


def _industries(ctx):
    return {sid: str(_pget(profile, 'industry_l2') or '').strip()
            for sid, profile in _profiles(ctx).items()
            if _pget(profile, 'industry_l2')}


def _keyword_terms(ctx):
    keyword_ids, terms = set(), defaultdict(set)
    for sid, profile in _profiles(ctx).items():
        words = _pget(profile, 'keywords') or []
        if isinstance(words, str):
            words = [words]
        clean = {str(word).strip() for word in words if str(word).strip()}
        if not clean:
            continue
        keyword_ids.add(sid)
        for word in clean:
            terms[word].add(sid)
    return keyword_ids, terms


def _term_length(term):
    return sum(1 for char in term if char.strip())


def _term_industries(terms, industries):
    result = {}
    for term, members in terms.items():
        result[term] = Counter(industries[sid] for sid in members if industries.get(sid))
    return result


def _generic_term(term, industry_names):
    for name in industry_names:
        stem = name[:-1] if name.endswith('业') else name
        if term == name or term == stem:
            return True
    return False


def _append(rows, row):
    if row:
        rows.append(row)


def _row(ctx, label, members, *, known=None, scope=None, column='', note=''):
    return ctx.row(label, members, known=known, scope=scope, column=column, note=note)


def _top_counts(counts, limit):
    return sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[:limit]


def _join_counts(counter, limit=3):
    return '、'.join(f'{name} {count} 家' for name, count in _top_counts(counter, limit))


# ---------------------------------------------------------------------------
# chapter 2: business map and roles


def _business_panels(ctx):
    panels = []
    profiles = _profiles(ctx)
    industries = _industries(ctx)
    industry_sources = _industry_sources(ctx)
    keyword_ids, terms = _keyword_terms(ctx)

    if industries and industry_sources:
        industry_counts = Counter(industries.values())
        known = set(industries)
        rows = []
        top = _top_counts(industry_counts, 8)
        for name, _ in top:
            members = {sid for sid, value in industries.items() if value == name}
            rows.append(_row(ctx, name, members, known=known, scope=_ids(ctx),
                             note=f'{len(known)} 家企业有二级行业，其中 {len(members)} 家登记为{name}。'))
        missing = len(_ids(ctx)) - len(known)
        top_three = sum(count for _, count in top[:3])
        finding = (f'{len(_ids(ctx))} 家企业中，{len(known)} 家有二级行业，'
                   f'分布在 {len(industry_counts)} 个行业：{_join_counts(industry_counts)}；'
                   f'最多的 {len(top[:3])} 个行业合计 {top_three} 家。')
        if missing:
            finding += f'其余 {missing} 家没有二级行业。'
        limit = f'图中只列企业最多的 {len(top)} 个行业'
        if len(industry_counts) > len(top):
            limit += f'，另外 {len(industry_counts) - len(top)} 个行业没有展开'
        limit += '。'
        if missing:
            limit += f'{missing} 家没有二级行业，不在图中。'
        panels.append(panel(
            'biz-industry-mix',
            '登记二级行业分布',
            finding,
            rows=rows,
            sources=industry_sources,
            period=f'登记信息快照（资料截至 {ctx.as_of}）',
            limit=limit,
            interpretation='登记行业只说明工商登记分类，不代表企业实际提供的产品或收入来源。',
            display='bar',
        ))

    if keyword_ids and industries and industry_sources:
        matrix = _industry_term_matrix(ctx, keyword_ids, terms, industries, industry_sources)
        if matrix:
            panels.append(matrix)
        heterogeneity = _heterogeneity_panel(ctx, keyword_ids, terms, industries, industry_sources)
        if heterogeneity:
            panels.append(heterogeneity)

    roles = _role_panel(ctx)
    if roles:
        panels.append(roles)

    projects = _project_panel(ctx)
    if projects:
        panels.append(projects)

    return panels


def _term_candidates(terms, industry_map):
    candidates = []
    names = set(industry_map.values())
    minimum = 2 if len({sid for members in terms.values() for sid in members}) < 12 else 3
    for term, members in terms.items():
        if len(members) < minimum or _term_length(term) < 4:
            continue
        if _generic_term(term, names):
            continue
        by_industry = Counter(industry_map[sid] for sid in members if industry_map.get(sid))
        if len(by_industry) < 2:
            continue
        maximum = max(by_industry.values())
        candidates.append({
            'term': term, 'members': members, 'industries': by_industry,
            'df': len(members), 'industry_count': len(by_industry),
            'max_share': maximum / len(members),
        })
    return candidates


def _industry_term_matrix(ctx, keyword_ids, terms, industries, sources):
    keyword_sources = _keyword_sources(ctx)
    if not keyword_sources:
        return None
    candidates = _term_candidates(terms, industries)
    if not candidates:
        return None

    common = [item for item in candidates
              if item['industry_count'] >= 3 and _term_length(item['term']) >= 5]
    if len(common) < 2:
        common = [item for item in candidates
                  if item['industry_count'] >= 3 and _term_length(item['term']) >= 4]
    common.sort(key=lambda item: (-item['industry_count'], -item['df'], item['term']))
    spill = [item for item in candidates if item['max_share'] >= 0.6]
    spill.sort(key=lambda item: (-item['max_share'], -item['df'], item['term']))

    selected = []
    for item in common[:4] + spill[:4]:
        if item['term'] not in {chosen['term'] for chosen in selected}:
            selected.append(item)
    if len(selected) < 2:
        return None

    selected_terms = [item['term'] for item in selected]
    cell_industries = sorted(
        {industry for item in selected for industry in item['industries']},
        key=lambda industry: (-sum(1 for value in industries.values() if value == industry), industry),
    )
    rows = []
    for industry in cell_industries:
        base = {sid for sid in keyword_ids if industries.get(sid) == industry}
        if not base:
            continue
        truncated = sum(1 for sid in base
                        if bool(_pget(_profiles(ctx).get(sid, {}), 'keywords_truncated')))
        for term in selected_terms:
            members = {sid for sid in base if term in
                       {str(word) for word in (_pget(_profiles(ctx).get(sid, {}), 'keywords') or [])}}
            if not members:
                continue
            note = f'{len(base)} 家企业有业务词，其中 {len(members)} 家出现该词'
            note += f'；该行业另有 {truncated} 家词表不完整' if truncated else ''
            rows.append(_row(ctx, industry, members, scope=base, column=term, note=note + '。'))

    if not rows:
        return None

    example_item = selected[0]
    for item in selected:
        if item['max_share'] >= 0.6 and item['max_share'] > example_item['max_share']:
            example_item = item
    if example_item['max_share'] < 0.6:
        example_item = max(selected, key=lambda item: (item['industry_count'], item['df']))
    example_counts = _top_counts(example_item['industries'], 3)
    example_industries = '、'.join(f'{name}（{count} 家）' for name, count in example_counts)
    if example_item['industry_count'] > len(example_counts):
        example_industries += f'等 {example_item["industry_count"]} 个行业'
    brief = (f'例如「{example_item["term"]}」出现在{example_industries}，'
             f'共 {example_item["df"]} 家。')
    truncated = sum(1 for sid in keyword_ids
                    if _pget(_profiles(ctx).get(sid, {}), 'keywords_truncated'))
    finding = (f'{len(keyword_ids)} 家企业至少有一个业务词；这 {len(selected_terms)} 个词'
               f'都至少出现在两个二级行业，共涉及 {len(cell_industries)} 个行业。')
    return panel(
        'biz-industry-term',
        '哪些业务词跨行业出现',
        finding,
        rows=rows,
        sources=sources + keyword_sources,
        period=f'资料快照（资料截至 {ctx.as_of}）',
        limit=(f'{len(keyword_ids)} 家企业有业务词，其中 {truncated} 家词表不完整；'
               '表中空白只表示没有看到该词，不能说明企业不做这项业务。'),
        interpretation=(
            '每一格只说明同一家企业既有这个登记行业、又在词表里出现该词，不代表成交、销量或收入。'
            '词表来自企业标签和产品标签，同一个词只能提示业务相近。'
        ),
        display='matrix',
    ) | {'spotlight': True, 'brief': brief,
         'row_label': '登记二级行业', 'column_label': '业务词'}


def _heterogeneity_panel(ctx, keyword_ids, terms, industries, sources):
    keyword_sources = _keyword_sources(ctx)
    if not keyword_sources:
        return None
    by_industry = defaultdict(list)
    for term, members in terms.items():
        if _term_length(term) < 4 or _generic_term(term, set(industries.values())):
            continue
        counts = Counter(industries[sid] for sid in members if industries.get(sid))
        for industry, count in counts.items():
            if count >= 2:
                by_industry[industry].append((term, count))

    choices = []
    for industry, items in by_industry.items():
        base = {sid for sid in keyword_ids if industries.get(sid) == industry}
        if len(base) < 3 or len(items) < 2:
            continue
        maximum = max(count for _, count in items)
        distinct = len({term for term, _ in items})
        choices.append((distinct * (1 - maximum / max(1, len(base))), len(base), distinct, industry))
    if not choices:
        return None
    _, base_size, _, industry = max(choices)
    base = {sid for sid in keyword_ids if industries.get(sid) == industry}
    items = sorted(by_industry[industry], key=lambda pair: (-pair[1], pair[0]))[:6]
    rows = []
    for term, count in items:
        members = {sid for sid in base if term in
                   {str(word) for word in (_pget(_profiles(ctx).get(sid, {}), 'keywords') or [])}}
        rows.append(_row(ctx, term, members, scope=base,
                         note=f'{len(base)} 家企业有业务词，其中 {count} 家出现该词。'))
    if len(rows) < 2:
        return None
    repeated = len({term for term, _ in by_industry[industry]})
    finding = (f'{industry}有 {base_size} 家企业至少有一个业务词；'
               f'{repeated} 个词至少在两家企业出现，其中'
               f'{"、".join(f"{word} {count} 家" for word, count in items[:4])}。')
    truncated = sum(1 for sid in base
                    if _pget(_profiles(ctx).get(sid, {}), 'keywords_truncated'))
    limit = (f'该行业有 {truncated} 家词表不完整，没出现的词不能当作没有。其他行业没有展开。'
             if truncated else
             '该行业词表完整，没出现的词仍不能当作没有。其他行业没有展开。')
    return panel(
        'biz-industry-heterogeneity',
        f'{industry}内部的业务词',
        finding,
        rows=rows,
        sources=sources + keyword_sources,
        period=f'资料快照（资料截至 {ctx.as_of}）',
        limit=limit,
        interpretation=(
            '业务词来自企业标签和产品标签，可能混有产品、服务和经营方式；'
            '词频只反映标签写法，不代表收入结构或需求强弱。'
        ),
        display='bar',
    ) | {'spotlight': True}


def _role_panel(ctx):
    profiles = _profiles(ctx)
    roles = {}
    for sid, profile in profiles.items():
        text = _pget(profile, 'enterprise_classification') or ''
        if isinstance(text, (list, tuple, set)):
            parts = {str(part).strip() for part in text if str(part).strip()}
        else:
            parts = {part.strip() for part in str(text).replace('，', '、').split('、')
                     if part.strip()}
        if parts:
            roles[sid] = parts
    if not roles:
        return None
    counts = Counter(role for parts in roles.values() for role in parts)
    known = set(roles)
    scope = _scope(ctx, TAGS) or _ids(ctx)
    rows = []
    for role, _ in _top_counts(counts, len(counts)):
        members = {sid for sid, parts in roles.items() if role in parts}
        rows.append(_row(ctx, role, members, known=known, scope=scope,
                         note=f'带“{role}”标签的 {len(members)} 家；角色可多选，行间有重叠。'))
    multi = {sid for sid, parts in roles.items() if len(parts) > 1}
    if multi:
        rows.append(_row(ctx, '同时具备多个来源角色', multi, known=known, scope=scope,
                         note=f'{len(multi)} 家同时带多个角色；各行可重叠，不能相加成客户数。'))
    missing = len(_ids(ctx)) - len(known)
    finding = (f'{len(known)} 家企业有角色标签：{_join_counts(counts)}'
               + (f'，其中 {len(multi)} 家同时带多个标签' if multi else '')
               + '。')
    return panel(
        'biz-source-roles',
        '企业标签里的生产型与销售型',
        finding,
        rows=rows,
        sources=[(TAGS, 'enterpriseClassification')],
        period=f'资料快照（资料截至 {ctx.as_of}）',
        limit=f'其余 {missing} 家没有角色标签，不能算作没有生产或销售身份；'
              '各行可重叠，不能相加成企业数。',
        interpretation=(
            '“生产型/销售型”是企业的多标签分类，说明不了它是不是你的经销商或终端客户。'
            '要判断交易关系，需要你的客户标签、合同或授权记录。'
        ),
        display='bar',
    )


def _project_panel(ctx):
    records = _rows(ctx, PROJECT, 'resultList.role')
    if not records:
        return None
    scope = _scope(ctx, PROJECT)
    values = defaultdict(set)
    announcements = set()
    for sid, items in records.items():
        for record in items:
            if record.get('status') != 'observed':
                continue
            for role in _labels(record.get('raw_value')):
                values[role].add(sid)
            key = record.get('resultList.biddingId') or record.get('biddingId') or record.get('source_record_id')
            announcements.add((sid, key))
    if not values:
        return None
    known = {sid for members in values.values() for sid in members}
    rows = []
    for role, members in sorted(values.items(), key=lambda pair: (-len(pair[1]), pair[0])):
        rows.append(_row(ctx, role, members, known=known, scope=scope or known,
                         note=f'公告里标为“{role}”的企业 {len(members)} 家。'))
    role_counts = Counter({role: len(members) for role, members in values.items()})
    finding = (f'招投标只查了 {len(scope)} 家，共有 {len(announcements)} 条公告记录：'
               f'{_join_counts(role_counts)}。公告里的角色不代表成交或回款。')
    sources = [(PROJECT, 'resultList.role')]
    if _has_field(ctx, PROJECT, 'resultList.biddingId'):
        sources.append((PROJECT, 'resultList.biddingId'))
    return panel(
        'biz-project-signals',
        '招投标公告中的企业角色',
        finding,
        rows=rows,
        sources=sources,
        period=f'已收录公告（资料截至 {ctx.as_of}）',
        limit=f'只有 {len(scope)} 家查过招投标，其余 {len(_ids(ctx)) - len(scope)} 家没有查，'
              '不能当作没有公开项目。',
        interpretation=(
            '招标、候选、中标是企业在公告中的角色；同一企业同一公告只计一次。'
            '公告不等于成交，中标也不等于回款。'
        ),
        display='bar',
    )


# ---------------------------------------------------------------------------
# chapter 3: scale, age, people and organisation


def _size_values(ctx):
    values = {}
    for sid, profile in _profiles(ctx).items():
        size = str(_pget(profile, 'size') or '').strip()
        if size in SIZE_ORDER:
            values[sid] = size
    return values


def _age_values(ctx):
    values = {}
    for sid, profile in _profiles(ctx).items():
        value = _pget(profile, 'age_years')
        if _numeric(value) and float(value) >= 0:
            values[sid] = float(value)
            continue
        found = _pget(profile, 'found_time')
        if not found:
            year = _pget(profile, 'found_year')
            if _numeric(year) and str(ctx.as_of)[:4].isdigit():
                values[sid] = max(0.0, float(str(ctx.as_of)[:4]) - float(year))
            continue
        try:
            start = date.fromisoformat(str(found)[:10])
            end = date.fromisoformat(str(ctx.as_of)[:10])
        except ValueError:
            continue
        values[sid] = max(0.0, (end - start).days / 365.25)
    return values


def _social_values(ctx):
    by_year = defaultdict(dict)
    year_field = {}
    for sid, records in _rows(ctx, SOCIAL, 'year').items():
        for record in records:
            if record.get('status') in ('observed', 'zero'):
                value = str(record.get('raw_value') or '').strip()
                if value:
                    year_field[sid] = value[:4]
    for sid, records in _rows(ctx, SOCIAL, 'oldAgeInsuranceNum').items():
        for record in records:
            if record.get('status') not in ('observed', 'zero'):
                continue
            raw = _number(record.get('raw_value'))
            if raw is None:
                continue
            time = record.get('business_time') or {}
            year = ''
            if isinstance(time, dict):
                year = str(time.get('value') or '')[:4]
            year = year or year_field.get(sid, '')
            if year:
                by_year[year][sid] = raw
            else:
                by_year['年度未标'][sid] = raw
    return by_year


def _organization_panels(ctx):
    panels = []
    sizes = _size_values(ctx)
    investment = _total_map(ctx, INVESTMENT)
    branch = _total_map(ctx, BRANCH)
    inv_scope, branch_scope = _scope(ctx, INVESTMENT), _scope(ctx, BRANCH)
    joint = set()

    if investment or branch:
        inv_positive = {sid for sid, value in investment.items() if value > 0}
        branch_positive = {sid for sid, value in branch.items() if value > 0}
        joint = inv_positive & branch_positive
        joint_known = set(investment) & set(branch)
        joint_scope = inv_scope & branch_scope
        inv_known = (set(investment)
                     if inv_scope <= set(investment) or any(value == 0 for value in investment.values())
                     else None)
        branch_known = (set(branch)
                        if branch_scope <= set(branch) or any(value == 0 for value in branch.values())
                        else None)
        joint_zero = any(value == 0 for sid, value in investment.items() if sid in joint_known)
        joint_zero = joint_zero or any(value == 0 for sid, value in branch.items() if sid in joint_known)
        joint_known_arg = (joint_known
                           if joint_scope <= joint_known or joint_zero else None)
        rows = []
        if investment:
            rows.append(_row(
                ctx, '对外投资有记录', inv_positive, known=inv_known, scope=inv_scope,
                note=f'{len(investment)} 家返回投资数量，其中 {len(inv_positive)} 家大于 0；'
                     f'{len(inv_scope - set(investment))} 家没有返回数量，未记为零。'))
        if branch:
            rows.append(_row(
                ctx, '分支有记录', branch_positive, known=branch_known, scope=branch_scope,
                note=f'{len(branch)} 家返回分支数量，其中 {len(branch_positive)} 家大于 0；'
                     f'{len(branch_scope - set(branch))} 家没有返回数量，未记为零。'))
        if joint:
            rows.append(_row(
                ctx, '两项均有记录', joint, known=joint_known_arg, scope=joint_scope,
                note=f'两项都有可用数量、且都大于 0 的 {len(joint)} 家；'
                     f'两项都有可用数量的共 {len(joint_known)} 家。'
                     '没有数量的企业不参与交集，不能当作没有。'))
        if rows:
            parts = []
            if investment:
                parts.append(f'{len(inv_positive)} 家查到对外投资')
            if branch:
                parts.append(f'{len(branch_positive)} 家查到分支机构')
            if joint:
                parts.append(f'{len(joint)} 家两项都有')
            missing_bits = []
            if investment:
                missing_bits.append(f'{len(inv_scope - set(investment))} 家没有返回投资数量')
            if branch:
                missing_bits.append(f'{len(branch_scope - set(branch))} 家没有返回分支数量')
            sources = []
            if investment:
                sources.append((INVESTMENT, 'total'))
            if branch:
                sources.append((BRANCH, 'total'))
            finding = f'{len(_ids(ctx))} 家企业中，' + '，'.join(parts) + '。'
            if missing_bits:
                finding += '另有 ' + '、'.join(missing_bits) + '，不能当作没有。'
            brief = (f'至少 {len(joint)} 家同时有分支和对外投资记录。'
                     if joint else '，'.join(parts) + '。')
            panels.append(panel(
                'org-network',
                '对外投资与分支机构记录',
                finding,
                rows=rows,
                sources=sources,
                period=f'累计资料快照（资料截至 {ctx.as_of}）',
                limit=('这些是累计记录，不是观察期内的新增数量。'
                       + ('同一家企业可能出现在不止一项，家数不能相加。' if len(parts) > 1 else '')),
                display='bar',
            ) | {'brief': brief})

    if joint and sizes:
        joint_sizes = {sid: size for sid, size in sizes.items() if sid in joint}
        if joint_sizes:
            counts = Counter(joint_sizes.values())
            rows = []
            for size in SIZE_ORDER:
                members = {sid for sid, value in joint_sizes.items() if value == size}
                if members:
                    rows.append(_row(
                        ctx, f'两项均有记录：{size}', members, known=set(joint_sizes),
                        scope=joint, note=f'两项均有记录、规模为{size}；'
                                         f'该组 {len(joint)} 家中 {len(joint_sizes)} 家有明确规模档。'))
            missing = joint - set(joint_sizes)
            if missing:
                rows.append(_row(ctx, '两项均有记录：规模未返回', missing, known=joint,
                                 scope=joint, note=f'这 {len(missing)} 家没有规模档，未归入任何一档。'))
            size_bits = '、'.join(f'{size} {count} 家' for size, count in _top_counts(counts, len(counts)))
            finding = (f'两项都有记录的 {len(joint)} 家中，{len(joint_sizes)} 家有明确规模档：'
                       f'{size_bits}。')
            if missing:
                finding += f'其余 {len(missing)} 家没有规模档。'
            largest_size, largest_count = _top_counts(counts, 1)[0]
            brief = (f'有规模档的 {len(joint_sizes)} 家中，'
                     f'{largest_count} 家为{largest_size}。')
            interpretation = (f'这里只描述这 {len(joint)} 家的规模分布，'
                              '不说明规模和投资、分支之间有因果关系。')
            if missing:
                interpretation += f'{len(missing)} 家没有规模档，未归入任何一档。'
            panels.append(panel(
                'org-network-size',
                '同时有投资和分支的企业规模',
                finding,
                rows=rows,
                sources=[(INVESTMENT, 'total'), (BRANCH, 'total'), (SIZE, 'enterpriseSize')],
                period=f'资料快照（资料截至 {ctx.as_of}）',
                limit='规模档来自企业指标；人数区间和注册资本不补档。',
                interpretation=interpretation,
                display='table',
            ) | {'brief': brief})

    if sizes:
        counts = Counter(sizes.values())
        known = set(sizes)
        rows = []
        for size in SIZE_ORDER:
            members = {sid for sid, value in sizes.items() if value == size}
            if members:
                rows.append(_row(ctx, size, members, known=known, scope=_ids(ctx),
                                 note=f'{len(known)} 家企业有规模档，其中 {len(members)} 家为{size}。'))
        missing = len(_ids(ctx)) - len(known)
        size_bits = '、'.join(f'{size} {count} 家' for size, count in _top_counts(counts, len(counts)))
        finding = f'{len(known)} 家企业有明确规模档：{size_bits}。'
        if missing:
            finding += f'其余 {missing} 家没有规模档。'
        panels.append(panel(
            'org-size',
            '企业规模档位分布',
            finding,
            rows=rows,
            sources=[(SIZE, 'enterpriseSize')],
            period=f'当前快照（无统计年份，资料截至 {ctx.as_of}）',
            limit=(f'其余 {missing} 家没有规模档，不用工商辅助文字或人数区间补。'
                   if missing else
                   '所有企业都有规模档；不用工商辅助文字或人数区间补。'),
            interpretation=(
                '大中小微是来源给出的企业档位，不代表员工总数、营收或授信额度。'
                '它与人数区间、社保人数是不同口径，不能合并。'
            ),
            display='bar',
        ))

    ages = _age_values(ctx)
    if ages:
        bands = ((0, 3, '0–3年'), (4, 6, '4–6年'), (7, 10, '7–10年'),
                 (11, 15, '11–15年'), (16, 20, '16–20年'), (21, None, '21年以上'))
        known = set(ages)
        rows = []
        for low, high, label in bands:
            members = {sid for sid, value in ages.items()
                       if value >= low and (high is None or value <= high)}
            if members:
                rows.append(_row(ctx, label, members, known=known, scope=_ids(ctx),
                                 note=f'{len(known)} 家有成立时间，其中 {len(members)} 家落在这一区间。'))
        median = statistics.median(ages.values())
        short = sum(1 for value in ages.values() if value <= 5)
        long = sum(1 for value in ages.values() if value >= 20)
        missing = len(_ids(ctx)) - len(known)
        panels.append(panel(
            'org-age',
            '企业成立年限分布',
            f'以资料日计算，{len(known)} 家企业的成立年限中位数约 {median:.1f} 年；'
            f'{short} 家成立不超过 5 年，{long} 家已满 20 年。',
            rows=rows,
            sources=[(FACE, 'foundTime')],
            period=f'成立日期至 {ctx.as_of}',
            limit=(f'{missing} 家没有成立时间，未计入；年限只按登记日期计算，不代表成长阶段。'
                   if missing else
                   f'{len(known)} 家都有成立时间；年限只按登记日期计算，不代表成长阶段。'),
            interpretation=(
                '成立年限只说明企业从登记到现在有多久，不代表增长快慢、'
                '与你合作的长短或采购成熟度。'
            ),
            display='bar',
        ))

    people = _people_panel(ctx)
    if people:
        panels.append(people)

    return panels


def _people_panel(ctx):
    rows = []
    sources = []
    bits = []
    headcount = {sid for sid, profile in _profiles(ctx).items()
                 if str(_pget(profile, 'headcount_band') or '').strip()}
    if headcount:
        rows.append(_row(
            ctx, '工商照面人数区间文字', headcount, known=headcount, scope=_ids(ctx),
            note=f'{len(headcount)} 家有人数区间原文；区间彼此重叠，不能相加成员工总数。'))
        sources.append((FACE, 'calEnterpriseScale'))
        bits.append(f'{len(headcount)} 家工商照面写了人数区间')
    if _has_field(ctx, WORKFORCE, 'enterpriseScale'):
        values = {}
        for sid, records in _rows(ctx, WORKFORCE, 'enterpriseScale').items():
            labels = {str(record.get('raw_value')).strip() for record in records
                      if record.get('status') == 'observed' and record.get('raw_value')}
            if len(labels) == 1:
                values[sid] = labels.pop()
        if values:
            rows.append(_row(ctx, '经营规模人数区间', set(values), known=set(values),
                             scope=_scope(ctx, WORKFORCE),
                             note=f'{len(values)} 家有经营规模区间；保留原区间，不取中点、不汇总。'))
            sources.append((WORKFORCE, 'enterpriseScale'))
            bits.append(f'{len(values)} 家有经营规模区间')
    if _has_field(ctx, ANNUAL, 'annualReportList.arEmployeesNum'):
        by_year = defaultdict(dict)
        for sid, records in _rows(ctx, ANNUAL, 'annualReportList.arEmployeesNum').items():
            for record in records:
                if record.get('status') not in ('observed', 'zero'):
                    continue
                raw = _number(record.get('raw_value'))
                if raw is None:
                    continue
                time = record.get('business_time') or {}
                year = str(time.get('value') or '')[:4] if isinstance(time, dict) else ''
                by_year[year or '年度未标'][sid] = raw
        for year, values in sorted(by_year.items()):
            rows.append(_row(ctx, f'年报从业人数（{year}）', set(values), known=set(values),
                             scope=_scope(ctx, ANNUAL),
                             note=f'{len(values)} 家有 {year} 年报从业人数；没有披露的不算零。'))
            bits.append(f'{len(values)} 家有 {year} 年报从业人数')
        if by_year:
            sources.append((ANNUAL, 'annualReportList.arEmployeesNum'))
    social = _social_values(ctx)
    if social:
        for year, values in sorted(social.items()):
            known = set(values)
            zero = {sid for sid, value in values.items() if value == 0}
            rows.append(_row(ctx, f'社保养老保险人数（{year}）', known, known=known,
                             scope=_scope(ctx, SOCIAL),
                             note=f'{len(known)} 家有 {year} 年养老保险人数，其中 {len(zero)} 家为 0；'
                                  '这是单险种参保人数，不是员工总数。'))
            bits.append(f'{len(known)} 家有 {year} 年养老保险人数'
                        + (f'（其中 {len(zero)} 家为 0）' if zero else ''))
            if zero:
                rows.append(_row(ctx, f'社保养老保险人数为 0（{year}）', zero, known=known,
                                 scope=_scope(ctx, SOCIAL),
                                 note=f'这 {len(zero)} 家明确为 0；没有返回的企业不能补成 0。'))
        sources.append((SOCIAL, 'oldAgeInsuranceNum'))
        if _has_field(ctx, SOCIAL, 'year'):
            sources.append((SOCIAL, 'year'))
    if not rows:
        return None
    return panel(
        'org-people',
        '几种人数口径的覆盖情况',
        '；'.join(bits[:4])
        + '。这些数字的年度和统计范围不同，不能相加成员工总数。',
        rows=rows,
        sources=sources,
        period=f'各来源按各自快照/年度（资料截至 {ctx.as_of}）',
        limit='社保和年报只覆盖查过的企业；没查或没披露的不算在总数里，也不算零。',
        interpretation=(
            '工商辅助人数、经营规模区间、年报从业人数和养老保险人数是四套口径。'
            '这里只说明各有多少家，不合并、不取中点，也不推算员工总数。'
        ),
        display='table',
    )


# ---------------------------------------------------------------------------
# chapter 4: registration, observed locations and cross-city pairs


def _city_of(raw):
    if isinstance(raw, dict):
        value = raw.get('city')
        return str(value).strip() if value else ''
    if isinstance(raw, str):
        return raw.strip()
    return ''


def _city_map(ctx, pid, field):
    values = {}
    for sid, records in _rows(ctx, pid, field).items():
        cities = {_city_of(record.get('raw_value')) for record in records
                  if record.get('status') == 'observed'}
        cities.discard('')
        if len(cities) == 1:
            values[sid] = cities.pop()
    return values


def _city_sets(ctx, pid, field):
    values = defaultdict(set)
    records = 0
    missing = 0
    for sid, items in _rows(ctx, pid, field).items():
        for record in items:
            if record.get('status') != 'observed':
                continue
            records += 1
            city = _city_of(record.get('raw_value'))
            if city:
                values[sid].add(city)
            else:
                missing += 1
    return dict(values), records, missing


def _office_cities(ctx):
    for pid, field in ((OFFICE_STATS, 'officeCityStats.city'),
                       (OFFICE_STATS, 'officeCityStats')):
        if not _has_field(ctx, pid, field):
            continue
        values = defaultdict(set)
        for sid, records in _rows(ctx, pid, field).items():
            for record in records:
                if record.get('status') != 'observed':
                    continue
                raw = record.get('raw_value')
                if isinstance(raw, dict):
                    city = _city_of(raw)
                    if not city:
                        pieces = raw.get('officeCityStats')
                        if isinstance(pieces, list):
                            for piece in pieces:
                                city = _city_of(piece)
                                if city:
                                    values[sid].add(city)
                    elif city:
                        values[sid].add(city)
                else:
                    city = _city_of(raw)
                    if city:
                        values[sid].add(city)
        if values:
            return {sid: cities for sid, cities in values.items() if cities}, field
    return {}, ''


def _geography_panels(ctx):
    panels = []
    industries = _industries(ctx)
    industry_sources = _industry_sources(ctx)
    registration = _city_map(ctx, FACE, 'addressValue.city')

    if registration and industries and industry_sources:
        city_counts = Counter(registration.values())
        industry_counts = Counter(industries.values())
        top_cities = [city for city, _ in _top_counts(city_counts, 6)]
        top_industries = [industry for industry, _ in _top_counts(industry_counts, 6)]
        rows = []
        for city in top_cities:
            city_ids = {sid for sid, value in registration.items() if value == city}
            city_known = {sid for sid in city_ids if industries.get(sid)}
            for industry in top_industries:
                base = {sid for sid in city_ids if industries.get(sid) == industry}
                if not base:
                    continue
                rows.append(_row(ctx, city, base, scope=city_known,
                                 column=industry,
                                 note=f'{city}注册的 {len(city_known)} 家企业中，'
                                      f'{len(base)} 家登记为{industry}。'))
        if rows:
            top_city = top_cities[0]
            top_count = city_counts[top_city]
            top_cells = Counter({row['column']: row['H'] for row in rows if row['label'] == top_city})
            panels.append(panel(
                'geo-registration-sector',
                '注册城市与登记行业分布',
                f'{len(registration)} 家企业都有注册城市，其中 {top_count} 家注册在{top_city}。'
                f'表中列出{top_city}的 {len(top_cells)} 个二级行业，'
                f'最多的是{_join_counts(top_cells)}。',
                rows=rows,
                sources=industry_sources + [(FACE, 'addressValue.city')],
                period=f'登记信息快照（资料截至 {ctx.as_of}）',
                limit=f'表中只列企业最多的 {len(top_cities)} 个注册城市和 '
                      f'{len(top_industries)} 个二级行业；没有列出的城市或行业，不代表没有企业。',
                interpretation=(
                    '这里只是注册城市和登记行业，不说明企业实际在哪里办公、生产或销售。'
                    '企业数量也不代表市场需求，不能用来计算渗透率或份额。'
                ),
                display='matrix',
            ) | {'row_label': '注册城市', 'column_label': '登记二级行业'})

    branch_sets, branch_records, branch_missing = _city_sets(
        ctx, BRANCH, 'resultList.addressValue')
    project_sets, project_records, project_missing = _city_sets(
        ctx, PROJECT, 'resultList.projectRegion')
    office_sets, office_field = _office_cities(ctx)

    source_rows = []
    location_sources = []
    if registration:
        source_rows.append(_row(
            ctx, '注册地（工商照面）', set(registration), known=set(registration),
            scope=_ids(ctx),
            note=f'每家企业一个注册城市，共涉及 {len(set(registration.values()))} 个城市；'
                 '登记地址不一定是实际办公地。'))
        location_sources.append((FACE, 'addressValue.city'))
    if branch_sets:
        pairs = sum(len(cities) for cities in branch_sets.values())
        source_rows.append(_row(
            ctx, '分支地址（分支机构）', set(branch_sets),
            scope=_scope(ctx, BRANCH),
            note=f'{branch_records} 条分支地址记录，去重后 {pairs} 个企业-城市对，'
                 f'涉及 {len({city for cities in branch_sets.values() for city in cities})} 个城市；'
                 f'{branch_missing} 条没有城市。分页可能不全，未出现的企业不代表没有分支。'))
        location_sources.append((BRANCH, 'resultList.addressValue'))
    if project_sets:
        pairs = sum(len(cities) for cities in project_sets.values())
        source_rows.append(_row(
            ctx, '项目地区（招投标公告）', set(project_sets),
            scope=_scope(ctx, PROJECT),
            note=f'{project_records} 条项目地区记录，去重后 {pairs} 个企业-城市对，'
                 f'涉及 {len({city for cities in project_sets.values() for city in cities})} 个城市；'
                 f'{project_missing} 条没有城市。未出现的企业不代表没有项目。'))
        location_sources.append((PROJECT, 'resultList.projectRegion'))
    if office_sets:
        pairs = sum(len(cities) for cities in office_sets.values())
        source_rows.append(_row(
            ctx, '办公地址（办公地址统计）', set(office_sets),
            scope=_scope(ctx, OFFICE_STATS),
            note=f'去重后 {pairs} 个企业-城市对；办公地址来源混合，不都是独立核实的实际办公地。'))
        location_sources.append((OFFICE_STATS, office_field))
    if source_rows:
        segments = []
        if registration:
            segments.append(f'{len(registration)} 家有注册城市')
        if branch_sets:
            segments.append(f'{len(branch_sets)} 家有分支地址')
        if project_sets:
            segments.append(f'{len(project_sets)} 家有项目地区记录')
        if office_sets:
            segments.append(f'{len(office_sets)} 家有办公地址记录')
        panels.append(panel(
            'geo-location-source',
            '地点记录的来源与覆盖',
            '，'.join(segments) + '。这些记录的覆盖范围不同，不能相加成经营地点总数。',
            rows=source_rows,
            sources=location_sources,
            period=f'各产品快照（资料截至 {ctx.as_of}）',
            limit='分支、项目和办公地址各有自己的查询范围；没查、没有地址和空结果都不补成零。',
            interpretation=(
                '注册地来自工商登记，分支地址来自分支机构记录，项目地区只是公告里的项目地点，'
                '办公地址则混合了多个来源。同一企业在同城的多条地址只算一个企业-城市对，'
                '这些来源也不能互相替代。'
            ),
            display='table',
        ))

    cross = _cross_city_panel(ctx, registration, branch_sets, project_sets)
    if cross:
        panels.append(cross)
    pairs = _cross_city_matrix(ctx, registration, branch_sets, project_sets)
    if pairs:
        panels.append(pairs)

    return panels


def _cross_city_panel(ctx, registration, branch_sets, project_sets):
    if not registration:
        return None
    reg_known = set(registration)
    branch_known = {sid for sid in branch_sets if sid in registration}
    project_known = {sid for sid in project_sets if sid in registration}
    if not branch_known and not project_known:
        return None

    branch_cross = {sid for sid in branch_known
                    if any(city != registration[sid] for city in branch_sets[sid])}
    branch_same = branch_known - branch_cross
    project_cross = {sid for sid in project_known
                     if any(city != registration[sid] for city in project_sets[sid])}
    seen_known = branch_known | project_known
    seen_cross = branch_cross | project_cross
    only_registration = reg_known - seen_known

    rows = []
    if branch_known:
        rows.append(_row(
            ctx, '已收录分支地点见异地', branch_cross, scope=branch_known,
            note=f'{len(branch_known)} 家有分支地址，其中 {len(branch_cross)} 家至少有一个分支城市'
                 '与注册城市不同。记录可能分页不全，不能反推其余 '
                 f'{len(branch_same)} 家没有异地分支。'))
        rows.append(_row(
            ctx, '已收录分支地点仅见同城', branch_same, scope=branch_known,
            note=f'{len(branch_known)} 家中有 {len(branch_same)} 家的分支城市都在注册城市；'
                 '这只说明已见记录，不证明没有异地分支。'))
    if project_known:
        rows.append(_row(
            ctx, '已收录项目地区见异地', project_cross, scope=project_known,
            note=f'{len(project_known)} 家有项目地区记录，其中 {len(project_cross)} 家至少有一个'
                 '异地项目城市；项目地点不是常设机构。'))
    rows.append(_row(
        ctx, '分支或项目记录见异地', seen_cross, scope=seen_known,
        note=f'至少有一类地点记录的 {len(seen_known)} 家中，{len(seen_cross)} 家出现异地城市；'
             '同一企业同城多来源只算一次，这个家数是已见记录的下限。'))
    if not rows:
        return None
    parts = []
    if branch_known:
        parts.append(f'有分支地址记录的 {len(branch_known)} 家中，'
                     f'至少 {len(branch_cross)} 家在注册城市以外有分支')
    elif project_known:
        parts.append(f'有项目地区记录的 {len(project_known)} 家中，'
                     f'{len(project_cross)} 家至少有一个异地项目城市')
    if only_registration:
        parts.append(f'另有 {len(only_registration)} 家没有可比较的分支或项目城市记录')
    finding = '；'.join(parts) + '。'
    brief = (f'有分支地址记录的 {len(branch_known)} 家中，'
             f'至少 {len(branch_cross)} 家在注册城市以外有分支。'
             if branch_known else finding)
    sources = [(FACE, 'addressValue.city')]
    if branch_known:
        sources.append((BRANCH, 'resultList.addressValue'))
    if project_known:
        sources.append((PROJECT, 'resultList.projectRegion'))
    limit_bits = []
    if branch_known:
        limit_bits.append(f'分支记录可能分页不全，{len(branch_cross)} 家是已见记录的下限')
    if project_known:
        limit_bits.append(f'项目地区只覆盖查过招投标的 {len(project_known)} 家')
    limit = '；'.join(limit_bits) + '。没有城市记录的企业不进入比较。'
    return panel(
        'geo-cross-city',
        '注册城市与分支、项目记录中的城市',
        finding,
        rows=rows,
        sources=sources,
        period=f'登记与业务记录快照（资料截至 {ctx.as_of}）',
        limit=limit,
        interpretation=(
            '跨城判断只在同一企业的注册城市和分支或项目城市都有记录时成立，'
            '同城多条地址只算一次。分支记录不代表机构仍在经营，项目地点也不是常设机构，'
            '更不能用来推断收入归属或资金流。'
        ),
        display='table',
    ) | {'spotlight': True, 'brief': brief}


def _cross_city_matrix(ctx, registration, branch_sets, project_sets):
    if not registration:
        return None
    pairs = defaultdict(set)
    kinds = defaultdict(set)
    reg_counts = Counter()
    dest_counts = Counter()
    for sid, registered in registration.items():
        destinations = set()
        for source, sets in (('branch', branch_sets), ('project', project_sets)):
            for city in sets.get(sid, ()):
                if city and city != registered:
                    pairs[(registered, city)].add(sid)
                    kinds[(registered, city)].add(source)
                    destinations.add(city)
        if destinations:
            reg_counts[registered] += 1
            dest_counts.update(destinations)
    if not pairs:
        return None

    top_regs = [city for city, _ in _top_counts(reg_counts, 4)]
    top_dests = [city for city, _ in _top_counts(dest_counts, 6)]
    location_known = set(branch_sets) | set(project_sets)
    rows = []
    for registered in top_regs:
        denominator = {sid for sid in registration
                       if registration[sid] == registered and sid in location_known}
        for city in top_dests:
            members = pairs.get((registered, city), set())
            if not members:
                continue
            note = (f'来源：' + ('、'.join('分支' if value == 'branch' else '项目'
                                          for value in sorted(kinds[(registered, city)])))
                    + f'；同一企业去重后 {len(members)} 家。')
            rows.append(_row(ctx, registered, members, scope=denominator,
                             column=city, note=note))
    if not rows:
        return None
    (top_reg, top_dest), members = min(pairs.items(), key=lambda item: (-len(item[1]), item[0]))
    pair_kinds = kinds[(top_reg, top_dest)]
    kind_word = ('分支记录' if pair_kinds == {'branch'} else
                 '项目记录' if pair_kinds == {'project'} else '分支或项目记录')
    finding = (f'{top_reg}注册、在{top_dest}有{kind_word}的企业有 {len(members)} 家。'
               f'表中保留 {len({row["label"] for row in rows})} 个注册城市和 '
               f'{len({row["column"] for row in rows})} 个异地城市。')
    sources = [(FACE, 'addressValue.city')]
    if branch_sets:
        sources.append((BRANCH, 'resultList.addressValue'))
    if project_sets:
        sources.append((PROJECT, 'resultList.projectRegion'))
    return panel(
        'geo-cross-city-pairs',
        '注册城市与异地城市：同一企业的跨城记录',
        finding,
        rows=rows,
        sources=sources,
        period=f'登记与业务记录快照（资料截至 {ctx.as_of}）',
        limit='表中只列跨城企业最多的注册城市和异地城市，没有列出的组合不代表为零。'
              '每格是已见记录的企业数下限；同一企业可以出现在多个城市格，'
              '各格不能相加成客户数；分支和项目合并时只按企业计。',
        interpretation=(
            '每一格都要求同一企业的注册城市和分支或项目城市同时有记录；'
            '同城多条地址按企业去重。项目地点可能只是投标或施工所在地，'
            '格内家数也不代表市场份额或交易额。'
        ),
        display='matrix',
    ) | {'row_label': '注册城市', 'column_label': '分支所在地或项目地（异地）'}
