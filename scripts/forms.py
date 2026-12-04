"""Render a local editable form and validate its exported decisions against the frozen roster."""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path

from common import DISCOVERY_EDITION, OVERVIEW_EDITION, ROOT, ROUTES, SkillError, digest

TOPICS = dict(factory='制造与代工', channel='渠道与市场', projects='项目与经营关系', construction='建筑合同', trade='历史外贸', food_chain='餐饮连锁', estore='电商经营', technology='技术与资质', office='办公布局', organization='组织关系', workforce='经营与用工规模', performance='经营变化', listed='上市业务构成', investment='投资布局', promotion='推广触达', website='官网与域名', trademark='商标与品牌', risk='法律与经营风险')
UNIVERSAL_TOPICS = (
    'organization', 'investment', 'workforce', 'performance', 'technology',
    'trademark', 'website', 'promotion', 'projects', 'trade', 'factory',
    'channel', 'estore', 'office',
)
NICHE_TOPICS = ('construction', 'food_chain', 'listed', 'risk')
CAPS = dict(max_targets=100_000, max_calls=100_000, max_page_size=200, max_pages_per_view=10_000, max_child_keys=10_000)
BUSINESS_ERROR = '请写您公司提供的具体产品或服务，例如“生产改性塑料”或“提供对公存款和结算服务”。'


def default_limits(n):
    return dict(max_targets=min(100000, max(n, 1)), max_calls=min(100000, max(n * 7, 12)),
                max_page_size=10, max_pages_per_view=1, max_child_keys=3)


def default_period():
    today = date.today()
    month = (today.replace(day=1) - timedelta(days=1)).isoformat()[:7]
    return dict(start_month=month, end_month=month, observation_cutoff=today.isoformat(), max_months_per_entity=1)


def full_analysis_period(today=None):
    """Multi-year observation window for one-shot universal 10-board deep analysis."""
    ref = today if isinstance(today, date) else date.today()
    start_year = ref.year - 2 if ref.month <= 6 else ref.year - 1
    months = (ref.year - start_year) * 12 + ref.month
    return dict(
        start_month=f'{start_year:04d}-01',
        end_month=f'{ref.year:04d}-{ref.month:02d}',
        observation_cutoff=ref.isoformat(),
        max_months_per_entity=min(120, max(1, months)),
    )


def parse_extra_topics(values):
    """Parse repeatable / comma-separated --include-topics tokens into validated topic keys."""
    if not values:
        return ()
    tokens = []
    for raw in values:
        if not isinstance(raw, str):
            raise SkillError('追加专题参数必须是字符串。')
        for part in re.split(r'[,，\s]+', raw.strip()):
            if part:
                tokens.append(part.strip())
    if not tokens:
        return ()
    chosen = set()
    for token in tokens:
        if token.lower() == 'all':
            chosen.update(TOPICS)
            continue
        if token not in TOPICS:
            raise SkillError(f'未知专题：{token}；可选专题：{", ".join(TOPICS)} 或 all。')
        chosen.add(token)
    return tuple(t for t in TOPICS if t in chosen)


def resolve_full_topics(extra_topics=(), *, base_topics=UNIVERSAL_TOPICS):
    """Merge universal default topics with optional extra topics in deterministic order."""
    base = tuple(t for t in base_topics if t in TOPICS)
    extras = parse_extra_topics(extra_topics)
    merged = set(base) | set(extras)
    ordered = [t for t in UNIVERSAL_TOPICS if t in merged]
    ordered.extend(t for t in TOPICS if t in merged and t not in ordered)
    return tuple(ordered)


def _is_paged_product(product_id):
    fields = ROUTES[product_id].get('inputs', {}).get('fields') or []
    return any(str(field.get('name')) in ('pageIndex', 'pageSize') for field in fields)


def _is_monthly_product(route):
    return ((route.get('time') or {}).get('filter') == 'statsMonth'
            or (route.get('inputs') or {}).get('subject') == 'enterprise_month')


def _is_yearly_product(route):
    return (route.get('time') or {}).get('filter') == 'arYear'


