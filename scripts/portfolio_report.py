"""Compose a research edition from one confirmed frozen cohort; no transport or fitting."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone

from common import ROUTES, SkillError, now
from evidence_preparation import processing_notes
from portfolio_article import build_article
from portfolio_board_modeling import build_board_modeling, build_conclusion_panels
from portfolio_brief import build_brief
from portfolio_business_similarity import build_business_similarity
from portfolio_commonality import commonalities
from portfolio_facts import FACE, INDUSTRY, PRODUCT, SIZE, TAGS, PortfolioFacts, panel
from portfolio_operations import operations
from portfolio_risk_dual import build_cohort_risk_dual_track, build_risk_dual_chapter
from portfolio_segments import validated_result_panels
from portfolio_structure import structure

EDITION = 'customer-portfolio-v7'
TITLE = '存量客户业务识别与相似度报告'
GOAL = '从客户名单提炼高共识业务与经营共性，识别主要目标客群与筛选口径，剥离泛化套话与外围噪声。'


def _chapter(key, title, panels, kind='名单统计'):
    return dict(key=key, title=title, panels=[{**p, 'kind': p.get('kind', kind)} for p in panels])


def _base_coverage(ctx):
    fields = (('登记二级行业', 'industry_l2'), ('企业规模四档', 'size'),
              ('至少一个业务词', 'keywords'), ('注册区县', 'district'))
    rows = []
    for label, key in fields:
        ids = {sid for sid, p in ctx.profiles.items() if p.get(key)}
        rows.append(ctx.row(label, ids, known=ids))
    truncated = sum(p['keywords_truncated'] for p in ctx.profiles.values())
    sources = [(FACE, 'industry.secondIndustry'), (INDUSTRY, 'secondIndustry'), (SIZE, 'enterpriseSize'),
               (TAGS, 'businessTags'), (PRODUCT, 'tagNames'), (FACE, 'addressValue.district')]
    return panel('field-coverage', '哪些资料拿到了',
                 f"{ctx.N} 家中，{rows[0]['H']} 家有登记二级行业，{rows[1]['H']} 家有规模档位，"
                 f"{rows[2]['H']} 家有业务词，{rows[3]['H']} 家有注册区县。"
                 + (f'其中 {truncated} 家的业务词没有列全。' if truncated else ''),
                 rows=rows, sources=[s for s in sources if ctx.field(*s)], period=ctx.as_of,
                 limit='规模只用企业指标给出的档位，没有用人数区间填补缺项。')


def _member_ledger(ctx, groups):
    members = []
    for group in groups:
        ids = set(group['subject_ids'])
        if not ids <= ctx.ids or len(ids) != len(group['subject_ids']):
            raise SkillError('客群成员不属于冻结确权名单或有重复。')
        supplied = group.pop('member_evidence', {})
        sources = group.get('sources', [])
        for sid in sorted(ids):
            p = ctx.profiles[sid]
            p.setdefault('rule_groups', []).append(group['title'])
            p.setdefault('group_ids', []).append(group['cohort_key'])
            refs = supplied.get(sid) or sorted({e['evidence_id'] for s in sources for e in
                                                ctx.field(s['product_id'], s['source_field']).get(sid, ())
                                                if e.get('evidence_id') and e.get('status') in ('observed', 'zero', 'truncated')})
            members.append(dict(cohort_key=group['cohort_key'], subject_id=sid, source=group['source'],
                                cohort_source_label=group['title'], evidence_ids=refs))
    return members


def _detail_facts(evidence, fields):
    """Separate periods and units before joining; a many-to-many source never multiplies customers."""
    ledger = defaultdict(list)
    for e in evidence:
        pid, field = e['product_id'], e['source_field']
        if (pid, field) in fields:
            time = e.get('business_time') or {}
            period = (time.get('value') or time.get('start') or '未提供业务日期') if isinstance(time, dict) else str(time)
            ledger[e.get('subject_id') or e['entity_id'], pid, field, str(period), e.get('unit') or 'none'].append(e)
    rows = []
    for (sid, pid, field, period, unit), items in sorted(ledger.items()):
        count = len({e.get('source_record_id') or e['evidence_id'] for e in items})
        observed = [e for e in items if e.get('status') in ('observed', 'zero', 'truncated')]
        if not observed:
            continue  # Unknowns retain their own status in the evidence sheet, not a measured zero.
        first = observed[0]
        value = first.get('display_value') if len(observed) == 1 else f'{count} 条来源记录（不代表企业数）'
        rows.append(dict(row_kind='subject', subject_id=sid, topic=first.get('topic', ''),
                         product_id=pid, source_field=field, metric=field, period=period,
                         unit='' if unit == 'none' or len(observed) != 1 else unit, value=value,
                         evidence_ids=[e['evidence_id'] for e in items],
                         note='同一企业、产品、字段、业务日期及单位；多记录按来源键去重，不跨行相乘。'))
    return rows


def _project_sources(ctx, core, chapters, include_archived):
    def inside(row):
        return (row.get('subject_id') or row.get('entity_id')) in ctx.scope(row.get('product_id'))

    evidence = [e for e in core.get('evidence', []) if inside(e)]
    coverage = [r for r in core.get('coverage', []) if r.get('subject_id') in ctx.ids and
                (include_archived or inside(r) or r.get('state') in ('not_queried', 'not_applicable'))]
    fields = {(s['product_id'], s['source_field']) for c in chapters for p in c['panels'] for s in p['sources']}
    by_pid = Counter(e['product_id'] for e in evidence)
    states = defaultdict(Counter)
    for c in coverage:
        states[c['product_id']][c.get('state')] += 1
    products = []
    selected = {pid for s in core.get('confirmed_scope', {}).get('selections', []) for pid in s.get('product_ids', [])}
    for pid, route in ROUTES.items():
        queried = len(ctx.queried(pid))
        products.append(dict(product_id=pid, name=route['name'], topic=route['topic'], selected=pid in selected,
                             used=bool(queried), applicable_subjects=len(ctx.scope(pid)), queried_subjects=queried,
                             coverage_subjects=len(ctx.covered(pid)), coverage_states=dict(states[pid]),
                             evidence_count=by_pid[pid], cited_fields=sorted(f for p, f in fields if p == pid)))
    return evidence, coverage, products, _detail_facts(evidence, fields)


def _project_roster(ctx, core, evidence):
    # Only identity and disposition leave the original local roster. Rebind proof links to this delivery.
    by_subject = defaultdict(list)
    for e in evidence:
        by_subject[e.get('subject_id') or e['entity_id']].append(e['evidence_id'])
    seen = {eid for ids in by_subject.values() for eid in ids}
    for sid, p in ctx.profiles.items():
        ids = by_subject[sid]
        p.update(evidence_count=len(ids), evidence_ids=ids[:100], evidence_ids_truncated=len(ids) > 100)
    mappings = [{k: r[k] for k in ('row_id', 'source_row_number', 'enterprise_name', 'social_credit_code',
                                    'outcome', 'mapping_status', 'subject_id', 'match_basis', 'reason',
                                    'candidate_ids', 'duplicate_of_subject', 'counted_in_N') if k in r}
                | {'evidence_ids': [eid for eid in r.get('evidence_ids', []) if eid in seen]}
                for r in core.get('mappings', [])]
    return mappings


def build_portfolio(report, *, source_file_sha256=None):
    """Derive a new, separate publication. Inputs, raw values and past deliveries are never edited."""
    subject, source, core = (report.get(k) or {} for k in ('subject', 'data_source', 'core_analysis'))
    if (report.get('report_type') != 'customer_cohort_profile_analysis' or subject.get('stage') != 'final'
            or not subject.get('snapshot_id') or subject['snapshot_id'] != source.get('snapshot_id')
            or not isinstance(core.get('profiles'), list) or not isinstance(core.get('evidence'), list)
            or not isinstance(core.get('coverage'), list)):
        raise SkillError('需要同批次已确权的深查冻结报告；不拼接其他快照，也不以基础报告代替。')
    if 'portfolio_chapters' in core:
        raise SkillError('这已经是组合报告；请用 render_report.py 直接重渲染冻结结论。')
    include_archived = source_file_sha256 is not None and core.get('confirmed_scope', {}).get('mode') == 'saved_scopes'
    ctx = PortfolioFacts(report, include_archived=include_archived)
    business_chapters, similarity = build_business_similarity(ctx)
    stats = similarity['counts']
    business, organization, geography = structure(ctx)
    operating, history = operations(ctx)
    risk_dual = build_cohort_risk_dual_track(ctx)
    risk_chapters = build_risk_dual_chapter(ctx, risk_dual)
    evidence_chapters, groups = commonalities(ctx)
    members = _member_ledger(ctx, groups)
    from portfolio_cohort_discovery import build_cohort_discovery

    cohort_chapters = build_cohort_discovery(ctx, similarity)
    board_chapters = build_board_modeling(ctx, similarity=similarity)
    title = ('存量客户多维度B2B画像与客群建模报告' if board_chapters else TITLE)
    scope_panel = _base_coverage(ctx)
    chapters = [_chapter(key, title, blocks, '目标客群与共性提炼')
                for key, title, blocks in cohort_chapters]
    chapters.extend(_chapter(key, title, blocks, '企业业务研究')
                    for key, title, blocks in business_chapters)
    chapters.extend(_chapter(key, title, blocks, '多维画像与建模')
                    for key, title, blocks in board_chapters)
    chapters.extend(_chapter(key, title, blocks, '风险时效分层')
                    for key, title, blocks in risk_chapters)
    chapters.extend(_chapter(key, title, blocks, '名单内共性核对')
                    for key, title, blocks in evidence_chapters)
    main_panels = [blocks[0] for _, _, blocks in (*cohort_chapters, *business_chapters, *risk_chapters, *evidence_chapters)]
    chapters.extend([
        _chapter('overview', '名单与资料口径', [scope_panel]),
        _chapter('business', '登记行业与业务词备查', business),
        _chapter('organization', '企业规模、人员与组织备查', organization),
        _chapter('geography', '注册地、分支和项目地备查', geography),
        _chapter('operations', '其他经营资料备查', operating),
    ])
    if history:
        chapters.append(_chapter('history', '已有同口径期间记录', history))
    validation = validated_result_panels(ctx)
    if validation:
        chapters.append(_chapter('validation', '优质客户对照分析', validation, '结果验证'))
    if conclusion_panels := build_conclusion_panels(ctx, chapters):
        chapters.append(_chapter('conclusion-charts', '结论图表', conclusion_panels, '结论总览'))
    brief = build_brief(ctx, similarity, chapters)
    evidence, coverage, products, facts = _project_sources(ctx, core, chapters, include_archived)
    mappings = _project_roster(ctx, core, evidence)
    counts = dict(enterprise_count=ctx.N, cohort_count=len(groups), rule_group_count=len(groups), user_group_count=0)
    known = {k: sum(bool(p.get(k)) for p in ctx.profiles.values()) for k in ('industry_l2', 'size', 'city', 'district', 'keywords')}
    quality = dict(input_rows=len(mappings), unique_subjects=ctx.N, profile_count=ctx.N,
                   counted_rows=sum(m.get('counted_in_N') is True for m in mappings),
                   outcome_counts=dict(Counter(m.get('outcome') for m in mappings)),
                   evidence_records=len(evidence), coverage_records=len(coverage), members_records=len(members),
                   members_unique_subjects=len({m['subject_id'] for m in members}), base_field_known=known,
                   total_sections=len(chapters), populated_sections=sum(bool(c['panels']) for c in chapters),
                   business_profiled_subjects=stats['profiled_count'],
                   business_activity_subjects=stats['activity_count'],
                   business_comparable_pairs=stats['comparable_pairs'],
                   evidence_status_counts=dict(Counter(e.get('status') for e in evidence)),
                   coverage_state_counts=dict(Counter(r.get('state') for r in coverage)), complete=source.get('complete'))
    quality['empty_sections'] = quality['total_sections'] - quality['populated_sections']
    quality['coverage_pct'] = round(100 * quality['populated_sections'] / quality['total_sections']) if quality['total_sections'] else 0
    provenance = {k: source[k] for k in ('mcp_server', 'snapshot_id', 'run_key', 'stage', 'mode', 'period', 'as_of', 'complete') if k in source}
    provenance.update(analysis_edition=EDITION, analysis_mode='offline', generated_at=now(),
                      source_generated_at=source.get('generated_at'), products=products, quality_report=quality,
                      routed_product_count=len(ROUTES), queried_product_count=sum(p['used'] for p in products),
                      observed_product_count=len({e['product_id'] for e in evidence if e.get('status') in ('observed', 'zero', 'truncated')}))
    acquired = []
    for stamp in sorted({e['acquired_at'] for e in evidence if isinstance(e.get('acquired_at'), str)}):
        try:
            moment = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        except ValueError:
            continue
        if moment.tzinfo is not None:
            acquired.append(moment.astimezone(timezone.utc))
    if acquired:
        provenance.update(evidence_acquired_from=min(acquired).isoformat().replace('+00:00', 'Z'),
                          evidence_acquired_to=max(acquired).isoformat().replace('+00:00', 'Z'))
    if source_file_sha256:
        provenance['source_file_sha256'] = source_file_sha256
    scope = core.get('confirmed_scope', {})
    declared = {'mode': scope.get('mode'), 'period': scope.get('period'), 'scope_snapshots': scope.get('scope_snapshots', []),
                'selections': [{k: s[k] for k in ('topic', 'product_ids', 'subject_ids') if k in s}
                               for s in scope.get('selections', [])],
                'scope_note': ('合并稿保留曾经实际查询的子集；未选专题不扩为全名单，'
                               '各期字段按各自业务日期解读。' if include_archived else '仅限本次确认的主体与产品。')}
    new_core = dict(portfolio_chapters=chapters, profiles=list(ctx.profiles.values()), mappings=mappings,
                    cohorts=groups, members=members, topics=facts, evidence=evidence, coverage=coverage,
                    business_similarity=similarity, portfolio_brief=brief,
                    models=core.get('models', []), confirmed_scope=declared)
    if risk_dual:
        new_core['risk_dual_track'] = risk_dual
    summary = [p['finding'] for p in main_panels]
    archetypes = next((p for _, _, ps in cohort_chapters for p in ps if p.get('key') == 'cohort-target-archetypes'), None)
    consensus = next((p for _, _, ps in cohort_chapters for p in ps if p.get('key') == 'cohort-consensus-traits'), None)
    if archetypes:
        abstract = archetypes['finding'] + (f' {consensus["finding"]}' if consensus else '')
    else:
        abstract = (f'核对 {ctx.N} 家企业，{stats["profiled_count"]} 家找到具体业务线索；'
                    f'其中 {stats["activity_count"]} 家有登记以外的资料支持。'
                    f'有 {stats["multi_match_pairs"]} 对企业重合至少两项业务特征。')
    metrics = [dict(label='确权企业', value=f'{ctx.N} 家', hint='按主体去重，不按名单行或机构数计。'),
               *[dict(label=r['label'], value=f"{r['H']} 家", hint=f"名单 {ctx.N} 家；以各字段的有效记录为准。") for r in scope_panel['rows'][:3]]]
    caliber = {k: report['caliber'][k] for k in ('match_target', 'match_type', 'statistical_unit') if k in report.get('caliber', {})}
    caliber.update(business=ctx.business, goal=ctx.goal or GOAL, period=ctx.period, as_of=ctx.as_of,
                   data_scope=f'单一冻结快照，{ctx.N} 家确权企业；按主体、产品、字段和各自业务日期复算。',
                   products=[p['name'] for p in products if p['used']],
                   denominators=dict(N='整份确权名单', A='适用主体；含范围内未查和失败，不含明确不适用',
                                     K='该字段可判；未给分母表示仅证实出现', H='满足本格条件的去重企业数'),
                   limit='不同模块不共享分母。累计布局不是期间新增；空返回不补零，名单内共现不是采购需求或业务价值。')
    result = dict(report_type=report['report_type'], title=title, subject={**subject, **counts, 'goal': ctx.goal or GOAL}, abstract=abstract,
                summary=' '.join(summary), executive_summary=[c['finding'] for c in brief['conclusions']] or summary, metrics=metrics, caliber=caliber, core_analysis=new_core,
                representative_records=[dict(cohort=g['title'], enterprise=ctx.profiles[sid]['enterprise_name'], subject_id=sid)
                                        for g in groups for sid in g.get('representative_subject_ids', [])],
                insights=[dict(feature=p['title'], evidence=p['finding'], interpretation=p.get('limit') or p.get('interpretation', ''),
                               ref=p['key']) for p in main_panels],
                data_source=provenance)
    new_core['processing_notes'] = processing_notes(result)
    new_core['portfolio_article'] = build_article(result)
    return result
