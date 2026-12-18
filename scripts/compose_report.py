#!/usr/bin/env python3
"""Compose a cohort portrait from a private roster and immutable MCP snapshots."""
from __future__ import annotations

import argparse
import asyncio
import fcntl
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from common import DISCOVERY_EDITION, OVERVIEW_EDITION, OUTPUT, ROOT, ROUTES, VIEWS, SkillError, digest, now, output_path, read_json, write_json
from forms import (
    TOPICS, UNIVERSAL_TOPICS, _estimate_topic_calls, build_full_topic_scope,
    default_limits, form_id, full_analysis_period, limits, parse_extra_topics,
    question_business, render_form, resolve_full_topics, text, validate_submission,
)
from intake import detect_suspect_rows, identity_rows, load_roster, roster_business_hint


def parser():
    p = argparse.ArgumentParser(description='存量客户画像：本地预检、名单确权、业务确认与可复核交付')
    p.add_argument('--input', type=Path, help='新批次的 CSV / XLSX；续办只需 --run')
    p.add_argument('--run', help='本 Skill output/ 下的批次名；默认生成独立批次')
    p.add_argument('--business', help='您公司的主要产品或服务，不是名单里企业的业务')
    p.add_argument('--goal', help='本次要验证的业务问题')
    p.add_argument('--sheet')
    p.add_argument('--name-column')
    p.add_argument('--credit-column')
    p.add_argument('--local-column', action='append', default=[], help='明确允许留在本机的附加列；可重复')
    p.add_argument('--allow-model-file', type=Path, action='append', default=[], help='明确授权的额外本地建模文件；与确认单路径对应')
    p.add_argument('--max-calls', type=int, help='基础阶段的参考调用数（仅统计提示，不做硬性拦截）')
    p.add_argument('--topic-max-calls', type=int, help='全量十板块专题阶段的参考调用数（默认按主体数与专题数自动统计，不做硬性拦截）')
    p.add_argument('--base-only', action='store_true', help='仅执行基础确权（工商/标签/指标）并输出轻量基础画像，不自动拉取全量十板块专题')
    p.add_argument('--include-topics', action='append', default=[], help='在默认通用十板块全量基础上追加冷门专项（如 construction,food_chain,listed,risk 或 all）；可重复')
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--live', action='store_true', help='允许本次自动执行基础确权与全量十板块专题取数并直接输出完整分析报告（加 --base-only 则只跑基础画像）')
    mode.add_argument('--dry-run', action='store_true', help='只做本地预检（默认），不接触 MCP')
    action = p.add_mutually_exclusive_group()
    action.add_argument('--overview', action='store_true', help='从基础证据提炼本批核心问题，不追加专题')
    action.add_argument('--submit', type=Path, help='提交表单导出的 JSON')
    action.add_argument('--review-snapshot', metavar='SNAPSHOT', help='用当前产品目录离线重开本批已保存快照的深查表单，不取数')
    action.add_argument('--publish-snapshot', metavar='SNAPSHOT', help='离线按已冻结的同期间范围发布完整画像，补页不缩小原客群')
    action.add_argument('--publish-partial', action='store_true', help='离线按本批已封存的部分/中断快照交付报告（保留 uncertain 账本记录，不重发查询）')
    action.add_argument('--from-report', type=Path, help='从本批已冻结的基础或深查 report.json 离线重编，不读取账本或取数')
    p.add_argument('--skip-uncertain', action='store_true', help='与 --live 同用：若此前阶段因单笔计费未知中断，保留该 uncertain 派发不重发并续跑其余主体')
    p.add_argument('--exclude-suspects', action='store_true', help='显式排除预检识别的疑似无效/测试/删除标记行（默认不静默删除，先给建议清单）')
    p.add_argument('--out-dir', type=Path, help='--from-report 专用：同批次内的新目录，禁止覆盖旧件')
    p.add_argument('--output', type=Path, help='JSON 文件名或本批次内的路径')
    p.add_argument('--report-output', type=Path, help='本批次内报告路径；默认产出 HTML 看板、Word 专报 (.docx) 与冻结 JSON')
    p.add_argument('--markdown-only', action='store_true', help='仅生成 JSON/Markdown（离线轻量校验模式，无需 Node.js）')
    p.add_argument('--pdf', action='store_true', help='兼容参数：额外生成 PDF（V3 默认不输出 PDF）')
    return p


def short_hash(value):
    return digest(value)[7:27]


def _patharg(path):
    if not path.is_absolute() and path.parts[0] == 'output':
        return ROOT / path
    return path


def run_directory(a):
    key = a.run
    if not key and a.submit:
        doc = read_json(a.submit)
        key = doc.get('run_key') if isinstance(doc, dict) else None
        if not key:
            raise SkillError('确认单缺少批次名。')
    for path in (a.output, a.report_output):
        if path and len(path.parts) > 1:
            relative = output_path(_patharg(path)).relative_to(OUTPUT.resolve())
            if len(relative.parts) < 2:
                raise SkillError('请使用 output/<批次名>/ 下的输出路径。')
            if key and key != relative.parts[0]:
                raise SkillError('输出必须位于当前批次目录中。')
            key = relative.parts[0]
    key = key or ('portrait-' + now()[:10] + '-' + secrets.token_hex(4))
    if not isinstance(key, str) or not re.fullmatch(r'[\w-]{1,80}', key):
        raise SkillError('批次名只允许字母、数字、汉字、下划线和连字符。')
    return output_path(OUTPUT / key)


