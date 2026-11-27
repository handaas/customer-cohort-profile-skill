"""Extract business cues from authorised evidence, once per confirmed entity."""
from __future__ import annotations

import re
from collections import defaultdict
from unicodedata import normalize

from portfolio_business_terms import CUES, CUE_BY_LABEL
from portfolio_facts import FACE, PRODUCT, TAGS
from portfolio_hiring_commonality import (SOURCES as HIRING_FIELDS, clean_job_title,
                                          dated_postings, event_day,
                                          observation_window, unique_text_records)
from portfolio_operations import (CERT, CHANNEL, ESTORE_OVERVIEW, FACTORY,
                                  FACTORY_PRODUCTS, HIRING, PATENT, PROJECTS,
                                  SOFTWARE, STANDARD, TRADE_DETAIL)

INTRO = '6682b0b370f56cb7d77701e0'
PATENT_DETAIL = '675ce2520e009a9ea37eda0e'
TRADEMARK_STATS = '66d5b7df537c3f61d646c2dc'
TRADEMARK_OVERVIEW = '671357d127ab3417e1f3f21b'
TRADEMARK_LIST = '6713537822fc5904b878fbcc'
BRAND_OVERVIEW = '66c33eff3c0917a9a02feb80'
TRADE_OVERVIEW = '66a0f2dd99487dc935c43946'
WINBID_STATS = '6707813f7427e966078e391d'
PURCHASE_LIST = '6725e5b9ba65854594baeba9'
LISTED_MAIN = '66f509f628fcc6f71008a41a'
FOOD_STORE = '66f3d8bf64bd2be52d68a0e9'
PATENTS = (PATENT, 'patentTypeStat')
SCOPE_FIELDS = ((FACE, 'business'), (TAGS, 'businessTags'), (PRODUCT, 'tagNames'))
INTRO_FIELDS = ((INTRO, 'desc'), (CHANNEL, 'description'), (CHANNEL, 'productList'))
BOARD_TEXT_SPECS = (
    ((FACTORY, 'companyTechnicList'), '工厂工艺', 'self', 'factory'),
    ((FACTORY, 'factoryTypeList'), '工厂类型', 'self', 'factory'),
    ((FACTORY_PRODUCTS, 'productCategoriesStatInfo'), '工厂产品类目', 'self', 'factory'),
    ((FACTORY_PRODUCTS, 'tagNames'), '工厂产品标签', 'self', 'factory'),
    ((TRADE_DETAIL, 'resultList.productName'), '外贸商品', 'self', 'trade'),
    ((TRADE_DETAIL, 'resultList.hsCodeName'), '海关编码商品', 'self', 'trade'),
    ((TRADE_OVERVIEW, 'tradeProductsList'), '外贸主要商品', 'self', 'trade'),
    ((ESTORE_OVERVIEW, 'domesticEshopProductList'), '国内网店商品', 'self', 'estore'),
    ((ESTORE_OVERVIEW, 'foreignEshopProductList'), '海外网店商品', 'self', 'estore'),
    ((SOFTWARE, 'resultList.srSoftwareName'), '软著名称', 'self', 'software'),
    ((STANDARD, 'resultList.stdTitle'), '行业标准', 'self', 'standard'),
    ((CERT, 'resultList.certType'), '资质证书', 'self', 'cert'),
    ((PATENT_DETAIL, 'patentList.patentName'), '专利名称', 'self', 'patent_detail'),
    ((PATENT_DETAIL, 'patentList.patentAbstract'), '专利摘要', 'self', 'patent_detail'),
    ((TRADEMARK_LIST, 'resultList.tmServiceContents.detail'), '商标服务详情', 'self', 'trademarks'),
    ((BRAND_OVERVIEW, 'brandProductList'), '品牌主营产品', 'self', 'trademarks'),
    ((WINBID_STATS, 'winbidStatList.subjectMatter'), '中标统计标的', 'award', 'awards'),
    ((PURCHASE_LIST, 'resultList.productNameList'), '采购明细标的', 'self', 'procurement'),
    ((LISTED_MAIN, 'resultList.reportMainBusinessAnalysis.itemName'), '上市主营构成', 'self', 'listed'),
)
DUTIES = 'resultList.recruitingDesc'
AWARD_FIELDS = ((PROJECTS, 'resultList.subjectMatterList'), (PROJECTS, 'resultList.role'),
                (PROJECTS, 'resultList.publishDate'))
