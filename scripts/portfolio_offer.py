"""Compare the confirmed offer with observed operations, separately from roster similarity."""
from __future__ import annotations

from collections import defaultdict

from common import ROUTES
from forms import question_business
from portfolio_business_terms import (CUES, ENGINEERING_PLASTIC, INJECTION_MOLDING, MODIFIED_PLASTIC,
                                      PLASTIC_FEEDSTOCK, PLASTIC_PROCESSING)
from portfolio_facts import panel
from portfolio_structure import BRANCH
from research_routing import split_business

KEY = 'offer-roster'
TITLE = '与贵公司业务有关的记录'
_LIMIT = ('按企业去重，同一家可出现在多项。登记和标签只提供线索；未见记录不等于没有。'
          '这些记录不证明买卖关系、采购意向或实际需求。')
_MATERIALS = {MODIFIED_PLASTIC, ENGINEERING_PLASTIC, PLASTIC_FEEDSTOCK}
_COMPLEMENTS = {
    MODIFIED_PLASTIC: (ENGINEERING_PLASTIC, PLASTIC_PROCESSING),
    ENGINEERING_PLASTIC: (PLASTIC_PROCESSING,),
    PLASTIC_FEEDSTOCK: (PLASTIC_PROCESSING,),
}


def _labels(text):
    return {cue.label for cue in CUES if cue.anchor and cue.pattern.search(text)}


def _branch_records(ctx):
    for sid, records in ctx.field(BRANCH, 'total').items():
        usable = [r for r in records if r.get('status') in ('observed', 'zero')
                  and type(r.get('raw_value')) is int and r['raw_value'] >= 0]
        if usable and all(r['raw_value'] > 0 for r in usable):
            ids = {r['evidence_id'] for r in usable if r.get('evidence_id')}
            if ids:
                yield sid, ids