def _estimate_topic_calls(selections, period, cap_limits):
    """Mirror portrait_task.planning.topics call estimation so auto-full plans are executable."""
    start_y, start_m = int(period['start_month'][:4]), int(period['start_month'][5:7])
    end_y, end_m = int(period['end_month'][:4]), int(period['end_month'][5:7])
    month_span = max(0, (end_y - start_y) * 12 + (end_m - start_m) + 1)
    capped_months = max(0, min(month_span, period['max_months_per_entity']))
    years_count = max(0, end_y - start_y + 1)
    capped_years = max(0, min(years_count, period['max_months_per_entity']))
    pages = cap_limits['max_pages_per_view']
    child_keys = cap_limits['max_child_keys']

    product_subjects = {}
    for item in selections:
        for pid in item['product_ids']:
            product_subjects.setdefault(pid, set()).update(item['subject_ids'])
            chain = ROUTES[pid].get('chain')
            if isinstance(chain, dict):
                parent_id = str(chain.get('parent_product_id') or '')
                if parent_id in ROUTES:
                    product_subjects.setdefault(parent_id, set()).update(item['subject_ids'])

    total = 0
    for pid, sids in product_subjects.items():
        route = ROUTES[pid]
        n = len(sids)
        if isinstance(route.get('chain'), dict):
            total += n * child_keys * pages if _is_paged_product(pid) else n * child_keys
        elif _is_monthly_product(route):
            total += n * capped_months
        elif _is_yearly_product(route):
            total += n * capped_years
        elif _is_paged_product(pid):
            total += n * pages
        else:
            total += n
    return total


def build_full_topic_scope(subject_ids, request, *, topics=UNIVERSAL_TOPICS, period=None, topic_max_calls=None):
    """Build a canonical mode='deep' scope covering all confirmed subjects across selected topics."""
    clean_ids = sorted({s for s in subject_ids if isinstance(s, str) and s.strip()})
    if not clean_ids:
        return None
    target_topics = resolve_full_topics((), base_topics=topics)
    if not target_topics:
        raise SkillError('全量分析专题列表为空。')
    chunk_size = 5000
    chunks = [clean_ids[i:i + chunk_size] for i in range(0, len(clean_ids), chunk_size)]
    selections = []
    for idx, chunk in enumerate(chunks, 1):
        cohort_key = '全体已确权客户' if len(chunks) == 1 else f'全体已确权客户-{idx}'
        for topic in target_topics:
            pids = sorted(pid for pid, route in ROUTES.items() if route['topic'] == topic)
            if pids:
                selections.append({
                    'cohort_key': cohort_key,
                    'topic': topic,
                    'subject_ids': chunk,
                    'product_ids': pids,
                })
    if not 1 <= len(selections) <= 100:
        raise SkillError(
            f'全量专题组合数（{len(selections)}）超过单计划 100 条上限；请分批处理名单、改用 --base-only 先做基础画像，或在确认单中分批勾选专题。'
        )
    window = dict(period) if isinstance(period, dict) else full_analysis_period()
    base_limits = dict(request.get('limits') or default_limits(len(clean_ids)))
    base_limits['max_targets'] = min(CAPS['max_targets'], max(int(base_limits.get('max_targets', 1)), len(clean_ids)))
    estimated = _estimate_topic_calls(selections, window, base_limits)
    if topic_max_calls is not None:
        if type(topic_max_calls) is not int or not 1 <= topic_max_calls <= CAPS['max_calls']:
            raise SkillError(f'--topic-max-calls 必须为 1 至 {CAPS["max_calls"]} 之间的整数。')
        chosen_calls = topic_max_calls
    else:
        if estimated > CAPS['max_calls']:
            raise SkillError(
                f'全量专题预计需要 {estimated} 次调用，超过单计划上限 {CAPS["max_calls"]} 次；'
                '请缩小名单规模、改用 --base-only 先做基础画像，或在确认单中分批勾选专题。'
            )
        chosen_calls = min(CAPS['max_calls'], max(estimated, int(base_limits.get('max_calls', 1)), 40))
    topic_limits = limits({**base_limits, 'max_calls': chosen_calls})
    return {
        'business': request['business'],
        'goal': request['goal'],
        'mode': 'deep',
        'auto_full': True,
        'topics': list(target_topics),
        'user_groups': [],
        'models': {'task': 'none'},
        'selections': selections,
        'period': window,
        'limits': topic_limits,
    }


def limits(value):
    if not isinstance(value, dict) or set(value) != set(CAPS):
        raise SkillError('调用上限字段不完整；请重新导出确认单。')
    for k, cap in CAPS.items():
        if type(value[k]) is not int or not 1 <= value[k] <= cap:
            raise SkillError('调用上限超出服务允许范围：' + k)
    return value


def text(value, label, maximum=500):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise SkillError(f'{label}必须填写，最多 {maximum} 字。')
    return value.strip()


# Exact non-answers only: a niche offer does not have to match a known industry.
BUSINESS_PLACEHOLDERS = ('', '-', 'n/a', 'unknown', '其他', '未知', '不知道', '不清楚', '暂未提供',
                         '软件', '贸易', '服务', '产品', '销售', '企业服务', '提供服务', '做生意',
                         '银行', '金融', '金融服务', '找客户', '我想拓客', '找优质客户', '分析客户画像')