SEMANTIC_FIELDS = (*SCOPE_FIELDS, *INTRO_FIELDS, *(s[0] for s in BOARD_TEXT_SPECS),
                   *HIRING_FIELDS, (HIRING, DUTIES), *AWARD_FIELDS)
SOURCES = (*SEMANTIC_FIELDS, PATENTS,
           (TRADEMARK_STATS, 'tmTypeStats'), (TRADEMARK_OVERVIEW, 'tmTypeList'),
           (TRADEMARK_LIST, 'resultList.tmInternationalClass'))

_BREAK = re.compile(r'[;；。\n\r！？!?]+')
_PARENS = re.compile(r'\([^()]*\)')
_OWNER = re.compile(
    r'^(?:公司简介|企业简介|关于我们)?\s*'
    r'([\u3400-\u9fff\w()]{2,50}?(?:股份有限公司|有限责任公司|有限公司))'
)
_DUTY_START = re.compile(r'岗位职责|职位职责|工作职责|工作内容|主要职责|岗位工作内容')
_DUTY_END = re.compile(r'任职(?:要求|条件|资格)|岗位要求|职位要求|资格要求|应聘条件|'
                       r'薪资(?:待遇|范围)|福利待遇|公司福利|职位福利|加分项')
_PATENT_NAMES = {'inventionLicPatentCount': '发明授权', 'inventionAppPatentCount': '发明申请',
                 'utilityModelPatentCount': '实用新型', 'appearanceDesignPatentCount': '外观设计'}


_DICT_TEXT_KEYS = ('name', 'product', 'subjectMatter', 'detail', 'tmName', 'itemName', 'categoryName', 'value')
_OPEN_BOILERPLATE = frozenset({
    '技术服务', '技术开发', '技术咨询', '技术交流', '技术转让', '技术推广', '技术开发服务',
    '货物进出口', '技术进出口', '进出口业务', '国内贸易', '国内贸易代理', '销售代理', '贸易经纪',
    '企业管理', '企业管理服务', '企业管理咨询', '企业管理咨询服务', '信息咨询服务', '社会经济咨询服务',
    '市场营销策划', '市场调研服务', '会议及展览服务', '礼仪服务', '策划创意服务', '组织文化艺术交流活动',
    '商品批发贸易', '商品零售贸易', '互联网销售', '互联网商品销售', '互联网商品零售', '供应链管理',
    '普通货物仓储服务', '装卸搬运', '住房租赁', '非居住房地产租赁', '物业管理', '办公服务',
    '以自有资金从事投资活动', '自有资金投资的资产管理服务', '企业自有资金投资', '投资咨询服务', '贸易咨询服务',
    '工程和技术研究和试验发展', '自然科学研究和试验发展', '工程和技术基础科学研究服务',
})


def _items(value):
    if isinstance(value, str):
        return (value,)
    if isinstance(value, dict):
        return tuple(str(value[k]).strip() for k in _DICT_TEXT_KEYS
                     if isinstance(value.get(k), str) and value[k].strip())
    if isinstance(value, list):
        out = []
        for item in value:
            out.extend(_items(item))
        return tuple(out)
    return ()

def _observed(ctx, pid, field):
    for sid, records in ctx.field(pid, field).items():
        for record in records:
            if record.get('status') == 'observed' and record.get('evidence_id'):
                yield sid, record


def _owner_conflict(name, text):
    head = normalize('NFKC', text).strip()
    name = normalize('NFKC', name).strip()
    head = re.sub(r'^(?:公司简介|企业简介|关于我们)\s*[:：]?\s*', '', head)
    if not name or head.startswith(name):
        return ''
    owner = _OWNER.match(head)
    return owner[1] if owner else ''


def _duty_text(text):
    start = _DUTY_START.search(text)
    if not start:
        return ''
    duties = text[start.end():]
    end = _DUTY_END.search(duties)
    return duties[:end.start()] if end else duties