@contextmanager
def locked_run(run):
    run.mkdir(parents=True, exist_ok=True, mode=0o700)
    state = run / '.state'
    state.mkdir(mode=0o700, exist_ok=True)
    with (state / 'lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SkillError('该批次正在处理；请稍后使用同一 --run 继续。') from None
        yield state


def intake(a, run, state):
    request_path, roster_path = state / 'request.json', state / 'roster.json'
    rows = None
    if a.input:
        rows = load_roster(a.input, sheet=a.sheet, name_column=a.name_column, credit_column=a.credit_column,
                           local_columns=a.local_column)
    if request_path.exists():
        req = read_json(request_path)
        if rows is not None and digest(rows) != req['input_digest']:
            raise SkillError('本批名单已冻结。更换名单或授权列请另建批次。')
        if a.max_calls is not None and req['limits']['max_calls'] != a.max_calls:
            req['limits'] = limits({**req['limits'], 'max_calls': a.max_calls})
            write_json(request_path, req)
        if a.business and req['business'] and req['business'] != a.business.strip():
            raise SkillError('已冻结的批次不能用命令行改业务线；请使用确认单或另开批次。')
        if a.goal and req['goal'] and req['goal'] != a.goal.strip():
            raise SkillError('分析目标已冻结；请通过确认单调整。')
        if a.business and not req['business']:
            req['business'] = text(a.business, '您公司的主要产品或服务')
            write_json(request_path, req)
        return req, rows if rows is not None else read_json(roster_path)
    if rows is None:
        raise SkillError('新批次必须提供 --input CSV/XLSX。')
    caps = default_limits(len(rows))
    if a.max_calls is not None:
        caps['max_calls'] = a.max_calls
    req = dict(run_key=run.name, row_count=len(rows), input_digest=digest(rows), local_columns=a.local_column,
               business=text(a.business,'您公司的主要产品或服务') if a.business else '', goal=text(a.goal,'分析目标') if a.goal else '从名单提炼高共识客户共性与业务方向，锁定目标客群群体及筛选口径',
               batch_key='batch_' + secrets.token_hex(12), limits=limits(caps), created_at=now())
    write_json(roster_path, rows)
    write_json(request_path, req)
    return req, rows


def meta(request, current, *, stage, live, scope=None):
    scope = scope or {}
    history = current.get('history', [])
    if stage == 'overview':
        history = [r for r in history if r.get('stage') in ('base', 'resolution')]
        return {'run_key': request['run_key'], 'business': request['business'], 'goal': request['goal'], 'stage': stage,
                'mode': 'live' if live else 'dry-run', 'snapshot_id': current.get('snapshot_id'),
                'generated_at': now(), 'complete': bool(history and all(r.get('complete') for r in history)),
                'run_history': history}
    return {'run_key':request['run_key'], 'business':request['business'], 'goal':request['goal'],
            'mode':'live' if live else 'dry-run', 'stage':stage,'snapshot_id':current.get('snapshot_id'),
            'generated_at':now(), 'complete': bool(history and all(r.get('complete') for r in history)),
            'period':scope.get('period', current.get('period')), 'selections':scope.get('selections', current.get('selections', [])),
            'user_groups':scope.get('user_groups', current.get('user_groups', [])), 'models':scope.get('models', {'task':'none'}),
            'run_history':history, 'local_columns':list(request['local_columns'])}


def _saved_scope(state, current):
    """Only combine scopes actually executed on this lineage and in the same window."""
    period = current.get('period')
    sources, selections, groups = [], {}, {}
    for step in current['history']:
        if step['stage'] != 'topics':
            continue
        sid = step['snapshot_id']
        saved = current if sid == current['snapshot_id'] else read_json(
            state / 'enriched' / (short_hash(sid) + '.json'))
        if saved.get('snapshot_id') != sid or saved.get('root_snapshot') != current.get('root_snapshot'):
            raise SkillError('专题确认记录与快照链不一致；未合并其他名单或生成报告。')
        if saved.get('period') != period:
            continue
        sources.append(sid)
        for item in saved.get('selections', []):
            key = (item['cohort_key'], item['topic'], tuple(sorted(item['product_ids'])))
            selections.setdefault(key, set()).update(item['subject_ids'])
        for group in saved.get('user_groups', []):
            groups.setdefault(group['cohort_key'], set()).update(group['subject_ids'])
    return {'mode': 'saved_scopes', 'models': {'task': 'none'}, 'period': period,
            'scope_snapshots': sources,
            'selections': [{'cohort_key': k, 'topic': t, 'product_ids': list(p), 'subject_ids': sorted(ids)}
                           for (k, t, p), ids in selections.items()],
            'user_groups': [{'cohort_key': k, 'subject_ids': sorted(ids)} for k, ids in groups.items()]}


def _preview_call_estimate(request, views=None):
    confirmed_ids = [
        r['subject_id'] for r in (views or {}).get('subjects', [])
        if r.get('resolution_status') in ('confirmed', 'deduplicated') and r.get('subject_id')
    ]
    n = len(confirmed_ids) or int(request.get('row_count') or 0)
    sample_ids = confirmed_ids if confirmed_ids else [f'subj_{i:012d}' for i in range(1, n + 1)]
    window = request.get('full_period') or full_analysis_period()
    cap_limits = dict(request.get('limits') or default_limits(n))
    def _est(topics):
        sels = [
            {'cohort_key': '全体', 'topic': t, 'subject_ids': sample_ids,
             'product_ids': sorted(pid for pid, r in ROUTES.items() if r['topic'] == t)}
            for t in topics
        ]
        sels = [s for s in sels if s['product_ids']]
        return _estimate_topic_calls(sels, window, cap_limits) if sels and sample_ids else 0
    base_calls = max(n * 4, 1) if n else 0
    univ_calls = _est(UNIVERSAL_TOPICS)
    all_calls = _est(tuple(TOPICS))
    return {
        'subject_count': n,
        'base_calls': base_calls,
        'full_universal_calls': univ_calls,
        'full_all_calls': all_calls,
    }


def draft(run, request, current, views=None, build=None, *, rows=()):
    sid = current.get('snapshot_id')
    hint = roster_business_hint(rows) if not sid and question_business(request['business']) else None
    suspects = detect_suspect_rows(rows) if rows and not sid else []
    directory = run / 'forms' / form_id(request,sid)[7:27]
    if sid:
        directory = directory / ('catalog-' + short_hash(ROUTES))
    page = directory / 'review.html'
    if not page.exists():
        render_form(page, request=request, snapshot_id=sid, views=views, report=build() if build else None,
                    business_hint=hint, suggested_exclusions=suspects)
    est = _preview_call_estimate(request, views)
    reminder = (
        f"预计调用统计：基础查证约 {est['base_calls']} 次、通用十板块全量深查约 {est['full_universal_calls']} 次"
        f"（含全部冷门专项约 {est['full_all_calls']} 次；仅统计提示，不做硬性限制）。"
        "请直接在对话中确认业务与范围后执行，无需下载确认单 JSON。"
    )
    return {'run':run.name, 'status':'awaiting_scope' if sid else 'awaiting_business', 'form':str(page),
            'snapshot_id':sid, 'row_count':request['row_count'], 'subject_count':len((views or {}).get('subjects', [])),
            'call_estimate': est, 'reminder': reminder,
            **({'business_hint': hint} if hint else {}),
            **({'suggested_exclusions': suspects} if suspects else {})}


def _outputs(a, run, folder):
    def dest(arg, default, suffixes):
        p = folder / default if arg is None else (folder / arg if len(arg.parts)==1 else _patharg(arg))
        p = output_path(p, run)
        if p.is_relative_to(run / '.state') or p.is_relative_to(run / 'forms') or p.suffix.lower() not in suffixes:
            raise SkillError('输出扩展名或路径无效，不得写入状态或表单目录。')
        return p
    document = dest(a.report_output, 'report.html', {'.html', '.docx', '.md'})
    paths = {'json': dest(a.output, 'report.json', {'.json'})}
    if a.markdown_only:
        paths['md'] = document.with_suffix('.md')
    else:
        paths.update(html=document.with_suffix('.html'), docx=document.with_suffix('.docx'))
        if a.pdf:
            paths['pdf'] = document.with_suffix('.pdf')
    return paths


def public_scope(scope):
    settings = scope.get('models', {})
    if not settings.get('files'):
        return scope
    sources = [{k: v for k, v in source.items() if k != 'path'} for source in settings['files']]
    return {**scope, 'models': {**settings, 'files': sources}}


def _write_bundle(report, paths):
    import pathlib as _ndg_pl, sys as _ndg_sys
    _ndg_dir = str(_ndg_pl.Path(__file__).resolve().parent)
    if _ndg_dir not in _ndg_sys.path:
        _ndg_sys.path.insert(0, _ndg_dir)
    from no_data_guard import abort_if_no_data as _abort_if_no_data
    _abort_if_no_data(report, domain_slug="customer-cohort-profile-skill", domain_label="存量客户群体画像")
    from render_report import publish
    write_json(paths['json'], report)
    publish(
        report,
        html_path=paths.get('html'),
        docx_path=paths.get('docx'),
        md_path=paths.get('md'),
        xlsx_path=paths.get('xlsx'),
        pdf_path=paths.get('pdf'),
    )


def _recompile_target(run, source, path):
    target = output_path(run / path if len(path.parts) == 1 else _patharg(path), run)
    if (target == run or target.relative_to(run).parts[0] in ('.state', 'forms')
            or target.exists() or source.is_relative_to(target)):
        raise SkillError('新报告必须写入本批次下尚不存在的独立目录，不覆盖历史交付。')
    return target


def _recompile_overview(frozen, checksum):
    from analysis import BASE_PRODUCT_IDS, refresh_quality
    from overview_questions import write_overview

    core, subject, data = (frozen.get(k) for k in ('core_analysis', 'subject', 'data_source'))
    if not all(isinstance(item, dict) for item in (core, subject, data, frozen.get('caliber'))):
        raise SkillError('基础报告缺少统计、名单或溯源结构。')
    if core.get('portfolio_article'):
        raise SkillError('这已经是重编的研究报告；请用 render_report.py 直接重渲染冻结结论。')
    if (data.get('stage') != 'overview' or data.get('snapshot_id') != subject.get('snapshot_id')
            or any(core.get(k) for k in ('topics', 'cohorts', 'models', 'local_labels', 'portfolio_chapters'))):
        raise SkillError('基础报告的快照或范围不一致，未重编。')
    profiles = core.get('profiles')
    if not all(isinstance(core.get(k), list) for k in ('profiles', 'mappings', 'evidence', 'coverage')):
        raise SkillError('基础报告缺少冻结的主体、名单映射、证据或覆盖记录。')
    ids = {p.get('subject_id') for p in profiles if isinstance(p, dict) and p.get('subject_id')}
    if len(ids) != len(profiles) or len(ids) != subject.get('enterprise_count'):
        raise SkillError('基础报告的独立企业数与名单不一致。')
    if any(not isinstance(row, dict) or row.get('product_id') not in BASE_PRODUCT_IDS
           for key in ('evidence', 'coverage') for row in core[key]):
        raise SkillError('基础报告混有非基础产品记录，未重编。')
    data.update(analysis_edition=OVERVIEW_EDITION, analysis_mode='offline',
                source_file_sha256=checksum, generated_at=now())
    report = refresh_quality(write_overview(frozen))
    comparison = core.get('offer_roster')
    if comparison and comparison.get('study_title') and comparison.get('rows'):
        from materials_manuscript import build_materials_research

        return build_materials_research(report)
    from portfolio_board_modeling import build_universal_overview_research

    return build_universal_overview_research(report)


def _from_report(a):
    if (a.live or a.input or a.business or a.goal or a.local_column or a.allow_model_file or
            a.max_calls is not None or a.topic_max_calls is not None or a.base_only or a.include_topics or
            a.output or a.report_output or a.sheet or a.name_column or a.credit_column):
        raise SkillError('--from-report 只读取一份冻结报告；不接受取数、改业务、训练或改名单选项。')
    source = output_path(_patharg(a.from_report))
    parts = source.relative_to(OUTPUT.resolve()).parts
    if len(parts) < 2 or source.suffix.lower() != '.json' or (a.run and a.run != parts[0]):
        raise SkillError('请指定同一批次 output/ 下已有的 report.json。')
    run = OUTPUT.resolve() / parts[0]
    target = _recompile_target(run, source, a.out_dir) if a.out_dir is not None else None
    payload = source.read_bytes()
    checksum = hashlib.sha256(payload).hexdigest()
    try:
        frozen = json.loads(payload)
    except (UnicodeError, ValueError):
        raise SkillError('冻结报告不是有效的 JSON。') from None
    del payload
    subject = frozen.get('subject') if isinstance(frozen, dict) else None
    if not isinstance(subject, dict) or subject.get('run_key') != run.name:
        raise SkillError('冻结报告与批次名不符，未生成报告。')
    if subject.get('stage') == 'overview':
        report = _recompile_overview(frozen, checksum)
    else:
        from portfolio_report import build_portfolio
        report = build_portfolio(frozen, source_file_sha256=checksum)
    if target is None:
        target = _recompile_target(run, source, Path(report['title']))
    del frozen
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.recompile-', dir=target.parent) as tmp:
        bundle = Path(tmp) / 'bundle'
        paths = _outputs(a, run, bundle)
        _write_bundle(report, paths)
        # All formats are siblings. An existing populated directory cannot be replaced by rename.
        if target.exists():
            raise SkillError('目标目录已存在；未覆盖已有文件。')
        bundle.rename(target)
    return {'status': 'delivered', 'mode': 'offline', 'snapshot_id': report['subject']['snapshot_id'],
            'subject_count': report['subject']['enterprise_count'], 'source_file_sha256': checksum,
            'files': {k: str(target / p.name) for k, p in paths.items()}}


def deliver(a, run, request, rows, views, metadata, scope):
    from analysis import build_report, refresh_quality
    basic = metadata['stage'] == 'overview'
    portfolio = not basic and scope.get('mode') in ('deep', 'saved_scopes')
    if portfolio:
        from portfolio_report import EDITION, build_portfolio
        edition = EDITION
    else:
        edition = OVERVIEW_EDITION if basic else DISCOVERY_EDITION
    signature = short_hash(['v3-html-docx-json', edition, request['input_digest'], metadata['snapshot_id'], metadata['business'], metadata['goal'],
                            metadata['mode'], scope, a.markdown_only, a.pdf, str(a.output or ''), str(a.report_output or '')])
    folder = run / 'deliveries' / signature
    manifest = folder / 'manifest.json'
    if manifest.exists():
        receipt = read_json(manifest)
        if not all(Path(p).is_file() for p in receipt['files'].values()):
            raise SkillError('已归档交付物有缺失；请用保留的 JSON 独立重渲染，不重新取数。')
        return receipt
    paths = _outputs(a,run,folder)
    if any(p.exists() or p == manifest for p in paths.values()):
        raise SkillError('指定文件已存在或与交付清单同名；不会覆盖历史交付物。')
    visible = public_scope(scope)
    settings = scope.get('models', {'task': 'none'})
    report = build_report(rows, views, {**metadata, 'models': visible.get('models', {'task': 'none'})})
    if settings['task'] != 'none':
        from modeling import evaluate
        report['core_analysis']['models'] = evaluate(report, rows, settings)
        refresh_quality(report)
    report['data_source']['snapshot_id'] = metadata['snapshot_id']
    report['data_source']['analysis_edition'] = edition
    report['data_source']['analysis_mode'] = metadata['mode']
    history_fields = ('stage', 'run_id', 'snapshot_id', 'state', 'complete')
    if not basic:
        history_fields += ('calls_used', 'products', 'products_queried', 'counts', 'warnings')
    report['data_source']['run_history'] = [
        {k: r[k] for k in history_fields if k in r}
        for r in metadata['run_history']
    ]
    report['core_analysis']['confirmed_scope'] = visible
    if portfolio:
        report = build_portfolio(report)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix='.publish-', dir=folder) as tmp:
        stage = {kind: Path(tmp) / target.name for kind, target in paths.items()}
        _write_bundle(report, stage)
        for key, dest in paths.items():
            dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.replace(stage[key], dest)
    # Also place user-friendly V3 named copies at the top of the run directory alongside archived deliveries/<signature>/
    import shutil
    safe_proj = re.sub(r'[\\/:*?"<>|\s]+', '_', str(run.name or '客群画像')).strip('_') or '客群画像'
    named_files: dict[str, str] = {}
    for key, dest in paths.items():
        if dest.is_file() and dest.suffix.lower() in ('.html', '.docx'):
            friendly = run / f'存量客户多维画像报告_{safe_proj}{dest.suffix.lower()}'
            shutil.copy2(dest, friendly)
            named_files[key] = str(friendly)
        elif key == 'json' and dest.is_file():
            friendly = run / 'report.json'
            shutil.copy2(dest, friendly)
            named_files[key] = str(friendly)
    if not a.markdown_only:
        for retired_ext in ('.md', '.pdf', '.xlsx'):
            if retired_ext.lstrip('.') not in paths:
                stale = run / f'存量客户多维画像报告_{safe_proj}{retired_ext}'
                stale.unlink(missing_ok=True)
    receipt = {'run':run.name, 'status':'dry_run' if metadata['mode']=='dry-run' else 'delivered',
               'snapshot_id':metadata['snapshot_id'], 'complete':metadata['complete'], 'row_count':len(rows),
               'subject_count': len(report['core_analysis']['profiles']), 'files':{k:str(p) for k,p in paths.items()},
               'named_files': named_files}
    write_json(manifest, receipt)
    return receipt


