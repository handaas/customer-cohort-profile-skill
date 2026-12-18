"""Cohort-level & per-enterprise Current vs Historical risk dual-track stratification.

Built strictly on frozen evidence and coverage records from ``portrait_query_enterprise_litigation``
(66bb1aa834d3cd3e43928163) and ``portrait_query_enterprise_operating_anomalies``
(66a248f381d41651f2689d95), delegating recency classification to self-contained
``risk_time_split.analyze_risk_bundle_dual``.

Design guarantees:
* Never conflates historical resolved/removed records with active deteriorating risks.
* Never fabricates risk scores or counts unqueried/errored enterprises as clean.
* Preserves exact H / K / A / N denominators and evidence traceability.
"""
from __future__ import annotations

import datetime as _dt
from collections import defaultdict
from typing import Any, Mapping, Sequence

from portfolio_facts import panel
from risk_time_split import (
    analyze_risk_bundle_dual,
    cutoff_date,
    parse_date_str,
    split_records_by_recency,
)

LEGAL = '66bb1aa834d3cd3e43928163'
ANOMALY = '66a248f381d41651f2689d95'

ACTIVE_STATUSES = frozenset(('observed', 'zero'))

TIER_ORDER: tuple[tuple[str, str, str, str], ...] = (
    (
        'current_high',
        '当前高危/恶化回款预警（优先介入）',
        '存在当前失信、限制高消费、当前在列/近12个月经营异常或近12个月新增被执行记录',
        '优先启动资信复核与回款预警，逐案核验被执行/失信/限高或经营异常状态，审慎管控赊销与账期敞口。',
    ),
    (
        'current_watch',
        '近12月一般涉诉观察',
        '无失信/限高/近12个月被执行或当前经营异常红线，但近12个月有裁判文书、开庭/法院/立案公告动态',
        '保持常规客情跟进并按季复核涉诉进展，核实原被告角色与标的占比，避免将大企业常态涉诉误判为高危。',
    ),
    (
        'historical_only',
        '当前清洁 · 仅存历史已结记录',
        '当前存续及近12个月内无新增涉诉或异常，仅存在12个月前历史诉讼/被执行或已移出历史经营异常',
        '当前合规面清洁，历史记录仅作背景留档，切勿因历史已结案件误伤正常客户合作或过度收紧信用政策。',
    ),
    (
        'all_clean',
        '全周期低风险清洁',
        '已核查法律诉讼与经营异常维度，当前及历史公开记录均未见涉诉、执行或经营异常',
        '合规表现稳健，可作为正常维系、信用授信与同类客群扩样的低风险参照样本。',
    ),
)

TIER_META = {
    code: {
        'tier_code': code,
        'tier_label': label,
        'criteria': criteria,
        'action_hint': action,
    }
    for code, label, criteria, action in TIER_ORDER
}

_LEGAL_TOTAL_FIELDS = (
    'caTotal',
    'caLianTotal',
    'caKaitingTotal',
    'jdTotal',
    'enforcementTotal',
    'edTotal',
    'limitedTotal',
)

_LEGAL_LIST_PREFIXES = (
    'enforcementList',
    'jdList',
    'caList',
    'caKaitingList',
    'caLianList',
    'edList',
    'limitedList',
)