def _excerpt(original, cleaned, match):
    # NFKC usually preserves offsets. For a length-changing character, keep the
    # exact source clause instead of presenting a synthetic matched substring.
    if len(cleaned) != len(original) or len(original) <= 112:
        return original
    start = max(0, match.start() - 32)
    return original[start:max(start + 112, match.end())].strip()


def _add(hits, sid, text, kind, source, ids, *, name='', day=''):
    ids = [eid for eid in ids if eid]
    if not isinstance(text, str) or not text.strip() or not ids:
        return
    norm_name = normalize('NFKC', name)
    for clause in _BREAK.split(text):
        piece = clause.strip().strip('、').strip()
        cleaned = normalize('NFKC', piece)
        cleaned = _PARENS.sub(lambda m: ' ' * len(m[0]), cleaned)
        if norm_name:
            cleaned = cleaned.replace(norm_name, ' ' * len(norm_name))
        if cleaned.lstrip().startswith(('不含', '不涉及', '不从事', '不得', '禁止', '除外')):
            continue
        for cue in CUES:
            match = cue.pattern.search(cleaned)
            if match is None:
                continue
            quote = _excerpt(piece, cleaned, match)
            evidence = hits[sid][cue.label]
            before = evidence.get(source)
            if before and (len(before['quote']), before['quote'], before['evidence_ids']) <= (len(quote), quote, ids):
                continue
            evidence[source] = dict(feature=cue.label, source=source, quote=quote, date=day,
                                    evidence_ids=ids, kind=kind)


def _static_texts(ctx, hits, coverage, notes):
    rejected = set()
    for pid, field in INTRO_FIELDS[:-1]:
        for sid, e in _observed(ctx, pid, field):
            text = e.get('raw_value')
            if not isinstance(text, str) or not text.strip():
                continue
            coverage['intro_raw'].add(sid)
            conflict = _owner_conflict(ctx.profiles[sid].get('enterprise_name', ''), text)
            if conflict:
                rejected.add((sid, pid, e.get('source_record_id')))
                coverage['identity_conflict'].add(sid)
                notes[sid].append(f'简介开头写的是“{conflict}”，已排除该条简介及同记录列品。')
    specs = (*zip(SCOPE_FIELDS, ('工商经营范围', '企业标签', '企业产品标签'),
                  ('register', 'tag', 'tag'), ('registry', 'tags', 'tags')),
             *zip(INTRO_FIELDS, ('企业简介', '渠道简介', '渠道列品'),
                  ('self', 'self', 'self'), ('intro', 'intro', 'catalog')))
    for (pid, field), source, kind, key in specs:
        for sid, record in _observed(ctx, pid, field):
            values = [v for v in _items(record.get('raw_value')) if isinstance(v, str) and v.strip()]
            if not values:
                continue
            if key == 'catalog':
                coverage['catalog_raw'].add(sid)
            if (sid, pid, record.get('source_record_id')) in rejected:
                continue
            coverage[key].add(sid)
            if key == 'registry' and any(len(_BREAK.split(v)) >= 16 for v in values):
                coverage['broad_registry'].add(sid)
            # A catalogue that quotes the statutory disclaimer is not a new source.
            weight_kind = kind
            if key == 'catalog' and any('依法须经批准' in v or '方可开展经营活动' in v for v in values):
                weight_kind = 'tag'
                notes[sid].append('渠道列品夹带工商审批条款，按登记线索使用，不作为独立佐证。')
            for value in values:
                _add(hits, sid, value, weight_kind, source, (record['evidence_id'],),
                     name=ctx.profiles[sid].get('enterprise_name', ''))
    for sid, records in ctx.field(TAGS, 'businessTags').items():
        if any(e.get('status') == 'truncated' for e in records):
            coverage['truncated_tags'].add(sid)

    for (pid, field), source, kind, key in BOARD_TEXT_SPECS:
        for sid, record in _observed(ctx, pid, field):
            values = [v for v in _items(record.get('raw_value')) if isinstance(v, str) and v.strip()]
            if not values:
                continue
            coverage[key].add(sid)
            for value in values:
                _add(hits, sid, value, kind, source, (record['evidence_id'],),
                     name=ctx.profiles[sid].get('enterprise_name', ''))