def question_business(value):
    return not isinstance(value, str) or value.strip().casefold().rstrip('。.!！') in BUSINESS_PLACEHOLDERS


def form_id(request, snapshot_id):
    return digest([DISCOVERY_EDITION, OVERVIEW_EDITION, request['run_key'], request['input_digest'], request['business'], request['goal'], snapshot_id])


def render_form(path, *, request, snapshot_id=None, views=None, report=None, business_hint=None, suggested_exclusions=None):
    core = (report or {}).get('core_analysis', {})
    views = views or {}
    topics = {key: {'label': label, 'products': {p: r['name'] for p, r in ROUTES.items() if r['topic'] == key}}
              for key, label in TOPICS.items()}
    pending = {r['row_id']: dict(name=r.get('enterprise_name') or r.get('social_credit_code') or r['row_id'], candidates=[])
               for r in views.get('identities', []) if r.get('mapping_status') in ('ambiguous', 'unmatched')}
    for c in views.get('candidates', []):
        if c['row_id'] in pending:
            pending[c['row_id']]['candidates'].append({k:c.get(k) for k in ('candidate_id', 'enterprise_name', 'match_reason')})
    payload = {'run_key': request['run_key'], 'input_digest': request['input_digest'], 'business': request['business'],
               'goal': request['goal'], 'snapshot_id': snapshot_id, 'limits': request['limits'],
               'period': request.get('full_period') or default_period(),
               'local_columns': request.get('local_columns', []), 'topics': topics, 'pending': pending,
               'subjects': {r['subject_id']:r['enterprise_name'] for r in views.get('subjects', []) if r['resolution_status'] in ('confirmed','deduplicated')},
               'suggestions': core.get('recommendations', []), 'cohorts': [r['description'] for r in core.get('cohorts', []) if r.get('description')],
               'row_count':request['row_count']}
    payload['business_placeholders'] = BUSINESS_PLACEHOLDERS
    payload['business_error'] = BUSINESS_ERROR
    payload['business_hint'] = (business_hint or {}).get('observation', '')
    payload['suggested_exclusions'] = list(suggested_exclusions or [])
    payload['confirmed_rows'] = {
        r['row_id']: r.get('enterprise_name') or r.get('social_credit_code') or r['row_id']
        for r in views.get('identities', []) if r.get('subject_id') and r['row_id'] not in pending
    }
    payload['form_id'] = form_id(request, snapshot_id)
    discovery = core.get('dimension_discovery')
    discovery = discovery if isinstance(discovery, dict) else {}
    discovery_patterns = discovery.get('patterns')
    discovery_questions = discovery.get('questions')
    payload['dimension_discovery'] = {
        'patterns': [
            {k: item.get(k) for k in ('title', 'H', 'K', 'N', 'subject_ids', 'evidence_ids', 'finding', 'question', 'limit')}
            for item in (discovery_patterns if isinstance(discovery_patterns, list) else [])
            if isinstance(item, dict)
        ],
        'questions': [
            question.strip()
            for question in (discovery_questions if isinstance(discovery_questions, list) else [])
            if isinstance(question, str) and question.strip()
        ],
    }
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    template = (ROOT / 'scripts/review-form.html').read_text(encoding='utf-8')
    model_form = (ROOT / 'scripts/model-form.js').read_text(encoding='utf-8')
    template = template.replace('@@MODEL_FORM_JS@@', model_form)
    path.write_text(template.replace('@@CONTEXT@@', data), encoding='utf-8')