def _to_number(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        text = value.strip().replace(',', '')
        if text.lstrip('-').isdigit():
            return int(text)
    return None


def _parse_window_start(period: Any) -> _dt.date | None:
    if not isinstance(period, Mapping):
        return None
    start = period.get('start_month')
    if isinstance(start, str) and len(start.strip()) >= 7:
        s = start.strip()
        try:
            year, month = int(s[:4]), int(s[5:7])
            return _dt.date(year, month, 1)
        except (TypeError, ValueError):
            return parse_date_str(s)
    return None


def _parse_ref_date(as_of: Any, period: Any = None) -> _dt.date:
    for candidate in (
        as_of,
        period.get('observation_cutoff') if isinstance(period, Mapping) else None,
    ):
        parsed = parse_date_str(candidate)
        if parsed:
            return parsed
    return _dt.date.today()


def _reconstruct_subject_inputs(
    sid: str,
    legal_records: Sequence[Mapping[str, Any]],
    anomaly_records: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], set[str]]:
    """Rebuild structured litigation_profile & anomalies dicts from flat field-level evidence rows."""
    lp: dict[str, Any] = {}
    list_buckets: dict[str, dict[str, dict[str, Any]]] = {
        prefix: defaultdict(dict) for prefix in _LEGAL_LIST_PREFIXES
    }
    evidence_ids: set[str] = set()

    for rec in legal_records:
        if rec.get('status') not in ACTIVE_STATUSES:
            continue
        eid = rec.get('evidence_id')
        if isinstance(eid, str) and eid:
            evidence_ids.add(eid)
        field = str(rec.get('source_field') or '')
        raw = rec.get('raw_value')
        if field in _LEGAL_TOTAL_FIELDS:
            num = _to_number(raw)
            if num is not None:
                lp[field] = max(num, _to_number(lp.get(field)) or 0)
            continue
        if '.' in field:
            prefix, leaf = field.split('.', 1)
            if prefix in list_buckets:
                rid = str(rec.get('source_record_id') or rec.get('evidence_id') or '')
                if rid and raw not in (None, ''):
                    list_buckets[prefix][rid][leaf] = raw

    for prefix, bucket in list_buckets.items():
        if bucket:
            lp[prefix] = list(bucket.values())

    anom: dict[str, Any] = {}
    anom_bucket: dict[str, dict[str, Any]] = defaultdict(dict)
    for rec in anomaly_records:
        status = rec.get('status')
        field = str(rec.get('source_field') or '')
        raw = rec.get('raw_value')
        eid = rec.get('evidence_id')
        if status in ACTIVE_STATUSES and isinstance(eid, str) and eid:
            evidence_ids.add(eid)
        if field == 'anomalyCount' and status in ACTIVE_STATUSES:
            num = _to_number(raw)
            if num is not None:
                anom['anomalyCount'] = max(num, _to_number(anom.get('anomalyCount')) or 0)
        elif field.startswith('anomalyList.'):
            leaf = field.split('.', 1)[1]
            rid = str(rec.get('source_record_id') or rec.get('evidence_id') or '')
            if not rid:
                continue
            # Ensure the record exists in the bucket even if removeDate is not_returned.
            entry = anom_bucket[rid]
            if status in ACTIVE_STATUSES and raw not in (None, ''):
                entry[leaf] = raw

    if anom_bucket:
        anom['anomalyList'] = [row for row in anom_bucket.values() if row]

    return lp, anom, evidence_ids


def _has_filtered_out_of_period(reason: str) -> bool:
    return 'filtered_out_of_period' in (reason or '')


