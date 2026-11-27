"""Describe observed business labels within registered industries."""
from collections import Counter, defaultdict


def industry_vocabulary(profiles):
    """Select one evidenced example per sector from the published profiles."""
    seen = set()
    sources = set()
    sector_counts = Counter()
    term_counts = Counter()
    pairs = defaultdict(Counter)
    for profile in profiles:
        subject = profile.get('subject_id')
        if not subject or subject in seen:
            continue
        seen.add(subject)
        sector = profile.get('industry_l2')
        labels = profile.get('keywords')
        if not (sector and profile.get('keyword_sources')
                and isinstance(labels, (list, tuple))):
            continue
        terms = {label for label in labels if isinstance(label, str) and label}
        if not terms:
            continue
        sector_counts[sector] += 1
        sources.update(profile['keyword_sources'])
        term_counts.update(terms)
        pairs[sector].update(terms)

    known = sum(sector_counts.values())
    examples = []
    for sector, counts in pairs.items():
        base = sector_counts[sector]
        if base < 5:
            continue
        # A sector shouldn't win just for being large in the sample. A label
        # repeating the sector name adds no information about its activities.
        candidates = ((term, hits) for term, hits in counts.items()
                      if hits >= 3 and 2 * hits > term_counts[term]
                      and hits * known > term_counts[term] * base
                      and sector not in (term, term + '业'))
        best = min(candidates, default=None,
                   key=lambda p: (-p[1], term_counts[p[0]], p[0]))
        if best is None:
            continue
        term, hits = best
        examples.append({
            'label': f'{sector} · {term}', 'value': hits, 'sector': sector,
            'term': term, 'term_total': term_counts[term], 'sector_known': base,
        })
    if not examples:
        return None
    examples.sort(key=lambda r: (-r['value'], r['term_total'],
                                 r['sector'], r['term']))
    lines = [
        f"{r['sector']}有 {r['sector_known']} 家披露业务词，"
        f"其中 {r['value']} 家出现“{r['term']}”"
        f"（在行业已知的名单里，共 {r['term_total']} 家出现该词）"
        for r in examples[:2]
    ]
    return {'key': 'industry-vocabulary', 'section': 'who', 'relation': 'rank',
            'title': '同一登记行业里，客户具体做什么？', 'summary': '；'.join(lines) + '。',
            'source': '行业大类 industry.secondIndustry × ' + '、'.join(sorted(sources)),
            'limit': '每家至多取画像保留的前 20 个完整标签项，一企一词一次。每行业至少 5 家有词才选例，'
                     '选本行业至少 3 家出现、占该词已观察企业过半且高于该行业在可观察名单中比重的词；每个行业最多举一例。'
                     '标签可能不全。这是公开业务描述，不是客户向你采购的品类。',
            'known': known, 'total': len(seen), 'rows': examples}
