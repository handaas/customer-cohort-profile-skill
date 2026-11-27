"""Compare observed business features; absence of a match is not a business fact."""
from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations

from portfolio_business_profiles import SOURCES, resolve_businesses
from portfolio_business_terms import direction_of
from portfolio_facts import panel

_CROSS = '跨登记行业'
_SAME = '同登记行业'
_UNKNOWN = '行业资料不全'
_RELATIONS = (_SAME, _CROSS, _UNKNOWN)
_NONE = '仅登记或标签'
_ONE = '一方有非登记线索'
_BOTH = '双方分别有非登记线索'
_SAME_PROOF = '同一项在双方都有非登记线索'
_STRENGTH = {name: i for i, name in enumerate((_NONE, _ONE, _BOTH, _SAME_PROOF))}


def _count_pairs(n):
    return n * (n - 1) // 2


def _level(left, right, shared):
    a, b = left & shared, right & shared
    if a & b:
        return _SAME_PROOF
    return _BOTH if a and b else _ONE if a or b else _NONE


def _relation(left, right):
    return (_SAME if left == right else _CROSS) if left and right else _UNKNOWN


def _pair_rank(pair):
    return (pair['overlap_count'] >= 2, pair['score'], pair['overlap_count'],
            _STRENGTH[pair['evidence_level']])


def _compare(ctx, profiles):
    features = {p['subject_id']: set(p['features']) for p in profiles if p['features']}
    supported = {p['subject_id']: set(p['corroborated_features']) for p in profiles}
    industry = {sid: ctx.profiles[sid].get('industry_l2') for sid in features}
    by_feature = defaultdict(list)
    for sid in sorted(features):
        for key in sorted(features[sid]):
            by_feature[key].append(sid)

    # Enumerate only pairs that share an observed feature. The other denominators
    # are calculated from group sizes, not emitted as millions of empty rows.
    overlapping = set()
    for group in by_feature.values():
        overlapping.update(combinations(group, 2))
    pairs = []
    for left, right in sorted(overlapping):
        a, b = features[left], features[right]
        shared = a & b
        size = len(a) + len(b) - len(shared)
        pairs.append(dict(pair_id=f'{left}|{right}', left_id=left, right_id=right,
                          score=100 * len(shared) / size, shared=sorted(shared),
                          left_only=sorted(a - b), right_only=sorted(b - a),
                          overlap_count=len(shared), union_count=size,
                          evidence_level=_level(supported[left], supported[right], shared),
                          relation=_relation(industry[left], industry[right])))
    pairs.sort(key=_pair_rank, reverse=True)
    peer_list = {p['subject_id']: p['neighbors'] for p in profiles}
    for pair in pairs:
        left, right = pair['left_id'], pair['right_id']
        for own, other in ((left, right), (right, left)):
            if len(peer_list[own]) < 3:
                peer_list[own].append({k: pair[k] for k in ('score', 'shared', 'evidence_level', 'pair_id')}
                                      | {'subject_id': other})

    sectors = Counter(s for s in industry.values() if s)
    comparable = _count_pairs(len(features))
    with_industry = _count_pairs(sum(sectors.values()))
    same = sum(_count_pairs(n) for n in sectors.values())
    totals = dict(zip(_RELATIONS, (same, with_industry - same, comparable - with_industry)))
    matches = Counter(x['relation'] for x in pairs)
    multiple = Counter(x['relation'] for x in pairs if x['overlap_count'] >= 2)
    counts = dict(profile_count=ctx.N, profiled_count=len(features),
                  activity_count=sum(bool(p['corroborated_features']) for p in profiles),
                  pair_total=_count_pairs(ctx.N), comparable_pairs=comparable,
                  matched_pairs=len(pairs), multi_match_pairs=sum(multiple.values()),
                  cross_industry_pairs=multiple[_CROSS],
                  multi_pairs_with_two_sided_evidence=sum(
                      x['overlap_count'] >= 2 and x['evidence_level'] in (_BOTH, _SAME_PROOF) for x in pairs),
                  by_industry=[dict(relation=k, comparable=totals[k], matched=matches[k], multiple=multiple[k])
                               for k in _RELATIONS])
    return pairs, counts, by_feature