def _evaluate_subject(
    sid: str,
    name: str,
    *,
    legal_records: Sequence[Mapping[str, Any]],
    anomaly_records: Sequence[Mapping[str, Any]],
    legal_state: str,
    anomaly_state: str,
    legal_reason: str,
    anomaly_reason: str,
    ref_date: _dt.date,
    window_start: _dt.date | None,
    months: int = 12,
) -> dict[str, Any]:
    cut = cutoff_date(months=months, ref_date=ref_date)
    evaluated = (
        legal_state in ('covered', 'empty')
        or anomaly_state in ('covered', 'empty')
        or any(r.get('status') in ACTIVE_STATUSES for r in legal_records)
        or any(r.get('status') in ACTIVE_STATUSES for r in anomaly_records)
    )
    if not evaluated:
        status_label = '查询异常/待复核' if 'error' in (legal_state, anomaly_state) else '未核查/待补查'
        return {
            'subject_id': sid,
            'enterprise_name': name,
            'evaluated': False,
            'legal_state': legal_state,
            'anomaly_state': anomaly_state,
            'tier_code': 'not_evaluated',
            'tier_label': status_label,
            'cutoff_date': cut.isoformat(),
            'months': months,
            'verdict': f'{status_label}（未取得有效法律诉讼或经营异常核查结果，不计入有效分母）',
            'current_count': 0,
            'historical_count': 0,
            'current_high_count': 0,
            'current_items': [],
            'historical_items': [],
            'dimensions': {},
            'action_hint': '按需补查法律诉讼与经营异常后再做风险分层，不将未核查视为无风险。',
            'evidence_ids': [],
        }

    lp, anom, evidence_ids = _reconstruct_subject_inputs(sid, legal_records, anomaly_records)
    window_covers_12m = window_start is not None and window_start <= cut
    legal_filtered = _has_filtered_out_of_period(legal_reason)
    anom_filtered = _has_filtered_out_of_period(anomaly_reason)

    # Preserve pre-window historical enforcement records when the period filter excluded
    # records older than window_start (<= 12m cutoff), preventing false "undated current" flags.
    raw_enf_tot = _to_number(lp.get('enforcementTotal')) or 0
    enf_list = lp.get('enforcementList') or []
    pre_window_enf_only = bool(raw_enf_tot > 0 and not enf_list and legal_filtered and window_covers_12m)

    lp_for_split = dict(lp)
    if pre_window_enf_only:
        lp_for_split['enforcementTotal'] = 0

    dual = analyze_risk_bundle_dual(
        litigation_profile=lp_for_split if lp_for_split else None,
        anomalies=anom if anom else None,
        months=months,
        ref_date=ref_date,
    )

    current_items = list(dual.get('current_items') or [])
    historical_items = list(dual.get('historical_items') or [])
    dimensions = dict(dual.get('dimensions') or {})

    # 1. Reconcile pre-window historical enforcement records
    if pre_window_enf_only:
        win_tag = window_start.isoformat() if window_start else cut.isoformat()
        dimensions['enforcement'] = {
            'total': raw_enf_tot,
            'current': 0,
            'historical': raw_enf_tot,
            'latest_current': '',
            'latest_historical': f'早于 {win_tag}',
        }
        historical_items.append({
            'category': '历史被执行人',
            'count': raw_enf_tot,
            'latest_date': f'早于 {win_tag}',
            'label': f'12个月前历史被执行 {raw_enf_tot} 条（均早于观察窗口 {win_tag}）',
        })
    elif enf_list and raw_enf_tot > len(enf_list) and legal_filtered and window_covers_12m:
        extra_hist = raw_enf_tot - len(enf_list)
        enf_dim = dimensions.setdefault('enforcement', {'total': raw_enf_tot, 'current': 0, 'historical': 0})
        enf_dim['historical'] = int(enf_dim.get('historical') or 0) + extra_hist
        existing_h = next((it for it in historical_items if it.get('category') == '历史被执行人'), None)
        if existing_h:
            existing_h['count'] = enf_dim['historical']
            existing_h['label'] = f"12个月前历史被执行 {enf_dim['historical']} 条（含早于观察窗口记录）"
        else:
            historical_items.append({
                'category': '历史被执行人',
                'count': extra_hist,
                'latest_date': f'早于 {window_start.isoformat()}',
                'label': f'12个月前历史被执行 {extra_hist} 条（早于观察窗口 {window_start.isoformat()}）',
            })

    # 2. Check filing announcements (caLianList / caLianTotal)
    lian_list = lp.get('caLianList') or []
    lian_tot = _to_number(lp.get('caLianTotal')) or 0
    if lian_list:
        sp = split_records_by_recency(
            lian_list,
            ('caPublishDate', 'publishDate'),
            case_no_keys=('caRelatedCaseNumber', 'relatedCaseNumber'),
            months=months,
            ref_date=ref_date,
        )
        hist_lian = max(sp['historical_count'], max(0, lian_tot - sp['current_count']) if (legal_filtered and window_covers_12m) else sp['historical_count'])
        dimensions['filing_announcements'] = {
            'total': max(lian_tot, len(lian_list)),
            'current': sp['current_count'],
            'historical': hist_lian,
            'latest_current': sp['latest_current_date'],
            'latest_historical': sp['latest_historical_date'],
        }
        if sp['current_count'] > 0:
            current_items.append({
                'category': '立案公告（近12月）',
                'count': sp['current_count'],
                'latest_date': sp['latest_current_date'],
                'label': f"近12月/近期案号立案公告 {sp['current_count']} 条",
                'severity': 'medium',
            })
        if hist_lian > 0:
            historical_items.append({
                'category': '历史立案公告',
                'count': hist_lian,
                'latest_date': sp['latest_historical_date'],
                'label': f'历史立案公告 {hist_lian} 条',
            })
    elif lian_tot > 0 and legal_filtered and window_covers_12m:
        dimensions['filing_announcements'] = {'total': lian_tot, 'current': 0, 'historical': lian_tot}
        historical_items.append({
            'category': '历史立案公告',
            'count': lian_tot,
            'label': f'12个月前历史立案公告 {lian_tot} 条（均早于观察窗口）',
        })

    # 3. Reconcile pre-window historical caTotal / caKaitingTotal when filtered out
    ca_tot = _to_number(lp.get('caTotal')) or 0
    if ca_tot > 0 and not (lp.get('caList') or []) and legal_filtered and window_covers_12m:
        dimensions.setdefault('court_announcements', {'total': ca_tot, 'current': 0, 'historical': ca_tot})
        historical_items.append({
            'category': '历史法院公告',
            'count': ca_tot,
            'label': f'12个月前历史法院公告 {ca_tot} 条（均早于观察窗口）',
        })
    kt_tot = _to_number(lp.get('caKaitingTotal')) or 0
    if kt_tot > 0 and not (lp.get('caKaitingList') or []) and legal_filtered and window_covers_12m:
        dimensions.setdefault('court_hearings', {'total': kt_tot, 'current': 0, 'historical': kt_tot})
        historical_items.append({
            'category': '历史开庭公告',
            'count': kt_tot,
            'label': f'历史开庭公告 {kt_tot} 条（均早于观察窗口）',
        })

    # 4. Reconcile pre-window historically removed operating anomalies
    # Open anomalies (no removeDate) are NEVER excluded by event_interval window_start,
    # so excluded anomalies are guaranteed to have removeDate < window_start <= cut.
    anom_tot = _to_number(anom.get('anomalyCount')) or 0
    anom_list = anom.get('anomalyList') or []
    if anom_tot > len(anom_list) and anom_filtered and window_covers_12m:
        extra_removed = anom_tot - len(anom_list)
        anom_dim = dimensions.setdefault(
            'anomalies',
            {'total': anom_tot, 'current': 0, 'historical': 0, 'active_in_list': 0, 'removed': 0},
        )
        anom_dim['total'] = max(int(anom_dim.get('total') or 0), anom_tot)
        anom_dim['historical'] = int(anom_dim.get('historical') or 0) + extra_removed
        anom_dim['removed'] = int(anom_dim.get('removed') or 0) + extra_removed
        existing_a = next((it for it in historical_items if '经营异常' in str(it.get('category') or '')), None)
        if existing_a:
            existing_a['count'] = anom_dim['historical']
            existing_a['label'] = f"历史已移出经营异常 {anom_dim['historical']} 条（含早于观察窗口移出记录）"
        else:
            historical_items.append({
                'category': '历史经营异常（已移出）',
                'count': extra_removed,
                'label': f'历史已移出经营异常 {extra_removed} 条（均早于观察窗口 {window_start.isoformat()} 移出）',
            })

    # 5. Re-derive authoritative verdict & 4-tier cohort classification
    current_high_count = sum(1 for item in current_items if item.get('severity') == 'high')
    if current_high_count > 0:
        tier_code = 'current_high'
        verdict = '高风险关注（存在当前存续或近12月实质红线风险）'
    elif current_items:
        tier_code = 'current_watch'
        verdict = '中度关注（存在近12月一般涉诉/公告动态，需核验进展）'
    elif historical_items:
        tier_code = 'historical_only'
        verdict = '当前清洁 · 仅存历史记录（近12月无新增实质风险，历史风险已过窗口或已移出）'
    else:
        tier_code = 'all_clean'
        verdict = '低风险清洁（当前及历史公开维度均未见异常或涉诉记录）'

    meta = TIER_META[tier_code]
    return {
        'subject_id': sid,
        'enterprise_name': name,
        'evaluated': True,
        'legal_state': legal_state,
        'anomaly_state': anomaly_state,
        'tier_code': tier_code,
        'tier_label': meta['tier_label'],
        'cutoff_date': cut.isoformat(),
        'months': months,
        'verdict': verdict,
        'current_count': len(current_items),
        'historical_count': len(historical_items),
        'current_high_count': current_high_count,
        'current_items': current_items,
        'historical_items': historical_items,
        'dimensions': dimensions,
        'action_hint': meta['action_hint'],
        'evidence_ids': sorted(evidence_ids),
    }


