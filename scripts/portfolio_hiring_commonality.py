"""Compare job functions in the same set of archived, dated announcements."""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from fractions import Fraction
from itertools import combinations
from statistics import median

from portfolio_facts import panel
from portfolio_operations import HIRING

_TITLE = 'resultList.recruitingName'
_DATE = 'resultList.recruitingPublishedTime'
SOURCES = ((HIRING, _TITLE), (HIRING, _DATE))
_PREFIX = re.compile(r'^.{2,32}?招聘[:：\s]*')
_ROLES = {
    '财务': re.compile(r'财务|会计|出纳|税务'),
    '采购物流': re.compile(r'采购|供应链|物流|关务|报关|货代|仓储'),
    '销售': re.compile(r'销售|商务拓展|招商主管|客户经理|业务员'),
    '生产与质检': re.compile(r'机械|工艺|质检|质量|生产|车间|设备维修'),
    '研发': re.compile(r'研发|算法|嵌入式|(?:软件|固件|硬件|系统|工艺|结构)开发|软件工程师|测试工程师|Java开发|前端开发|后端开发', re.I),
}


def unique_text_records(ctx, product, field):
    """One unambiguous value per (subject, source record), never zip pages."""
    records = defaultdict(dict)
    for sid, rows in ctx.field(product, field).items():
        for row in rows:
            key, value = row.get('source_record_id'), row.get('raw_value')
            if key and row.get('status') == 'observed' and isinstance(value, str) and value.strip():
                records[sid, key].setdefault(value.strip(), row.get('evidence_id'))
    return {key: next(iter(values.items())) for key, values in records.items() if len(values) == 1}


def observation_window(ctx):
    return ctx.report['core_analysis'].get('confirmed_scope', {}).get('period') or {}


def event_day(value, period):
    start, end = period.get('start_month'), period.get('end_month')
    if not start or not end or not value:
        return ''
    try:
        day = date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        return ''
    cutoff = period.get('observation_cutoff')
    return day if start <= day[:7] <= end and (not cutoff or day <= cutoff) else ''


def dated_postings(ctx):
    period = observation_window(ctx)
    dates = unique_text_records(ctx, HIRING, _DATE)
    postings = defaultdict(list)
    for key, (title, ev_title) in unique_text_records(ctx, HIRING, _TITLE).items():
        raw_date, ev_date = dates.get(key, ('', None))
        if day := event_day(raw_date, period):
            sid, record_id = key
            postings[sid].append((day, record_id, title, ev_title, ev_date))
    return postings


def clean_job_title(title):
    return _PREFIX.sub('', title, count=1)


def _same_year(left, right):
    right = sorted(right)
    for first in sorted(left):
        for second in right:
            if (first[1] != second[1] and first[0][:4] == second[0][:4]
                    and first[2] != second[2]):
                return first, second
    return None


def _match_roles(postings):
    roles = {role: defaultdict(list) for role in _ROLES}
    for sid, posts in postings.items():
        for post in posts:
            title = clean_job_title(post[2])
            for role, pattern in _ROLES.items():
                if pattern.search(title):
                    roles[role][sid].append(post)
    return roles


def _pairs(roles, population):
    for left, right in combinations(roles, 2):
        a, b = set(roles[left]), set(roles[right])
        joint = a & b
        if not a or not b or len(a) == population or len(b) == population:
            continue
        yield left, right, a, b, joint, Fraction(len(a) * len(b), population)


def _count_text(number):
    return str(number.numerator) if number.denominator == 1 else f'约 {float(number):.1f}'


def _by_posting_volume(posts, left, right):
    """Compare within a pre-set split to account for the number of saved titles."""
    cut = int(median(map(len, posts.values())))
    short = {sid for sid, records in posts.items() if len(records) <= cut}
    long = posts.keys() - short
    if min(len(short), len(long)) < 5:
        return None
    expected = sum(Fraction(len(left & group) * len(right & group), len(group))
                   for group in (short, long))
    return cut, expected