def _coverage_panel(ctx, coverage, counts):
    def n(key):
        return len(coverage[key])

    usable = counts['profiled_count']
    activity = counts['activity_count']
    finding = (f'逐企核对 {ctx.N} 家，{usable} 家可定位至少一项具体产品、服务或经营环节。'
               f'其中 {activity} 家另有企业自述、与业务项相符的招聘或中标记录；'
               f'{usable - activity} 家仅有登记或标签线索。其余 {ctx.N - usable} 家资料不足，未纳入比较。')
    result = panel('business-source-coverage', '哪些资料能识别业务', finding,
                   sources=[s for s in SOURCES if ctx.field(*s)], period=ctx.as_of,
                   interpretation='逐企明细分开列入比较的特征、未采用的其他线索与出处。公司名称、行业代码、地区和规模不用于识别或打分。',
                   limit='工商是许可范围；企业标签可能由登记资料抽取，不当作第二份独立证据。招聘只佐证岗位工作，不等于已销售该产品。')
    result['proof_table'] = dict(title='业务资料及其用途', columns=['资料', '涉及企业', '使用方式'], rows=[
        ['工商经营范围', f'{n("registry")} 家', '提取具体业务词；不把登记许可当作主营。'],
        ['企业及产品标签', f'{n("tags")} 家', f'作辅助归类；{n("truncated_tags")} 家的截断标签不采用。'],
        ['企业简介与渠道列品', f'简介 {n("intro")} 家；列品 {n("catalog")} 家',
         (f'{n("identity_conflict")} 家的简介主语不符，连同同记录列品剔除。' if n('identity_conflict') else '')
         + '公司自述不是销售凭证。'],
        ['招聘标题和职责', f'标题 {n("postings")} 家；职责 {n("duties")} 家',
         '标题和日期按同一公告核对；正文只用职责段，不采任职要求。'],
        ['公示中标标的', f'{n("awards")} 家', '只用名字对应且明确标为中标的记录，不用招标或仅候选。'],
        ['专利统计', f'{n("patents")} 家', '有数量和类型，无技术主题；列入逐企备查，不评分。'],
        ['商标记录', f'{n("trademarks")} 家' if n('trademarks') else '未归档',
         '已核对商标类别或品牌列品；仅类别或数量时不单独计入相似度打分。' if n('trademarks') else '不推断品牌、商品类目或商标数量。'],
        *([['制造、外贸与网店商品',
            f'工厂 {n("factory")} 家；外贸 {n("trade")} 家；网店 {n("estore")} 家',
            '提取具体工艺、出口商品与电商商品，作为非登记经营实证。']]
          if (n('factory') or n('trade') or n('estore')) else []),
        *([['软著、标准、资质与专利明细',
            f'软著 {n("software")} 家；标准 {n("standard")} 家；资质 {n("cert")} 家；专利明细 {n("patent_detail")} 家',
            '提取具体软件系统、技术标准与专利主题。']]
          if (n('software') or n('standard') or n('cert') or n('patent_detail')) else []),
    ])
    return result


def _evidence_fields(profiles, sources, labels=None):
    return sorted({sources[eid] for p in profiles for item in p['evidence']
                   if item['included'] and (labels is None or item['feature'] in labels)
                   for eid in item['evidence_ids'] if eid in sources})


def _directions_panel(ctx, by_feature, profiles, sources):
    order = sorted(by_feature.items(), key=lambda item: (-len(item[1]), item[0]))
    min_count = max(4, round(0.02 * ctx.N))
    chosen = {}
    for label, ids in order:
        if len(ids) < min_count:
            break
        direction = direction_of(label)
        chosen.setdefault(direction, (label, ids))
    selected = list(chosen.values())[:6]
    if not selected:
        return None
    items = '、'.join(label for label, _ in selected[:3])
    result = panel('business-shared-directions', '反复出现的具体业务项',
                   f'{items}等业务项在多家企业的资料中重复出现。它们是产品、服务或流程，不是登记行业。',
                   sources=_evidence_fields(profiles, sources, {label for label, _ in selected}),
                   period=ctx.as_of,
                   rows=[ctx.row(label, ids) for label, ids in selected],
                   limit=f'只列出现至少 {min_count} 家的业务项；每个方向一项，最多六项。企业可在多项出现，未列入不代表没有该业务。',
                   display='table')
    result['proof_table'] = dict(
        title='反复出现的具体业务项',
        columns=['业务项', '出现家数', '说明'],
        rows=[[label, f'{len(ids)} 家', '按企业去重；企业可在多项出现。'] for label, ids in selected],
    )
    return result


def _comparison_panel(ctx, counts, sources):
    coverage = counts['comparable_pairs']
    matched = counts['matched_pairs']
    finding = (f'名单可组成 {counts["pair_total"]:,} 对，两边都有可用业务项的有 {coverage:,} 对。'
               f'{matched:,} 对至少重合一项，{counts["multi_match_pairs"]:,} 对重合两项或以上。')
    if counts['cross_industry_pairs']:
        finding += f'后者有 {counts["cross_industry_pairs"]} 对来自不同登记行业。'
    level = counts['multi_pairs_with_two_sided_evidence']
    statement = (f'多项重合中有 {level} 对，双方各自都有非登记资料支持至少一个重合项。'
                 if counts['multi_match_pairs'] else '')
    same, cross, _ = counts['by_industry']
    if same['comparable'] and cross['comparable']:
        a = 100 * same['multiple'] / same['comparable']
        b = 100 * cross['multiple'] / cross['comparable']
        statement += (f'按各自可比较的企业对计算，同业多项重合约占 {a:.1f}%，跨行业约占 {b:.1f}%。'
                      '两组的企业对数不同，不能只比件数。')
    result = panel('business-pair-comparison', '相似度不等于同一个行业', finding,
                   sources=sources, period=ctx.as_of,
                   interpretation=statement,
                   limit='相似度＝共同业务项数 ÷ 两家合计的不同业务项数。单项重合只当作线索；缺资料不打分，未见重合不等于企业互不相似。')
    result['proof_table'] = dict(title='同业与跨行业的两两对照（单位：对）',
                                 columns=['登记行业关系', '可比较', '有重合', '其中重合两项及以上', '未见重合'],
                                 rows=[[r['relation'], str(r['comparable']), str(r['matched']), str(r['multiple']),
                                        str(r['comparable'] - r['matched'])] for r in counts['by_industry'] if r['comparable']])
    if not coverage:
        result.pop('proof_table')
    return result