def build_risk_dual_from_records(
    profiles: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]],
    coverage: Sequence[Mapping[str, Any]],
    *,
    as_of: Any = '',
    period: Any = None,
    scope_ids: Sequence[str] | None = None,
    months: int = 12,
) -> dict[str, Any] | None:
    """Compute cohort & per-enterprise dual-track risk stratification from raw views/report arrays."""
    by_sid_name = {
        str(p.get('subject_id')): str(p.get('enterprise_name') or p.get('subject_id') or '')
        for p in profiles
        if isinstance(p, Mapping) and p.get('subject_id')
    }
    if not by_sid_name:
        return None
    allowed_sids = set(scope_ids) if scope_ids is not None else set(by_sid_name)
    allowed_sids &= set(by_sid_name)

    legal_ev: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    anom_ev: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for rec in evidence:
        if not isinstance(rec, Mapping):
            continue
        sid = str(rec.get('subject_id') or rec.get('entity_id') or '')
        if sid not in allowed_sids:
            continue
        pid = rec.get('product_id')
        if pid == LEGAL:
            legal_ev[sid].append(rec)
        elif pid == ANOMALY:
            anom_ev[sid].append(rec)

    legal_cov: dict[str, Mapping[str, Any]] = {}
    anom_cov: dict[str, Mapping[str, Any]] = {}
    for cov in coverage:
        if not isinstance(cov, Mapping):
            continue
        sid = str(cov.get('subject_id') or '')
        if sid not in allowed_sids:
            continue
        pid = cov.get('product_id')
        if pid == LEGAL:
            legal_cov[sid] = cov
        elif pid == ANOMALY:
            anom_cov[sid] = cov

    # Determine whether risk topic was actually queried/observed for at least 1 enterprise
    any_queried = any(
        c.get('state') in ('covered', 'empty', 'error')
        for c in (*legal_cov.values(), *anom_cov.values())
    ) or bool(legal_ev) or bool(anom_ev)
    if not any_queried:
        return None

    ref_date = _parse_ref_date(as_of, period)
    window_start = _parse_window_start(period)
    cut = cutoff_date(months=months, ref_date=ref_date)

    enterprises: list[dict[str, Any]] = []
    applicable_ids: set[str] = set()
    evaluated_ids: set[str] = set()
    error_ids: set[str] = set()
    unqueried_ids: set[str] = set()

    for sid, name in by_sid_name.items():
        lc = legal_cov.get(sid) or {}
        ac = anom_cov.get(sid) or {}
        l_state = str(lc.get('state') or ('covered' if legal_ev.get(sid) else 'not_queried'))
        a_state = str(ac.get('state') or ('covered' if anom_ev.get(sid) else 'not_queried'))
        if sid in allowed_sids and not (l_state == 'not_applicable' and a_state == 'not_applicable'):
            applicable_ids.add(sid)
        item = _evaluate_subject(
            sid,
            name,
            legal_records=legal_ev.get(sid, ()),
            anomaly_records=anom_ev.get(sid, ()),
            legal_state=l_state,
            anomaly_state=a_state,
            legal_reason=str(lc.get('reason') or ''),
            anomaly_reason=str(ac.get('reason') or ''),
            ref_date=ref_date,
            window_start=window_start,
            months=months,
        )
        enterprises.append(item)
        if item['evaluated']:
            evaluated_ids.add(sid)
        elif 'error' in (l_state, a_state):
            error_ids.add(sid)
        else:
            unqueried_ids.add(sid)

    if not evaluated_ids:
        return None

    tier_rank = {code: idx for idx, (code, *_rest) in enumerate(TIER_ORDER)}
    tier_rank['not_evaluated'] = len(TIER_ORDER)
    def _high_volume(row: Mapping[str, Any]) -> int:
        return sum(
            int(item.get('count') or 0)
            for item in (row.get('current_items') or ())
            if isinstance(item, Mapping) and item.get('severity') == 'high'
        )

    def _current_volume(row: Mapping[str, Any]) -> int:
        return sum(
            int(item.get('count') or 0)
            for item in (row.get('current_items') or ())
            if isinstance(item, Mapping)
        )

    enterprises.sort(
        key=lambda row: (
            tier_rank.get(row['tier_code'], 99),
            -_high_volume(row),
            -int(row['current_high_count']),
            -_current_volume(row),
            -int(row['current_count']),
            -int(row['historical_count']),
            row['enterprise_name'],
        )
    )

    tiers: list[dict[str, Any]] = []
    k = len(evaluated_ids)
    for code, label, criteria, action in TIER_ORDER:
        members = [row['subject_id'] for row in enterprises if row['tier_code'] == code]
        rep_names = [row['enterprise_name'] for row in enterprises if row['tier_code'] == code][:3]
        tiers.append({
            'tier_code': code,
            'tier_label': label,
            'criteria': criteria,
            'action_hint': action,
            'count': len(members),
            'share_pct': round(100.0 * len(members) / k, 1) if k else 0.0,
            'subject_ids': sorted(members),
            'representatives': rep_names,
        })

    return {
        'cutoff_date': cut.isoformat(),
        'as_of': ref_date.isoformat(),
        'months': months,
        'total_subjects': len(by_sid_name),
        'applicable_subjects': len(applicable_ids),
        'evaluated_subjects': len(evaluated_ids),
        'unqueried_subjects': len(unqueried_ids),
        'error_subjects': len(error_ids),
        'applicable_ids': sorted(applicable_ids),
        'evaluated_ids': sorted(evaluated_ids),
        'tiers': tiers,
        'enterprises': enterprises,
    }