def _dated_texts(ctx, hits, coverage):
    descriptions = unique_text_records(ctx, HIRING, DUTIES)
    for sid, postings in dated_postings(ctx).items():
        coverage['postings'].add(sid)
        for day, rid, title, title_eid, date_eid in postings:
            _add(hits, sid, clean_job_title(title), 'hire', '招聘标题', (title_eid, date_eid), day=day)
            desc, eid = descriptions.get((sid, rid), ('', None))
            if desc:
                coverage['descriptions'].add(sid)
            if duties := _duty_text(desc):
                coverage['duties'].add(sid)
                _add(hits, sid, duties, 'hire', '招聘职责', (eid, date_eid), day=day)
    (product, matter), (_, role), (_, published) = AWARD_FIELDS
    roles = unique_text_records(ctx, product, role)
    dates = unique_text_records(ctx, product, published)
    period = observation_window(ctx)
    for sid, record in _observed(ctx, product, matter):
        key = sid, record.get('source_record_id')
        position, role_eid = roles.get(key, ('', None))
        date, date_eid = dates.get(key, ('', None))
        if position != '中标' or not (day := event_day(date, period)):
            continue
        for value in _items(record.get('raw_value')):
            if isinstance(value, str) and value.strip():
                coverage['awards'].add(sid)
                _add(hits, sid, value, 'award', '中标标的', (record['evidence_id'], role_eid, date_eid), day=day)


def _rank_directions(hits):
    directions = defaultdict(list)
    for label, refs in hits.items():
        if CUE_BY_LABEL[label].anchor:
            directions[CUE_BY_LABEL[label].direction].append({r['kind'] for r in refs.values()})
    priority = {}
    for direction, anchors in directions.items():
        qualified = [k for k in anchors if k - {'hire'}]
        if not qualified:
            continue  # A role alone may have been posted for another organisation.
        active = any(k & {'self', 'award'} or 'hire' in k for k in qualified)
        aligned = any({'register', 'tag'} <= k for k in qualified)
        # A filing and its tag agree on the direction, but are not independent.
        tier = 3 if active else 2 if aligned else 1
        priority[direction] = (tier, len(qualified) if tier == 1 else 0)
    best = max(priority.values(), default=(0, 0))
    return best[0], {key for key, rank in priority.items() if rank == best}


def _patent_notes(ctx, coverage):
    result = {}
    for sid, record in _observed(ctx, *PATENTS):
        value = record.get('raw_value')
        if not isinstance(value, dict):
            continue
        labels = [f'{_PATENT_NAMES[key]} {value[key]} 项' for key in _PATENT_NAMES
                  if type(value.get(key)) is int and value[key] > 0]
        if labels:
            coverage['patents'].add(sid)
            result.setdefault(sid, (labels, record['evidence_id']))
    return result



def _trademark_notes(ctx, coverage):
    result = {}
    specs = (
        (TRADEMARK_STATS, 'tmTypeStats', '商标统计'),
        (TRADEMARK_OVERVIEW, 'tmTypeList', '商标概况'),
        (TRADEMARK_OVERVIEW, 'tmValidNumber', '有效商标'),
        (TRADEMARK_OVERVIEW, 'tmCount', '商标总数'),
        (TRADEMARK_LIST, 'resultList.tmInternationalClass', '商标国际分类'),
        (TRADEMARK_LIST, 'resultList.tmName', '商标名称'),
        (BRAND_OVERVIEW, 'brandProductList', '品牌主营'),
        (CHANNEL, 'productBrandList', '渠道品牌'),
        (ESTORE_OVERVIEW, 'domesticEshopBrandList', '国内网店品牌'),
        (ESTORE_OVERVIEW, 'foreignEshopBrandList', '海外网店品牌'),
        (FOOD_STORE, 'storeList.brandName', '连锁品牌'),
    )
    by_sid = defaultdict(list)
    eids_by_sid = defaultdict(list)
    for pid, field, label in specs:
        for sid, record in _observed(ctx, pid, field):
            raw = record.get('raw_value')
            if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
                text = f'{label} {raw} 项'
            else:
                items = [v for v in _items(raw) if v]
                text = f'{label}：{"、".join(items[:4])}' if items else ''
            if text:
                coverage['trademarks'].add(sid)
                if text not in by_sid[sid]:
                    by_sid[sid].append(text)
                if record['evidence_id'] not in eids_by_sid[sid]:
                    eids_by_sid[sid].append(record['evidence_id'])
    for sid, texts in by_sid.items():
        result[sid] = (texts[:3], eids_by_sid[sid][:6])
    return result