def _counterexample(ctx, profiles):
    by_industry = defaultdict(list)
    for p in profiles:
        sector = ctx.profiles[p['subject_id']].get('industry_l2')
        if sector and len(p['features']) >= 2:
            by_industry[sector].append(p)
    for candidates in sorted(by_industry.values(), key=len, reverse=True):
        ordered = sorted(candidates, key=lambda p: (-len(p['corroborated_features']), p['subject_id']))
        for a, b in combinations(ordered[:16], 2):
            if set(a['features']).isdisjoint(b['features']) and set(a['directions']).isdisjoint(b['directions']):
                return a, b
    return None


def _case_panel(ctx, profiles, pairs, sources):
    multi = [x for x in pairs if x['overlap_count'] >= 2]
    cross = max((x for x in multi if x['relation'] == _CROSS),
                key=lambda p: (p['overlap_count'], p['score'], _STRENGTH[p['evidence_level']]), default=None)
    best_other = next((p for p in multi if (cross is None or set(p['shared']).isdisjoint(cross['shared']))
                       and p['evidence_level'] in (_SAME_PROOF, _BOTH)), None)
    positive = [p for p in (cross, best_other) if p]
    if not positive and pairs:
        positive.append(pairs[0])
    counter = _counterexample(ctx, profiles)
    if not positive and not counter:
        return None

    def name(sid):
        return ctx.profiles[sid].get('enterprise_name') or sid

    table, rows = [], []
    for p in positive:
        left, right = p['left_id'], p['right_id']
        shared = '、'.join(p['shared'])
        difference = (f'甲另见{"、".join(p["left_only"])}。' if p['left_only'] else '')
        difference += (f'乙另见{"、".join(p["right_only"])}。' if p['right_only'] else '')
        table.append([f'甲 {name(left)}；乙 {name(right)}', f'{p["score"]:.1f}%',
                      f'共同项：{shared}。{difference}', f'{p["relation"]}；{p["evidence_level"]}'])
        row = ctx.row(f'{name(left)} / {name(right)}', (left, right), scope=(left, right),
                      note=shared)
        rows.append(row | {'value': p['score']})
    if counter:
        a, b = counter
        left, right = a['subject_id'], b['subject_id']
        difference = f'甲：{"、".join(a["features"])}。乙：{"、".join(b["features"])}。'
        sector = ctx.profiles[left]['industry_l2']
        table.append([f'甲 {name(left)}；乙 {name(right)}', '未见重合', difference, f'均登记为{sector}'])
        rows.append(ctx.row(f'{name(left)} / {name(right)}', (left, right), scope=(left, right),
                            note=difference) | {'value': 0})
    finding = ('并排列出实际业务重合与同业不重合的样例，避免按行业归类后就认作同一客群。' if counter else
               '按两家已有业务项，比对共同点和只在一边出现的记录。')
    compared_ids = {sid for row in rows for sid in row['subject_ids']}
    result = panel('business-pair-cases', '核对相似对与反例', finding,
                   rows=rows, sources=_evidence_fields(
                       (p for p in profiles if p['subject_id'] in compared_ids),
                       sources), period=ctx.as_of,
                   limit='高分只表示本轮可见的业务项重合，不等于产品完全相同、彼此合作或交易。逐企依据见配套明细。')
    result['proof_table'] = dict(title='企业业务对照', columns=['企业对', '相似度', '重合与差异', '资料说明'], rows=table)
    return result


def build_business_similarity(ctx):
    profiles, coverage = resolve_businesses(ctx)
    pairs, counts, by_feature = _compare(ctx, profiles)
    sources = {e['evidence_id']: (e['product_id'], e['source_field'])
               for e in ctx.report['core_analysis']['evidence']
               if e.get('evidence_id') and e.get('product_id') and e.get('source_field')}
    identification = [_coverage_panel(ctx, coverage, counts)]
    if direction := _directions_panel(ctx, by_feature, profiles, sources):
        identification.append(direction)
    comparison = [_comparison_panel(ctx, counts, _evidence_fields(profiles, sources))]
    if cases := _case_panel(ctx, profiles, pairs, sources):
        comparison.append(cases)
    chapters = [('business-identification', '逐企业务识别', identification),
                ('business-similarity', '业务相似度及反例', comparison)]
    ledger = dict(profiles=profiles, pairs=pairs, counts=counts,
                  source_coverage={key: sorted(ids) for key, ids in sorted(coverage.items())})
    return chapters, ledger