def hiring_commonality(ctx):
    """One exploratory pair; all claims are conditional on the saved texts."""
    posts = dated_postings(ctx)
    known = set(posts)
    if len(known) < 10:
        return [], None
    roles = _match_roles(posts)
    candidates = list(_pairs(roles, len(known)))
    ranked = []
    for left, right, a, b, joint, expected in candidates:
        if min(len(a), len(b)) < 5 or len(joint) - expected < 2:
            continue
        proofs = {sid: pair for sid in joint
                  if (pair := _same_year(roles[left][sid], roles[right][sid]))}
        if len(proofs) >= 5:
            ranked.append((left, right, a, b, joint, expected, proofs))
    if not ranked:
        return [], None
    left, right, a, b, joint, expected, proofs = max(
        ranked, key=lambda item: (len(item[6]), len(item[4]) - item[5])
    )
    years = sorted({first[0][:4] for first, _ in proofs.values()})
    sectors = {ctx.profiles[sid].get('industry_l2') for sid in proofs} - {'', None}
    rows = []
    for y, group in ((f'有{right}岗', b), (f'未见{right}岗', known - b)):
        for x, hit in ((f'有{left}岗', a), (f'未见{left}岗', known - a)):
            rows.append(ctx.row(y, group & hit, known=group, scope=known, column=x,
                                note='只表示保留的岗位标题中出现或未出现，不指企业设不设该职能。'))
    period = sorted(post[0] for records in posts.values() for post in records)
    text = (f'在 {len(known)} 家有可核对招聘公告的企业中，{len(b)} 家的公告有{right}岗位，'
            f'其中 {len(joint)} 家也有{left}岗位；其余 {len(known - b)} 家中，'
            f'{len(a - b)} 家有{left}岗位。若两类岗位独立出现，'
            f'按这批企业中两类岗位各自出现的家数计算，预期交集为 {_count_text(expected)} 家。')
    check = (f'回查标题和发布日期，{len(proofs)} 家在同一年分别发布了这两类岗位。'
             + (f'这些企业横跨 {len(sectors)} 个登记行业。' if len(sectors) > 1 else ''))
    by_volume = _by_posting_volume(posts, a, b)
    if by_volume:
        cut, split_expected = by_volume
        check += (f'以每家保存 {cut} 条公告为界分成两组，预期交集加总为 '
                  f'{_count_text(split_expected)} 家，实际是 {len(joint)} 家。')
    alternatives = [item for item in candidates if item[0] == left and item[1] != right]
    if alternatives:
        p, q, _, _, observed, baseline = max(alternatives, key=lambda item: len(item[3]))
        check += (f'作参照，{p}与{q}同见于 {len(observed)} 家的公告，'
                  f'按两类岗位独立出现计算为 {_count_text(baseline)} 家。')
    matrix = panel('common-hiring', f'{left}与{right}岗位在公告中的交集', text,
                   rows=rows, sources=SOURCES, period=f'{period[0]} 至 {period[-1]} 的已保存公告',
                   interpretation=check,
                   limit=(f'只比较 {len(known)} 家、{len(period)} 条已保存且日期可对齐的公告。'
                          '未收录不等于没有。岗位由标题归类，先比较多组岗位再挑出值得复核的一组；'
                          '这些数字描述已保存的公告，不代表全部客户。'),
                   display='matrix')
    matrix.update(row_label=f'{right}岗位记录', column_label=f'{left}岗位记录', spotlight=True)
    by_subject = {}
    case_rows = []
    for sid, (one, two) in sorted(proofs.items()):
        by_subject[sid] = list(dict.fromkeys(eid for post in (one, two) for eid in post[3:] if eid))
        values = f'{one[0]}：{one[2]}；{two[0]}：{two[2]}'
        case_rows.append(ctx.row(ctx.profiles[sid]['enterprise_name'] or sid, (sid,),
                                 known=(sid,), scope=(sid,), note=values))
    proof = panel('common-hiring-proof', '同年两类岗位的逐企记录', check, rows=case_rows,
                  sources=SOURCES, period='、'.join(years),
                  limit='岗位标题按来源原文保留；按两条不同来源记录与同年日期核对。')
    group = dict(key='hiring-role-pair',
                 title=f'同年发布{left}与{right}岗位', ids=set(proofs), sources=SOURCES,
                 rule='同一企业同一年，两条不同公告分别在岗位标题中明确出现所列职能。',
                 note=matrix['limit'], member_evidence=by_subject)
    return [matrix, proof], group