def _open_domain_fallback(ctx, results, coverage):
    """Universal open-vocabulary business term extraction when curated cues miss an industry."""
    open_sources = (
        ((TAGS, 'businessTags'), '企业标签', 'tag'),
        ((PRODUCT, 'tagNames'), '企业产品标签', 'tag'),
        ((CHANNEL, 'productList'), '渠道列品', 'self'),
        ((FACTORY, 'companyTechnicList'), '工厂工艺', 'self'),
        ((FACTORY_PRODUCTS, 'productCategoriesStatInfo'), '工厂产品类目', 'self'),
        ((FACTORY_PRODUCTS, 'tagNames'), '工厂产品标签', 'self'),
        ((TRADE_DETAIL, 'resultList.productName'), '外贸商品', 'self'),
        ((TRADE_OVERVIEW, 'tradeProductsList'), '外贸主要商品', 'self'),
        ((ESTORE_OVERVIEW, 'domesticEshopProductList'), '国内网店商品', 'self'),
        ((ESTORE_OVERVIEW, 'foreignEshopProductList'), '海外网店商品', 'self'),
        ((SOFTWARE, 'resultList.srSoftwareName'), '软著名称', 'self'),
        ((PATENT_DETAIL, 'patentList.patentName'), '专利名称', 'self'),
        ((TRADEMARK_LIST, 'resultList.tmServiceContents.detail'), '商标服务详情', 'self'),
        ((BRAND_OVERVIEW, 'brandProductList'), '品牌主营产品', 'self'),
        ((WINBID_STATS, 'winbidStatList.subjectMatter'), '中标统计标的', 'award'),
    )
    generics = set(_OPEN_BOILERPLATE)
    for p in ctx.profiles.values():
        for k in ('industry_l1', 'industry_l2', 'industry_l3', 'industry_l4'):
            val = p.get(k)
            if val:
                generics.add(val)
                generics.add(val.removesuffix('业'))
    term_subjects = defaultdict(set)
    per_subject = defaultdict(lambda: defaultdict(dict))
    for (pid, field), source, kind in open_sources:
        for sid, record in _observed(ctx, pid, field):
            if kind == 'tag' and sid in coverage['truncated_tags']:
                continue
            for raw_item in _items(record.get('raw_value')):
                term = normalize('NFKC', raw_item).strip().strip('、;；。 ')
                if not (3 <= len(term) <= 24) or term in generics:
                    continue
                if any(term.startswith(prefix) for prefix in ('不含', '不涉及', '依法须经', '一般项目', '许可项目')):
                    continue
                term_subjects[term].add(sid)
                per_subject[sid][term].setdefault(source, dict(
                    feature=term, source=source, quote=raw_item.strip(), date='',
                    evidence_ids=[record['evidence_id']], kind=kind,
                ))
    by_sid = {r['subject_id']: r for r in results}
    for sid, r in by_sid.items():
        if r['features'] or sid in coverage['broad_registry']:
            continue
        cand_terms = per_subject.get(sid, {})
        if not cand_terms:
            continue
        chosen_terms = [
            term for term, src_map in sorted(
                cand_terms.items(),
                key=lambda item: (-len(term_subjects[item[0]]), -len(item[0]), item[0]),
            )
            if len(term_subjects[term]) >= 2 or any(v['kind'] in {'self', 'award'} for v in src_map.values())
        ][:6]
        if not chosen_terms:
            continue
        selected, supported, evidence = [], [], list(r['evidence'])
        for term in chosen_terms:
            src_map = cand_terms[term]
            kinds = {v['kind'] for v in src_map.values()}
            selected.append(term)
            if kinds & {'self', 'award', 'hire'}:
                supported.append(term)
            for v in src_map.values():
                evidence.append({k: val for k, val in v.items() if k != 'kind'} | {'included': True})
        direction = ctx.profiles[sid].get('industry_l2') or '开放业务特征'
        r['directions'] = [direction]
        r['features'] = selected
        r['corroborated_features'] = supported
        r['evidence'] = evidence
        r['status'] = '有自述、招聘或中标业务线索' if supported else '仅有登记或标签线索'
        r['overview'] = f"{direction}：{'、'.join(selected)}"