def build_cohort_risk_dual_track(ctx: Any, *, months: int = 12) -> dict[str, Any] | None:
    """Build cohort dual-track risk stratification from PortfolioFacts (ctx)."""
    risk_scope = set(ctx.scope(LEGAL)) | set(ctx.scope(ANOMALY))
    risk_queried = set(ctx.queried(LEGAL)) | set(ctx.queried(ANOMALY))
    if not risk_scope and not risk_queried:
        return None
    core = ctx.report.get('core_analysis') or {}
    period = (core.get('confirmed_scope') or {}).get('period')
    summary = build_risk_dual_from_records(
        list(ctx.profiles.values()),
        core.get('evidence') or [],
        core.get('coverage') or [],
        as_of=ctx.as_of,
        period=period,
        scope_ids=sorted(risk_scope or risk_queried),
        months=months,
    )
    if summary is None:
        return None
    by_sid = {row['subject_id']: row for row in summary['enterprises']}
    for sid, profile in ctx.profiles.items():
        if sid in by_sid:
            profile['risk_dual_track'] = by_sid[sid]
    return summary


def _join_items(items: Sequence[Mapping[str, Any]], empty_text: str, limit: int = 4) -> str:
    if not items:
        return empty_text
    shown = [str(it.get('label') or it.get('category') or '') for it in items[:limit] if it]
    text = '；'.join(s for s in shown if s)
    if len(items) > limit:
        text += f'（另 {len(items) - limit} 项见明细）'
    return text or empty_text