def check_model_files(settings, allowed):
    files = settings.get('files', [])
    if not isinstance(files, list):
        raise SkillError('附加建模文件必须是列表。')
    whitelist = {p.resolve() for p in allowed}
    for source in files:
        if not isinstance(source, dict) or not isinstance(source.get('path'), str) or Path(source['path']).expanduser().resolve() not in whitelist:
            raise SkillError('附加文件只可读取通过 --allow-model-file 显式授权的路径。')


def _preflight_live_batch(a, state):
    if a.live:
        from portrait_task import assert_live_batch
        assert_live_batch(state)


async def run_workflow(a, run, state):
    if a.base_only and (a.include_topics or a.topic_max_calls is not None):
        raise SkillError('--base-only 不自动执行专题深查，不能与 --include-topics 或 --topic-max-calls 同用。')
    if a.include_topics:
        parse_extra_topics(a.include_topics)
    # Read-only admission under the batch lock, ahead of intake/form mutations
    # or opening an MCP session.
    _preflight_live_batch(a, state)
    req, rows = intake(a,run,state)
    def cohort_ref(key):
        return 'grp_' + short_hash([req['batch_key'], key])

    def relabel(view_data, labels):
        for subject in view_data['subjects']:
            if subject.get('cohort_keys'):
                subject['cohort_keys'] = [labels.get(k, k) for k in subject['cohort_keys']]

    latest = state / 'latest.json'
    current = read_json(latest) if latest.exists() else {}
    root_snapshot = current.get('snapshot_id')
    views = {name: [] for name in VIEWS}
    answer = read_json(a.submit) if a.submit else None
    replay = state / ('submitted-' + short_hash([answer, a.markdown_only, a.pdf, str(a.output or ''), str(a.report_output or '')]) + '.json') if answer else None
    if replay and replay.exists():
        return read_json(replay)
    archive = a.review_snapshot if a.review_snapshot is not None else a.publish_snapshot
    requested_snapshot = archive if archive is not None else (answer.get('snapshot_id') if isinstance(answer, dict) else None)
    if requested_snapshot is not None and requested_snapshot != root_snapshot:
        previous = state / 'enriched' / (short_hash(requested_snapshot) + '.json')
        if previous.is_file():
            ref = read_json(previous)
            if ref.get('root_snapshot') == root_snapshot and ref.get('snapshot_id') == requested_snapshot:
                current = ref
    if archive is not None and (not current or current['snapshot_id'] != archive):
        raise SkillError('本批次没有该快照的已保存结果；不会联网或改用基础快照。')
    if current:
        from workflow import load_phase
        views, _ = load_phase(state / current['phase'])
        relabel(views, current.get('cohort_labels', {}))
    async def overview():
        base, base_views = current, views
        if current.get('root_snapshot'):
            # The user can choose "only the basics" on a previously enriched
            # form. Never borrow its period, scoped groups, or acquired topics.
            base = read_json(latest)
            if base.get('snapshot_id') != current['root_snapshot']:
                raise SkillError('当前名单的基础快照与专题确认单不一致；未交付其他名单的数据。')
            base_views, _ = load_phase(state / base['phase'])
        metadata = meta(req, base, stage='overview', live=bool(base) or a.live)
        res = await asyncio.to_thread(deliver, a, run, req, rows, base_views, metadata, {'mode': 'overview'})
        if not base and not a.live:
            est = _preview_call_estimate(req)
            res = {
                **res,
                'call_estimate': est,
                'reminder': (
                    f"预计调用统计：基础查证约 {est['base_calls']} 次、通用十板块全量深查约 {est['full_universal_calls']} 次"
                    f"（含全部冷门专项约 {est['full_all_calls']} 次；仅统计提示，不做硬性限制）。"
                    "请直接在对话中确认后加 --live 执行，无需下载确认单 JSON。"
                ),
            }
            suspects = detect_suspect_rows(rows)
            if suspects:
                res = {**res, 'suggested_exclusions': suspects}
        return res

    if a.publish_partial:
        from workflow import load_partial_snapshot
        p_views, p_meta = load_partial_snapshot(state)
        if p_meta.get('stage') == 'topics' and req.get('full_period'):
            confirmed_ids = sorted(
                r['subject_id'] for r in p_views.get('subjects', [])
                if r.get('resolution_status') in ('confirmed', 'deduplicated') and r.get('subject_id')
            )
            p_scope = build_full_topic_scope(
                confirmed_ids, req, topics=tuple(req.get('full_topics') or UNIVERSAL_TOPICS),
                period=req['full_period'],
            )
            if p_scope:
                p_labels = {**current.get('cohort_labels', {}),
                            **{cohort_ref(s['cohort_key']): s['cohort_key'] for s in p_scope['selections']}}
                relabel(p_views, p_labels)
                partial_current = {
                    'snapshot_id': p_meta['snapshot_id'],
                    'phase': p_meta.get('phase') or current.get('phase'),
                    'history': [*(current.get('history') or []), p_meta] if not any(
                        h.get('snapshot_id') == p_meta['snapshot_id'] for h in (current.get('history') or [])
                    ) else list(current.get('history') or []),
                    'selections': p_scope['selections'],
                    'period': p_scope['period'],
                    'user_groups': [],
                    'root_snapshot': root_snapshot,
                }
                metadata = meta(req, partial_current, stage='final', live=True, scope=p_scope)
                metadata['complete'] = False
                receipt = await asyncio.to_thread(
                    deliver, a, run, req, rows, p_views, metadata, {**p_scope, 'partial_recovery': True}
                )
                receipt['partial_recovery'] = True
                receipt['uncertain_dispatches'] = int(p_meta.get('uncertain_dispatches') or 0)
                receipt['warnings'] = list(p_meta.get('warnings') or [])
                return receipt
        relabel(p_views, current.get('cohort_labels', {}))
        partial_current = {
            'snapshot_id': p_meta['snapshot_id'],
            'phase': p_meta.get('phase') or current.get('phase'),
            'history': [*(current.get('history') or []), p_meta] if not any(
                h.get('snapshot_id') == p_meta['snapshot_id'] for h in (current.get('history') or [])
            ) else list(current.get('history') or []),
        }
        metadata = meta(req, partial_current, stage='overview', live=True)
        metadata['complete'] = False
        receipt = await asyncio.to_thread(deliver, a, run, req, rows, p_views, metadata, {'mode': 'overview', 'partial_recovery': True})
        receipt['partial_recovery'] = True
        receipt['uncertain_dispatches'] = int(p_meta.get('uncertain_dispatches') or 0)
        receipt['warnings'] = list(p_meta.get('warnings') or [])
        return receipt

    if a.publish_snapshot is not None:
        if not current.get('root_snapshot'):
            return await overview()
        scope = _saved_scope(state, current)
        metadata = meta(req, current, stage='final', live=True, scope=scope)
        return await asyncio.to_thread(deliver, a, run, req, rows, views, metadata, scope)
    def review_current():
        from analysis import build_report
        def build():
            scope = _saved_scope(state, current) if current.get('root_snapshot') else None
            return build_report(rows, views, meta(req, current, stage='review', live=True, scope=scope))
        return draft(run, req, current, views, build)

    if a.review_snapshot is not None:
        return review_current()
    # A transient transport failure must not invalidate the original business form.
    business_memo = state / 'business-submission.json'
    resumed_business = False
    if isinstance(answer, dict) and answer.get('mode') == 'business' and business_memo.exists():
        approved = read_json(business_memo)
        resumed_business = (approved['digest'] == digest(answer) and approved['scope']['business'] == req['business']
                            and approved['scope']['goal'] == req['goal'])
    if resumed_business:
        scope = approved['scope']
    else:
        scope = validate_submission(answer, req, current.get('snapshot_id'), views) if answer is not None else {}
    mode = scope.get('mode') or ('overview' if a.overview else None)
    if scope:
        if mode == 'business' and not a.live:
            raise SkillError('业务表单已填写；要开始全量分析请加 --live（仅做基础画像请另加 --base-only）。本次未发起查询。')
        check_model_files(scope.get('models',{}), a.allow_model_file)
        changed = (scope['business'],scope['goal']) != (req['business'],req['goal'])
        if mode == 'business' and not resumed_business:
            write_json(business_memo, {'digest': digest(answer), 'scope': scope})
        req.update(business=scope['business'], goal=scope['goal'])
        write_json(state / 'request.json', req)
        if changed and current and mode != 'overview':
            return review_current()
    if question_business(req['business']):
        return draft(run, req, {}, rows=rows)
    if not current and not a.live:
        return await overview()
    if mode in ('resolve','deep') and not a.live:
        raise SkillError('已选新的确权或深查范围；要发起数据查询请显式指定 --live。')
    roster_rows = None if current else identity_rows(rows, exclude_suspects=bool(a.exclude_suspects))
    if not current and not roster_rows:
        return await overview()
    auto_full = bool(a.live and not a.base_only and mode in (None, 'business', 'resolve'))
    if not current or mode in ('resolve', 'deep') or auto_full:
        from mcp_client import connect
        from portrait_task import open_task
        from workflow import execute_stage, phase_has_failed_billing_unknown, stage

        async def _run_stage(task, op, args, *, hash_scope=None):
            phase = 'phases/' + op + '-' + short_hash(args)
            if a.skip_uncertain and phase_has_failed_billing_unknown(state / phase):
                # Safe continuation without deleting ledger or re-sending uncertain dispatches:
                # create a new continuation phase on the SAME roster & ledger so all done dispatches
                # are reused at 0 cost and locked uncertain rows are skipped without re-dispatching.
                cont_idx = 1
                while (state / f'phases/{op}-cont{cont_idx}-{short_hash(args)}').exists():
                    cont_idx += 1
                if op == 'base':
                    args = {**args, 'business_scope_hash': digest([req['business'], req['goal'], f'skip_uncertain:{cont_idx}'])}
                elif op == 'topics':
                    args = {**args, 'analysis_scope_hash': digest([hash_scope, f'skip_uncertain:{cont_idx}'])}
                phase = f'phases/{op}-cont{cont_idx}-{short_hash(args)}'
            stage_views, stage_result = await execute_stage(task, op, args, state / phase)
            return stage_views, stage_result, phase

        async with connect() as client, open_task(client, state, live=a.live) as task:
            if not current:
                roster = await stage(task, roster_rows, req['batch_key'])
                args = dict(roster_id=roster, business_scope_hash=digest([req['business'], req['goal']]), limits=req['limits'])
                views, stage_result, phase = await _run_stage(task, 'base', args)
                current = {'snapshot_id': stage_result['snapshot_id'], 'phase': phase, 'history': [stage_result],
                           'selections': [], 'period': None, 'user_groups': []}
                root_snapshot = current['snapshot_id']
                write_json(latest, current)
            elif mode == 'resolve':
                args = dict(snapshot_id=current['snapshot_id'], decisions=scope['decisions'], limits=scope['limits'])
                views, stage_result, phase = await _run_stage(task, 'resolution', args)
                current = {'snapshot_id': stage_result['snapshot_id'], 'phase': phase,
                           'history': [*current.get('history', []), stage_result],
                           'selections': [], 'period': None, 'user_groups': []}
                root_snapshot = current['snapshot_id']
                write_json(latest, current)
            elif mode == 'deep':
                selections = [{**s, 'cohort_key': cohort_ref(s['cohort_key'])} for s in scope['selections']]
                args = dict(snapshot_id=current['snapshot_id'], analysis_scope_hash=digest(scope),
                            selections=selections, period=scope['period'], limits=scope['limits'])
                views, stage_result, phase = await _run_stage(task, 'topics', args, hash_scope=scope)
                labels = {**current.get('cohort_labels', {}),
                          **{cohort_ref(s['cohort_key']): s['cohort_key'] for s in scope.get('selections', [])}}
                relabel(views, labels)
                current = {'snapshot_id': stage_result['snapshot_id'], 'phase': phase,
                           'history': [*current.get('history', []), stage_result],
                           'selections': scope.get('selections', []), 'period': scope.get('period'),
                           'user_groups': scope.get('user_groups', []), 'cohort_labels': labels,
                           'root_snapshot': root_snapshot}
                write_json(state / 'enriched' / (short_hash(stage_result['snapshot_id']) + '.json'), current)

            if auto_full:
                confirmed_ids = sorted(
                    r['subject_id'] for r in views.get('subjects', [])
                    if r.get('resolution_status') in ('confirmed', 'deduplicated') and r.get('subject_id')
                )
                if confirmed_ids:
                    existing_topics = tuple(req.get('full_topics') or UNIVERSAL_TOPICS)
                    target_topics = resolve_full_topics(a.include_topics, base_topics=existing_topics)
                    changed_req = False
                    if not req.get('full_period'):
                        req['full_period'] = full_analysis_period()
                        changed_req = True
                    if list(target_topics) != req.get('full_topics'):
                        req['full_topics'] = list(target_topics)
                        changed_req = True
                    if changed_req:
                        write_json(state / 'request.json', req)
                    full_scope = build_full_topic_scope(
                        confirmed_ids, req, topics=target_topics,
                        period=req['full_period'], topic_max_calls=a.topic_max_calls,
                    )
                    selections = [{**s, 'cohort_key': cohort_ref(s['cohort_key'])} for s in full_scope['selections']]
                    topic_args = dict(
                        snapshot_id=current['snapshot_id'],
                        analysis_scope_hash=digest(full_scope),
                        selections=selections,
                        period=full_scope['period'],
                        limits=full_scope['limits'],
                    )
                    views, topic_result, topic_phase = await _run_stage(
                        task, 'topics', topic_args, hash_scope=full_scope,
                    )
                    labels = {**current.get('cohort_labels', {}),
                              **{cohort_ref(s['cohort_key']): s['cohort_key'] for s in full_scope['selections']}}
                    relabel(views, labels)
                    current = {
                        'snapshot_id': topic_result['snapshot_id'],
                        'phase': topic_phase,
                        'history': [*current.get('history', []), topic_result],
                        'selections': full_scope['selections'],
                        'period': full_scope['period'],
                        'user_groups': full_scope['user_groups'],
                        'cohort_labels': labels,
                        'root_snapshot': root_snapshot,
                    }
                    write_json(state / 'enriched' / (short_hash(topic_result['snapshot_id']) + '.json'), current)
                    scope = full_scope
                    mode = 'deep'
    if mode in (None, 'business', 'resolve', 'overview'):
        result = await overview()
        if mode != 'overview':
            # The customer already has a complete basic delivery. The form is
            # a separate, optional entry point, never part of its contents.
            result = {**result, 'form': review_current()['form']}
    else:
        metadata = meta(req,current,stage='final',live=True,scope=scope)
        result = await asyncio.to_thread(deliver, a, run, req, rows, views, metadata, scope)
        if mode == 'deep':
            # One canonical review per snapshot, including previously confirmed
            # same-period subjects; the delivery itself keeps the scope asked for.
            result['form'] = review_current()['form']
            if scope.get('auto_full'):
                extra = [t for t in scope.get('topics', []) if t not in UNIVERSAL_TOPICS]
                result['analysis_scope'] = 'full_extended' if extra else 'full_universal'
                result['topics_queried'] = list(scope.get('topics', []))
    if replay:
        write_json(replay, result)
    return result