def validate_submission(answer, request, snapshot_id, views):
    if not isinstance(answer, dict) or answer.get('run_key') != request['run_key'] or answer.get('input_digest') != request['input_digest'] or answer.get('snapshot_id') != snapshot_id:
        raise SkillError('确认单不对应本批名单和当前快照；请使用当前批次最新表单。')
    if answer.get('form_id') != form_id(request, snapshot_id):
        raise SkillError('业务口径或画像分析版本已变更，请使用最新确认单。')
    if question_business(answer.get('business')):
        raise SkillError(BUSINESS_ERROR)
    business = text(answer['business'], '您公司的主要产品或服务')
    goal = text(answer.get('goal') or '识别现有客户的共同特征和差异', '分析目标')
    mode = answer.get('mode')
    result = dict(business=business, goal=goal, mode=mode)
    if snapshot_id is None:
        if mode != 'business':
            raise SkillError('先完成业务说明，再对已确权主体选择专题。')
        return result
    if mode not in ('resolve', 'overview', 'deep', 'model'):
        raise SkillError('请选择核对候选、仅概览、专题深查或在已有数据上建模。')
    if mode == 'overview':
        if answer.get('user_groups') or answer.get('selections') or answer.get('models') not in (None, {}, {'task': 'none'}):
            raise SkillError('基础画像只描述当前名单，不能携带分群、深查或建模请求。')
        return result
    if mode == 'resolve':
        decisions = answer.get('decisions')
        if not isinstance(decisions, list) or not decisions or len(decisions) > 2000:
            raise SkillError('请提交 1 到 2000 个不同名单行的选择。')
        candidates = {(c['row_id'], c['candidate_id']) for c in views['candidates']}
        row_ids = {r['row_id'] for r in views['identities']}
        seen, clean = set(), []
        for d in decisions:
            if not isinstance(d, dict) or d.get('row_id') not in row_ids or d['row_id'] in seen:
                raise SkillError('需核对的行重复或不属于当前快照。')
            seen.add(d['row_id'])
            if d.get('action') == 'select_candidate' and (d['row_id'], d.get('candidate_id')) in candidates:
                clean.append({k:d[k] for k in ('row_id','action','candidate_id')})
            elif d.get('action') == 'exclude' and d.get('reason_code') in ('not_a_customer','duplicate_subject','no_reliable_match','out_of_scope','user_excluded'):
                clean.append({k:d[k] for k in ('row_id','action','reason_code')})
            else:
                raise SkillError('候选不属于该行或排除原因无效。')
        return {**result, 'decisions':clean, 'limits': limits(answer.get('limits', request['limits']))}
    subjects = {r['subject_id'] for r in views['subjects'] if r.get('resolution_status') in ('confirmed','deduplicated')}
    def membership(group):
        if not isinstance(group, dict):
            raise SkillError('请检查客群成员格式。')
        ids = group.get('subject_ids')
        if not isinstance(ids, list) or not ids or len(ids) > 5000 or any(not isinstance(s,str) or s not in subjects for s in ids):
            raise SkillError('客群必须包含当前快照内已核实的企业，单组最多 5000 家。')
        return {'cohort_key':text(group.get('cohort_key'), '客群名',80), 'subject_ids':sorted(set(ids))}
    groups = answer.get('user_groups', [])
    if not isinstance(groups, list) or len(groups) > 100:
        raise SkillError('手动客群数量无效。')
    result['user_groups'] = [membership(g) for g in groups]
    result['models'] = answer.get('models') or {'task':'none'}
    if not isinstance(result['models'], dict) or result['models'].get('task') not in ('none','cluster','association','classify','regress'):
        raise SkillError('建模配置无效。')
    requested = answer.get('selections', [])
    if mode == 'model':
        if requested or result['models']['task'] == 'none':
            raise SkillError('本地建模需要明确的建模目标，且不能附加取数。')
        return result
    if not isinstance(requested, list) or not 1 <= len(requested) <= 100:
        raise SkillError('专题深查须明确指定 1 到 100 个客群与专题组合。')
    checked = []
    for item in requested:
        group = membership(item)
        topic, ids = item.get('topic'), item.get('product_ids')
        if not isinstance(topic, str) or topic not in TOPICS or not isinstance(ids,list) or not ids or any(not isinstance(p,str) or p not in ROUTES or ROUTES[p]['topic'] != topic for p in ids):
            raise SkillError('所选产品与专题不一致。')
        checked.append({**group, 'topic':topic,'product_ids':sorted(set(ids))})
    period = answer.get('period')
    if not isinstance(period, dict) or set(period) != {'start_month','end_month','observation_cutoff','max_months_per_entity'}:
        raise SkillError('请填写完整的历史期间和可知截点。')
    for k in ('start_month','end_month'):
        if not re.fullmatch(r'(?:19|20)\d\d-(?:0[1-9]|1[0-2])', str(period[k])):
            raise SkillError('期间须为 YYYY-MM。')
    try:
        cutoff = date.fromisoformat(period['observation_cutoff'])
    except (TypeError, ValueError):
        raise SkillError('可知截点须是有效日期。') from None
    if not period['start_month'] <= period['end_month'] <= cutoff.isoformat()[:7] or cutoff > date.today():
        raise SkillError('起止月顺序不符，或期间/可知截点晚于可用历史日期。')
    if type(period['max_months_per_entity']) is not int or not 1 <= period['max_months_per_entity'] <= 120:
        raise SkillError('每企业月份上限必须在 1 至 120 内。')
    return {**result,'selections':checked,'period':period,'limits':limits(answer.get('limits', request['limits']))}