def build_risk_dual_chapter(ctx: Any, summary: Mapping[str, Any] | None) -> list[tuple[str, str, list[dict[str, Any]]]]:
    """Build the first-class Cohort Compliance & Risk Dual-Track chapter for portfolio reports."""
    if not summary or not summary.get('evaluated_subjects'):
        return []

    applicable = frozenset(summary.get('applicable_ids') or ctx.ids)
    evaluated = frozenset(summary.get('evaluated_ids') or ())
    if not evaluated:
        return []

    cut = summary['cutoff_date']
    k = len(evaluated)
    n = ctx.N
    unqueried = int(summary.get('unqueried_subjects') or 0)
    errors = int(summary.get('error_subjects') or 0)

    tier_by_code = {t['tier_code']: t for t in summary['tiers']}
    high_cnt = tier_by_code['current_high']['count']
    watch_cnt = tier_by_code['current_watch']['count']
    hist_cnt = tier_by_code['historical_only']['count']
    clean_cnt = tier_by_code['all_clean']['count']

    overview_rows = []
    overview_table_rows = []
    for tier in summary['tiers']:
        members = frozenset(tier['subject_ids'])
        rep_str = '、'.join(tier['representatives']) if tier['representatives'] else '—'
        overview_rows.append(
            ctx.row(
                tier['tier_label'],
                members,
                known=evaluated,
                scope=applicable,
                column='风险时效分层',
                note=f"{tier['criteria']}；{tier['action_hint']}",
            )
        )
        overview_table_rows.append([
            tier['tier_label'],
            f"{tier['count']} 家（{tier['share_pct']:.1f}%）",
            tier['criteria'],
            rep_str,
            tier['action_hint'],
        ])

    finding_parts = [
        f'在已核查风险的 {k} 家存量客户（共 {n} 家确权主体，切分点 {cut}）中，'
        f'当前高危/恶化回款预警（优先介入） {high_cnt} 家（{100 * high_cnt / k:.1f}%）、'
        f'近12月一般涉诉观察 {watch_cnt} 家（{100 * watch_cnt / k:.1f}%）、'
        f'当前清洁·仅存历史已结记录 {hist_cnt} 家（{100 * hist_cnt / k:.1f}%）、'
        f'全周期低风险清洁 {clean_cnt} 家（{100 * clean_cnt / k:.1f}%）',
    ]
    if high_cnt and tier_by_code['current_high']['representatives']:
        finding_parts.append(
            '优先介入名单包括：' + '、'.join(tier_by_code['current_high']['representatives'])
        )
    if hist_cnt:
        finding_parts.append(
            f'另有 {hist_cnt} 家近12个月无新增风险、仅留历史已结记录，需与当前恶化风险严格隔离'
        )
    finding = '；'.join(finding_parts) + '。'

    boundary_parts = []
    if unqueried:
        boundary_parts.append(f'{unqueried} 家未核查风险维度')
    if errors:
        boundary_parts.append(f'{errors} 家查询异常')
    boundary_note = (
        ('；'.join(boundary_parts) + '，均不计入有效分母也不按清洁处理。')
        if boundary_parts
        else '全部适用主体均完成风险核查，各层互斥且合计等于有效核查数。'
    )

    risk_sources = []
    for pid, field in (
        (LEGAL, 'enforcementTotal'),
        (LEGAL, 'enforcementList.efCaseCreateTime'),
        (LEGAL, 'edTotal'),
        (LEGAL, 'limitedTotal'),
        (LEGAL, 'jdTotal'),
        (LEGAL, 'jdList.jdPublishDate'),
        (LEGAL, 'caTotal'),
        (LEGAL, 'caList.caPublishDate'),
        (LEGAL, 'caKaitingTotal'),
        (LEGAL, 'caKaitingList.caRelatedCaseNumber'),
        (ANOMALY, 'anomalyCount'),
        (ANOMALY, 'anomalyList.createDate'),
        (ANOMALY, 'anomalyList.removeDate'),
    ):
        if ctx.field(pid, field):
            risk_sources.append((pid, field))
    if not risk_sources:
        risk_sources = [(LEGAL, 'enforcementTotal'), (ANOMALY, 'anomalyCount')]

    overview_panel = panel(
        'compliance-risk-dual-overview',
        '存量客群风险时效分层总览',
        finding,
        rows=overview_rows,
        sources=risk_sources,
        period=f'时间切分点 {cut}（近12个月新增及当前在列存续 vs 12个月前/已移出历史记录）；资料截至 {summary["as_of"]}。',
        interpretation=(
            '将存量客户的当前存续/近12个月恶化风险与历史已结记录双轨拆分：'
            '一方面快速锁定需优先介入回款与授信复核的高危主体，另一方面避免因历史已结案件或已移出经营异常误伤正常优质客户。'
        ),
        limit=(
            f'{boundary_note}本分层仅基于公开诉讼/执行/经营异常的时间与存续状态做客观归类，'
            '不构成综合信用评分或违约概率预测；大企业常态涉诉需结合原被告角色与涉案金额进一步核验。'
        ),
        display='bar',
    )
    overview_panel['proof_table'] = {
        'title': f'存量客群风险时效分层矩阵（有效核查 {k} 家 · 切分点 {cut}）',
        'columns': ['风险时效分层', '企业数与占比', '判定口径与信号边界', '代表企业', '客群处置建议'],
        'rows': overview_table_rows,
    }
    overview_panel['risk_dual_summary'] = {
        'cutoff_date': cut,
        'as_of': summary['as_of'],
        'evaluated_subjects': k,
        'tiers': summary['tiers'],
    }

    # Panel 2: Per-enterprise dual-track ledger + dimension breakdown rows
    eval_enterprises = [row for row in summary['enterprises'] if row['evaluated']]
    cur_enf_ids = {
        row['subject_id']
        for row in eval_enterprises
        if int(((row.get('dimensions') or {}).get('enforcement') or {}).get('current') or 0) > 0
    }
    cur_redline_ids = {
        row['subject_id']
        for row in eval_enterprises
        if any(it.get('category') in ('失信被执行人', '限制高消费') for it in row.get('current_items') or ())
    }
    cur_anom_ids = {
        row['subject_id']
        for row in eval_enterprises
        if int(((row.get('dimensions') or {}).get('anomalies') or {}).get('current') or 0) > 0
    }
    cur_general_ids = {
        row['subject_id']
        for row in eval_enterprises
        if any(it.get('severity') != 'high' for it in row.get('current_items') or ())
    }
    hist_only_ids = frozenset(tier_by_code['historical_only']['subject_ids'])
    hist_any_ids = {
        row['subject_id']
        for row in eval_enterprises
        if int(row.get('historical_count') or 0) > 0
    }

    dim_rows = [
        ctx.row(
            '近12个月新增被执行（高危）',
            cur_enf_ids,
            known=evaluated,
            scope=applicable,
            column='当前/近12月',
            note='按立案日期落在切分点及之后的被执行记录计数。',
        ),
        ctx.row(
            '当前失信/限制高消费红线',
            cur_redline_ids,
            known=evaluated,
            scope=applicable,
            column='当前/近12月',
            note='存在当前有效失信被执行或限制高消费记录的企业。',
        ),
        ctx.row(
            '当前在列/近12月经营异常',
            cur_anom_ids,
            known=evaluated,
            scope=applicable,
            column='当前/近12月',
            note='未见移出日期（当前仍在列）或近12个月新列入经营异常的企业。',
        ),
        ctx.row(
            '近12月一般涉诉/公告动态',
            cur_general_ids,
            known=evaluated,
            scope=applicable,
            column='当前/近12月',
            note='近12个月裁判文书、法院公告、立案或当年案号开庭公告。',
        ),
        ctx.row(
            '含12个月前/已移出历史记录',
            hist_any_ids,
            known=evaluated,
            scope=applicable,
            column='历史已结',
            note=f'其中 {len(hist_only_ids)} 家当前及近12个月清洁、仅存历史记录。',
        ),
    ]

    enterprise_table_rows = []
    for row in eval_enterprises:
        enterprise_table_rows.append([
            row['enterprise_name'],
            row['tier_label'],
            _join_items(row.get('current_items') or (), '当前及近12个月未检出新增实质风险'),
            _join_items(row.get('historical_items') or (), '未检出12个月前历史风险记录'),
            row['action_hint'],
        ])

    detail_finding = (
        f'逐企拆分 {k} 家已核查客户：近12个月新增被执行 {len(cur_enf_ids)} 家、'
        f'当前失信/限高 {len(cur_redline_ids)} 家、当前在列/近12月经营异常 {len(cur_anom_ids)} 家、'
        f'近12月一般涉诉/公告 {len(cur_general_ids)} 家；'
        f'另有 {len(hist_any_ids)} 家留存历史记录（其中 {len(hist_only_ids)} 家当前完全清洁）。'
    )
    detail_panel = panel(
        'compliance-risk-dual-enterprises',
        '逐企当前存续与历史已结风险双轨台账',
        detail_finding,
        rows=dim_rows,
        sources=risk_sources,
        period=f'切分点 {cut}；按风险紧急程度从高到低排列（优先介入 → 一般观察 → 仅存历史 → 全周期清洁）。',
        interpretation='逐企对照“当前存续/近12个月新增”与“历史已结/已移出”两栏，可直接区分回款恶化预警对象与仅存历史背景记录的正常客户。',
        limit='各项风险维度允许同一家企业同时命中多类，维度行之间不可直接相加；明细单类上限为接口披露前 50 条。',
        display='table',
    )
    detail_panel['proof_table'] = {
        'title': f'存量客户逐企风险时效双轨台账（{len(enterprise_table_rows)} 家已核查企业）',
        'columns': [
            '企业名称',
            '风险时效分层',
            '当前存续 / 近12个月新增（优先核验）',
            '历史已结 / 12个月前记录（背景参考）',
            '处置建议',
        ],
        'rows': enterprise_table_rows,
    }

    return [('compliance-risk-dual', '存量客群合规与风险时效分层', [overview_panel, detail_panel])]