def resolve_businesses(ctx):
    """A profile even for unknown businesses; notes distinguish missing and rejected data."""
    hits = defaultdict(lambda: defaultdict(dict))
    coverage, extra = defaultdict(set), defaultdict(list)
    _static_texts(ctx, hits, coverage, extra)
    _dated_texts(ctx, hits, coverage)
    patents = _patent_notes(ctx, coverage)
    trademarks = _trademark_notes(ctx, coverage)
    results = []
    for sid in ctx.profiles:
        records = hits.get(sid, {})
        if sid in coverage['broad_registry']:
            narrowed = {
                label: refs for label, refs in records.items()
                if {item['kind'] for item in refs.values()} - {'register'}
            }
            if narrowed:
                records = narrowed
        level, directions = _rank_directions(records)
        notes = list(extra[sid])
        if level == 1 and sid in coverage['broad_registry']:
            qualifying = [refs for label, refs in records.items()
                          if CUE_BY_LABEL[label].anchor and CUE_BY_LABEL[label].direction in directions
                          and any(r['kind'] != 'hire' for r in refs.values())]
            if len(qualifying) == 1 and all(r['kind'] == 'register' for r in qualifying[0].values()):
                level, directions = 0, set()
                notes.append('经营范围较宽，只有一项具体登记线索且无其他支持，不据此确定业务方向。')
        selected, supported, alternatives, evidence = [], [], [], []
        for cue in CUES:
            refs = records.get(cue.label)
            if not refs:
                continue
            kinds = {item['kind'] for item in refs.values()}
            include = cue.direction in directions and bool(kinds - {'hire'})
            if include:
                selected.append(cue.label)
                if kinds & {'hire', 'self', 'award'}:
                    supported.append(cue.label)
            elif cue.anchor or kinds & {'hire', 'self', 'award'}:
                alternatives.append(cue.label)
            for item in refs.values():
                evidence.append({k: v for k, v in item.items() if k != 'kind'} | {'included': include})
        if sid in coverage['truncated_tags']:
            notes.append('企业标签有截断，未采用截断文本。')
        if sid not in coverage['postings']:
            notes.append('无本期可对齐日期的招聘文字。')
        if sid not in coverage['intro'] and sid not in coverage['catalog']:
            notes.append('无可采用的企业简介或渠道列品。')
        if sid in patents:
            labels, eid = patents[sid]
            quote = '、'.join(labels)
            notes.append(f'专利类型统计：{quote}；无名称或技术主题，不参与打分。')
            evidence.append(dict(feature='专利类型（不评分）', source='专利统计', quote=quote,
                                 date='', evidence_ids=[eid], included=False))
        else:
            notes.append('无可用的专利类型正记录。')
        if sid in trademarks:
            tm_labels, tm_eids = trademarks[sid]
            tm_quote = '；'.join(tm_labels)
            notes.append(f'商标与品牌记录：{tm_quote}。')
            if not any(item['source'] in ('商标服务详情', '品牌主营产品') and item['included'] for item in evidence):
                evidence.append(dict(feature='商标与品牌（不评分）', source='商标与品牌', quote=tm_quote,
                                     date='', evidence_ids=tm_eids, included=False))
        else:
            notes.append('本次无归档商标明细，不参与打分。')
        if len(directions) > 1 and level < 3:
            notes.append('现有登记资料支持多个方向，无法区分主营和兼营。')
        ordered = sorted(directions)
        status = ('有自述、招聘或中标业务线索' if level == 3 else
                  '仅有登记或标签线索' if level else '未识别出具体业务')
        overview = ('；'.join(ordered) + '：' + '、'.join(selected) if selected else
                    '现有文字不足以定位具体产品、服务或经营环节。')
        results.append(dict(subject_id=sid, status=status, overview=overview, directions=ordered,
                            features=selected, corroborated_features=supported, alternatives=alternatives,
                            evidence=evidence, source_notes=notes, neighbors=[]))
    _open_domain_fallback(ctx, results, coverage)
    return results, coverage