def main():
    a = parser().parse_args()
    if a.pdf and a.markdown_only:
        raise SkillError('--pdf 不能与 --markdown-only 一起使用。')
    os.umask(0o077)
    if a.from_report is not None:
        print(json.dumps(_from_report(a), ensure_ascii=False, indent=2))
        return
    if a.out_dir is not None:
        raise SkillError('--out-dir 仅与 --from-report 同用；常规批次使用 --report-output。')
    if a.review_snapshot is not None or a.publish_snapshot is not None or a.publish_partial:
        if not a.run or a.live or a.input or a.business or a.goal:
            raise SkillError('离线快照操作必须使用已有 --run，不接受新名单、业务或 --live。')
        if a.base_only or a.include_topics or a.topic_max_calls is not None:
            raise SkillError('离线快照操作不接受 --base-only、--include-topics 或 --topic-max-calls。')
    if a.overview and (a.base_only or a.include_topics or a.topic_max_calls is not None):
        raise SkillError('--overview 仅输出基础概览，不接受 --base-only、--include-topics 或 --topic-max-calls。')
    if a.base_only and (a.include_topics or a.topic_max_calls is not None):
        raise SkillError('--base-only 不自动执行专题深查，不能与 --include-topics 或 --topic-max-calls 同用。')
    if a.include_topics:
        parse_extra_topics(a.include_topics)
    if a.skip_uncertain and not a.live:
        raise SkillError('--skip-uncertain 须与 --live 同用以续跑其余未完成主体；离线出报告请使用 --publish-partial。')
    if a.review_snapshot is not None and (a.output or a.report_output or a.pdf or a.markdown_only):
        raise SkillError('--review-snapshot 只重开表单；发布报告请使用 --publish-snapshot。')
    directory = run_directory(a)
    _preflight_live_batch(a, directory / '.state')
    with locked_run(directory) as state:
        result = asyncio.run(run_workflow(a,directory,state))
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__ == '__main__':
    try:
        main()
    except (SkillError, OSError) as err:
        sys.exit(str(err) if isinstance(err, SkillError) else '本地文件或依赖不可用，未覆盖已有交付物。')
    except ImportError:
        sys.exit('缺少本 Skill 的脚本或依赖，请按 README 配置后使用同一批次继续。')
    except Exception:
        sys.exit('本地画像处理失败；已保留状态。请不要清空账本或另起批次重新取数。')