def compare_offer(ctx, profiles, business):
    if question_business(business):
        return None
    offer, target, _ = split_business(business)
    same = _labels(offer)
    audience = _labels(target)
    if '注塑厂' in target:
        audience.add(INJECTION_MOLDING)
    related = {v for label in same for v in _COMPLEMENTS.get(label, ())}
    relation = {label: '相关经营环节' for label in related}
    relation.update({label: '所述客户类型的线索' for label in audience})
    relation.update({label: '同类业务线索' for label in same})
    members = defaultdict(dict)
    supported = defaultdict(set)
    for profile in profiles:
        sid = profile['subject_id']
        for item in profile['evidence']:
            label = item['feature']
            if item['included'] and label in relation and item['evidence_ids']:
                members[label].setdefault(sid, set()).update(item['evidence_ids'])
                if label in profile['corroborated_features']:
                    supported[label].add(sid)

    # A branch record is useful context for corporate settlement, not evidence of an account or deposit.
    branch_label = '有分支机构记录'
    if '企业结算与账户服务' in same:
        for sid, refs in _branch_records(ctx):
            members[branch_label][sid] = refs
        relation[branch_label] = '相关经营环节'

    plastic_study = MODIFIED_PLASTIC in same and INJECTION_MOLDING in audience
    if plastic_study and ENGINEERING_PLASTIC not in same:
        engineering = members.get(ENGINEERING_PLASTIC, {})
        for sid in engineering.keys() & members.get(MODIFIED_PLASTIC, {}).keys():
            del engineering[sid]
    material_labels = same & _MATERIALS
    material_ids = {sid for label in material_labels for sid in members.get(label, ())}
    overlaps = [
        (label, material_ids & members.get(label, {}).keys())
        for label in (PLASTIC_PROCESSING, INJECTION_MOLDING)
        if label in relation and label not in same
    ]

    rows, cells, ids_used = [], [], set()
    for label, hits in sorted(members.items(), key=lambda item: (-len(item[1]), item[0])):
        if not hits:
            continue
        note = ('可区分有分支的经营组织；不说明开户主体、收付安排或余额。' if label == branch_label else
                f'其中 {len(supported[label])} 家另有简介、列品、招聘职责或中标等线索。' if supported[label] else
                '目前只有登记或标签线索。')
        refs = set().union(*hits.values())
        ids_used.update(refs)
        rows.append(ctx.row(f'{relation[label]}：{label}', hits, note=note)
                    | {'feature': label, 'evidence_ids': sorted(refs)})
        cells.append([relation[label], label, f'{len(hits)} 家', note])
    leads = cells[:3]
    material = MODIFIED_PLASTIC if material_labels == {MODIFIED_PLASTIC} else '材料'
    for feature, shared_ids in overlaps:
        if not shared_ids:
            continue
        process = '注塑' if feature == INJECTION_MOLDING else '制品加工'
        label = f'{material}与{process}同见'
        note = '两类记录落在同一企业名下，不说明是否自产自用、向外供货或向贵公司采购。'
        refs = {eid for item in material_labels | {feature}
                for sid in shared_ids for eid in members.get(item, {}).get(sid, ())}
        ids_used.update(refs)
        rows.append(ctx.row(label, shared_ids, note=note) | {'evidence_ids': sorted(refs)})
        cells.append(['同一主体共现', label, f'{len(shared_ids)} 家', note])

    fields = {e['evidence_id']: (e['product_id'], e['source_field']) for e in ctx.report['core_analysis']['evidence']
              if e.get('evidence_id') in ids_used and e.get('source_field')}
    sources = sorted(set(fields.values()))
    finding = ('；'.join(f'至少 {r[2]}见“{r[1]}”（{r[0]}）' for r in leads) + '。' if leads else
               '现有资料不足以把贵公司的产品或服务与名单企业的经营活动直接对照。')
    if plastic_study and cells:
        injection = members.get(INJECTION_MOLDING, {})
        explicit = len(injection)
        general = len(members.get(PLASTIC_PROCESSING, ()))
        modified = len(members.get(MODIFIED_PLASTIC, ()))
        direct_fields = {fields[eid][1] for refs in injection.values() for eid in refs if eid in fields}
        if explicit:
            source = ('的注塑线索只来自标签' if direct_fields and direct_fields <= {'businessTags', 'tagNames'}
                      else '的资料明确提到注塑')
            finding = f'有 {explicit} 家{source}。'
        else:
            finding = '已有资料未见明确的注塑线索。'
        if general:
            finding += f'{general} 家有塑料制品制造或加工线索，但这类表述本身不能指明工艺。'
        if modified:
            finding += f'{modified} 家的记录明确涉及改性塑料，不把泛称工程塑料的企业算入。'
        if 0 < explicit <= 3:
            names = '、'.join(sorted(ctx.profiles[sid]['enterprise_name'] for sid in injection))
            finding += f'明确提到注塑的企业为{names}。'
    for feature, shared_ids in overlaps:
        if shared_ids:
            process = '注塑' if feature == INJECTION_MOLDING else '制品加工'
            finding += f'有 {len(shared_ids)} 家同时有{material}和{process}线索。'
    result = panel(KEY, '材料与加工线索' if plastic_study else TITLE, finding,
                   rows=rows, sources=sources, period=ctx.as_of, limit=_LIMIT)
    if plastic_study:
        result['study_title'] = '改性塑料供货客户画像报告'
        result['focus_features'] = sorted(same | audience | related)
    if cells:
        result['proof_table'] = dict(title='可核对的业务对照', columns=['关系', '记录里的业务或活动', '出现家数', '证据说明'], rows=cells)
    return result


def overview_panel(result, total):
    """Adapt the same positive counts to the basic report's existing panel format."""
    rows = [dict(label=r.get('feature', r['label']), value=r['H'], note=r['note'], positive_only=True)
            for r in result['rows']]
    source = '、'.join(f"{ROUTES[s['product_id']]['name']}.{s['source_field']}" for s in result['sources'])
    return dict(key=KEY, section='who', relation='table' if result.get('study_title') else 'rank',
                title=result['title'], summary=result['finding'], source=source, limit=result['limit'],
                total=total, rows=rows, digest_rows=True)
