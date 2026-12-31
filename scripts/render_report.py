#!/usr/bin/env python3
"""Render one frozen cohort report to HTML / Markdown / Excel / optional PDF.

Only requested formats are generated. The HTML file is fully offline: ECharts
is inlined from ``assets/vendor``, charts are pre-rendered to SVG by
``static_charts.py`` with the same option factory used by the browser, and the
static diagram remains visible if JavaScript or the browser chart layer fails.
Markdown never starts Node. Excel is written with ``write_string`` for all
untrusted text, so a leading ``=`` cannot become a formula.

Publication selection is by frozen shape. When ``core_analysis`` carries a
``portfolio_chapters`` list, the editorial seven-chapter edition in
``portfolio_render.py`` is used. When it carries ``overview_questions``, the
frozen question edition renders exactly those ordered questions and their
selected panels, with at most one planned figure per question. Reports with
neither key keep the historical three-question/table renderers below unchanged.

Programmatic use::

    from render_report import publish
    publish(report, html_path=..., md_path=..., xlsx_path=..., pdf_path=...)

CLI examples::

    python scripts/render_report.py report.json --out-dir output/run-01
    python scripts/render_report.py report.json --markdown-only --out-dir output/run-01
    python scripts/render_report.py report.json --html output/run-01/report.html \\
        --pdf output/run-01/report.pdf
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote
from typing import Any, Mapping, Sequence

from common import OUTPUT, SkillError, output_path, read_json
from report_model import (
    BASE_PORTRAIT_TITLES,
    CONCLUSION_HIGHLIGHT_CSS,
    MISSING,
    NA,
    PORTRAIT_PANEL_SECTIONS,
    UNKNOWN,
    ReportView,
    anchor,
    as_list,
    base_portrait_dimension_allowed,
    claim_label,
    compact_json,
    cross_dimension_key,
    comparison_rate,
    count_text,
    group_source_label,
    has_value,
    highlight_conclusion_html,
    insight_rows,
    metric_rows,
    mode_label,
    number,
    plain_text,
    product_name,
    ratio_text,
    scrub_public_copy,
    sentence_list,
    topic_label,
    unique_texts,
    value_text,
)
from workbook import (
    CANDIDATE_COLUMNS,
    COMPARISON_COLUMNS,
    TOPIC_COLUMNS,
    write_workbook,
)

ROOT = Path(__file__).resolve().parents[1]
VENDOR_PATH = ROOT / "assets" / "vendor" / "echarts.min.js"



# HTML/Markdown tables are business-facing; the workbook keeps the full audit
# columns. Wide, low-signal columns (raw credit code, candidate internals,
# per-row source paths) stay in Excel/JSON instead of squeezing the A4 page.
MAPPING_HTML_COLUMNS = [
    {"key": "source_row_number", "label": "原表行号", "kind": "count", "width": 8},
    {"key": "input_text", "label": "名单原文（名称 / 信用代码）", "kind": "text", "width": 30},
    {"key": "outcome", "label": "去向", "kind": "text", "width": 16},
    {"key": "subject_id", "label": "已匹配主体", "kind": "subject_id", "width": 18},
    {"key": "counted_in_N", "label": "计入 N", "kind": "text", "width": 8},
    {"key": "reason_display", "label": "说明", "kind": "text", "width": 26},
    {"key": "evidence_ids", "label": "证据", "kind": "evidence", "width": 18},
]
PROFILE_HTML_COLUMNS = [
    {"key": "enterprise_name", "label": "企业名称", "kind": "text", "width": 30},
    {"key": "industry", "label": "国标行业", "kind": "text", "width": 26},
    {"key": "size", "label": "规模", "kind": "text", "width": 8},
    {"key": "location", "label": "注册地", "kind": "text", "width": 18},
    {"key": "keywords", "label": "业务关键词", "kind": "list", "width": 28},
    {"key": "groups_display", "label": "用户 / 规则分组", "kind": "text", "width": 22},
    {"key": "evidence_count", "label": "证据数", "kind": "count", "width": 8},
    {"key": "evidence_ids", "label": "证据", "kind": "evidence", "width": 18},
]
MEMBER_HTML_COLUMNS = [
    {"key": "cohort_key", "label": "客群", "kind": "text", "width": 18},
    {"key": "enterprise_name", "label": "企业", "kind": "subject", "width": 30},
    {"key": "source", "label": "分群来源", "kind": "text", "width": 12},
    {"key": "cohort_source_label", "label": "来源标签", "kind": "text", "width": 18},
    {"key": "evidence_ids", "label": "证据", "kind": "evidence", "width": 18},
]
EVIDENCE_HTML_COLUMNS = [
    {"key": "evidence_id", "label": "证据 ID", "kind": "text", "width": 20},
    {"key": "enterprise_name", "label": "企业", "kind": "text", "width": 26},
    {"key": "topic", "label": "专题", "kind": "text", "width": 12},
    {"key": "source_field", "label": "来源字段", "kind": "text", "width": 22},
    {"key": "display_value", "label": "显示值", "kind": "text", "width": 24},
    {"key": "status", "label": "状态", "kind": "text", "width": 14},
    {"key": "period", "label": "业务时间", "kind": "text", "width": 16},
    {"key": "quality_flags", "label": "质量标记", "kind": "list", "width": 16},
]
COVERAGE_HTML_COLUMNS = [
    {"key": "coverage_id", "label": "覆盖 ID", "kind": "text", "width": 20},
    {"key": "enterprise_name", "label": "企业", "kind": "text", "width": 26},
    {"key": "topic", "label": "专题", "kind": "text", "width": 12},
    {"key": "state", "label": "状态", "kind": "text", "width": 14},
    {"key": "record_count", "label": "记录数", "kind": "count", "width": 8},
    {"key": "denominator_eligible", "label": "可进入 K/A", "kind": "text", "width": 10},
    {"key": "reason", "label": "原因", "kind": "text", "width": 30},
]
MODEL_HTML_COLUMNS = [
    {"key": "status", "label": "状态", "kind": "text", "width": 13},
    {"key": "method", "label": "方法", "kind": "text", "width": 18},
    {"key": "target", "label": "目标/标签", "kind": "text", "width": 22},
    {"key": "sample", "label": "有效样本", "kind": "text", "width": 16},
    {"key": "holdout", "label": "留出/验证", "kind": "text", "width": 16},
    {"key": "metrics", "label": "指标与误差", "kind": "text", "width": 28},
    {"key": "validation", "label": "验证详情", "kind": "text", "width": 34},
    {"key": "warnings", "label": "警示", "kind": "text", "width": 26},
    {"key": "stability", "label": "稳定性/复核", "kind": "text", "width": 20},
    {"key": "reason", "label": "结论/理由", "kind": "text", "width": 30},
]
MODEL_GROUP_HTML_COLUMNS = [
    {"key": "enterprise_name", "label": "企业", "kind": "subject", "width": 30},
    {"key": "cluster_id", "label": "模型簇", "kind": "text", "width": 16},
    {"key": "cluster_name", "label": "簇名称", "kind": "text", "width": 20},
    {"key": "method", "label": "模型方法", "kind": "text", "width": 22},
    {"key": "status", "label": "状态", "kind": "text", "width": 12},
]


# --------------------------------------------------------------------------- #
# Small text helpers
# --------------------------------------------------------------------------- #


def _e(value: Any) -> str:
    return html.escape(scrub_public_copy(value_text(value)), quote=True)


def _eh(value: Any) -> str:
    return highlight_conclusion_html(_e(value))


def _plain(value: Any) -> str:
    return value_text(value)


def _slug(value: Any) -> str:
    return anchor(value, prefix="")


def _plural(count: int, unit: str) -> str:
    return f"{count} {unit}"


def _source_join(*parts: Any) -> str:
    return " · ".join(plain_text(part) for part in parts if has_value(part))


PROFILE_HTML_LIMIT = 1000
PRINT_SKIP_CHAPTERS = {"profiles", "crosses", "recommendations", "evidence"}

BASIC_TITLE = "我的客户基础画像"
BASIC_BRAND_TITLE = "存量客户基础画像"
BASIC_WORKBOOK_LABEL = "客户三问明细与来源"
OVERVIEW_WORKBOOK_LABEL = "客户画像明细与来源"
BASIC_DIMENSION_LIMIT = 5
BASIC_CHART_LIMIT = 8

BASIC_QUESTION_NOTES = {
    "who": "本批已确认主体是谁；只描述工商登记与名单事实。",
    "features": "只描述已观测的企业特征；缺失不按零计。",
    "where": "注册地口径，不是实际经营、销售或项目所在地。",
}

BASIC_DIMENSION_NOTES = {
    "industry_l1": "注册国标行业门类；登记行业不等于实际业务或采购结构。",
    "industry_l2": "注册国标行业大类；登记行业不等于实际业务或采购结构。",
    "industry_l3": "注册国标行业中类；登记行业不等于实际业务或采购结构。",
    "enterprise_type": "登记类型的明细口径，不等同于登记组织形式。",
    "legal_form": "登记组织形式，严格按登记类型归类；不与明细登记类型混算。",
    "oper_status": "当前登记经营状态快照。",
    "size": "大中小微规模档位；与人员数量区间、注册资本不是同一口径。",
    "headcount_band": "人员数量为来源区间口径，不折算为规模档位；缺失不按 0 人计。",
    "size_range": "人员数量为来源区间口径，不折算为规模档位；缺失不按 0 人计。",
    "keywords": "多标签按去重企业计；同一企业多个标签分别计入，合计可大于 N。",
    "age_band": "按当前快照与成立日期计算的成立年限区间；不反推历史经营表现。",
    "qualification": "每项资质标记单独统计，K/H/未知以行为准；缺失不当作不具备。",
    "found_year": "按当前工商快照的成立年份；不反推历史经营表现。",
    "province": "注册省份，不是办公地、销售地或项目地。",
    "city": "注册城市，不是办公地、销售地或项目地。",
    "district": "注册区县按注册城市限定展示；同名区县不跨城市合并。",
}

BASIC_DIMENSION_COLUMNS = [
    {"key": "value", "label": "取值", "kind": "text", "width": 28},
    {"key": "H", "label": "客户数 H（家）", "kind": "count", "width": 11},
    {"key": "K", "label": "可判断 K（家）", "kind": "count", "width": 12},
    {"key": "N", "label": "主体 N（家）", "kind": "count", "width": 10},
    {"key": "unknown_count", "label": "未知（家）", "kind": "count", "width": 9},
    {"key": "ratio_hk", "label": "已知占比 H/K", "kind": "ratio", "numerator": "H", "denominator": "K", "width": 12},
]

BASIC_CROSS_COLUMNS = [
    {"key": "value", "label": "实际组合", "kind": "text", "width": 30},
    {"key": "H", "label": "客户数 H（家）", "kind": "count", "width": 11},
    {"key": "K", "label": "可判断 K（家）", "kind": "count", "width": 12},
    {"key": "N", "label": "主体 N（家）", "kind": "count", "width": 10},
    {"key": "unknown_count", "label": "未知（家）", "kind": "count", "width": 9},
    {"key": "ratio_hk", "label": "已知占比 H/K", "kind": "ratio", "numerator": "H", "denominator": "K", "width": 12},
]

# The visual edition is deliberately small: at most three figures per question
# and eight in the whole report, each bound to an analysis-owned panel. Panels
# that lose the budget still keep their written read and a collapsed table.
VISUAL_CHART_TYPES = ("bar", "pie", "dot", "scatter", "heatmap", "line")
VISUAL_MAX_CHARTS_PER_SECTION = 3
VISUAL_MAX_CHARTS = 8

VISUAL_QUESTION_NOTES = {
    "who": "从登记行业、行业词汇与登记角色看客户是谁；多标签逐值计企业数，不求和。",
    "features": "从规模、人员、成立年份与资质看客户有什么特征；缺失不按零计。",
    "where": "从注册省市、区县与实际交叉看客户在哪里；登记地不是经营或销售发生地。",
}

VISUAL_EXTRA_ROW_COLUMNS = {
    "sector": {"key": "sector", "label": "所属行业", "kind": "text", "width": 18},
    "term": {"key": "term", "label": "行业词汇", "kind": "text", "width": 18},
    "term_total": {"key": "term_total", "label": "词项全行业命中（家）", "kind": "count", "width": 16},
    "sector_known": {"key": "sector_known", "label": "行业可判断（家）", "kind": "count", "width": 14},
}


def _collect_evidence_ids(view: ReportView, limit: int = 600) -> list[str]:
    """Referenced evidence first, then the remaining index, always bounded."""
    referenced: list[str] = []
    for pattern in view.discovery_patterns:
        referenced.extend(pattern["evidence_ids"])
    for insight in view.insights:
        referenced.extend(insight["evidence_ids"])
    for row in view.topics:
        referenced.extend(row["evidence_ids"])
    for row in view.cohorts:
        referenced.extend(row["evidence_ids"])
    for row in view.members:
        referenced.extend(row["evidence_ids"])
    for row in view.mappings:
        referenced.extend(row["evidence_ids"])
    ordered: list[str] = []
    seen: set[str] = set()
    for evidence_id in referenced:
        if evidence_id in view.evidence_by_id and evidence_id not in seen:
            seen.add(evidence_id)
            ordered.append(evidence_id)
    for row in view.evidence:
        evidence_id = row["evidence_id"]
        if evidence_id and evidence_id not in seen:
            seen.add(evidence_id)
            ordered.append(evidence_id)
        if len(ordered) >= limit:
            break
    return ordered[:limit]


def _evidence_refs_html(view: ReportView, values: Any, shown: set[str]) -> str:
    refs = []
    for evidence_id, exists in view.evidence_links(values):
        if exists and evidence_id in shown:
            refs.append(
                f'<a class="ref-link" href="#evidence-{_e(_slug(evidence_id))}">{_e(evidence_id)}</a>'
            )
        else:
            refs.append(f'<span class="ref-id">{_e(evidence_id)}</span>')
    return " ".join(refs)


def _cohort_link_html(view: ReportView, cohort_key: Any) -> str:
    key = plain_text(cohort_key)
    if not key:
        return ""
    if any(row["cohort_key"] == key for row in view.cohorts):
        return f'<a class="ref-link" href="#cohort-{_e(_slug(key))}">{_e(key)}</a>'
    return f'<span class="ref-id">{_e(key)}</span>'


def _subject_link_html(view: ReportView, subject_id: Any, label: Any = None) -> str:
    raw = plain_text(subject_id)
    text = plain_text(label) or view.subject_name(raw) or raw
    if raw and raw in view.profile_by_subject:
        return f'<a class="ref-link" href="#subject-{_e(_slug(raw))}">{_e(text)}</a>'
    return _e(text or UNKNOWN)


def _evidence_ids_text(values: Any) -> str:
    ids = unique_texts(values)
    return "、".join(ids)


# --------------------------------------------------------------------------- #
# Table rendering
# --------------------------------------------------------------------------- #


class _TableCounter:
    def __init__(self) -> None:
        self.value = 0

    def next(self) -> int:
        self.value += 1
        return self.value


def _cell_kind_value(
    view: ReportView,
    record: Mapping[str, Any],
    column: Mapping[str, Any],
    *,
    shown_evidence: set[str],
    shown_subjects: set[str],
) -> tuple[str, bool, str]:
    kind = column.get("kind", "text")
    key = column.get("key", "")
    if kind == "evidence":
        ids = unique_texts(record.get("evidence_ids"))
        if not ids:
            return UNKNOWN, True, "text"
        return _evidence_refs_html(view, ids, shown_evidence), False, "html"
    if kind in {"subject", "subject_id"}:
        subject_id = plain_text(record.get("subject_id"))
        if kind == "subject_id":
            label = subject_id
        else:
            label = plain_text(record.get("enterprise_name")) or view.subject_name(subject_id) or subject_id
        if subject_id and subject_id in shown_subjects:
            return _subject_link_html(view, subject_id, label), False, "html"
        return label or UNKNOWN, not bool(label), "text"
    if kind == "ratio":
        text = comparison_rate(record, column["numerator"], column["denominator"])
        return text, text in {UNKNOWN, MISSING}, "num"
    if kind == "count":
        text = count_text(record.get(key))
        return text, text == UNKNOWN, "num"
    if kind == "list":
        text = "、".join(unique_texts(record.get(key))) or UNKNOWN
        return text, text == UNKNOWN, "text"
    text = value_text(record.get(key), unknown=UNKNOWN)
    return text, text in {UNKNOWN, MISSING, NA}, "text"


def _table_html(
    view: ReportView,
    records: Sequence[Mapping[str, Any]],
    columns: Sequence[Mapping[str, Any]],
    *,
    table_id: str,
    caption: str,
    source: str,
    note: str = "",
    counter: _TableCounter,
    limit: int | None = None,
    anchor_key: str | None = None,
    anchor_prefix: str = "",
    shown_evidence: set[str] | None = None,
    shown_subjects: set[str] | None = None,
    empty_text: str = "",
    css_class: str = "",
    numbered: bool = True,
) -> str:
    rows = list(records)
    if not rows:
        return f'<p class="empty-line">{_e(empty_text)}</p>' if empty_text else ""
    total = len(rows)
    if limit is not None:
        rows = rows[:limit]
    if not rows:
        return f'<p class="empty-line">{_e(empty_text)}</p>' if empty_text else ""
    columns = _visible_columns(rows, columns)
    shown_evidence = shown_evidence if shown_evidence is not None else set(view.evidence_by_id)
    shown_subjects = shown_subjects if shown_subjects is not None else set(view.profile_by_subject)
    ordinal = counter.next() if numbered else None
    head = "".join(f"<th>{_e(column.get('label', column.get('key', '')))}</th>" for column in columns)
    body = []
    for record in rows:
        row_id = ""
        if anchor_key:
            raw_anchor = plain_text(record.get(anchor_key))
            if raw_anchor:
                row_id = f' id="{anchor_prefix}{_e(_slug(raw_anchor))}"'
        cells = []
        for column in columns:
            content, muted, align = _cell_kind_value(
                view,
                record,
                column,
                shown_evidence=shown_evidence,
                shown_subjects=shown_subjects,
            )
            classes = []
            if align == "num":
                classes.append("num")
            if column.get("key") in {"row_id", "candidate_id", "subject_id", "cohort_key", "evidence_id", "coverage_id"}:
                classes.append("id")
            if muted:
                classes.append("muted")
            class_attr = f' class="{" ".join(classes)}"' if classes else ""
            cells.append(f"<td{class_attr}>{content}</td>")
        body.append(f"<tr{row_id}>{''.join(cells)}</tr>")
    number_html = f'<span class="table-no">表 {ordinal}</span>' if ordinal is not None else '<span class="table-no">摘要</span>'
    caption_html = (
        f'<div class="table-caption">{number_html}'
        f'<span class="table-title">{_e(caption)}</span></div>'
    )
    source_html = f'<p class="table-source">{_e(source)}</p>' if source else ""
    note_html = f'<p class="table-note">{_e(note)}</p>' if note else ""
    truncation = ""
    if limit is not None and total > len(rows):
        truncation = (
            f'<p class="table-note">共 {total} 行；正文展示前 {len(rows)} 行。'
            f'完整明细请查看同批次工作簿或冻结报告 JSON。</p>'
        )
    return (
        f'<figure class="data-block {css_class}" id="{_e(table_id)}">'
        f"{caption_html}"
        f'<div class="table-wrap"><table class="fixed">{_colgroup(columns)}<thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'
        f"{source_html}{note_html}{truncation}</figure>"
    )


def _columns_subset(columns: Sequence[Mapping[str, Any]], keys: Sequence[str]) -> list[Mapping[str, Any]]:
    by_key = {column["key"]: column for column in columns}
    return [by_key[key] for key in keys if key in by_key]


def _column_has_data(record: Mapping[str, Any], column: Mapping[str, Any]) -> bool:
    kind = column.get("kind", "text")
    if kind == "evidence":
        return bool(unique_texts(record.get("evidence_ids")))
    if kind == "ratio":
        return number(record.get(column.get("numerator"))) is not None or number(record.get(column.get("denominator"))) is not None
    if kind in {"subject", "subject_id"}:
        return has_value(record.get("subject_id"))
    return has_value(record.get(column.get("key")))


def _visible_columns(
    records: Sequence[Mapping[str, Any]],
    columns: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    if not records:
        return list(columns)
    visible = [
        column
        for column in columns
        if any(_column_has_data(record, column) for record in records)
    ]
    return visible or list(columns)


def _colgroup(columns: Sequence[Mapping[str, Any]]) -> str:
    weights = []
    for column in columns:
        hint = column.get("width")
        weights.append(float(hint) if isinstance(hint, (int, float)) and hint > 0 else 14.0)
    total = sum(weights) or 1.0
    cells = "".join(
        f'<col style="width:{max(4.0, weight / total * 100):.2f}%">'
        for weight in weights
    )
    return f"<colgroup>{cells}</colgroup>"


# --------------------------------------------------------------------------- #
# Chart rendering
# --------------------------------------------------------------------------- #

_COLOR_PALETTE = ("#0b5ca8", "#0284c7", "#0f766e", "#b45309", "#7c3aed", "#be123c")


def _dimension_priority(dimension: str) -> tuple[int, str]:
    order = ["keywords", "industry", "size", "province", "city", "district"]
    try:
        return (order.index(dimension), dimension)
    except ValueError:
        return (len(order), dimension)


def _group_distributions(view: ReportView) -> list[tuple[str, list[dict[str, Any]]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in view.distributions:
        grouped.setdefault(row["dimension_raw"] or row["dimension"], []).append(row)
    return sorted(grouped.items(), key=lambda item: _dimension_priority(item[0]))


def _chart_fallback_table(
    rows: Sequence[Mapping[str, Any]],
    columns: Sequence[Mapping[str, Any]],
    *,
    table_id: str,
    caption: str,
) -> str:
    if not rows or not columns:
        return ""
    head = "".join(f"<th>{_e(column.get('label', ''))}</th>" for column in columns)
    body = []
    for record in rows:
        cells = []
        for column in columns:
            kind = column.get("kind", "text")
            key = column.get("key", "")
            if kind == "ratio":
                text = comparison_rate(record, column["numerator"], column["denominator"])
                cells.append(f'<td class="num">{_e(text)}</td>')
            elif kind == "count":
                text = count_text(record.get(key))
                cells.append(f'<td class="num">{_e(text)}</td>')
            else:
                cells.append(f"<td>{_e(value_text(record.get(key)))}</td>")
        body.append(f"<tr>{''.join(cells)}</tr>")
    return (
        f'<figure class="data-block" id="{_e(table_id)}">'
        f'<div class="table-caption"><span class="table-no">图据</span>'
        f'<span class="table-title">{_e(caption)}</span></div>'
        f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead>'
        f'<tbody>{"".join(body)}</tbody></table></div></figure>'
    )


def _chart_html(
    *,
    chart_id: str,
    chart_type: str,
    spec: Mapping[str, Any],
    caption: str,
    source: str,
    table_id: str,
    table_number: int,
    fallback_rows: Sequence[Mapping[str, Any]],
    fallback_columns: Sequence[Mapping[str, Any]],
    link_text: str | None = None,
    detail_note: str = "",
    scroll_hint: bool = False,
) -> str:
    spec_json = html.escape(json.dumps(spec, ensure_ascii=False, separators=(",", ":")), quote=True)
    fallback = _chart_fallback_table(
        fallback_rows,
        fallback_columns,
        table_id=f"{chart_id}-data",
        caption=f"{caption} · 图表数据",
    )
    link_label = link_text or f"表 {table_number}"
    detail = f'<p class="visual-meta">{_e(detail_note)}</p>' if detail_note else ""
    hint = '<p class="chart-pan-guide">可左右滑动查看完整矩阵</p>' if scroll_hint else ""
    region = f' tabindex="0" role="region" aria-label="{_e(caption)}，可横向滚动"' if scroll_hint else ""
    return (
        f'<figure class="chart-figure" id="{_e(chart_id)}">'
        f'<figcaption><span class="chart-title">{_e(caption)}</span>'
        f'<span class="chart-link">数据见 <a href="#{_e(table_id)}">{_e(link_label)}</a></span></figcaption>'
        f'{hint}<div class="chart-box"{region}><div class="chart-canvas" data-chart="{_e(chart_type)}" '
        f'data-spec="{spec_json}"></div></div>'
        f'<details class="chart-data"><summary>图表数据（与图同源）</summary>{detail}{fallback}</details>'
        f'<p class="table-source">{_e(source)}</p>'
        f"</figure>"
    )


_CHART_DIMENSION_ORDER = [
    "industry_l2",
    "industry",
    "size",
    "province",
    "city",
    "industry_l1",
    "keywords",
    "enterprise_classification",
    "enterprise_type",
    "oper_status",
    "found_year",
    "user_group",
    "rule_group",
]


def _chart_group_order(dimension_raw: str) -> tuple[int, str]:
    try:
        return (_CHART_DIMENSION_ORDER.index(dimension_raw), dimension_raw)
    except ValueError:
        return (len(_CHART_DIMENSION_ORDER), dimension_raw)


def _distribution_charts(view: ReportView, counter: _TableCounter, table_number: int) -> str:
    charts = []
    grouped = sorted(_group_distributions(view), key=lambda item: _chart_group_order(item[0]))
    for ordinal, (dimension_raw, rows) in enumerate(grouped[:2]):
        dimension = rows[0]["dimension"] if rows else dimension_raw
        # A count comparison is valid even when both observed counts are 1;
        # it is explicitly labelled as small-sample and never as dominance.
        # High-cardinality keyword distributions are left to the table because
        # a 40-category equal-count bar chart is not a business chart.
        known = [
            row
            for row in rows
            if row["K"] is not None
            and row["K"] > 0
            and row["H"] is not None
            and row["value"] not in {UNKNOWN, NA}
        ]
        if len(known) < 2 or len(known) > 12:
            continue
        if sum(int(row["H"] or 0) for row in known) <= 0:
            continue
        known.sort(key=lambda row: (-(row["H"] or 0), row["value"]))
        shown = known[:12]
        if not shown:
            continue
        labels = [row["value"][:6] + "…" if len(row["value"]) > 6 else row["value"] for row in shown]
        values = [row["H"] for row in shown]
        source = _source_join(
            f"{dimension}分布，按 H 命中企业数计数",
            f"K/A/H/N 见表 {table_number}",
            view.period,
            "小样本计数：仅比较已确认主体，不作主导性结论" if (view.confirmed_subjects or 0) < 20 else "",
        )
        fallback_columns = [
            {"key": "value", "label": "取值", "kind": "text"},
            {"key": "H", "label": "H 命中", "kind": "count"},
            {"key": "K", "label": "K 可判断", "kind": "count"},
            {"key": "A", "label": "A 适用", "kind": "count"},
            {"key": "N", "label": "N 名单主体", "kind": "count"},
            {"key": "ratio_hk", "label": "H/K", "kind": "ratio", "numerator": "H", "denominator": "K"},
            {"key": "ratio_hn", "label": "H/N", "kind": "ratio", "numerator": "H", "denominator": "N"},
            {"key": "unknown_count", "label": "未知", "kind": "count"},
        ]
        note = ""
        if len(known) > len(shown):
            note = f"图中仅展示命中数最高的 {len(shown)} 类；完整分布见下方总表。"
        charts.append(
            _chart_html(
                chart_id=f"chart-{ordinal}",
                chart_type="bar",
                spec={"type": "bar", "names": labels, "values": values, "orient": "h"},
                caption=f"{dimension}分布（H 命中企业数{'·小样本' if (view.confirmed_subjects or 0) < 20 else ''}）",
                source=source if not note else f"{source}；{note}",
                table_id=f"table-{dimension_raw or 'distribution'}",
                table_number=table_number,
                fallback_rows=shown,
                fallback_columns=fallback_columns,
            )
        )
    return "".join(charts)


# --------------------------------------------------------------------------- #
# HTML page
# --------------------------------------------------------------------------- #

CSS = r"""
:root{
  --navy:#102a43; --navy2:#173f5f; --blue:#0b5ca8; --teal:#0f766e;
  --ink:#1f2d3d; --muted:#64748b; --line:#d8e2ec; --soft:#eef4fa;
  --gold:#b45309; --red:#991b1b; --paper:#ffffff; --bg:#e9eef4;
}
*{box-sizing:border-box;letter-spacing:0}
html{background:var(--bg)}
body{
  margin:0;color:var(--ink);background:var(--bg);
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB",
    "Microsoft YaHei","Noto Sans SC",sans-serif;
  line-height:1.75;font-size:14px;
}
a{color:var(--blue);text-decoration:none}
a:hover{text-decoration:underline}
.page{
  width:min(210mm,calc(100% - 30px));margin:24px auto 44px;background:var(--paper);
  box-shadow:0 18px 44px rgba(16,42,67,.16);border:1px solid #c8d4e1;
  padding:18mm 16mm 16mm;position:relative;
}
.cover{min-height:calc(297mm - 34mm);display:flex;flex-direction:column;padding-bottom:10mm}
.cover-top{display:flex;justify-content:space-between;gap:20px;align-items:flex-start;
  border-bottom:3px solid var(--navy);padding-bottom:12px}
.brand-kicker{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-size:11px;letter-spacing:.18em;color:var(--teal);font-weight:800;text-transform:uppercase}
.brand-title{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--navy);font-size:13px;font-weight:800;letter-spacing:.08em;margin-top:4px}
.cover-mode{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-size:11px;font-weight:800;color:#7c4a03;background:#fff8eb;border:1px solid #f0cf9c;
  padding:5px 10px;white-space:nowrap}
.cover-mode.live{color:#065f46;background:#ecfdf5;border-color:#a7f3d0}
.cover-main{padding:24mm 0 0;flex:1;display:flex;flex-direction:column}
.cover-kicker{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--blue);font-size:12px;font-weight:800;letter-spacing:.2em;margin:0 0 14px}
h1{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--navy);font-size:31px;line-height:1.28;margin:0 0 18px;font-weight:800;letter-spacing:-.02em}
.cover-lead{font-size:18px;line-height:1.85;color:#173f5f;font-weight:700;margin:0 0 22px;
  border-left:5px solid var(--gold);padding:2px 0 2px 16px}
.cover-meta{display:flex;flex-wrap:wrap;gap:7px 9px;margin:16px 0 0}
.chip{display:inline-flex;gap:5px;align-items:baseline;border:1px solid var(--line);background:#f8fbfe;
  padding:5px 9px;font-size:11.5px;color:#334155;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.chip em{font-style:normal;color:var(--muted);font-size:10.5px}
.chip strong{color:var(--navy);font-weight:700}
.cover-metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:8px;margin:22px 0 0}
.metric{border:1px solid var(--line);background:#f8fbfe;padding:11px 12px;min-height:76px;display:flex;flex-direction:column}
.metric .m-label{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--muted);font-size:10.5px;font-weight:700;line-height:1.35}
.metric .m-value{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--navy);font-size:23px;font-weight:900;line-height:1.2;margin-top:auto;word-break:break-word}
.metric .m-value .unit{font-size:11px;font-weight:700;color:var(--muted);margin-left:4px}
.metric .m-note{font-size:9.5px;color:var(--muted);line-height:1.4;margin-top:4px}
.cover-scope{margin-top:18px;border-top:1px solid var(--line);padding-top:12px;display:grid;
  grid-template-columns:repeat(2,minmax(0,1fr));gap:4px 18px;font-size:11.5px}
.cover-scope div{display:flex;gap:6px;line-height:1.6}
.cover-scope span{color:var(--muted);white-space:nowrap}
.cover-scope strong{color:var(--navy);font-weight:700;overflow-wrap:anywhere}
.cover-findings{margin-top:14px;border-top:1px solid var(--line);padding-top:8px}
.cover-finding{border-left:3px solid var(--blue);padding:1px 0 1px 9px;margin:5px 0}
.cover-finding .cf-head{display:flex;justify-content:space-between;gap:10px;align-items:baseline}
.cover-finding .cf-head b{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--navy);font-size:12px;line-height:1.55;font-weight:800}
.cover-finding p{margin:2px 0 0;font-size:11px;line-height:1.65;color:#334155}
.basic-answers{border-top:1px solid var(--line);margin-top:14px;padding-top:8px;display:grid;
  grid-template-columns:1fr;gap:5px}
.basic-answer{border-left:3px solid var(--teal);padding:2px 0 2px 10px}
.basic-answer .ba-title{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--navy);font-size:12.5px;font-weight:800;line-height:1.55}
.basic-answer p{margin:1px 0 0;font-size:11px;line-height:1.65;color:#334155}
.basic-summary{font-size:14px;line-height:1.9;margin:0 0 15px;text-align:justify}
.basic-summary.muted{color:var(--muted);font-size:12.5px}
.basic-dim-head{display:flex;flex-wrap:wrap;justify-content:space-between;gap:4px 10px;align-items:baseline;
  margin:16px 0 3px;border-bottom:1px solid var(--line);padding-bottom:3px}
.basic-dim-head h3{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--navy);font-size:14px;line-height:1.5;margin:0;font-weight:800}
.basic-dim-meta{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-size:10px;color:var(--muted);line-height:1.5;text-align:left;overflow-wrap:anywhere}
.basic-foot{margin:22px 0 0;padding-top:10px;border-top:1px solid var(--line);
  font-size:10.8px;line-height:1.7;color:#475569}
.visual-panel{margin:18px 0 20px;break-inside:avoid}
.visual-panel .chart-figure{margin:6px 0 0}
.visual-read{font-size:13.5px;line-height:1.9;margin:0 0 8px;text-align:justify}
.visual-read.muted{color:var(--muted);font-size:12px}
.visual-note{border:1px solid var(--line);border-left:4px solid var(--teal);background:#f7fdfb;
  padding:12px 14px;margin:14px 0;break-inside:avoid}
.visual-note .vn-head{display:flex;justify-content:space-between;gap:10px;align-items:baseline;
  margin:0 0 5px}
.visual-note h3{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--navy);font-size:14px;line-height:1.55;margin:0;font-weight:800}
.visual-note .vn-tag{font-size:9.5px;font-weight:800;color:var(--teal);background:#ecfdf5;
  border:1px solid #a7f3d0;padding:2px 6px;white-space:nowrap}
.visual-meta{font-size:10.5px;color:var(--muted);line-height:1.7;margin:6px 0 0}
.visual-note .panel-data{margin:6px 0 0}
.panel-data{margin:6px 0 0;font-size:9.5px;color:#475569}
.panel-data summary{cursor:pointer;color:var(--blue);font-size:10px}
.panel-data .data-block{margin:5px 0 0}
.panel-data .table-caption{display:none}
.panel-data .table-source{display:none}
.panel-data table{font-size:9.3px}
.cover-index{margin-top:auto;border-top:1px solid var(--line);padding-top:7mm}
.cover-index-label{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-size:10px;color:var(--teal);font-weight:800;letter-spacing:.14em;margin:0 0 7px}
.cover-index-grid{display:grid;grid-template-columns:1fr 1fr;gap:3px 18px}
.cover-index-grid a{display:flex;gap:7px;align-items:baseline;color:#334155;font-size:11px;line-height:1.65}
.cover-index-grid .ci-no{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--teal);font-size:9px;font-weight:800;min-width:18px}
.cover-foot{margin-top:6mm;border-top:1px solid var(--line);padding-top:10px;display:flex;
  justify-content:space-between;gap:20px;color:var(--muted);font-size:10px;
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.download-link{margin:10px 0 4px;padding:8px 12px;border:1px solid #cfe3f6;background:#f4faff;
  font-size:12px;color:#334155;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.download-link a{font-weight:800}
.notice{border:1px solid #f0cf9c;background:#fff8eb;color:#7c4a03;padding:12px 14px;margin:16px 0;
  font-size:12.5px;line-height:1.7;border-left:5px solid var(--gold)}
.notice.danger{border-color:#fecaca;background:#fef2f2;color:#7f1d1d;border-left-color:#b91c1c}
.notice .notice-title{font-weight:800;display:block;margin-bottom:3px;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.toc{display:flex;flex-wrap:wrap;gap:5px 18px;border-top:1px solid var(--line);border-bottom:1px solid var(--line);
  padding:10px 0;margin:0 0 4px;font-size:11.5px;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.toc a{color:#334155}
.toc .toc-label{color:var(--muted);font-weight:700;margin-right:2px}
.chapter{margin:26px 0 0;padding-top:4px}
.chapter-head{display:flex;gap:12px;align-items:flex-start;border-bottom:2px solid var(--navy);padding-bottom:7px;margin-bottom:14px}
.page{counter-reset:chapter}
.chapter{counter-increment:chapter}
.chapter-no{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--teal);font-size:0;font-weight:900;line-height:1.7;letter-spacing:.08em;min-width:24px}
.chapter-no::before{content:counter(chapter,decimal-leading-zero);font-size:12px}
.cover-index-grid{counter-reset:coverchapter}
.cover-index-grid a{counter-increment:coverchapter}
.cover-index-grid .ci-no{font-size:0}
.cover-index-grid .ci-no::before{content:counter(coverchapter,decimal-leading-zero);font-size:9px}
.chapter h2{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--navy);font-size:21px;line-height:1.35;margin:0;font-weight:800}
.chapter .chapter-note{color:var(--muted);font-size:11.5px;margin:3px 0 0;line-height:1.55}
.lead{font-size:14px;line-height:1.9;margin:0 0 10px;text-align:justify}
.exec-list{list-style:none;padding:0;margin:12px 0 0}
.exec-list li{position:relative;padding:9px 0 9px 20px;border-bottom:1px solid #edf2f7;font-size:13px;line-height:1.75}
.exec-list li:last-child{border-bottom:0}
.exec-list li:before{content:"";position:absolute;left:0;top:16px;width:7px;height:7px;background:var(--blue);border-radius:50%}
.stat-strip{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:7px;margin:8px 0 14px}
.stat{border:1px solid var(--line);background:#f8fbfe;padding:8px 10px}
.stat .s-label{font-size:10px;color:var(--muted);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.stat .s-value{font-size:20px;font-weight:900;color:var(--navy);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;line-height:1.25}
.stat .s-note{font-size:9.5px;color:var(--muted);line-height:1.35}
.insight{border:1px solid var(--line);border-left:5px solid var(--blue);background:#fbfdff;padding:11px 13px;margin:9px 0}
.insight.claim-user{border-left-color:var(--gold)}
.insight.claim-model{border-left-color:#7c3aed;background:#fcfaff}
.insight.claim-rule{border-left-color:var(--teal)}
.insight .i-head{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}
.insight h3{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  margin:0;color:var(--navy);font-size:14px;line-height:1.55;font-weight:800}
.insight .i-body{font-size:12.5px;line-height:1.78;margin:5px 0 0;color:#334155}
.insight .i-sub{font-size:11.5px;line-height:1.7;margin:6px 0 0;color:#475569}
.insight .i-sub b{color:var(--navy)}
.badge{display:inline-block;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-size:9.5px;font-weight:800;line-height:1.4;padding:2px 6px;background:var(--soft);color:var(--blue);
  border:1px solid #cfe3f6;white-space:nowrap}
.badge.gold{background:#fff8eb;color:#7c4a03;border-color:#f0cf9c}
.badge.purple{background:#f5f3ff;color:#5b21b6;border-color:#ddd6fe}
.badge.teal{background:#ecfdf5;color:#065f46;border-color:#a7f3d0}
.badge.red{background:#fef2f2;color:#991b1b;border-color:#fecaca}
.cohort-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.cohort-card{border:1px solid var(--line);border-top:4px solid var(--teal);background:#fff;padding:12px 13px;break-inside:avoid}
.cohort-card h3{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--navy);font-size:15px;line-height:1.45;margin:0 0 5px;font-weight:800}
.cohort-meta{display:flex;flex-wrap:wrap;gap:5px;align-items:center;font-size:10.5px;color:var(--muted);margin:0 0 6px}
.cohort-card p{font-size:11.8px;line-height:1.72;margin:6px 0 0;color:#334155}
.cohort-card ul{margin:5px 0 0;padding-left:16px}
.cohort-card li,.pattern li{font-size:11.2px;line-height:1.65;margin:2px 0;color:#334155}
.mini-label{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-size:9.5px;color:var(--teal);font-weight:800;letter-spacing:.04em;margin:7px 0 0;text-transform:uppercase}
.rep-line{font-size:10.8px;color:#475569;margin:7px 0 0;line-height:1.6}
.legend{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px;background:#f8fbfe;border:1px solid var(--line);padding:9px 11px;margin:4px 0 12px}
.legend div{font-size:10.5px;line-height:1.5;color:#475569}
.legend b{color:var(--navy);font-size:12px;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.data-block{margin:10px 0 18px;break-inside:auto}
.table-caption{display:flex;gap:9px;align-items:baseline;margin:0 0 5px}
.table-no{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-size:10px;font-weight:800;color:#fff;background:var(--navy2);padding:2px 6px;white-space:nowrap}
.table-title{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-weight:800;color:var(--navy);font-size:12.5px;line-height:1.5}
.table-wrap{width:100%;overflow-x:auto;border:1px solid #cfdae6}
table{border-collapse:collapse;width:100%;font-size:10.2px;line-height:1.5;background:#fff}
table.fixed{table-layout:fixed}
thead th{background:var(--navy2);color:#fff;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-weight:700;text-align:left;padding:5px 5px;border:1px solid #2f5677;white-space:normal;vertical-align:bottom;overflow-wrap:anywhere;line-height:1.35}
tbody td{padding:4px 5px;border:1px solid #e0e8f0;vertical-align:top;overflow-wrap:anywhere}
tbody tr:nth-child(even){background:#f8fbfe}
td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
td.muted{color:#8894a3;font-style:italic}
td.id{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:8.8px;white-space:nowrap}
td .ref-link{font-size:9.8px}
.ref-id{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-size:9.6px;color:#475569;background:#f1f5f9;padding:0 3px;border-radius:2px}
.table-source{font-size:9.8px;color:var(--muted);line-height:1.55;margin:4px 0 0}
.table-note{font-size:10px;color:#7c4a03;line-height:1.55;margin:3px 0 0}
.empty-line{color:var(--muted);font-size:11.5px;margin:6px 0}
.chart-grid{display:grid;grid-template-columns:1fr;gap:10px;margin:10px 0 6px}
.chart-figure{border:1px solid var(--line);background:#fbfdff;padding:10px 12px 7px;margin:8px 0 12px;break-inside:avoid}
.chart-figure figcaption{display:flex;justify-content:space-between;gap:12px;align-items:baseline;margin-bottom:3px}
.chart-title{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-weight:800;color:var(--navy);font-size:12px;line-height:1.5}
.chart-link{font-size:9.8px;color:var(--muted);white-space:nowrap}
.chart-box{height:300px}
.chart-pan-guide{display:none}
.chart-data{margin:2px 0 0;font-size:9.5px;color:#475569}
.chart-data summary{cursor:pointer;color:var(--blue);font-size:10px}
.chart-data .data-block{margin:5px 0 0}
.chart-data .table-caption{display:none}
.chart-data .table-source{display:none}
.chart-data table{font-size:9.3px}
.chart-data thead th{padding:4px 4px}
.chart-data tbody td{padding:3px 4px}
details.appendix{border:1px solid var(--line);background:#fbfdff;margin:8px 0 14px;padding:7px 10px}
details.appendix>summary{cursor:pointer;color:var(--blue);font-size:11px;font-weight:700;
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
details.appendix .data-block{margin-top:8px}
details.appendix .table-source{color:var(--muted)}
.rec,.pattern{border:1px solid var(--line);border-left:4px solid var(--blue);padding:10px 12px;margin:8px 0;background:#fbfdff}
.pattern{border-left-color:#0f766e;background:#f7fdfb}
.rec h3,.pattern h3{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-size:13px;color:var(--navy);line-height:1.55}
.rec p,.pattern p{font-size:11.5px;line-height:1.7;margin:5px 0 0;color:#334155}
.rec .scope-line,.pattern .scope-line{font-size:10.5px;color:#475569;margin-top:6px}
.kv{display:grid;grid-template-columns:minmax(120px,26%) 1fr;border:1px solid var(--line);background:#fff}
.kv div{padding:6px 9px;border-bottom:1px solid #e8eef5;font-size:10.8px;line-height:1.65;overflow-wrap:anywhere}
.kv div:nth-child(odd){background:#f8fbfe;color:var(--navy);font-weight:700;border-right:1px solid var(--line)}
.kv div:last-child,.kv div:nth-last-child(2){border-bottom:0}
.kv-section{margin:10px 0 16px}
.kv-section h3{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--teal);font-size:12px;margin:0 0 5px;font-weight:800}
.digest{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:9.5px;overflow-wrap:anywhere;color:#334155}
.cover-lead .muted{color:var(--muted);font-weight:400}
.print-only{display:none}
@media screen{
  .visual-edition.page{width:min(960px,calc(100% - 32px));padding:34px clamp(18px,5vw,60px) 48px}
  .visual-edition .cover{min-height:0;padding-bottom:0}
  .visual-edition .cover-main{padding-top:28px}
  .visual-edition .cover-foot{margin-top:18px}
  .visual-edition .visual-read{font-size:15px;line-height:1.75}
}
@media screen and (max-width:700px){
  .page{width:100%;margin:0;padding:18px 14px 32px;border:0;border-radius:0;box-shadow:none}
  .cover{min-height:0;padding-bottom:0}
  .cover-main{padding-top:20px}
  .cover-top{flex-wrap:wrap;gap:10px}
  h1{font-size:25px}
  .cover-lead{font-size:15.5px;padding-left:12px}
  .cover-scope,.cover-index-grid,.cohort-grid{grid-template-columns:1fr}
  .stat-strip,.legend{grid-template-columns:repeat(2,minmax(0,1fr))}
  .kv{grid-template-columns:1fr}
  .kv div:nth-child(odd){border-right:0}
  .cover-foot{flex-direction:column;gap:4px}
}
@media screen and (max-width:600px){
  .visual-edition.page{width:100%;margin:0;padding:18px 14px 32px;border:0;border-radius:0;box-shadow:none}
  .visual-edition .chart-figure{padding:8px 5px}
  .visual-edition .cover-index-grid{grid-template-columns:1fr}
  .visual-edition .chart-box:has([data-chart="heatmap"]){overflow-x:auto}
  .visual-edition .chart-box:has([data-chart="heatmap"]) .chart-frame{min-width:600px}
  .visual-edition .chart-pan-guide{display:block;margin:2px 0 6px;color:var(--muted);font-size:11px}
  .visual-edition .chart-box[tabindex]{overscroll-behavior-inline:contain}
  .visual-edition .chart-box[tabindex] .chart-canvas *{touch-action:pan-x pan-y !important}
}
@page{size:A4;margin:14mm 12mm 14mm}
@media print{
  html,body{background:#fff}
  body{font-size:10pt}
  .page{width:auto;margin:0;box-shadow:none;border:0;padding:0}
  .cover{min-height:calc(297mm - 28mm);break-after:page;padding:0 0 6mm}
  .cover-main{padding-top:24mm}
  .chapter{margin-top:8mm;break-inside:auto}
  .chapter h2{break-after:avoid}
  .chapter-head{break-after:avoid}
  .chart-figure,.cohort-card,.insight,.rec,.pattern,.stat,.metric,.kv-section{break-inside:avoid}
  .visual-panel,.visual-note{break-inside:avoid}
  .visual-panel .chart-figure,.visual-note{background:#fff}
  .table-wrap{overflow:visible;border-color:#aebdcc}
  table{font-size:8.2pt}
  thead{display:table-header-group}
  tbody tr{break-inside:avoid}
  .chart-frame{height:auto}
  .chart-box{height:auto}
  .toc{break-after:avoid}
  .no-print{display:none !important}
  .screen-only{display:none !important}
  .print-only{display:block !important}
  .print-skip{display:none !important}
  .print-skip-link{display:none !important}
  .chart-link,.chart-data{display:none !important}
  .rep-line a[href^="#table-"]{display:none !important}
  a{color:inherit;text-decoration:none}
}
""" + CONCLUSION_HIGHLIGHT_CSS


def _short(value: Any, limit: int = 120) -> str:
    text = value_text(value)
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


def _cover_chip_pairs(view: ReportView) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    if view.business:
        pairs.append(("业务/产品", view.business))
    if view.goal:
        pairs.append(("分析目标", view.goal))
    for label, value in view.subject_pairs():
        if label in {"企业数", "客群数"} and has_value(value):
            pairs.append((label, value))
    if len(pairs) < 2:
        for pair in view.subject_pairs():
            if pair not in pairs:
                pairs.append(pair)
    return pairs[:6]


def _cover_findings_html(view: ReportView) -> str:
    findings = [item for item in view.insights if item["title"] or item["finding"]][:2]
    if not findings:
        return ""
    cards = []
    for item in findings:
        badge_class = "gold" if item["claim_type"] == "用户自报" else ("purple" if item["claim_type"] == "模型推断" else ("teal" if item["claim_type"] in {"规则判断", "待核假设"} else ""))
        cards.append(
            '<div class="cover-finding">'
            f'<div class="cf-head"><b>{_e(item["title"] or "业务发现")}</b>'
            f'<span class="badge {badge_class}">{_e(item["claim_type"])}</span></div>'
            f'<p>{_eh(_short(item["finding"] or item["interpretation"], 150))}</p></div>'
        )
    return (
        '<div class="cover-findings"><p class="cover-index-label">KEY FINDINGS · 核心发现</p>'
        f'{"".join(cards)}</div>'
    )


def _metric_cards_html(view: ReportView) -> str:
    cards = []
    if view.metrics:
        for metric in view.metrics[:8]:
            label = metric["label"] or "指标"
            value = metric["value"] or UNKNOWN
            unit = f'<span class="unit">{_e(metric["unit"])}</span>' if metric["unit"] else ""
            note_bits = [metric["note"], f"分母：{metric['denominator']}" if metric["denominator"] else ""]
            note = _source_join(*note_bits)
            note_html = f'<div class="m-note">{_e(note)}</div>' if note else ""
            cards.append(
                f'<div class="metric"><div class="m-label">{_e(label)}</div>'
                f'<div class="m-value">{_e(value)}{unit}</div>'
                f"{note_html}</div>"
            )
        return f'<div class="cover-metrics">{"".join(cards)}</div>' if cards else ""
    derived: list[tuple[str, str, str, str]] = []
    if view.input_rows:
        derived.append(("原名单行", str(view.input_rows), "行", "每行仅一个去向"))
    if view.confirmed_subjects:
        derived.append(("已确权独立企业", str(view.confirmed_subjects), "家", "按主体去重，非名单行数"))
    if view.cohorts:
        derived.append(("客群", str(len(view.cohorts)), "个", "用户分组与规则分群分列"))
    if view.has_topics:
        summary_count = sum(1 for row in view.topics if row["row_kind"] == "summary")
        derived.append(("专题汇总行", str(summary_count), "行", "只描述已取得快照"))
    elif view.has_evidence:
        derived.append(("证据记录", str(len(view.evidence)), "条", "可回溯来源字段"))
    for label, value, unit, note in derived[:4]:
        cards.append(
            f'<div class="metric"><div class="m-label">{_e(label)}</div>'
            f'<div class="m-value">{_e(value)}<span class="unit">{_e(unit)}</span></div>'
            f'<div class="m-note">{_e(note)}</div></div>'
        )
    return f'<div class="cover-metrics">{"".join(cards)}</div>' if cards else ""


def _cover_headline(view: ReportView) -> str:
    if view.abstract:
        return view.abstract
    if view.summary:
        return view.summary
    if view.has_portrait:
        bits = []
        if view.confirmed_subjects:
            bits.append(f"{view.confirmed_subjects} 家已确权企业")
        if view.cohorts:
            bits.append(f"{len(view.cohorts)} 个客群")
        if view.input_rows:
            bits.insert(0, f"原名单 {view.input_rows} 行")
        return "；".join(bits) + "。" if bits else "冻结报告已生成，但未提供一句话画像。"
    if view.is_dry_run:
        return "本次试运行只确认业务范围与统计口径，冻结报告未包含企业画像数据。"
    return "冻结报告中暂无可以发布的企业画像数据。"


def _cover_scope_html(view: ReportView, *, include_business: bool = False) -> str:
    items = []
    if include_business and view.business:
        items.append(("业务/产品", view.business))
    if include_business and view.goal:
        items.append(("分析目标", view.goal))
    if view.list_label:
        items.append(("名单", view.list_label))
    if view.period:
        items.append(("观察期", view.period))
    if view.run_key:
        items.append(("运行批次", view.run_key))
    if view.snapshot_id:
        items.append(("结果快照", view.snapshot_id))
    if len(items) > 6:
        items = items[:6]
    if not items:
        return ""
    body = "".join(f"<div><span>{_e(label)}</span><strong>{_e(value)}</strong></div>" for label, value in items)
    return f'<div class="cover-scope">{body}</div>'


def _chapter(
    ordinal: int,
    chapter_id: str,
    title: str,
    note: str,
    body: str,
    *,
    css_class: str = "",
) -> str:
    note_html = f'<p class="chapter-note">{_e(note)}</p>' if note else ""
    class_attr = f"chapter {css_class}".strip()
    return (
        f'<section class="{class_attr}" id="{_e(chapter_id)}">'
        f'<div class="chapter-head"><span class="chapter-no">{ordinal:02d}</span>'
        f"<div><h2>{_e(title)}</h2>{note_html}</div></div>{body}</section>"
    )


def _details(summary: str, body: str, *, css_class: str = "appendix") -> str:
    if not body:
        return ""
    return (
        f'<details class="{_e(css_class)}"><summary>{_e(summary)}</summary>'
        f"{body}</details>"
    )


def _print_note(text: str) -> str:
    return f'<p class="print-only table-note">{_e(text)}</p>'


def _legend_html(view: ReportView) -> str:
    return (
        '<div class="legend">'
        "<div><b>N</b> 名单内独立主体数；重复名单行不重复计入。</div>"
        "<div><b>A</b> 该专题适用且获确认的主体数。</div>"
        "<div><b>K</b> 实际可判断的主体数；未查、不适用、错误不进 K。</div>"
        "<div><b>H</b> 命中数，H≤K≤A≤N；分母为 0 时比例显示 —。</div>"
        "</div>"
    )


def _summary_chapter(view: ReportView) -> tuple[str, str, str] | None:
    if not view.summary and not view.executive:
        return None
    body = []
    if view.summary and view.summary != view.abstract:
        body.append(f'<p class="lead">{_eh(view.summary)}</p>')
    if view.executive:
        body.append('<ul class="exec-list">' + "".join(f"<li>{_eh(line)}</li>" for line in view.executive) + "</ul>")
    if not body:
        return None
    note = "只复述冻结报告中的业务判断；公开登记事实、用户自报与模型推断在专节分列。"
    return ("summary", "业务摘要", note, "".join(body))


def _mapping_chapter(
    view: ReportView,
    counter: _TableCounter,
    *,
    shown_evidence: set[str],
    shown_subjects: set[str],
) -> tuple[str, str, str] | None:
    if not view.mappings and not view.candidates:
        return None
    body = []
    mapping_table = ""
    if view.mappings:
        confirmed = view.confirmed_subjects
        if not confirmed:
            confirmed = len({row["subject_id"] for row in view.mappings if row["subject_id"]})
        stats = [
            ("原名单行", str(view.input_rows), "每行只有一个去向"),
            ("已确权独立企业", str(confirmed), "按主体去重"),
            ("重复名单行", str(view.duplicate_rows), "合并不重复计入 N"),
            ("未解决行", str(view.unresolved_rows), "歧义、未匹配等"),
        ]
        body.append(
            '<div class="stat-strip">'
            + "".join(
                f'<div class="stat"><div class="s-label">{_e(label)}</div>'
                f'<div class="s-value">{_e(value)}</div><div class="s-note">{_e(note)}</div></div>'
                for label, value, note in stats
            )
            + "</div>"
        )
        if view.counted_rows:
            body.append(
                f'<p class="lead">名单对账：{view.input_rows} 行中 {view.mapped_rows} 行指向已匹配主体，'
                f'{view.counted_rows} 行标记为计入 N；重复行共享主体，不把名单行数当作企业数。</p>'
            )
        mapping_table = _table_html(
                view,
                view.mappings,
                MAPPING_HTML_COLUMNS,
                table_id="table-mappings",
                caption="原名单映射与去向",
                source=_source_join("来源：本地名单 + 冻结快照的身份/候选视图", view.period),
                note="企业名称与信用代码保留原表文本；未解决行不会进入专题分母或模型。— 表示该字段对本行不适用；未披露表示应有但未取得。",
                counter=counter,
                limit=800,
                anchor_key="row_id",
                anchor_prefix="mapping-",
                shown_evidence=shown_evidence,
                shown_subjects=shown_subjects,
                css_class="screen-only",
            )
    candidate_html = ""
    if view.candidates:
        candidate_html = (
            f'<p class="mini-label no-print">候选核实</p>'
            + _table_html(
                view,
                view.candidates,
                CANDIDATE_COLUMNS,
                table_id="table-candidates",
                caption="候选记录与核实状态",
                source="来源：确权快照的候选视图",
                note="候选不等于已确权主体；未选中的候选不进入画像。",
                counter=counter,
                limit=200,
                shown_evidence=shown_evidence,
                shown_subjects=shown_subjects,
                css_class="screen-only",
            )
        )
    if mapping_table or candidate_html:
        body.append(
            _details(
                f"完整名单映射（{len(view.mappings)} 行）与候选核实",
                mapping_table + candidate_html,
                css_class="appendix screen-only",
            )
        )
    mapping_print = _table_html(
        view,
        view.mappings,
        [
            {"key": "source_row_number", "label": "原表行号", "kind": "count", "width": 8},
            {"key": "input_text", "label": "名单原文", "kind": "text", "width": 30},
            {"key": "outcome", "label": "去向", "kind": "text", "width": 16},
            {"key": "counted_in_N", "label": "计入 N", "kind": "text", "width": 8},
            {"key": "reason_display", "label": "说明", "kind": "text", "width": 25},
        ],
        table_id="table-mapping-print",
        caption="名单去向示例（最多 8 行）",
        source="来源：本地名单映射；完整映射与候选核实见工作簿",
        note="只展示前 8 行示例；全部行与原因见「原名单映射」。",
        counter=counter,
        limit=8,
        numbered=False,
        css_class="print-only",
        shown_evidence=shown_evidence,
        shown_subjects=shown_subjects,
    )
    body.append(mapping_print)
    body.append(
        _print_note(
            f"打印版保留对账数字与少量去向示例；完整名单映射{('、候选核实' if view.candidates else '')}见同批次工作簿与冻结报告 JSON。"
        )
    )
    return ("mapping", "名单与确认", "原名单每一行有去向；重复行不重复计入独立主体。", "".join(body))


def _profiles_chapter(
    view: ReportView,
    counter: _TableCounter,
    *,
    shown_evidence: set[str],
    shown_subjects: set[str],
) -> tuple[str, str, str] | None:
    if not view.profiles:
        return None
    profile_table = _table_html(
        view,
        view.profiles,
        PROFILE_HTML_COLUMNS,
        table_id="table-profiles",
        caption="企业画像（一企一行）",
        source=_source_join("来源：已确权主体与基础画像快照", view.period),
        note="同主体多名单行已合并；不展示未授权的本地 CRM 字段。— 表示不适用，0 表示真实零，未披露表示应有但未取得。",
        counter=counter,
        limit=PROFILE_HTML_LIMIT,
        anchor_key="subject_id",
        anchor_prefix="subject-",
        shown_evidence=shown_evidence,
        shown_subjects=shown_subjects,
    )
    body = _details(f"完整企业画像（{len(view.profiles)} 家；一企一行）", profile_table)
    return ("profiles", "企业画像明细", "一企一行核对行业、规模、地域、业务关键词与证据数。", body)


def _cohorts_chapter(
    view: ReportView,
    counter: _TableCounter,
    *,
    shown_evidence: set[str],
    shown_subjects: set[str],
) -> tuple[str, str, str] | None:
    if not view.cohorts and not view.members:
        return None
    body = []
    if view.cohorts:
        cards = []
        for cohort_index, cohort in enumerate(view.cohorts):
            key = cohort["cohort_key"]
            title = cohort["title"] or key or "未命名客群"
            meta = [
                f"主体 N={cohort['N']}" if cohort["N"] is not None else "主体 N 未披露",
                cohort["source"],
            ]
            if cohort["rule"]:
                meta.append(f"规则：{cohort['rule']}")
            meta_html = "".join(f'<span class="badge teal">{_e(item)}</span>' for item in meta if item)
            paragraphs = []
            if cohort["description"]:
                paragraphs.append(f"<p>{_e(cohort['description'])}</p>")
            if cohort["differences"]:
                paragraphs.append(
                    '<p class="mini-label">与同名单其他群最不同</p><ul>'
                    + "".join(f"<li>{_e(item)}</li>" for item in cohort["differences"])
                    + "</ul>"
                )
            if cohort["counterexamples"]:
                paragraphs.append(
                    '<p class="mini-label">反例 / 不符合</p><ul>'
                    + "".join(f"<li>{_e(item)}</li>" for item in cohort["counterexamples"])
                    + "</ul>"
                )
            if cohort["questions"]:
                paragraphs.append(
                    '<p class="mini-label">下一次访谈要核实</p><ul>'
                    + "".join(f"<li>{_e(item)}</li>" for item in cohort["questions"])
                    + "</ul>"
                )
            reps = [item["enterprise_name"] or item["subject_id"] for item in cohort["representatives"]]
            if reps:
                paragraphs.append(f'<p class="rep-line">代表企业：{_e("、".join(reps))}</p>')
            if cohort["coverage_note"]:
                paragraphs.append(f'<p class="rep-line">覆盖说明：{_e(cohort["coverage_note"])}</p>')
            if cohort["evidence_ids"]:
                references = _evidence_refs_html(view, cohort["evidence_ids"], shown_evidence)
                paragraphs.append(f'<p class="rep-line">证据：{references}</p>')
            table_links = []
            if view.members:
                table_links.append('<a href="#table-members">成员明细</a>')
            if view.cohort_crosses:
                table_links.append('<a href="#table-cohort-comparison">群间比较</a>')
            if view.evidence:
                table_links.append('<a href="#table-evidence">证据索引</a>')
            if table_links:
                paragraphs.append(f'<p class="rep-line drill-line no-print">下钻：{" · ".join(table_links)}</p>')
            cards.append(
                f'<article class="cohort-card{" print-skip" if cohort_index >= 6 else ""}" id="cohort-{_e(_slug(key))}">'
                f"<h3>{_e(title)}</h3><div class=\"cohort-meta\">{meta_html}</div>{''.join(paragraphs)}</article>"
            )
        body.append(f'<div class="cohort-grid">{"".join(cards)}</div>')
    if view.cohort_crosses:
        comparison = _table_html(
                view,
                view.cohort_crosses,
                _columns_subset(
                    COMPARISON_COLUMNS,
                    ["cohort_key", "dimension", "value", "N", "A", "K", "H", "ratio_ka", "ratio_hk", "ratio_hn"],
                ),
                table_id="table-cohort-comparison",
                caption="客群之间的同口径差异",
                source=_source_join("来源：名单内可比客群的实际交叉计数", view.period),
                note="未知单列；多标签维度逐值计数。群间相关不等于原因。",
                counter=counter,
                limit=400,
                shown_evidence=shown_evidence,
                shown_subjects=shown_subjects,
            )
        body.append(_details(f"完整群间比较（{len(view.cohort_crosses)} 行）", comparison, css_class="appendix screen-only"))
    if view.members:
        members = _table_html(
                view,
                view.members,
                MEMBER_HTML_COLUMNS,
                table_id="table-members",
                caption="客群成员（客群键 + 主体）",
                source="来源：成员表；一企可属于多个客群",
                note="用户分组与规则分群分列；不把规则分群写成用户标签。",
                counter=counter,
                limit=500,
                shown_evidence=shown_evidence,
                shown_subjects=shown_subjects,
            )
        body.append(_details(f"完整客群成员（{len(view.members)} 条；一企可属多群）", members, css_class="appendix screen-only"))
    if view.cohorts:
        body.append(
            _print_note(
                "打印版保留前 6 个有效客群卡与差异"
                + (f"（其余 {len(view.cohorts) - 6} 个见工作簿）" if len(view.cohorts) > 6 else "")
                + "；完整成员、群间交叉和全部客群明细见同批次工作簿。"
            )
        )
    return ("cohorts", "客群与群间差异", "每群回答：哪群、多少家、与谁不同、对本业务意味着什么、证据在哪。", "".join(body))


def _print_distribution_rows(view: ReportView, *, per_dimension: int = 3, max_dimensions: int = 4) -> list[dict[str, Any]]:
    grouped = {raw: rows for raw, rows in _group_distributions(view)}
    preferred = ["industry_l2", "industry", "size", "province", "city", "keywords"]
    ordered = [key for key in preferred if key in grouped]
    ordered += [key for key in grouped if key not in ordered]
    rows: list[dict[str, Any]] = []
    for dimension_raw in ordered[:max_dimensions]:
        items = sorted(grouped[dimension_raw], key=lambda row: (-int(row["H"] or 0), row["value"]))
        rows.extend(items[:per_dimension])
    return rows


def _distributions_chapter(view: ReportView, counter: _TableCounter) -> tuple[str, str, str] | None:
    if not view.distributions:
        return None
    table_number = counter.value + 1
    charts = _distribution_charts(view, counter, table_number)
    body = [_legend_html(view)]
    if charts:
        body.append(f'<div class="chart-grid">{charts}</div>')
    print_rows = _print_distribution_rows(view)
    body.append(
        _table_html(
            view,
            print_rows,
            _columns_subset(
                COMPARISON_COLUMNS,
                ["dimension", "value", "N", "A", "K", "H", "ratio_ka", "ratio_hk", "ratio_hn"],
            ),
            table_id="table-distribution-print",
            caption="基础分布摘要（每维度前 3 项）",
            source=_source_join("来源：公开企业基础证据与本地名单统计", view.period),
            note="打印版只展示关键分布；完整分布见同批次工作簿。小样本计数不作主导性结论。",
            counter=counter,
            numbered=False,
            css_class="print-only",
        )
    )
    full = _table_html(
        view,
        _sorted_distributions(view),
        _columns_subset(
            COMPARISON_COLUMNS,
            ["dimension", "value", "N", "A", "K", "H", "ratio_ka", "ratio_hk", "ratio_hn", "unknown_count"],
        ),
        table_id="table-distribution",
        caption="基础画像分布与有效分母",
        source=_source_join("来源：公开企业基础证据与本地名单统计", view.period),
        note="业务关键词按覆盖企业数计；多标签逐值计算，合计可大于 N。未披露、不适用、未查不与 0 合并。",
        counter=counter,
        limit=800,
        css_class="screen-only",
    )
    body.append(_details(f"完整基础分布（{len(view.distributions)} 行）", full, css_class="appendix screen-only"))
    return ("distributions", "基础画像分布", "先看独立企业数与有效分母，再看命中和未知，不用词频代替客户数。", "".join(body))


def _sorted_distributions(view: ReportView) -> list[dict[str, Any]]:
    priority = {dimension: index for index, (dimension, _rows) in enumerate(_group_distributions(view))}
    return sorted(
        view.distributions,
        key=lambda row: (
            priority.get(row["dimension_raw"] or row["dimension"], 99),
            -int(row["H"] or 0),
            row["value"],
        ),
    )


def _crosses_chapter(view: ReportView, counter: _TableCounter) -> tuple[str, str, str] | None:
    if not view.other_crosses:
        return None
    table = _table_html(
        view,
        view.other_crosses,
        _columns_subset(
            COMPARISON_COLUMNS,
            ["dimension", "value", "N", "A", "K", "H", "ratio_ka", "ratio_hk", "ratio_hn", "unknown_count"],
        ),
        table_id="table-crosses",
        caption="实际交叉表与群间比较",
        source=_source_join("来源：同一名单、同一期间的实际交叉计数", view.period),
        note="交叉使用与分布一致的分母；未知单列，不以 0 填充；不把共现写成因果。",
        counter=counter,
        limit=600,
    )
    body = [
        _legend_html(view),
        _details(f"完整实际交叉（{len(view.other_crosses)} 行；共现不等于因果）", table),
        _print_note("打印版略去完整交叉表；交叉与分母复核见同批次工作簿。"),
    ]
    return ("crosses", "交叉与群间比较", "在同一分母下比较实际交叉，不用推断补空缺。", "".join(body))


def _print_topic_rows(view: ReportView, limit: int = 8) -> list[dict[str, Any]]:
    rows = sorted(
        view.topic_summary,
        key=lambda row: (
            0 if (row["A"] or 0) > 0 else 1,
            0 if (row["H"] or 0) > 0 else 1,
            -(row["A"] or 0),
            -(row["K"] or 0),
            row["topic"],
            row["metric"],
        ),
    )
    return rows[:limit]


def _topic_chapter(
    view: ReportView,
    counter: _TableCounter,
    *,
    shown_evidence: set[str],
    shown_subjects: set[str],
) -> tuple[str, str, str] | None:
    if not view.topics:
        return None
    body = [
        _table_html(
            view,
            _print_topic_rows(view),
            _columns_subset(
                TOPIC_COLUMNS,
                ["topic", "product_name", "metric", "value", "unit", "N", "A", "K", "H", "ratio_ka", "ratio_hk", "ratio_hn"],
            ),
            table_id="table-topic-print",
            caption="已确认专题关键观察（打印摘要）",
            source=_source_join("来源：专题方案与已取得公开专题证据", view.period),
            note="只列关键汇总行；缺报为未知，不是零；完整企业级明细见同批次工作簿。",
            counter=counter,
            numbered=False,
            css_class="print-only",
        )
    ]
    if view.topic_summary:
        body.append(
            _table_html(
                view,
                view.topic_summary,
                _columns_subset(
                    TOPIC_COLUMNS,
                    ["cohort_key", "topic", "product_name", "metric", "value", "unit", "N", "A", "K", "H", "ratio_ka", "ratio_hk", "ratio_hn", "evidence_ids"],
                ),
                table_id="table-topic-summary",
                caption="专题汇总：指标、分母与来源",
                source=_source_join("来源：专题计划与已取得公开专题证据", view.period),
                note="汇总行 N/A/K/H 是覆盖计数；缺报为未知，不是零；不把历史快照写成实时意向。",
                counter=counter,
                limit=400,
                shown_evidence=shown_evidence,
                shown_subjects=shown_subjects,
                css_class="screen-only",
            )
        )
    details = view.topic_details
    if details:
        body.append(
            f'<p class="mini-label no-print">企业级专题明细</p>'
            + _table_html(
                view,
                details,
                _columns_subset(
                    TOPIC_COLUMNS,
                    ["cohort_key", "topic", "enterprise_name", "metric", "value", "unit", "denominator", "evidence_ids"],
                ),
                table_id="table-topic-details",
                caption=f"企业级专题指标（共 {len(details)} 条）",
                source="来源：已取得专题证据；逐条保留来源字段与证据 ID",
                note="正文最多展示前 200 条；完整明细见同批次工作簿与冻结报告 JSON。",
                counter=counter,
                limit=200,
                shown_evidence=shown_evidence,
                shown_subjects=shown_subjects,
                css_class="screen-only",
            )
        )
    body.append(_print_note("打印版保留关键专题汇总；完整企业级指标、来源字段与证据 ID 见同批次工作簿。"))
    return ("topics", "专题发现", "专题只回答用户确认过的业务问题；覆盖不足先列缺口，不补造结果。", "".join(body))


def _claim_class(claim: str) -> str:
    if claim == "用户自报":
        return "claim-user"
    if claim == "模型推断":
        return "claim-model"
    if claim in {"规则判断", "待核假设"}:
        return "claim-rule"
    return ""


def _insights_chapter(view: ReportView, shown_evidence: set[str]) -> tuple[str, str, str] | None:
    if not view.insights:
        return None
    cards = []
    for index, insight in enumerate(view.insights[:60]):
        title = insight["title"] or "业务发现"
        badge_class = "gold" if insight["claim_type"] == "用户自报" else ("purple" if insight["claim_type"] == "模型推断" else ("teal" if insight["claim_type"] in {"规则判断", "待核假设"} else ""))
        refs = _evidence_refs_html(view, insight["evidence_ids"], shown_evidence)
        cohort = _cohort_link_html(view, insight["cohort_key"])
        meta = [f'<span class="badge {badge_class}">{_e(insight["claim_type"])}</span>']
        if cohort:
            meta.append(cohort)
        body = []
        if insight["finding"]:
            body.append(f'<p class="i-body">{_eh(insight["finding"])}</p>')
        if insight["interpretation"]:
            body.append(f'<p class="i-sub"><b>业务含义：</b>{_eh(insight["interpretation"])}</p>')
        if insight["counterexample"]:
            body.append(f'<p class="i-sub"><b>反例 / 不符合：</b>{_eh(insight["counterexample"])}</p>')
        if insight["limitation"]:
            body.append(f'<p class="i-sub"><b>局限：</b>{_eh(insight["limitation"])}</p>')
        if refs:
            body.append(f'<p class="i-sub"><b>证据：</b>{refs}</p>')
        print_class = " print-skip" if index >= 6 else ""
        cards.append(
            f'<article class="insight {_claim_class(insight["claim_type"])}{print_class}">'
            f'<div class="i-head"><h3>{_e(title)}</h3><div>{"".join(meta)}</div></div>'
            f'{"".join(body)}</article>'
        )
    note = "公开登记事实、用户自报、规则判断和模型推断分别标注；用户自报与模型不写成公开登记事实。"
    extra = f'<p class="print-only table-note">其余 {max(0, len(view.insights) - 6)} 条洞察见 HTML 全文。</p>' if len(view.insights) > 6 else ""
    return ("insights", "结构化洞察", note, "".join(cards) + extra)


def _print_model_rows(view: ReportView) -> list[dict[str, Any]]:
    rows = []
    for model in view.models[:4]:
        rows.append(
            {
                "status": model["status"],
                "method": model["method"],
                "target": _short(model["target"], 60),
                "validation": _short(model["validation"], 180),
                "warnings": _short(model["warnings"] or model["limits"], 160),
                "reason": _short(model["reason"], 220),
            }
        )
    return rows


def _models_chapter(view: ReportView, counter: _TableCounter) -> tuple[str, str, str] | None:
    if not view.models:
        return None
    print_columns = [
        {"key": "status", "label": "状态", "kind": "text", "width": 12},
        {"key": "method", "label": "方法", "kind": "text", "width": 18},
        {"key": "target", "label": "目标/标签", "kind": "text", "width": 22},
        {"key": "validation", "label": "留出/验证/警示", "kind": "text", "width": 30},
        {"key": "warnings", "label": "警示/限制", "kind": "text", "width": 24},
        {"key": "reason", "label": "结论/理由", "kind": "text", "width": 28},
    ]
    body = [
        _table_html(
            view,
            _print_model_rows(view),
            print_columns,
            table_id="table-model-print",
            caption="模型状态（打印摘要）",
            source="来源：建模评估输出；详细 validation 与门槛见工作簿「模型验证」",
            note="未通过验证不输出逐企估值、类别判定或高价值排名；未运行/仅探索如实保留。",
            counter=counter,
            numbered=False,
            css_class="print-only",
        ),
        _table_html(
            view,
            view.models,
            MODEL_HTML_COLUMNS,
            table_id="table-models",
            caption="模型状态、对照与验证",
            source="来源：建模评估输出；validation 中的留出、稳定性、门槛与警示均在此展开",
            note="未通过验证不输出逐企估值、类别判定或“高价值”排名；未运行/仅探索如实保留。",
            counter=counter,
            limit=100,
            css_class="screen-only",
        )
    ]
    if view.model_assignments:
        groups_table = _table_html(
            view,
            view.model_assignments,
            MODEL_GROUP_HTML_COLUMNS,
            table_id="table-model-groups",
            caption="稳定的探索/验证模型逐企簇",
            source="来源：建模 assignments；仅列状态为仅探索/通过验证且未标记不稳定的主体",
            note="模型簇是观察线索，不覆盖用户分组或规则分群；未归群、未运行、不采用的分组不填。",
            counter=counter,
            limit=800,
            shown_subjects=set(view.profile_by_subject),
            css_class="screen-only",
        )
        body.append(_details(f"模型探索群（{len(view.model_assignments)} 条；不覆盖用户与规则）", groups_table, css_class="appendix screen-only"))
    body.append(_print_note("打印版只保留模型状态与理由；validation、留出、警示、门槛和模型分群见同批次工作簿。"))
    return ("models", "建模验证", "先看目标、有效样本和留出指标；没有可核实目标时不跑监督学习。", "".join(body))


def _discovery_chapter(
    view: ReportView,
    shown_evidence: set[str],
    shown_subjects: set[str],
) -> tuple[str, str, str] | None:
    if not view.has_discovery:
        return None
    body: list[str] = []
    patterns = view.discovery_patterns

    def subject_ref(subject_id: str, label: str) -> str:
        if subject_id in shown_subjects:
            return _subject_link_html(view, subject_id, label)
        return _e(label or subject_id or UNKNOWN)

    for pattern in patterns[:12]:
        coverage = (
            f'<span class="badge">H 命中 {_e(count_text(pattern["H"]))}</span>'
            f'<span class="badge">K 已知 {_e(count_text(pattern["K"]))}</span>'
            f'<span class="badge teal">N 独立企业 {_e(count_text(pattern["N"]))}</span>'
        )
        parts = [
            f'<article class="pattern"><h3>{_e(pattern["title"] or "现有证据中的差异")}</h3>',
            f'<div class="cohort-meta">{coverage}</div>',
        ]
        if pattern["finding"]:
            parts.append(f'<p><b>发现：</b>{_e(pattern["finding"])}</p>')
        if pattern["question"]:
            parts.append(f'<p><b>业务复核问题：</b>{_e(pattern["question"])}</p>')
        if pattern["limit"]:
            parts.append(f'<p class="scope-line"><b>边界：</b>{_e(pattern["limit"])}</p>')
        pairs = list(zip(pattern["subject_labels"], pattern["subject_ids"]))
        shown = pairs[:30]
        subject_text = "、".join(subject_ref(subject_id, label) for label, subject_id in shown)
        if len(pairs) > len(shown):
            subject_text += f" 等 {len(pairs)} 家"
        evidence_text = _evidence_refs_html(view, pattern["evidence_ids"][:30], shown_evidence)
        if len(pattern["evidence_ids"]) > 30:
            evidence_text += f" 等 {len(pattern['evidence_ids'])} 条"
        scope = (
            f'<p class="scope-line"><b>涉及主体（{pattern["subject_count"] or len(pairs)}）：</b>{subject_text or UNKNOWN}</p>'
            f'<p class="scope-line"><b>证据：</b>{evidence_text or UNKNOWN}</p>'
        )
        parts.append(_details("涉及主体与证据", scope, css_class=""))
        parts.append("</article>")
        body.append("".join(parts))
    if len(patterns) > 12:
        body.append(
            f'<p class="table-note">共 {len(patterns)} 条现有证据发现；正文展示前 12 条，'
            "完整主体与证据见同批次工作簿「补充发现」或冻结报告 JSON。</p>"
        )
    if view.discovery_questions:
        items = "".join(f"<li>{_e(question)}</li>" for question in view.discovery_questions)
        body.append(
            '<article class="pattern"><h3>仍需你确认的业务口径</h3>'
            "<p>这些口径会影响上面差异的解释，但现有快照无法回答；它们是澄清问题，不是取数请求。</p>"
            f"<ul>{items}</ul>"
            '<p class="scope-line">请在范围确认单 01「这次想弄清什么」里补充答案后再交回 Skill；'
            "不补充则按现有范围交付，不会自动追加查询。</p></article>"
        )
    note = "H 是共同命中数，K 是所述范围内证据足以判断的企业数，N 是全名单已确认企业数。未披露不算没有；样本内共现不代表购买倾向或客户优劣。"
    return ("discovery", "补充发现与待确认口径", note, "".join(body))


def _recommendations_chapter(view: ReportView) -> tuple[str, str, str] | None:
    if not view.recommendations:
        return None
    cards = []
    extra_cards = []
    for index, recommendation in enumerate(view.recommendations):
        cohort = _cohort_link_html(view, recommendation["cohort_key"])
        subject_ids = recommendation["subject_ids"]
        shown_ids = "、".join(subject_ids[:10])
        if len(subject_ids) > 10:
            shown_ids += f" 等 {len(subject_ids)} 家"
        products = "、".join(recommendation["product_names"]) or "产品待确认"
        target = cards if index < 5 else extra_cards
        target.append(
            '<article class="rec">'
            f'<h3>{_e(recommendation["question"] or "建议的业务问题")}</h3>'
            f'<div class="cohort-meta"><span class="badge">{_e(recommendation["topic"])}</span>{cohort}'
            f'<span class="badge teal">{recommendation["subject_count"]} 家主体</span></div>'
            f'<p><b>为什么：</b>{_e(recommendation["reason"] or UNKNOWN)}</p>'
            f'<p class="scope-line"><b>预填产品：</b>{_e(products)}<br><b>预填主体：</b>{_e(shown_ids or UNKNOWN)}</p>'
            "</article>"
        )
    body = "".join(cards)
    if extra_cards:
        body += _details(f"其余建议范围（{len(extra_cards)} 条）", "".join(extra_cards))
    note = "这些是下一步取数范围建议，不代表已执行、已取数或已报价；新增主体或专题需重新确认范围。"
    return ("recommendations", "下一步可执行的业务问题", note, body)


def _source_chapter(view: ReportView) -> tuple[str, str, str] | None:
    source_pairs = view.source_pairs()
    caliber_pairs = view.caliber_pairs()
    if not source_pairs and not caliber_pairs and not view.digest:
        return None
    body = []
    if source_pairs:
        rows = "".join(f"<div>{_e(label)}</div><div>{_e(value)}</div>" for label, value in source_pairs)
        body.append(f'<div class="kv-section screen-only"><h3>实际数据来源</h3><div class="kv">{rows}</div></div>')
    if caliber_pairs:
        rows = "".join(f"<div>{_e(label)}</div><div>{_e(value)}</div>" for label, value in caliber_pairs)
        body.append(f'<div class="kv-section screen-only"><h3>报告口径</h3><div class="kv">{rows}</div></div>')
    source_labels = {label for label, _value in source_pairs}
    provenance = [("报告内容摘要", f'<span class="digest">{_e(view.digest)}</span>')]
    if "生成时间" not in source_labels:
        provenance.append(("生成时间", _e(view.generated_display or view.generated_at or UNKNOWN)))
    if "运行模式" not in source_labels:
        provenance.append(("运行模式", _e(mode_label(view.mode))))
    if view.period and "观察期" not in source_labels:
        provenance.append(("观察期", _e(view.period)))
    if "完整性" not in source_labels:
        provenance.append(("完整性", "完整" if view.complete is True else ("部分覆盖" if view.complete is False else UNKNOWN)))
    body.append(
        '<div class="kv-section screen-only"><h3>版本与可复核信息</h3><div class="kv">'
        + "".join(f"<div>{_e(label)}</div><div>{value}</div>" for label, value in provenance)
        + "</div></div>"
    )
    print_items = [(label, value) for label, value in source_pairs[:8]]
    print_items.append(("报告内容摘要", view.digest))
    body.append(
        '<div class="kv-section print-only"><h3>来源与口径摘要</h3><div class="kv">'
        + "".join(f"<div>{_e(label)}</div><div>{_e(value)}</div>" for label, value in print_items)
        + "</div></div>"
    )
    body.append(
        _print_note(
            "打印版为业务简报；完整名单映射、企业画像、客群成员、交叉、企业级专题、证据索引、"
            "逐行覆盖和建议范围保留在同批次工作簿与冻结报告 JSON。"
        )
    )
    return ("sources", "数据来源与口径", "每个数字都有分子、分母、期间和来源；重渲染不重新取数。", "".join(body))


def _evidence_chapter(
    view: ReportView,
    counter: _TableCounter,
    evidence_ids: Sequence[str],
    *,
    shown_evidence: set[str],
    shown_subjects: set[str],
) -> tuple[str, str, str] | None:
    if not view.evidence and not view.coverage:
        return None
    body = []
    if evidence_ids:
        rows = [view.evidence_by_id[evidence_id] for evidence_id in evidence_ids if evidence_id in view.evidence_by_id]
        evidence_table = _table_html(
                view,
                rows,
                EVIDENCE_HTML_COLUMNS,
                table_id="table-evidence",
                caption="证据索引（先列结论引用，再列其余记录）",
                source="来源：冻结快照的证据视图；原文保留在冻结报告与工作簿",
                note="状态区分已观测、真实零、未披露、未查询、不适用、截断和错误；未返回不等于查无。",
                counter=counter,
                limit=len(evidence_ids),
                anchor_key="evidence_id",
                anchor_prefix="evidence-",
                shown_evidence=shown_evidence,
                shown_subjects=shown_subjects,
            )
        body.append(_details(f"完整证据索引（{len(rows)} 条；可追溯到来源字段）", evidence_table))
    if view.coverage:
        coverage_table = _table_html(
                view,
                view.coverage,
                COVERAGE_HTML_COLUMNS,
                table_id="table-coverage",
                caption="逐主体 × 产品覆盖",
                source="来源：冻结快照的覆盖视图",
                note="未查、不适用、错误不进 K/A 有效分母；部分覆盖不冒充全量。",
                counter=counter,
                limit=500,
                shown_evidence=shown_evidence,
                shown_subjects=shown_subjects,
            )
        body.append(_details(f"逐主体覆盖（{len(view.coverage)} 条）", coverage_table))
    if not body:
        return None
    return ("evidence", "证据与覆盖索引", "从结论回链到企业、来源字段和取得时间；不把缺失写成零。", "".join(body))


# --------------------------------------------------------------------------- #
# HTML assembly
# --------------------------------------------------------------------------- #


def _chart_bootstrap_js() -> str:
    return r"""
(function(){
  if(window.__handaas_boot_charts){window.__handaas_boot_charts();return;}
  window.__echarts_instances=window.__echarts_instances||[];
  var status=window.__handaas_chart_status={state:'waiting',total:0,ready:0,failed:0};
  var timer=null,retries=0,MAX_RETRIES=80,layoutRetries=0,MAX_LAYOUT_RETRIES=40;
  var MSG_LOADING='图表库正在加载，静态图与数据明细仍可查看。';
  var MSG_MISSING='图表交互不可用，已保留静态图表，数据明细仍可查看。';
  var MSG_LAYOUT='图表等待布局完成后渲染，静态图保持可见。';
  var MSG_FAILED='图表交互初始化失败，已保留静态图表。';
  function summarize(nodes){
    status.total=nodes.length;status.ready=0;status.failed=0;
    nodes.forEach(function(el){
      if(el.getAttribute('data-chart-state')==='ready'){status.ready++;}
      else if(el.getAttribute('data-chart-state')==='error'){status.failed++;}
    });
    status.state=status.ready===status.total?'ready':((status.ready+status.failed===status.total)?(status.ready?'degraded':'error'):'waiting');
  }
  function frameOf(el){var p=el.parentElement;if(p&&(' '+p.className+' ').indexOf(' chart-frame ')>-1){return p;}return null;}
  function setStatus(el,msg){var f=frameOf(el);if(f){var p=f.querySelector('.chart-status');if(p){p.textContent=msg;}}else{el.textContent=msg;}}
  function raf(fn){if(window.requestAnimationFrame){window.requestAnimationFrame(fn);}else{fn();}}
  function hasGeometry(chart,el){
    if(!chart||chart.getWidth()<2||chart.getHeight()<2){return false;}
    var svg=el.querySelector('svg');if(!svg){return false;}
    return !!svg.querySelector('path,rect,circle,line,text,polygon,polyline');
  }
  function boot(){
    if(document.readyState==='loading'){return;}
    var nodes=document.querySelectorAll('.chart-canvas');
    if(!nodes.length){summarize(nodes);return;}
    if(!window.echarts||typeof window.echarts.init!=='function'||typeof window.handaasChartOption!=='function'){
      var exhausted=retries>=MAX_RETRIES;
      nodes.forEach(function(el){
        if(el.__handaas_chart_ready){return;}
        el.__handaas_dependency_error=true;
        el.setAttribute('data-chart-state',exhausted?'error':'waiting');
        setStatus(el,exhausted?MSG_MISSING:MSG_LOADING);
        var f=frameOf(el);if(f){f.setAttribute('data-chart-state',exhausted?'error':'static');}
      });
      summarize(nodes);
      if(!exhausted&&timer===null){retries++;timer=setTimeout(function(){timer=null;boot();},100);}
      return;
    }
    if(timer!==null){clearTimeout(timer);timer=null;}
    var pendingLayout=0;
    nodes.forEach(function(el){
      if(el.__handaas_chart_ready){return;}
      var f=frameOf(el);
      if(el.getAttribute('data-chart-state')==='error'&&!el.__handaas_dependency_error){return;}
      if(window.ResizeObserver&&!el.__handaas_resize_observer){
        el.__handaas_resize_observer=new ResizeObserver(function(){
          var current=el.__handaas_chart;
          if(current&&typeof current.resize==='function'){
            try{
              var w=el.clientWidth;
              if(w>60&&el.__handaas_spec&&Math.abs(w-(el.__handaas_last_w||0))>=20){
                var nextOpt=window.handaasChartOption(el.__handaas_spec,w);
                if(nextOpt){current.setOption(nextOpt,true);el.__handaas_last_w=w;}
              }
              current.resize();
            }catch(ignored){}
          }else{boot();}
        });
        el.__handaas_resize_observer.observe(el);
      }
      if((el.getClientRects&&el.getClientRects().length===0)||el.clientWidth<2||el.clientHeight<2){
        el.setAttribute('data-chart-state','waiting');setStatus(el,MSG_LAYOUT);
        if(f){f.setAttribute('data-chart-state','static');}
        pendingLayout++;return;
      }
      var chart=null;
      try{
        var raw=el.getAttribute('data-spec');
        if(!raw){throw new Error('Missing chart configuration');}
        var spec=JSON.parse(raw);
        var opt=window.handaasChartOption(spec,el.clientWidth);
        if(!opt){throw new Error('Unsupported chart type');}
        el.textContent='';
        chart=window.echarts.init(el,null,{renderer:'svg'});
        chart.setOption(opt);
        el.__handaas_spec=spec;el.__handaas_last_w=el.clientWidth;
        var zr=chart.getZr();
        if(zr&&typeof zr.flush==='function'){zr.flush();}
        if(!hasGeometry(chart,el)){throw new Error('Empty chart geometry');}
        el.__handaas_chart=chart;el.__handaas_chart_ready=true;el.__handaas_dependency_error=false;
        el.setAttribute('data-chart-state','ready');
        window.__echarts_instances.push(chart);
        if(f){f.setAttribute('data-chart-state','ready');var p=f.querySelector('.chart-status');if(p){p.textContent='';}}
        raf(function(){try{chart.resize();}catch(ignored){}});
      }catch(e){
        if(chart&&typeof chart.dispose==='function'){try{chart.dispose();}catch(ignored){}}
        el.__handaas_dependency_error=false;
        el.setAttribute('data-chart-state','error');
        setStatus(el,MSG_FAILED);
        if(f){f.setAttribute('data-chart-state','error');}
      }
    });
    summarize(nodes);
    if(pendingLayout&&layoutRetries<MAX_LAYOUT_RETRIES){layoutRetries++;setTimeout(boot,100);}
  }
  window.__handaas_boot_charts=boot;
  window.__echarts_resize_all=function(){(window.__echarts_instances||[]).forEach(function(c){try{c.resize();}catch(e){}});};
  function bootAfterLayout(){raf(function(){boot();window.__echarts_resize_all();});}
  window.addEventListener('resize',window.__echarts_resize_all);
  window.addEventListener('load',bootAfterLayout);
  window.addEventListener('pageshow',bootAfterLayout);
  window.addEventListener('handaas:echarts-ready',bootAfterLayout);
  window.addEventListener('orientationchange',bootAfterLayout);
  document.addEventListener('load',function(event){if(event.target&&event.target.tagName==='SCRIPT'){boot();}},true);
  document.addEventListener('DOMContentLoaded',bootAfterLayout);
  document.addEventListener('visibilitychange',boot);
  if(document.fonts&&document.fonts.ready){document.fonts.ready.then(function(){window.__echarts_resize_all();});}
  [0,300,1000,2500].forEach(function(ms){setTimeout(function(){boot();window.__echarts_resize_all();},ms);});
  boot();
})();
"""


def _anchor_script() -> str:
    return r"""
(function(){
  function openTarget(){
    var hash=location.hash;
    if(!hash||hash.length<2){return;}
    var target=document.querySelector(hash);
    if(target){var details=target.closest('details');if(details){details.open=true;}}
  }
  window.addEventListener('hashchange',openTarget);
  if(document.readyState==='loading'){document.addEventListener('DOMContentLoaded',openTarget);}
  else{openTarget();}
})();
"""


def _load_vendor() -> str:
    try:
        javascript = VENDOR_PATH.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise SkillError(
            f"缺少或无法读取本地 ECharts 图表库：{VENDOR_PATH}；请恢复 assets/vendor/echarts.min.js 后重试。"
        ) from exc
    if not javascript.strip():
        raise SkillError(f"本地 ECharts 图表库为空：{VENDOR_PATH}；不能生成离线图表报告。")
    return javascript


# --------------------------------------------------------------------------- #
# Baseline three-question publication
# --------------------------------------------------------------------------- #


def _basic_dimension_entries(view: ReportView, portrait: Mapping[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    entries: list[tuple[str, dict[str, Any]]] = []
    seen: set[tuple[str, str]] = set()
    for raw in portrait.get("dimensions") or ():
        if not base_portrait_dimension_allowed(raw):
            continue
        facts = view.portrait_dimension(raw)
        marker = ("dimension", facts["raw"])
        if marker in seen or not facts["raw"]:
            continue
        seen.add(marker)
        entries.append(("dimension", facts))
    # District values are already city-qualified ("广州市 / 天河区"). The
    # city×district intersection repeats the same counted combinations, so the
    # human read shows one of them; the audit workbook keeps both.
    district_listed = any(
        plain_text(raw).strip() == "district"
        and base_portrait_dimension_allowed(raw)
        for raw in (portrait.get("dimensions") or ())
    )
    district_rows = view.portrait_dimension("district")["rows"] if district_listed else []
    for raw in portrait.get("cross_dimensions") or ():
        if not base_portrait_dimension_allowed(raw):
            continue
        if district_rows and cross_dimension_key(raw) == cross_dimension_key("city×district"):
            continue
        facts = view.portrait_cross(raw)
        marker = ("cross", cross_dimension_key(raw))
        if marker in seen or not facts["raw"]:
            continue
        seen.add(marker)
        entries.append(("cross", facts))
    return entries


def _basic_metric_text(value: Any) -> str:
    text = count_text(value)
    return text if text in {UNKNOWN, MISSING} else f"{text} 家"


def _basic_ratio_note() -> str:
    return "已知占比只在 K > 0 时计算；未知单列，不按 0 计，也不计算未知占比。"


def _basic_order_note(limit: int) -> str:
    return (
        f"按客户数从多到少排列，仅列前 {limit} 项；并列按取值排序。"
        "这是本批计数排序，不代表整体占比、优劣或主导地位。"
    )


def _basic_dimension_meta(raw: str, facts: Mapping[str, Any]) -> str:
    if not facts.get("rows"):
        return "本批无可用记录"
    ks = {row.get("K") for row in facts["rows"]}
    unknowns = {row.get("unknown_count") for row in facts["rows"]}
    ns = {row.get("N") for row in facts["rows"]}
    if raw == "qualification" or len(ks) > 1 or len(unknowns) > 1 or len(ns) > 1:
        return f"主体 N={_basic_metric_text(facts.get('N'))}；各项 K / 未知见行"
    return (
        f"主体 N={_basic_metric_text(facts.get('N'))}"
        f" · 可判断 K={_basic_metric_text(facts.get('K'))}"
        f" · 未知 {_basic_metric_text(facts.get('unknown'))}"
    )


def _basic_dimension_note(raw: str, facts: Mapping[str, Any]) -> str:
    note = BASIC_DIMENSION_NOTES.get(raw, "只描述已取得的基础事实；缺失不按零计。")
    return f"{note} {_basic_order_note(BASIC_DIMENSION_LIMIT)} {_basic_ratio_note()}"


def _basic_dim_head(label: str, meta: str) -> str:
    meta_html = f'<span class="basic-dim-meta">{_e(meta)}</span>' if meta else ""
    return f'<div class="basic-dim-head"><h3>{_e(label)}</h3>{meta_html}</div>'


def _basic_chart_dimension(view: ReportView) -> str:
    preferred = ("city", "province", "industry_l2", "size", "headcount_band")
    for raw in preferred:
        if not any(raw in (portrait.get("dimensions") or ()) for portrait in view.base_portrait):
            continue
        facts = view.portrait_dimension(raw)
        if len(facts["rows"]) >= 2:
            return raw
    return ""


def _basic_chart_html(
    view: ReportView,
    raw: str,
    facts: Mapping[str, Any],
) -> str:
    rows = facts["rows"][:BASIC_CHART_LIMIT]
    labels = []
    values = []
    for row in rows:
        value = plain_text(row.get("value"))
        labels.append(value if len(value) <= 10 else value[:9] + "…")
        values.append(int(row.get("H") or 0))
    chart_id = f"basic-chart-{_slug(raw) or 'dimension'}"
    source = _source_join(
        BASIC_DIMENSION_NOTES.get(raw, ""),
        _basic_dimension_meta(raw, facts),
        f"共 {facts['total_values']} 个取值，图列客户数前 {len(rows)} 项；完整取值与分母见配套 Excel / 冻结 JSON",
        view.period,
    )
    return _chart_html(
        chart_id=chart_id,
        chart_type="bar",
        spec={"type": "bar", "names": labels, "values": values, "orient": "h"},
        caption=f"{facts['label']}（客户数 H，按家计）",
        source=source,
        table_id=f"{chart_id}-data",
        table_number=0,
        link_text="展开图据",
        fallback_rows=rows,
        fallback_columns=BASIC_DIMENSION_COLUMNS,
    )


def _basic_dimension_section(
    view: ReportView,
    raw: str,
    facts: Mapping[str, Any],
    counter: _TableCounter,
    *,
    as_chart: bool,
) -> str:
    head = _basic_dim_head(facts["label"], _basic_dimension_meta(raw, facts))
    if not facts["rows"]:
        return head + '<p class="empty-line">本批未取得该维度的可判断记录；不补造分类或比例。</p>'
    if as_chart and len(facts["rows"]) >= 2:
        return head + '<div class="chart-grid">' + _basic_chart_html(view, raw, facts) + "</div>"
    display_rows = facts["rows"]
    if raw == "district":
        display_rows = [
            {**row, "value": plain_text(row.get("value")).replace(" / ", " · ")}
            for row in facts["rows"]
        ]
    table = _table_html(
        view,
        display_rows,
        BASIC_DIMENSION_COLUMNS,
        table_id=f"basic-{_slug(raw) or 'dimension'}",
        caption="取值分布",
        source="",
        note=_basic_dimension_note(raw, facts),
        counter=counter,
        limit=BASIC_DIMENSION_LIMIT,
    )
    return head + table


def _basic_cross_note(raw: str) -> str:
    parts = set(cross_dimension_key(raw).split("×"))
    notes = ["实际共同出现计数，不使用两个独立排行榜拼接。共现不等于因果。"]
    if parts & {"province", "city", "district", "region"}:
        notes.append("注册地口径，不是实际经营、销售或项目所在地。")
    if "district" in parts:
        notes.append("区县按城市归属展示，同名区县不跨城市合并。")
    if "industry_l1" in parts or "industry_l2" in parts or "industry_l3" in parts:
        notes.append("行业层级为注册国标行业口径，不向下混算行业层级。")
    if "size" in parts:
        notes.append("规模档位为规范大中小微四档，不与人员数量来源区间混算。")
    if "headcount_band" in parts:
        notes.append("人员数量为来源区间，不折算规模档位。")
    if "keywords" in parts:
        notes.append("业务关键词为多标签，逐值计企业数，不求和。")
    if "qualification" in parts:
        notes.append("资质标记逐项独立分母，缺失不当作不具备。")
    return f"{' '.join(notes)} {_basic_order_note(BASIC_DIMENSION_LIMIT)} {_basic_ratio_note()}"


def _basic_cross_section(
    view: ReportView,
    raw: str,
    facts: Mapping[str, Any],
    counter: _TableCounter,
) -> str:
    head = _basic_dim_head(f"实际交叉：{facts['label']}", _basic_dimension_meta(raw, facts))
    if not facts["rows"]:
        return head + '<p class="empty-line">本批未取得该交叉的可判断组合；不推算未返回的组合。</p>'
    display_rows = [
        {**row, "value": plain_text(row.get("value")).replace(" / ", " · ")}
        for row in facts["rows"]
    ]
    table = _table_html(
        view,
        display_rows,
        BASIC_CROSS_COLUMNS,
        table_id=f"basic-cross-{_slug(facts['label']) or 'cross'}",
        caption="组合分布",
        source="",
        note=_basic_cross_note(raw),
        counter=counter,
        limit=BASIC_DIMENSION_LIMIT,
    )
    return head + table


def _basic_question_body(
    view: ReportView,
    portrait: Mapping[str, Any],
    counter: _TableCounter,
    chart_dimension: str,
) -> str:
    body = []
    summary = plain_text(portrait.get("summary"))
    if summary:
        body.append(f'<p class="basic-summary">{_e(summary)}</p>')
    else:
        body.append(
            '<p class="basic-summary muted">本批未提供该问题的文字摘要；下面只列已取得的事实计数，不作推断。</p>'
        )
    if not view.confirmed_subjects:
        body.append(
            '<p class="empty-line">名单尚未确认可发布的企业主体，本问题暂无可统计事实；'
            "不补造企业、分类或比例。</p>"
        )
        return "".join(body)
    entries = _basic_dimension_entries(view, portrait)
    if not entries:
        body.append('<p class="empty-line">本批未配置该问题的基础维度；不补充未查询的分类。</p>')
        return "".join(body)
    for kind, facts in entries:
        if kind == "cross":
            body.append(_basic_cross_section(view, facts["raw"], facts, counter))
        else:
            body.append(
                _basic_dimension_section(
                    view,
                    facts["raw"],
                    facts,
                    counter,
                    as_chart=facts["raw"] == chart_dimension,
                )
            )
    return "".join(body)


def _basic_headline(view: ReportView) -> str:
    if view.confirmed_subjects:
        return (
            f"本报告基于本批已确认的 {view.confirmed_subjects} 家企业，"
            "按三个问题整理基础画像：是谁、有什么特征、在哪里。"
        )
    if view.is_dry_run:
        return "本次试运行只确认名单与范围，未取得可发布的企业画像；三问按空状态呈现。"
    return "本批名单尚未确认可发布的企业主体，三个问题暂无可统计事实；不补造企业或比例。"


def _basic_metric_cards(view: ReportView) -> str:
    dims: set[str] = set()
    crosses: set[str] = set()
    for portrait in view.base_portrait:
        for raw in portrait.get("dimensions") or ():
            if base_portrait_dimension_allowed(raw) and view.portrait_dimension(raw)["rows"]:
                dims.add(plain_text(raw))
        for raw in portrait.get("cross_dimensions") or ():
            if base_portrait_dimension_allowed(raw) and view.portrait_cross(raw)["rows"]:
                crosses.add(cross_dimension_key(raw))
    items = [
        ("已确认主体", str(view.confirmed_subjects), "家", "按主体去重，非名单行数"),
        ("原名单", str(view.input_rows), "行", "重复行共享主体"),
        ("有数据的基础维度", str(len(dims)), "个", "只计已取得记录"),
        ("有数据的实际交叉", str(len(crosses)), "组", "只计已返回组合"),
    ]
    cards = []
    for label, value, unit, note in items:
        cards.append(
            f'<div class="metric"><div class="m-label">{_e(label)}</div>'
            f'<div class="m-value">{_e(value)}<span class="unit">{_e(unit)}</span></div>'
            f'<div class="m-note">{_e(note)}</div></div>'
        )
    return f'<div class="cover-metrics">{"".join(cards)}</div>' if cards else ""


def _basic_answers_html(view: ReportView) -> str:
    cards = []
    for portrait in view.base_portrait:
        summary = portrait.get("summary") or "本批暂无该问题的文字摘要；下列只列已取得的事实计数。"
        cards.append(
            '<div class="basic-answer">'
            f'<div class="ba-title">{_e(portrait["title"])}</div>'
            f'<p>{_e(_short(summary, 180))}</p></div>'
        )
    return (
        '<div class="basic-answers"><p class="cover-index-label">客户三问 · 先看结论</p>'
        f'{"".join(cards)}</div>'
    )


def _basic_cover_scope(view: ReportView) -> str:
    items = []
    if view.list_label:
        items.append(("名单", view.list_label))
    if view.input_rows:
        items.append(("原名单", f"{view.input_rows} 行"))
    if view.confirmed_subjects:
        items.append(("已确认主体", f"{view.confirmed_subjects} 家"))
    if view.period:
        items.append(("观察期", view.period))
    if view.complete is False:
        items.append(("数据状态", "部分覆盖"))
    if view.generated_display:
        items.append(("生成时间", view.generated_display))
    if not items:
        return ""
    body = "".join(f"<div><span>{_e(label)}</span><strong>{_e(value)}</strong></div>" for label, value in items[:6])
    return f'<div class="cover-scope">{body}</div>'


def _basic_cover_html(
    view: ReportView,
    chapters: Sequence[tuple[str, str]],
    *,
    with_workbook: bool,
    with_pdf: bool,
) -> str:
    mode_badge = (
        f'<span class="cover-mode {"live" if view.mode == "live" and not view.is_dry_run else ""}">'
        f"{_e(mode_label(view.mode)) if view.mode else '模式未披露'}</span>"
    )
    links = "".join(
        f'<a href="#{_e(chapter_id)}"><span class="ci-no">{order:02d}</span>'
        f"<span>{_e(title)}</span></a>"
        for order, (chapter_id, title) in enumerate(chapters, start=1)
    )
    generated = view.generated_display or view.generated_at or ""
    return (
        '<section class="cover">'
        '<div class="cover-top"><div><div class="brand-kicker">HANDaaS · CUSTOMER BASE</div>'
        f'<div class="brand-title">{BASIC_BRAND_TITLE}</div></div>'
        f"{mode_badge}</div>"
        '<div class="cover-main"><p class="cover-kicker">三个问题 · 事实计数 · 来源可核</p>'
        f"<h1>{BASIC_TITLE}</h1>"
        f'<p class="cover-lead">{_e(_basic_headline(view))}</p>'
        f"{_basic_answers_html(view)}"
        f"{_basic_metric_cards(view)}"
        f"{_basic_cover_scope(view)}"
        '<div class="cover-index"><p class="cover-index-label">REPORT MAP · 报告结构</p>'
        f'<div class="cover-index-grid">{links}</div></div>'
        f'<div class="cover-foot"><span>同一冻结报告生成 HTML / Markdown'
        f'{" / Excel" if with_workbook else ""}{" / PDF" if with_pdf else ""}</span>'
        f"<span>{_e(generated)}</span></div>"
        "</div></section>"
    )


def _basic_notices_html(view: ReportView) -> str:
    notices = []
    if view.is_dry_run:
        notices.append(
            '<div class="notice"><span class="notice-title">试运行，不是已取数报告</span>'
            "本次只确认名单与范围；没有示例企业、虚构统计或空图。</div>"
        )
    if not view.confirmed_subjects:
        notices.append(
            '<div class="notice"><span class="notice-title">尚未确认可发布主体</span>'
            "三个问题按空状态呈现；不补造企业、分类、比例或交叉。</div>"
        )
    if view.complete is False:
        notices.append(
            '<div class="notice"><span class="notice-title">部分覆盖</span>'
            "本次快照存在分页、调用上限或上游缺口；部分结果不冒充全量。</div>"
        )
    return "".join(notices)


def _basic_footer_html(view: ReportView, workbook_href: str | None, *, with_workbook: bool) -> str:
    pieces = [
        '<p class="basic-foot">',
        "口径：N 为本批已确认独立主体；K 为能判断该维度或组合的主体；H 为客户数命中；"
        "未知单列，不按 0 计；A（适用）与未查/不适用状态见配套明细。"
        "注册省市为登记地址，不是实际经营、销售或项目所在地。",
    ]
    if with_workbook:
        if workbook_href:
            pieces.append(
                f' 完整分布、交叉计数、名单映射、原始证据与覆盖见 '
                f'<a href="{_e(workbook_href)}">《{_e(BASIC_WORKBOOK_LABEL)}》Excel</a> 与冻结 JSON。'
            )
        else:
            pieces.append(
                f" 完整分布、交叉计数、名单映射、原始证据与覆盖见同批次《{_e(BASIC_WORKBOOK_LABEL)}》Excel 与冻结 JSON。"
            )
    else:
        pieces.append(" 完整分布、交叉计数、名单映射与原始证据见冻结 JSON。")
    pieces.append("</p>")
    return "".join(pieces)


def _build_basic_html(
    view: ReportView,
    *,
    with_workbook: bool,
    with_pdf: bool,
    workbook_href: str | None,
) -> str:
    counter = _TableCounter()
    chart_dimension = _basic_chart_dimension(view)
    chapters: list[tuple[str, str, str, str]] = []
    for ordinal, portrait in enumerate(view.base_portrait, start=1):
        key = portrait["key"]
        chapters.append(
            (
                key,
                portrait["title"],
                BASIC_QUESTION_NOTES.get(key, "只描述本批已取得的基础事实。"),
                _basic_question_body(view, portrait, counter, chart_dimension),
            )
        )
    body_chapters = [
        _chapter(order, chapter_id, title, note, body)
        for order, (chapter_id, title, note, body) in enumerate(chapters, start=1)
    ]
    cover = _basic_cover_html(
        view,
        [(chapter_id, title) for chapter_id, title, _note, _body in chapters],
        with_workbook=with_workbook,
        with_pdf=with_pdf,
    )
    download = ""
    if with_workbook:
        if workbook_href:
            download = (
                '<p class="download-link no-print">配套核对：'
                f'<a href="{_e(workbook_href)}">打开 / 下载《{_e(BASIC_WORKBOOK_LABEL)}》Excel</a></p>'
            )
        else:
            download = (
                f'<p class="download-link no-print">配套核对：同批次《{_e(BASIC_WORKBOOK_LABEL)}》Excel。</p>'
            )
    has_charts = 'class="chart-canvas"' in "".join(body_chapters)
    chart_scripts = (
        f"<script>{_load_vendor()}</script><script>{_chart_bootstrap_js()}</script>"
        if has_charts
        else ""
    )
    chart_scripts += f"<script>{_anchor_script()}</script>"
    document = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<link rel="icon" href="data:,">'
        f"<title>{BASIC_TITLE}</title>"
        f"<style>{CSS}</style>"
        "</head><body>"
        f'<main class="page">{cover}{_basic_notices_html(view)}{download}'
        f'{"".join(body_chapters)}{_basic_footer_html(view, workbook_href, with_workbook=with_workbook)}'
        "</main>"
        f"{chart_scripts}"
        "</body></html>"
    )
    try:
        from static_charts import embed_static_charts
    except ImportError as exc:  # pragma: no cover
        raise SkillError("缺少本地静态图表模块 scripts/static_charts.py；不能生成图表 HTML。") from exc
    try:
        return embed_static_charts(document, VENDOR_PATH)
    except RuntimeError as exc:
        raise SkillError(str(exc)) from None


# --------------------------------------------------------------------------- #
# Visual three-question edition (analysis-owned portrait panels)
# --------------------------------------------------------------------------- #


def _visual_groups(view: ReportView) -> dict[str, list[dict[str, Any]]]:
    return {section: list(view.portrait_panels_by_section.get(section, ())) for section in PORTRAIT_PANEL_SECTIONS}


def _portrait_panel_signature(panel: Mapping[str, Any]) -> tuple[Any, ...] | None:
    rows = panel.get("rows") or []
    if not rows:
        return None
    return tuple(
        (
            plain_text(row.get("label")),
            plain_text(row.get("column")),
            number(row.get("value")),
            number(row.get("x")),
            number(row.get("y")),
            number(row.get("denom")),
        )
        for row in rows
    )


def _portrait_chart_spec(panel: Mapping[str, Any], *, allow: bool) -> dict[str, Any] | None:
    """Ask the analysis-owned chart planner for one panel's JSON spec.

    Planning is pure Python, so the Markdown-only path never loads Node. A
    ``None`` result is a deliberate suppression (too few observations, a wall
    of categories, or a non-chart relation), not an error.
    """
    if not allow or not panel.get("rows"):
        return None
    try:
        from portrait_charts import plan_chart
    except ImportError as exc:  # pragma: no cover - dependency guard
        raise SkillError(
            "缺少本地图表规划模块 scripts/portrait_charts.py；不能生成视觉版报告。"
        ) from exc
    spec = plan_chart(dict(panel))
    if not isinstance(spec, Mapping):
        return None
    chart_type = plain_text(spec.get("type")).strip()
    if chart_type not in VISUAL_CHART_TYPES:
        return None
    return dict(spec)


def _portrait_chart_priority(panel: Mapping[str, Any]) -> int:
    # A within-industry comparison or a geographic intersection earns its
    # space: neither can be read from a list of marginal counts. Simple
    # breakdowns remain available as prose when another chart explains more.
    if panel["relation"] in {"paired", "matrix"} or panel["key"] == "industry-vocabulary":
        return 0
    if panel["relation"] in {"series", "rates"}:
        return 1
    return 2


def _visual_chart_plan(
    view: ReportView,
    groups: Mapping[str, Sequence[dict[str, Any]]],
) -> dict[str, tuple[set[int], dict[int, dict[str, Any] | None]]]:
    """Pick at most three nonredundant figures per question, eight overall.

    Prefer distinct encodings per question before adding a second rank chart.
    Identical counts are not drawn twice; unplotted evidence stays in prose.
    """
    allow = bool(view.confirmed_subjects) and not view.is_dry_run
    plan: dict[str, tuple[set[int], dict[int, dict[str, Any] | None]]] = {}
    for section in PORTRAIT_PANEL_SECTIONS:
        panels = list(groups.get(section) or ())
        specs = {index: _portrait_chart_spec(panel, allow=allow) for index, panel in enumerate(panels)}
        chosen: set[int] = set()
        used: set[tuple[Any, ...]] = set()
        seen_types: set[str] = set()
        for index in sorted(
            range(len(panels)),
            key=lambda item: (_portrait_chart_priority(panels[item]), item),
        ):
            panel = panels[index]
            spec = specs[index]
            if not spec:
                continue
            signature = _portrait_panel_signature(panel)
            if signature is None or signature in used or spec["type"] in seen_types:
                continue
            chosen.add(index)
            used.add(signature)
            seen_types.add(spec["type"])
            if len(chosen) >= VISUAL_MAX_CHARTS_PER_SECTION:
                break
        if len(chosen) < VISUAL_MAX_CHARTS_PER_SECTION:
            for index, panel in enumerate(panels):
                if index in chosen or not specs[index]:
                    continue
                signature = _portrait_panel_signature(panel)
                if signature is None or signature in used:
                    continue
                chosen.add(index)
                used.add(signature)
                if len(chosen) >= VISUAL_MAX_CHARTS_PER_SECTION:
                    break
        plan[section] = (chosen, specs)

    # The same data must not be drawn again in another question (for example
    # a city rank repeated in "who" and "where").
    seen_global: set[tuple[Any, ...]] = set()
    for section in PORTRAIT_PANEL_SECTIONS:
        chosen, _specs = plan[section]
        panels = list(groups.get(section) or ())
        for index in sorted(chosen):
            signature = _portrait_panel_signature(panels[index])
            if signature is None or signature in seen_global:
                chosen.discard(index)
            else:
                seen_global.add(signature)

    total = sum(len(chosen) for chosen, _specs in plan.values())
    while total > VISUAL_MAX_CHARTS:
        section = max(
            PORTRAIT_PANEL_SECTIONS,
            key=lambda name: (len(plan[name][0]), PORTRAIT_PANEL_SECTIONS.index(name)),
        )
        chosen, _specs = plan[section]
        if not chosen:
            break
        chosen.remove(max(chosen))
        total -= 1
    return plan


def _visual_coverage_text(view: ReportView, panel: Mapping[str, Any]) -> str:
    known = panel.get("known")
    qualifier = "同时有行业和业务词记录" if panel.get("positive_only") else "可判断"
    total = panel.get("total")
    if total is None and view.confirmed_subjects:
        total = view.confirmed_subjects
    if known is not None and total is not None:
        return f"{qualifier} {int(known)} 家 / 已确认 {int(total)} 家主体"
    if known is not None:
        return f"{qualifier} {int(known)} 家"
    if total is not None:
        return f"已确认 {int(total)} 家主体"
    return "面板未提供独立分母，不补算"


def _visual_meta_text(view: ReportView, panel: Mapping[str, Any]) -> str:
    pieces: list[str] = [f"覆盖：{_visual_coverage_text(view, panel)}"]
    relation = panel.get("relation")
    rows = panel.get("rows") or ()
    if relation in {"rates", "paired"} or any(
        row.get("sector_known") is not None or row.get("denom") is not None for row in rows
    ):
        pieces.append("逐项分母见图据")
    source = panel.get("source")
    if source:
        pieces.append(f"来源：{source}")
    if view.period:
        pieces.append(f"观察期：{view.period}")
    limit = panel.get("limit")
    if limit:
        pieces.append(f"读法：{limit}")
    return "；".join(pieces)


def _portrait_fallback_rows(panel: Mapping[str, Any]) -> list[dict[str, Any]]:
    relation = plain_text(panel.get("relation"))
    rows: list[dict[str, Any]] = []
    fraction_y = relation == "paired" and plain_text(panel.get("y_scale")) in {
        "fraction",
        "ratio",
        "proportion",
    }
    for raw in panel.get("rows") or ():
        item = dict(raw)
        item["H"] = number(raw.get("value"))
        if relation in {"rates", "paired"}:
            item["K"] = number(raw.get("denom"))
        elif raw.get("sector_known") is not None:
            # A vocabulary row is scoped to one industry; its own observed
            # denominator is more honest than the whole-panel known count.
            item["K"] = number(raw.get("sector_known"))
        else:
            item["K"] = number(panel.get("known"))
        if fraction_y:
            y_value = number(raw.get("y"))
            item["y_value"] = f"{y_value * 100:.1f}%" if y_value is not None else ""
        else:
            item["y_value"] = raw.get("y")
        rows.append(item)
    return rows


def _portrait_fallback_columns(
    panel: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    relation = plain_text(panel.get("relation"))
    if relation == "paired":
        columns = [
            {"key": "label", "label": "行业 / 取值", "kind": "text", "width": 26},
            {"key": "x", "label": plain_text(panel.get("x_label")) or "x（面板坐标）", "kind": "text", "width": 14},
            {"key": "y_value", "label": plain_text(panel.get("y_label")) or "y（比例）", "kind": "text", "width": 14},
            {"key": "H", "label": "命中 H（家）", "kind": "count", "width": 11},
            {"key": "K", "label": "可判断 K（家）", "kind": "count", "width": 12},
            {"key": "ratio_hk", "label": "H/K", "kind": "ratio", "numerator": "H", "denominator": "K", "width": 9},
        ]
    elif relation == "matrix":
        columns = [
            {"key": "label", "label": plain_text(panel.get("row_label")) or "行标签", "kind": "text", "width": 22},
            {"key": "column", "label": plain_text(panel.get("column_label")) or "列标签", "kind": "text", "width": 22},
            {"key": "H", "label": "客户数 H（家）", "kind": "count", "width": 12},
        ]
    elif relation == "series":
        columns = [
            {"key": "label", "label": "年份", "kind": "text", "width": 10},
            {"key": "H", "label": "客户数 H（家）", "kind": "count", "width": 12},
        ]
    elif relation == "rates":
        columns = [
            {"key": "label", "label": "指标 / 取值", "kind": "text", "width": 26},
            {"key": "H", "label": "命中 H（家）", "kind": "count", "width": 11},
            {"key": "K", "label": "可判断 K（家）", "kind": "count", "width": 12},
            {"key": "ratio_hk", "label": "H/K", "kind": "ratio", "numerator": "H", "denominator": "K", "width": 9},
        ]
    elif relation == "table":
        columns = [
            {"key": "label", "label": "名单里出现的记录", "kind": "text", "width": 26},
            {"key": "H", "label": "涉及企业（家）", "kind": "count", "width": 12},
            {"key": "note", "label": "如何解读", "kind": "text", "width": 46},
        ]
    else:
        columns = [
            {"key": "label", "label": "取值", "kind": "text", "width": 26},
            {"key": "H", "label": "客户数 H（家）", "kind": "count", "width": 12},
            {"key": "K", "label": "可判断 K（家）", "kind": "count", "width": 12},
            {"key": "ratio_hk", "label": "占比 H/K", "kind": "ratio", "numerator": "H", "denominator": "K", "width": 9},
        ]
    for key, column in VISUAL_EXTRA_ROW_COLUMNS.items():
        if not any(key in row for row in rows):
            continue
        if key in {"sector", "term"}:
            # The vocabulary label is usually "行业 · 词项"; repeating the
            # same text in its own column adds width without information.
            if all(
                not row.get(key) or plain_text(row.get(key)) in plain_text(row.get("label"))
                for row in rows
            ):
                continue
        columns.append(dict(column))
    return columns


def _portrait_summary_html(panel: Mapping[str, Any]) -> str:
    summary = plain_text(panel.get("summary"))
    if summary:
        return f'<p class="visual-read">{_e(summary)}</p>'
    return '<p class="visual-read muted">本图据只列已取得的计数；不补造解读。</p>'


def _portrait_panel_title(panel: Mapping[str, Any]) -> str:
    return (
        plain_text(panel.get("title"))
        or plain_text(panel.get("section_label"))
        or plain_text(panel.get("key"))
        or "图据"
    )


def _portrait_chart_panel(view: ReportView, panel: Mapping[str, Any], spec: Mapping[str, Any], position: int) -> str:
    section = _slug(panel.get("section")) or "section"
    slug = _slug(panel.get("key")) or f"panel-{position}"
    chart_id = f"panel-{section}-{slug}-{position}"
    rows = _portrait_fallback_rows(panel)
    meta = _visual_meta_text(view, panel)
    chart_note = plain_text(spec.get("note"))
    if chart_note:
        meta += f"；图注：{chart_note}"
    caption = _visual_coverage_text(view, panel)
    if panel["relation"] in {"rates", "paired"}:
        caption += "。分母随指标或行业而变，见各点的家数。"
    elif panel["relation"] == "series":
        caption += "。成立时间不等于获客时间。"
    elif panel["section"] == "where":
        caption += "。注册地不代表实际经营地。"
    if view.overview_questions is not None:
        if panel.get("positive_only"):
            caption += "。只标已出现的词；图中空白不是零。"
        if panel.get("source"):
            caption += f" 来源：{panel['source']}。"
    if (names := spec.get("names")) and len(names) < len(rows):
        caption += f" 图中列出 {len(names)} 项，完整 {len(rows)} 项见图据。"
    figure = _chart_html(
        chart_id=chart_id,
        chart_type=plain_text(spec.get("type")),
        spec=spec,
        caption=_portrait_panel_title(panel),
        source=caption,
        detail_note=meta,
        table_id=f"{chart_id}-data",
        table_number=0,
        fallback_rows=rows,
        fallback_columns=_portrait_fallback_columns(panel, rows),
        link_text="展开图据",
        scroll_hint=view.overview_questions is not None and spec["type"] == "heatmap",
    )
    return f'<article class="visual-panel">{_portrait_summary_html(panel)}{figure}</article>'


def _portrait_note_panel(view: ReportView, panel: Mapping[str, Any], position: int) -> str:
    section = _slug(panel.get("section")) or "section"
    slug = _slug(panel.get("key")) or f"panel-{position}"
    panel_id = f"panel-note-{section}-{slug}-{position}"
    title = _portrait_panel_title(panel)
    relation = plain_text(panel.get("relation_label")) or plain_text(panel.get("relation"))
    tag = f'<span class="vn-tag">{_e(relation)}</span>' if relation else ""
    details = ""
    rows = _portrait_fallback_rows(panel)
    if rows:
        table = _chart_fallback_table(
            rows,
            _portrait_fallback_columns(panel, rows),
            table_id=f"{panel_id}-data",
            caption=f"{title} · 图据",
        )
        if panel.get("relation") == "table":
            details = table
        else:
            print_class = " no-print" if view.overview_questions is not None else ""
            details = (
                f'<details class="panel-data{print_class}"><summary>展开图据（{len(rows)} 行）</summary>'
                f"{table}</details>"
            )
    return (
        f'<article class="visual-note" id="{_e(panel_id)}">'
        f'<div class="vn-head"><h3>{_e(title)}</h3>{tag}</div>'
        f"{_portrait_summary_html(panel)}"
        f'<p class="visual-meta">{_e(_visual_meta_text(view, panel))}</p>'
        f"{details}</article>"
    )


def _visual_question_body(
    view: ReportView,
    section: str,
    panels: Sequence[Mapping[str, Any]],
    plan: Mapping[str, tuple[set[int], dict[int, dict[str, Any] | None]]],
) -> str:
    if view.is_dry_run:
        return '<p class="empty-line">本问题暂无可统计事实。</p>'
    if not view.confirmed_subjects:
        return '<p class="empty-line">名单尚未确认可发布的企业主体，本问题暂无可统计事实；不补造企业、分类或比例。</p>'
    if not panels:
        return '<p class="empty-line">本次冻结报告未提供该问题的图据面板；不补充未查询的分类或比例。</p>'
    chosen, specs = plan.get(section, (set(), {}))
    charts: list[str] = []
    notes: list[str] = []
    for index, panel in enumerate(panels):
        spec = specs.get(index)
        if index in chosen and spec:
            charts.append(_portrait_chart_panel(view, panel, spec, index + 1))
        else:
            notes.append(_portrait_note_panel(view, panel, index + 1))
    # Selected figures lead the section; the remaining useful lenses stay as
    # short written reads with collapsed values rather than interrupting the
    # visual sequence.
    return "".join([*charts, *notes])



def _visual_headline(view: ReportView) -> str:
    if view.confirmed_subjects:
        panels = {p["key"]: p for p in view.portrait_panels}
        findings = []
        city = panels.get("where_city_structure")
        if city and city["rows"]:
            rows = city["rows"]
            if len(rows) == 1 or rows[0]["value"] > rows[1]["value"]:
                findings.append(f"注册城市已知的 {city['known']} 家中，"
                                f"{rows[0]['value']} 家注册在{rows[0]['label']}")
            else:
                findings.append(f"注册城市已知的 {city['known']} 家分布在 {len(rows)} 个城市")
        sector = panels.get("who_industry_l2_structure")
        if sector and sector["rows"]:
            findings.append(f"行业可判断的 {sector['known']} 家分属 {len(sector['rows'])} 个登记行业大类")
        if findings:
            return "；".join(findings) + "。"
        if view.portrait_panels:
            return plain_text(view.portrait_panels[0].get("summary"))
        return (
            f"本报告基于本批已确认的 {view.confirmed_subjects} 家企业，"
            "按三个问题整理已取得的基础事实。"
        )
    if view.is_dry_run:
        return "本次试运行只确认名单与范围，未取得可发布的企业画像；三问按空状态呈现。"
    return "本批名单尚未确认可发布的企业主体，三个问题暂无可统计事实；不补造企业或比例。"


def _visual_footer_html(
    view: ReportView,
    workbook_href: str | None,
    *,
    with_workbook: bool,
    workbook_label: str = BASIC_WORKBOOK_LABEL,
) -> str:
    pieces = [
        '<p class="basic-foot">',
        "口径：N 为本批已确认独立主体；K 为能判断该图据的主体；H 为图据行客户数；"
        "多标签逐值计企业数，不求和；未知单列，不按 0 计。"
        "注册省市为登记地址，不是实际经营、销售或项目所在地；交叉为同一主体同时具备两项记录的实际计数，不代表因果。",
    ]
    if with_workbook:
        if workbook_href:
            pieces.append(
                f' 图据逐行数值、完整分布与交叉、名单映射、原始证据见 '
                f'<a href="{_e(workbook_href)}">《{_e(workbook_label)}》Excel</a> 与冻结 JSON。'
            )
        else:
            pieces.append(
                f" 图据逐行数值、完整分布与交叉、名单映射、原始证据见同批次"
                f"《{_e(workbook_label)}》Excel 与冻结 JSON。"
            )
    else:
        pieces.append(" 图据逐行数值、完整分布、交叉与原始证据见冻结 JSON。")
    pieces.append("</p>")
    return "".join(pieces)


def _visual_cover_html(
    view: ReportView,
    chapters: Sequence[tuple[str, str]],
    *,
    with_workbook: bool,
    with_pdf: bool,
    title: str | None = None,
    headline: str | None = None,
) -> str:
    mode_badge = (
        f'<span class="cover-mode {"live" if view.mode == "live" and not view.is_dry_run else ""}">'
        f"{'历史数据' if view.mode == 'live' and not view.is_dry_run else _e(mode_label(view.mode))}</span>"
    )
    links = "".join(
        f'<a href="#{_e(chapter_id)}"><span class="ci-no">{order:02d}</span>'
        f"<span>{_e(chapter_title)}</span></a>"
        for order, (chapter_id, chapter_title) in enumerate(chapters, start=1)
    )
    index = (
        '<div class="cover-index"><p class="cover-index-label">REPORT MAP · 报告结构</p>'
        f'<div class="cover-index-grid">{links}</div></div>'
        if links
        else ""
    )
    title_text = title or BASIC_TITLE
    headline_text = _visual_headline(view) if headline is None else headline
    generated = view.generated_display or view.generated_at or ""
    return (
        '<section class="cover">'
        '<div class="cover-top"><div><div class="brand-kicker">HANDaaS · CUSTOMER BASE</div>'
        f'<div class="brand-title">{BASIC_BRAND_TITLE}</div></div>'
        f"{mode_badge}</div>"
        '<div class="cover-main"><p class="cover-kicker">已确认名单 · 企业画像</p>'
        f"<h1>{_e(title_text)}</h1>"
        f'<p class="cover-lead">{_e(headline_text)}</p>'
        f"{_basic_cover_scope(view)}"
        f"{index}"
        f'<div class="cover-foot"><span>同一冻结报告生成 HTML / Markdown'
        f'{" / Excel" if with_workbook else ""}{" / PDF" if with_pdf else ""}</span>'
        f"<span>{_e(generated)}</span></div>"
        "</div></section>"
    )


def _build_visual_html(
    view: ReportView,
    *,
    with_workbook: bool,
    with_pdf: bool,
    workbook_href: str | None,
) -> str:
    groups = _visual_groups(view)
    plan = _visual_chart_plan(view, groups)
    chapters: list[tuple[str, str, str, str]] = []
    for section in PORTRAIT_PANEL_SECTIONS:
        chapters.append(
            (
                section,
                BASE_PORTRAIT_TITLES[section],
                VISUAL_QUESTION_NOTES.get(section, "只描述本批已取得的基础事实。"),
                _visual_question_body(view, section, groups.get(section) or (), plan),
            )
        )
    body_chapters = [
        _chapter(order, chapter_id, title, note, body)
        for order, (chapter_id, title, note, body) in enumerate(chapters, start=1)
    ]
    cover = _visual_cover_html(
        view,
        [(chapter_id, title) for chapter_id, title, _note, _body in chapters],
        with_workbook=with_workbook,
        with_pdf=with_pdf,
    )
    download = ""
    if with_workbook:
        if workbook_href:
            download = (
                '<p class="download-link no-print">配套核对：'
                f'<a href="{_e(workbook_href)}">打开 / 下载《{_e(BASIC_WORKBOOK_LABEL)}》Excel</a>'
                "（含「画像图据」逐行数值）。</p>"
            )
        else:
            download = (
                f'<p class="download-link no-print">配套核对：同批次《{_e(BASIC_WORKBOOK_LABEL)}》Excel'
                "（含「画像图据」逐行数值）。</p>"
            )
    has_charts = 'class="chart-canvas"' in "".join(body_chapters)
    chart_scripts = (
        f"<script>{_load_vendor()}</script><script>{_chart_bootstrap_js()}</script>"
        if has_charts
        else ""
    )
    chart_scripts += f"<script>{_anchor_script()}</script>"
    document = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<link rel="icon" href="data:,">'
        f"<title>{BASIC_TITLE}</title>"
        f"<style>{CSS}</style>"
        "</head><body>"
        f'<main class="page visual-edition">{cover}{_basic_notices_html(view)}{download}'
        f'{"".join(body_chapters)}{_visual_footer_html(view, workbook_href, with_workbook=with_workbook)}'
        "</main>"
        f"{chart_scripts}"
        "</body></html>"
    )
    try:
        from static_charts import embed_static_charts
    except ImportError as exc:  # pragma: no cover
        raise SkillError("缺少本地静态图表模块 scripts/static_charts.py；不能生成图表 HTML。") from exc
    try:
        return embed_static_charts(document, VENDOR_PATH)
    except RuntimeError as exc:
        raise SkillError(str(exc)) from None


# --------------------------------------------------------------------------- #
# Frozen overview-question edition (arbitrary question keys and titles)
# --------------------------------------------------------------------------- #

_PARTIAL_OVERVIEW = "部分字段或企业的资料未取得，正文以各项实际覆盖为准。"


def _overview_notices_html(view: ReportView) -> str:
    notices = []
    if view.complete is False and view.confirmed_subjects and not view.is_dry_run:
        notices.append(
            '<div class="notice"><span class="notice-title">部分覆盖</span>'
            f'{_PARTIAL_OVERVIEW}</div>'
        )
    comparison = view.core.get("offer_roster")
    if not view.is_dry_run and isinstance(comparison, Mapping) and not comparison.get("rows"):
        notices.append(f'<div class="notice">{_e(comparison.get("finding"))}</div>')
    return "".join(notices)

def _overview_question_body(view: ReportView, question: Mapping[str, Any]) -> str:
    panels = question["panels"]
    specs = (
        (index, _portrait_chart_spec(panels[index], allow=True))
        for index in sorted(range(len(panels)), key=lambda i: _portrait_chart_priority(panels[i]))
    )
    chosen, spec = next(((index, spec) for index, spec in specs if spec), (None, None))
    return "".join(
        _portrait_chart_panel(view, panel, spec, index + 1)
        if index == chosen and spec else _portrait_note_panel(view, panel, index + 1)
        for index, panel in enumerate(panels)
    )


def _build_overview_html(
    view: ReportView,
    questions: Sequence[Mapping[str, Any]],
    *,
    with_workbook: bool,
    with_pdf: bool,
    workbook_href: str | None,
) -> str:
    chapters: list[tuple[str, str, str, str]] = []
    if not view.is_dry_run and view.confirmed_subjects:
        for question in questions:
            body = _overview_question_body(view, question)
            if not body:
                continue
            chapters.append(
                (
                    plain_text(question.get("key")),
                    plain_text(question.get("title")),
                    "",
                    body,
                )
            )
        if notes := [plain_text(item) for item in as_list(view.core.get("processing_notes")) if isinstance(item, str)]:
            chapters.append(("processing", "附录｜数据处理说明", "",
                             "".join(f"<p>{_e(note)}</p>" for note in notes)))
    body_chapters = [
        _chapter(order, chapter_id, title, note, body)
        for order, (chapter_id, title, note, body) in enumerate(chapters, start=1)
    ]
    title = view.title
    cover = _visual_cover_html(
        view,
        [(chapter_id, chapter_title) for chapter_id, chapter_title, _note, _body in chapters],
        with_workbook=with_workbook,
        with_pdf=with_pdf,
        title=title,
        headline=view.abstract,
    )
    download = ""
    if with_workbook:
        if workbook_href:
            download = (
                '<p class="download-link no-print">配套核对：'
                f'<a href="{_e(workbook_href)}">打开 / 下载《{OVERVIEW_WORKBOOK_LABEL}》Excel</a>'
                "（含「画像要点」与「画像图据」逐行数值）。</p>"
            )
        else:
            download = (
                f'<p class="download-link no-print">配套核对：同批次《{OVERVIEW_WORKBOOK_LABEL}》Excel'
                "（含「画像要点」与「画像图据」逐行数值）。</p>"
            )
    has_charts = 'class="chart-canvas"' in "".join(body_chapters)
    chart_scripts = (
        f"<script>{_load_vendor()}</script><script>{_chart_bootstrap_js()}</script>"
        if has_charts
        else ""
    )
    chart_scripts += f"<script>{_anchor_script()}</script>"
    document = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<link rel="icon" href="data:,">'
        f"<title>{_e(title)}</title>"
        f"<style>{CSS}</style>"
        "</head><body>"
        f'<main class="page visual-edition">{cover}{_overview_notices_html(view)}{download}'
        f'{"".join(body_chapters)}'
        f"{_visual_footer_html(view, workbook_href, with_workbook=with_workbook, workbook_label=OVERVIEW_WORKBOOK_LABEL)}"
        "</main>"
        f"{chart_scripts}"
        "</body></html>"
    )
    try:
        from static_charts import embed_static_charts
    except ImportError as exc:  # pragma: no cover
        raise SkillError("缺少本地静态图表模块 scripts/static_charts.py；不能生成图表 HTML。") from exc
    try:
        return embed_static_charts(document, VENDOR_PATH)
    except RuntimeError as exc:
        raise SkillError(str(exc)) from None


def _risk_dual_chapter(view: ReportView) -> tuple[str, str, str, str] | None:
    dual = view.core.get("risk_dual_track")
    if not isinstance(dual, Mapping) or not dual.get("evaluated_subjects"):
        return None
    cut = plain_text(dual.get("cutoff_date"))
    k = dual.get("evaluated_subjects") or 0
    tiers = [t for t in (dual.get("tiers") or ()) if isinstance(t, Mapping)]
    enterprises = [r for r in (dual.get("enterprises") or ()) if isinstance(r, Mapping) and r.get("evaluated")]
    if not tiers or not enterprises:
        return None
    tier_rows = "".join(
        "<tr>"
        f"<td>{_e(t.get('tier_label'))}</td>"
        f'<td class="num">{_e(t.get("count"))} 家（{_e(t.get("share_pct"))}%）</td>'
        f"<td>{_e(t.get('criteria'))}</td>"
        f"<td>{_e('、'.join(t.get('representatives') or ()) or '—')}</td>"
        f"<td>{_e(t.get('action_hint'))}</td>"
        "</tr>"
        for t in tiers
    )
    ent_rows = "".join(
        "<tr>"
        f"<td>{_e(r.get('enterprise_name'))}</td>"
        f"<td>{_e(r.get('tier_label'))}</td>"
        f"<td>{_e('；'.join(plain_text(x.get('label') or x.get('category')) for x in (r.get('current_items') or ())[:4]) or '当前及近12个月未检出新增实质风险')}</td>"
        f"<td>{_e('；'.join(plain_text(x.get('label') or x.get('category')) for x in (r.get('historical_items') or ())[:4]) or '未检出12个月前历史风险记录')}</td>"
        f"<td>{_e(r.get('action_hint'))}</td>"
        "</tr>"
        for r in enterprises[:120]
    )
    body = (
        f'<p class="lead">按时间切分点 {_e(cut)} 对有效核查的 {_e(k)} 家存量客户做“当前存续/近12个月新增”与“12个月前/已移出历史”双轨分层。</p>'
        '<div class="table-wrap"><table><thead><tr>'
        '<th>风险时效分层</th><th>企业数与占比</th><th>判定口径</th><th>代表企业</th><th>处置建议</th>'
        f'</tr></thead><tbody>{tier_rows}</tbody></table></div>'
        '<div class="table-wrap" style="margin-top:12px;"><table><thead><tr>'
        '<th>企业名称</th><th>风险时效分层</th><th>当前存续 / 近12个月新增</th><th>历史已结 / 12个月前记录</th><th>处置建议</th>'
        f'</tr></thead><tbody>{ent_rows}</tbody></table></div>'
    )
    return ("risk-dual-track", "存量客群合规与风险时效分层", f"有效核查 {k} 家 · 切分点 {cut}", body)


def _apply_print_parity(document: str) -> str:
    """Inject V3 @media print CSS + beforeprint JS from report_layout_flow."""
    from report_layout_flow import ensure_html_print_parity

    return ensure_html_print_parity(document)


def build_html(
    view: ReportView,
    *,
    with_workbook: bool = False,
    with_pdf: bool = False,
    workbook_href: str | None = None,
) -> str:
    """Build one offline A4 HTML document with static-first charts."""
    if isinstance(view.core.get("portfolio_chapters"), list):
        try:
            from portfolio_render import build_portfolio_html
        except ImportError as exc:  # pragma: no cover
            raise SkillError(
                "缺少本地编辑版渲染模块 scripts/portfolio_render.py；不能生成新版报告。"
            ) from exc
        return _apply_print_parity(build_portfolio_html(
            view,
            with_workbook=with_workbook,
            with_pdf=with_pdf,
            workbook_href=workbook_href,
            css=CSS,
            chart_bootstrap=_chart_bootstrap_js(),
            load_vendor=_load_vendor,
            anchor_script=_anchor_script(),
            vendor_path=VENDOR_PATH,
        ))
    overview_questions = view.overview_questions
    if overview_questions is not None:
        return _apply_print_parity(_build_overview_html(
            view,
            overview_questions,
            with_workbook=with_workbook,
            with_pdf=with_pdf,
            workbook_href=workbook_href,
        ))
    if view.has_portrait_panels:
        return _apply_print_parity(_build_visual_html(
            view,
            with_workbook=with_workbook,
            with_pdf=with_pdf,
            workbook_href=workbook_href,
        ))
    if view.has_base_portrait:
        return _apply_print_parity(_build_basic_html(
            view,
            with_workbook=with_workbook,
            with_pdf=with_pdf,
            workbook_href=workbook_href,
        ))
    counter = _TableCounter()
    evidence_display = _collect_evidence_ids(view)
    shown_evidence = set(evidence_display)
    shown_subjects = {
        row["subject_id"] for row in view.profiles[:PROFILE_HTML_LIMIT] if row["subject_id"]
    }
    chapters: list[tuple[str, str, str, str]] = []
    for candidate in (
        _summary_chapter(view),
        _discovery_chapter(view, shown_evidence, shown_subjects),
        _mapping_chapter(view, counter, shown_evidence=shown_evidence, shown_subjects=shown_subjects),
        _profiles_chapter(view, counter, shown_evidence=shown_evidence, shown_subjects=shown_subjects),
        _cohorts_chapter(view, counter, shown_evidence=shown_evidence, shown_subjects=shown_subjects),
        _distributions_chapter(view, counter),
        _crosses_chapter(view, counter),
        _topic_chapter(view, counter, shown_evidence=shown_evidence, shown_subjects=shown_subjects),
        _risk_dual_chapter(view),
        _insights_chapter(view, shown_evidence),
        _models_chapter(view, counter),
        _recommendations_chapter(view),
    ):
        if candidate:
            chapters.append(candidate)
    evidence_chapter = _evidence_chapter(
        view,
        counter,
        evidence_display,
        shown_evidence=shown_evidence,
        shown_subjects=shown_subjects,
    )
    if evidence_chapter:
        chapters.append(evidence_chapter)
    source_chapter = _source_chapter(view)
    if source_chapter:
        chapters.append(source_chapter)
    body_chapters = [
        _chapter(
            order,
            chapter_id,
            title,
            note,
            body,
            css_class="print-skip" if chapter_id in PRINT_SKIP_CHAPTERS else "",
        )
        for order, (chapter_id, title, note, body) in enumerate(chapters, start=1)
    ]

    notices = []
    if view.is_dry_run:
        notices.append(
            '<div class="notice"><span class="notice-title">试运行，不是已取数报告</span>'
            "本次只确认业务范围、口径和交付格式；没有调用上游、没有示例企业或虚构统计。</div>"
        )
    if not view.has_any_data:
        notices.append(
            '<div class="notice danger"><span class="notice-title">本次没有可发布的画像数据</span>'
            + (
                "试运行冻结报告不含企业画像行。"
                if view.is_dry_run
                else "冻结报告中没有企业画像行；不展示示例企业、空图或推断统计。"
            )
            + "</div>"
        )
    elif not view.has_portrait:
        notices.append(
            '<div class="notice"><span class="notice-title">只有汇总信息</span>'
            "冻结报告没有已确权企业、分布或专题行；本报告不生成空图或推断企业。</div>"
        )
    if view.complete is False:
        notices.append(
            '<div class="notice"><span class="notice-title">部分覆盖</span>'
            "本次快照存在分页、调用上限或上游缺口；部分结果不冒充全量。</div>"
        )

    headline = _cover_headline(view)
    mode_badge = (
        f'<span class="cover-mode {"live" if view.mode == "live" and not view.is_dry_run else ""}">'
        f"{_e(mode_label(view.mode)) if view.mode else '模式未披露'}</span>"
    )
    subject_chips = _cover_chip_pairs(view)
    chips = "".join(
        f'<span class="chip"><em>{_e(label)}</em><strong>{_e(value)}</strong></span>'
        for label, value in subject_chips
    )
    cover_index = ""
    if chapters:
        links = "".join(
            f'<a class="{"print-skip-link" if chapter_id in PRINT_SKIP_CHAPTERS else ""}" href="#{_e(chapter_id)}">'
            f'<span class="ci-no">{order:02d}</span><span>{_e(title)}</span></a>'
            for order, (chapter_id, title, _note, _body) in enumerate(chapters, start=1)
        )
        cover_index = (
            '<div class="cover-index"><p class="cover-index-label">REPORT MAP · 报告结构</p>'
            f'<div class="cover-index-grid">{links}</div></div>'
        )
    cover = (
        '<section class="cover">'
        '<div class="cover-top"><div><div class="brand-kicker">HANDaaS · CUSTOMER COHORT</div>'
        '<div class="brand-title">存量客户群体全景画像报告</div></div>'
        f"{mode_badge}</div>"
        f'<div class="cover-main"><p class="cover-kicker">名单确权 · 客群差异 · 证据索引</p>'
        f"<h1>{_e(view.title)}</h1>"
        f'<p class="cover-lead">{_eh(headline)}</p>'
        f'<div class="cover-meta">{chips}</div>'
        f"{_metric_cards_html(view)}"
        f"{_cover_scope_html(view, include_business=not subject_chips)}"
        f"{_cover_findings_html(view)}"
        f"{cover_index}"
        f'<div class="cover-foot"><span>同一冻结报告生成 HTML / Markdown'
        f'{" / Excel" if with_workbook else ""}{" / PDF" if with_pdf else ""}</span>'
        f'<span>{_e(view.generated_display or view.generated_at or "")}</span></div>'
        "</div></section>"
    )

    has_charts = 'class="chart-canvas"' in "".join(body_chapters)
    chart_scripts = (
        f"<script>{_load_vendor()}</script><script>{_chart_bootstrap_js()}</script>"
        if has_charts
        else ""
    )
    chart_scripts += f"<script>{_anchor_script()}</script>"
    doc = (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<link rel="icon" href="data:,">'
        f"<title>{_e(view.title)}</title>"
        f"<style>{CSS}</style>"
        "</head><body>"
        f'<main class="page">{cover}{"".join(notices)}'
        + (
            f'<p class="download-link no-print">配套核对：<a href="{_e(workbook_href)}">'
            "打开 / 下载《客户画像明细与分群依据》Excel</a></p>"
            if workbook_href
            else ""
        )
        + f'{"".join(body_chapters)}</main>'
        f"{chart_scripts}"
        "</body></html>"
    )
    try:
        from static_charts import embed_static_charts  # lazy: Markdown never needs Node
    except ImportError as exc:  # pragma: no cover
        raise SkillError("缺少本地静态图表模块 scripts/static_charts.py；不能生成图表 HTML。") from exc
    try:
        return _apply_print_parity(embed_static_charts(doc, VENDOR_PATH))
    except RuntimeError as exc:
        raise SkillError(str(exc)) from None


# --------------------------------------------------------------------------- #
# Markdown
# --------------------------------------------------------------------------- #


def _md_cell(value: Any) -> str:
    text = value_text(value, unknown=UNKNOWN)
    text = text.replace("\\", "\\\\").replace("|", "\\|")
    text = text.replace("\r", " ").replace("\n", "<br>")
    return text


def _md_row(values: Sequence[Any]) -> str:
    return "| " + " | ".join(_md_cell(value) for value in values) + " |"


def _md_table(
    view: ReportView,
    records: Sequence[Mapping[str, Any]],
    columns: Sequence[Mapping[str, Any]],
    *,
    caption: str,
    source: str,
    note: str = "",
    limit: int | None = None,
    counter: _TableCounter,
) -> str:
    if not records:
        return ""
    rows = list(records)
    total = len(rows)
    if limit is not None:
        rows = rows[:limit]
    if not rows:
        return ""
    columns = _visible_columns(rows, columns)
    ordinal = counter.next()
    lines = [f"**表 {ordinal}：{caption}**", "", _md_row([column.get("label", "") for column in columns])]
    lines.append("| " + " | ".join("---" for _ in columns) + " |")
    for record in rows:
        cells = []
        for column in columns:
            kind = column.get("kind", "text")
            key = column.get("key", "")
            if kind == "ratio":
                cells.append(comparison_rate(record, column["numerator"], column["denominator"]))
            elif kind == "count":
                cells.append(count_text(record.get(key)))
            elif kind == "list":
                cells.append("、".join(unique_texts(record.get(key))) or UNKNOWN)
            elif kind == "evidence":
                ids = unique_texts(record.get("evidence_ids"))
                if ids and view.evidence:
                    cells.append("、".join(f"[{item}](#证据与覆盖索引)" for item in ids))
                else:
                    cells.append("、".join(ids) or UNKNOWN)
            elif kind in {"subject", "subject_id"}:
                subject_id = plain_text(record.get("subject_id"))
                if kind == "subject_id":
                    label = subject_id
                else:
                    label = plain_text(record.get("enterprise_name")) or view.subject_name(subject_id) or subject_id
                cells.append(f"[{label}](#企业画像)" if subject_id in view.profile_by_subject else (label or UNKNOWN))
            else:
                cells.append(value_text(record.get(key)))
        lines.append(_md_row(cells))
    lines.append("")
    if source:
        lines.append(f"> 来源：{source}")
    if note:
        lines.append(f"> 说明：{note}")
    if limit is not None and total > len(rows):
        lines.append(f"> 共 {total} 行，正文展示前 {len(rows)} 行；完整明细见同批次工作簿或冻结报告 JSON。")
    lines.append("")
    return "\n".join(lines)


def _md_list(items: Sequence[str]) -> str:
    return "\n".join(f"- {item}" for item in items if has_value(item))


def _basic_md_dimension(
    view: ReportView,
    raw: str,
    facts: Mapping[str, Any],
    counter: _TableCounter,
) -> list[str]:
    lines = [f"### {facts['label']}", ""]
    meta = _basic_dimension_meta(raw, facts)
    if meta:
        lines.extend([f"{meta}。", ""])
    if not facts["rows"]:
        lines.extend(["本批未取得该维度的可判断记录；不补造分类或比例。", ""])
        return lines
    display_rows = facts["rows"]
    if raw == "district":
        display_rows = [
            {**row, "value": plain_text(row.get("value")).replace(" / ", " · ")}
            for row in facts["rows"]
        ]
    lines.append(
        _md_table(
            view,
            display_rows,
            BASIC_DIMENSION_COLUMNS,
            caption=f"{facts['label']}取值分布",
            source="",
            note="",
            limit=BASIC_DIMENSION_LIMIT,
            counter=counter,
        )
    )
    specific = BASIC_DIMENSION_NOTES.get(raw, "")
    if specific:
        lines.extend([f"> 说明：{specific}", ""])
    return lines


def _basic_md_cross(
    view: ReportView,
    raw: str,
    facts: Mapping[str, Any],
    counter: _TableCounter,
) -> list[str]:
    lines = [f"### 实际交叉：{facts['label']}", ""]
    meta = _basic_dimension_meta(raw, facts)
    if meta:
        lines.extend([f"{meta}。", ""])
    if not facts["rows"]:
        lines.extend(["本批未取得该交叉的可判断组合；不推算未返回的组合。", ""])
        return lines
    display_rows = [
        {**row, "value": plain_text(row.get("value")).replace(" / ", " · ")}
        for row in facts["rows"]
    ]
    lines.append(
        _md_table(
            view,
            display_rows,
            BASIC_CROSS_COLUMNS,
            caption=f"{facts['label']}实际组合",
            source="",
            note="",
            limit=BASIC_DIMENSION_LIMIT,
            counter=counter,
        )
    )
    lines.extend([f"> 说明：{_basic_cross_note(raw)}", ""])
    return lines


def _render_basic_markdown(
    view: ReportView,
    *,
    with_workbook: bool,
    workbook_href: str | None,
) -> str:
    counter = _TableCounter()
    lines: list[str] = [f"# {BASIC_TITLE}", "", f"> {_basic_headline(view)}", ""]
    overview = [("已确认主体", f"{view.confirmed_subjects} 家")]
    if view.input_rows:
        overview.append(("原名单", f"{view.input_rows} 行"))
    if view.list_label:
        overview.append(("名单", view.list_label))
    if view.period:
        overview.append(("观察期", view.period))
    if view.complete is False:
        overview.append(("数据状态", "部分覆盖"))
    if view.generated_display:
        overview.append(("生成时间", view.generated_display))
    for label, value in overview:
        if has_value(value):
            lines.append(f"- **{label}**：{plain_text(value)}")
    if with_workbook and workbook_href:
        lines.append(f"- **配套核对**：[《{BASIC_WORKBOOK_LABEL}》Excel]({workbook_href})")
    lines.append("")
    if view.is_dry_run:
        lines.extend(["> **试运行，不是已取数报告。** 本次只确认名单与范围，不含示例企业或虚构统计。", ""])
    if not view.confirmed_subjects:
        lines.extend(["> 名单尚未确认可发布的企业主体；三个问题按空状态呈现，不补造企业或比例。", ""])
    for portrait in view.base_portrait:
        lines.extend([f"## {portrait['title']}", ""])
        summary = plain_text(portrait.get("summary"))
        if summary:
            lines.extend([summary, ""])
        else:
            lines.extend(["本批未提供该问题的文字摘要；下面只列已取得的事实计数，不作推断。", ""])
        if not view.confirmed_subjects:
            lines.extend(["本问题暂无可统计事实；不补造企业、分类或比例。", ""])
            continue
        entries = _basic_dimension_entries(view, portrait)
        if not entries:
            lines.extend(["本批未配置该问题的基础维度；不补充未查询的分类。", ""])
            continue
        for kind, facts in entries:
            if kind == "cross":
                lines.extend(_basic_md_cross(view, facts["raw"], facts, counter))
            else:
                lines.extend(_basic_md_dimension(view, facts["raw"], facts, counter))
    lines.extend(
        [
            "> 口径：N 为本批已确认独立主体；K 为能判断该维度或组合的主体；H 为客户数命中；"
            "未知单列，不按 0 计；A（适用）与未查/不适用状态见配套明细。"
            "注册省市为登记地址，不是实际经营、销售或项目所在地。"
            "表内按客户数从多到少排列，仅列前 "
            f"{BASIC_DIMENSION_LIMIT} 项，并列按取值排序；不代表整体占比、优劣或主导地位。",
            ">",
        ]
    )
    if workbook_href:
        lines.append(
            f"> 完整分布、交叉计数、名单映射、原始证据与覆盖见 "
            f"[《{BASIC_WORKBOOK_LABEL}》Excel]({workbook_href}) 与冻结 JSON。"
        )
    elif with_workbook:
        lines.append(
            f"> 完整分布、交叉计数、名单映射、原始证据与覆盖见同批次《{BASIC_WORKBOOK_LABEL}》Excel 与冻结 JSON。"
        )
    else:
        lines.append("> 完整分布、交叉计数、名单映射与原始证据见冻结 JSON。")
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _visual_md_rows_text(
    panel: Mapping[str, Any], limit: int = 8, *, remainder: str = " Excel「画像图据」",
) -> str:
    rows = list(panel.get("rows") or ())
    if not rows:
        return ""
    relation = plain_text(panel.get("relation"))
    shown = rows[:limit]
    items: list[str] = []
    for row in shown:
        label = plain_text(row.get("label")) or UNKNOWN
        if relation == "matrix":
            column = plain_text(row.get("column")) or UNKNOWN
            items.append(f"{label} × {column}：{count_text(row.get('value'))} 家")
        elif relation == "paired":
            x_label = plain_text(panel.get("x_label")) or "x"
            y_label = plain_text(panel.get("y_label")) or "y"
            y_raw = number(row.get("y"))
            if y_raw is not None and plain_text(panel.get("y_scale")) in {
                "fraction",
                "ratio",
                "proportion",
            }:
                y_text = f"{y_raw * 100:.1f}%"
            else:
                y_text = value_text(row.get("y"))
            items.append(
                f"{label}：{x_label} {value_text(row.get('x'))}，"
                f"{y_label} {y_text}，"
                f"H/K {count_text(row.get('value'))}/{count_text(row.get('denom'))}"
            )
        elif relation == "rates":
            items.append(
                f"{label}：H/K {count_text(row.get('value'))}/{count_text(row.get('denom'))}"
            )
        else:
            sector = plain_text(row.get("sector"))
            if sector and sector not in label:
                label = f"{label}（{sector}）"
            items.append(f"{label}：{count_text(row.get('value'))} 家")
    text = "；".join(items)
    if len(rows) > len(shown):
        text += f"；另 {len(rows) - len(shown)} 行见{remainder}"
    return text


def _render_visual_markdown(
    view: ReportView,
    *,
    with_workbook: bool,
    workbook_href: str | None,
) -> str:
    groups = _visual_groups(view)
    lines: list[str] = [f"# {BASIC_TITLE}", "", f"> {_visual_headline(view)}", ""]
    overview = [("已确认主体", f"{view.confirmed_subjects} 家")]
    if view.input_rows:
        overview.append(("原名单", f"{view.input_rows} 行"))
    if view.list_label:
        overview.append(("名单", view.list_label))
    if view.period:
        overview.append(("观察期", view.period))
    if view.complete is False:
        overview.append(("数据状态", "部分覆盖"))
    if view.generated_display:
        overview.append(("生成时间", view.generated_display))
    for label, value in overview:
        if has_value(value):
            lines.append(f"- **{label}**：{plain_text(value)}")
    if with_workbook and workbook_href:
        lines.append(
            f"- **配套核对**：[《{BASIC_WORKBOOK_LABEL}》Excel]({workbook_href})"
            "（含「画像图据」逐行数值）"
        )
    lines.append("")
    if view.is_dry_run:
        lines.extend(["> **试运行，不是已取数报告。** 本次只确认名单与范围，不含示例企业、空图或虚构统计。", ""])
    if not view.confirmed_subjects:
        lines.extend(["> 名单尚未确认可发布的企业主体；三个问题按空状态呈现，不补造企业或比例。", ""])
    for section in PORTRAIT_PANEL_SECTIONS:
        title = BASE_PORTRAIT_TITLES[section]
        lines.extend([f"## {title}", ""])
        if view.is_dry_run:
            lines.extend(["本问题暂无可统计事实。", ""])
            continue
        if not view.confirmed_subjects:
            lines.extend(["本问题暂无可统计事实；不补造企业、分类或比例。", ""])
            continue
        panels = list(groups.get(section) or ())
        if not panels:
            lines.extend(["本次冻结报告未提供该问题的图据面板；不补充未查询的分类或比例。", ""])
            continue
        for panel in panels:
            lines.extend([f"### {_portrait_panel_title(panel)}", ""])
            summary = plain_text(panel.get("summary"))
            lines.extend(
                [
                    summary or "本图据只列已取得的计数；不补造解读。",
                    "",
                    f"- 覆盖：{_visual_coverage_text(view, panel)}",
                ]
            )
            if panel.get("relation") in {"rates", "paired"}:
                lines.append("- 分母：逐项分母见图据；已知占比只在 K > 0 时计算。")
            source = plain_text(panel.get("source"))
            if source:
                lines.append(f"- 来源：{source}")
            limit = plain_text(panel.get("limit"))
            if limit:
                lines.append(f"- 读法：{limit}")
            rows_text = _visual_md_rows_text(panel)
            if rows_text:
                lines.append(f"- 图据：{rows_text}")
            elif not panel.get("rows"):
                lines.append("- 图据：本面板未返回可判断取值；不按 0 补行。")
            lines.append("")
    lines.extend(
        [
            "> 口径：N 为本批已确认独立主体；K 为能判断该图据的主体；H 为图据行客户数；"
            "多标签逐值计企业数，不求和；未知单列，不按 0 计。"
            "注册省市为登记地址，不是实际经营、销售或项目所在地；交叉为同一主体同时具备两项记录的实际计数，不代表因果。",
            ">",
        ]
    )
    if workbook_href:
        lines.append(
            f"> 图据逐行数值、完整分布与交叉、名单映射、原始证据见 "
            f"[《{BASIC_WORKBOOK_LABEL}》Excel]({workbook_href}) 与冻结 JSON。"
        )
    elif with_workbook:
        lines.append(
            f"> 图据逐行数值、完整分布与交叉、名单映射、原始证据见同批次"
            f"《{BASIC_WORKBOOK_LABEL}》Excel 与冻结 JSON。"
        )
    else:
        lines.append("> 图据逐行数值、完整分布、交叉与原始证据见冻结 JSON。")
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _overview_has_denominator_rows(panel: Mapping[str, Any]) -> bool:
    return panel.get("relation") in {"rates", "paired"} or any(
        row.get("sector_known") is not None or row.get("denom") is not None
        for row in panel.get("rows") or ()
        if isinstance(row, Mapping)
    )


def _render_overview_markdown(
    view: ReportView,
    questions: Sequence[Mapping[str, Any]],
    *,
    with_workbook: bool,
    workbook_href: str | None,
) -> str:
    """Markdown from the frozen question contract; no tables or chart engine.

    Each selected question keeps its own order and panels. Every panel
    contributes its written finding, coverage, source and denominator. Rates,
    matrices and paired/series panels also keep a compact row digest because
    their values are the denominator or joint observation itself. Simple rank
    and composition panels never dump a ranking list into the brief.
    """
    lines: list[str] = [
        f"# {view.title}",
        "",
        f"> {view.abstract}",
        "",
    ]
    overview = [("已确认主体", f"{view.confirmed_subjects} 家")]
    if view.input_rows:
        overview.append(("原名单", f"{view.input_rows} 行"))
    if view.list_label:
        overview.append(("名单", view.list_label))
    if view.period:
        overview.append(("观察期", view.period))
    if view.complete is False:
        overview.append(("数据状态", "部分覆盖"))
    if view.generated_display:
        overview.append(("生成时间", view.generated_display))
    for label, value in overview:
        if has_value(value):
            lines.append(f"- **{label}**：{plain_text(value)}")
    if with_workbook and workbook_href:
        lines.append(
            f"- **配套核对**：[《{OVERVIEW_WORKBOOK_LABEL}》Excel]({workbook_href})"
            "（含「画像要点」与「画像图据」逐行数值）"
        )
    lines.append("")
    if view.complete is False and view.confirmed_subjects and not view.is_dry_run:
        lines.extend([f"> **部分覆盖** {_PARTIAL_OVERVIEW}", ""])
    comparison = view.core.get("offer_roster")
    if not view.is_dry_run and isinstance(comparison, Mapping) and not comparison.get("rows"):
        lines.extend([plain_text(comparison.get("finding")), ""])
    if not view.is_dry_run and view.confirmed_subjects:
        for question in questions:
            panels = list(question.get("panels") or ())
            if not panels:
                continue
            key = plain_text(question.get("key"))
            title = plain_text(question.get("title"))
            lines.extend([f'<a id="{key}"></a>', "", f"## {title}", ""])
            for panel in panels:
                lines.extend([f"### {_portrait_panel_title(panel)}", ""])
                summary = plain_text(panel.get("summary"))
                lines.extend(
                    [
                        summary or "本图据只列已取得的计数；不补造解读。",
                        "",
                        f"- 覆盖：{_visual_coverage_text(view, panel)}",
                    ]
                )
                relation = plain_text(panel.get("relation"))
                if _overview_has_denominator_rows(panel):
                    lines.append("- 分母：逐项分母见图据；已知占比只在 K > 0 时计算。")
                source = plain_text(panel.get("source"))
                if source:
                    lines.append(f"- 来源：{source}")
                limit = plain_text(panel.get("limit"))
                if limit:
                    lines.append(f"- 读法：{limit}")
                rows = list(panel.get("rows") or ())
                rows_text = ""
                if rows and (relation in {"rates", "matrix", "paired", "series"} or panel.get("digest_rows")):
                    rows_text = _visual_md_rows_text(
                        panel, limit=8 if relation == "table" else 4,
                        remainder=" Excel「画像图据」" if with_workbook else "冻结 JSON",
                    )
                if rows_text:
                    lines.append(f"- 图据：{rows_text}")
                elif not rows:
                    lines.append("- 图据：本面板未返回可判断取值；不按 0 补行。")
                lines.append("")
        if notes := [plain_text(item) for item in as_list(view.core.get("processing_notes")) if isinstance(item, str)]:
            lines.extend(["## 附录｜数据处理说明", "", *notes, ""])
    lines.extend(
        [
            "> 口径：N 为本批已确认独立主体；K 为能判断该图据的主体；H 为图据行客户数；"
            "多标签逐值计企业数，不求和；未知单列，不按 0 计。"
            "注册省市为登记地址，不是实际经营、销售或项目所在地；交叉为同一主体同时具备两项记录的实际计数，不代表因果。",
            ">",
        ]
    )
    if workbook_href:
        lines.append(
            f"> 本批要点逐行数值、完整分布与交叉、名单映射、原始证据见 "
            f"[《{OVERVIEW_WORKBOOK_LABEL}》Excel]({workbook_href}) 与冻结 JSON。"
        )
    elif with_workbook:
        lines.append(
            f"> 本批要点逐行数值、完整分布与交叉、名单映射、原始证据见同批次"
            f"《{OVERVIEW_WORKBOOK_LABEL}》Excel 与冻结 JSON。"
        )
    else:
        lines.append("> 本批要点逐行数值、完整分布、交叉与原始证据见冻结 JSON。")
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_markdown(
    view: ReportView,
    *,
    with_workbook: bool = False,
    workbook_href: str | None = None,
) -> str:
    """Plain Markdown from the same report; never invokes Node or a browser."""
    if isinstance(view.core.get("portfolio_chapters"), list):
        try:
            from portfolio_render import render_portfolio_markdown
        except ImportError as exc:  # pragma: no cover
            raise SkillError(
                "缺少本地编辑版渲染模块 scripts/portfolio_render.py；不能生成新版简报。"
            ) from exc
        return render_portfolio_markdown(
            view,
            with_workbook=with_workbook,
            workbook_href=workbook_href,
        )
    overview_questions = view.overview_questions
    if overview_questions is not None:
        return _render_overview_markdown(
            view,
            overview_questions,
            with_workbook=with_workbook,
            workbook_href=workbook_href,
        )
    if view.has_portrait_panels:
        return _render_visual_markdown(
            view,
            with_workbook=with_workbook,
            workbook_href=workbook_href,
        )
    if view.has_base_portrait:
        return _render_basic_markdown(
            view,
            with_workbook=with_workbook,
            workbook_href=workbook_href,
        )
    counter = _TableCounter()
    lines: list[str] = [f"# {view.title}", ""]
    lines.append(f"> {view.abstract or _cover_headline(view)}")
    lines.append("")
    overview = []
    if view.business:
        overview.append(("业务/产品", view.business))
    if view.goal:
        overview.append(("分析目标", view.goal))
    if view.period:
        overview.append(("观察期", view.period))
    overview.append(("运行模式", mode_label(view.mode)))
    overview.append(("完整性", "完整" if view.complete is True else ("部分覆盖" if view.complete is False else UNKNOWN)))
    if view.generated_display:
        overview.append(("生成时间", view.generated_display))
    if view.snapshot_id:
        overview.append(("结果快照", view.snapshot_id))
    for label, value in overview:
        if has_value(value):
            lines.append(f"- **{label}**：{plain_text(value)}")
    lines.append("")
    if view.is_dry_run:
        lines.append("> **试运行，不是已取数报告。** 本次只确认业务范围、口径和交付格式，不含示例企业或虚构统计。")
        lines.append("")
    if not view.has_any_data:
        lines.append("## 本次没有可发布的画像数据")
        lines.append("")
        lines.append(
            "冻结报告不含企业画像行；不展示示例企业、空图或推断统计。"
        )
        lines.append("")

    chapter_number = 0
    if view.summary or view.executive:
        chapter_number += 1
        lines.append(f"## {chapter_number}. 业务摘要")
        lines.append("")
        if view.summary and view.summary != view.abstract:
            lines.append(view.summary)
            lines.append("")
        if view.executive:
            lines.append(_md_list(view.executive))
            lines.append("")

    if view.has_discovery:
        chapter_number += 1
        lines.append('<a id="discovery"></a>')
        lines.append("")
        lines.append(f"## {chapter_number}. 补充发现与待确认口径")
        lines.append("")
        lines.append(
            "> 来自已取得快照：H 为共同命中，K 为所述范围内证据足以判断的企业数，N 为全名单已确认企业数。共现不代表客户优劣；澄清业务口径不会触发取数。"
        )
        lines.append("")
        for pattern in view.discovery_patterns[:12]:
            lines.append(f"### {pattern['title'] or '现有证据中的差异'}")
            lines.append("")
            lines.append(
                f"- **覆盖**：H 命中 {count_text(pattern['H'])} · K 已知 {count_text(pattern['K'])} · "
                f"N 独立企业 {count_text(pattern['N'])}"
            )
            if pattern["finding"]:
                lines.append(f"- **发现**：{pattern['finding']}")
            if pattern["question"]:
                lines.append(f"- **业务复核问题**：{pattern['question']}")
            labels = pattern["subject_labels"][:30]
            subject_text = "、".join(labels) or UNKNOWN
            if pattern["subject_count"] > len(labels):
                subject_text += f" 等 {pattern['subject_count']} 家"
            lines.append(f"- **涉及主体（{pattern['subject_count']}）**：{subject_text}")
            evidence = pattern["evidence_ids"]
            evidence_text = "、".join(evidence[:30]) or UNKNOWN
            if len(evidence) > 30:
                evidence_text += f" 等 {len(evidence)} 条"
            lines.append(f"- **证据**：{evidence_text}")
            if pattern["limit"]:
                lines.append(f"- **边界**：{pattern['limit']}")
            lines.append("")
        if len(view.discovery_patterns) > 12:
            lines.append(
                f"> 共 {len(view.discovery_patterns)} 条现有证据发现；正文展示前 12 条，"
                "完整主体与证据见同批次工作簿「补充发现」或冻结报告 JSON。"
            )
            lines.append("")
        if view.discovery_questions:
            lines.append("### 仍需你确认的业务口径")
            lines.append("")
            lines.append("这些会影响差异解释，但现有快照无法回答；不是取数请求。")
            lines.append("")
            lines.extend(f"- {question}" for question in view.discovery_questions)
            lines.append("")
            lines.append(
                "> 请在范围确认单 01「这次想弄清什么」里补充答案；不补充则按现有范围交付，不会自动追加查询。"
            )
            lines.append("")

    if view.mappings or view.candidates:
        chapter_number += 1
        lines.append(f"## {chapter_number}. 名单与确认")
        lines.append("")
        if view.mappings:
            stats = (
                f"原名单 {view.input_rows} 行；已确权独立企业 {view.confirmed_subjects} 家；"
                f"重复行 {view.duplicate_rows} 行；未解决 {view.unresolved_rows} 行。"
            )
            lines.extend([stats, ""])
            lines.append(
                _md_table(
                    view,
                    view.mappings,
                    MAPPING_HTML_COLUMNS,
                    caption="原名单映射与去向",
                    source=f"本地名单 + 冻结快照的身份/候选视图{(' · ' + view.period) if view.period else ''}",
                    note="每行只有一个去向；重复行不重复计入独立主体。",
                    limit=800,
                    counter=counter,
                )
            )
        if view.candidates:
            lines.append(
                _md_table(
                    view,
                    view.candidates,
                    CANDIDATE_COLUMNS,
                    caption="候选记录与核实状态",
                    source="确权快照的候选视图",
                    note="候选不等于已确权主体。",
                    limit=200,
                    counter=counter,
                )
            )

    if view.profiles:
        chapter_number += 1
        lines.append('<a id="企业画像"></a>')
        lines.append("")
        lines.append(f"## {chapter_number}. 企业画像")
        lines.append("")
        lines.append(
            _md_table(
                view,
                view.profiles,
                PROFILE_HTML_COLUMNS,
                caption="企业画像（一企一行）",
                source=f"已确权主体与基础画像快照{(' · ' + view.period) if view.period else ''}",
                note="同主体多名单行已合并；不展示未授权的本地 CRM 字段。",
                limit=PROFILE_HTML_LIMIT,
                counter=counter,
            )
        )

    if view.cohorts or view.members:
        chapter_number += 1
        lines.append(f"## {chapter_number}. 客群与群间差异")
        lines.append("")
        for cohort in view.cohorts:
            title = cohort["title"] or cohort["cohort_key"] or "未命名客群"
            lines.append(f"### {title}")
            lines.append("")
            meta = [f"主体 N={cohort['N']}", cohort["source"]]
            if cohort["rule"]:
                meta.append(f"规则：{cohort['rule']}")
            lines.append("- " + "；".join(item for item in meta if item))
            if cohort["description"]:
                lines.append(f"- 群画像：{cohort['description']}")
            for difference in cohort["differences"]:
                lines.append(f"- 与同名单其他群最不同：{difference}")
            for counterexample in cohort["counterexamples"]:
                lines.append(f"- 反例/不符合：{counterexample}")
            for question in cohort["questions"]:
                lines.append(f"- 下一次访谈要核实：{question}")
            representatives = [item["enterprise_name"] or item["subject_id"] for item in cohort["representatives"]]
            if representatives:
                lines.append(f"- 代表企业：{'、'.join(representatives)}")
            if cohort["coverage_note"]:
                lines.append(f"- 覆盖说明：{cohort['coverage_note']}")
            if cohort["evidence_ids"]:
                lines.append(f"- 证据：{'、'.join(cohort['evidence_ids'])}")
            lines.append("")
        if view.cohort_crosses:
            lines.append(
                _md_table(
                    view,
                    view.cohort_crosses,
                    _columns_subset(
                        COMPARISON_COLUMNS,
                        ["cohort_key", "dimension", "value", "N", "A", "K", "H", "ratio_ka", "ratio_hk", "ratio_hn"],
                    ),
                    caption="客群之间的同口径差异",
                    source="同一名单、同一期间的实际交叉计数",
                    note="未知单列；群间相关不等于原因。",
                    limit=400,
                    counter=counter,
                )
            )
        if view.members:
            lines.append(
                _md_table(
                    view,
                    view.members,
                    MEMBER_HTML_COLUMNS,
                    caption="客群成员（客群键 + 主体）",
                    source="成员表；一企可属于多个客群",
                    note="用户分组与规则分群分列。",
                    limit=500,
                    counter=counter,
                )
            )

    dual = view.core.get("risk_dual_track")
    if isinstance(dual, Mapping) and dual.get("evaluated_subjects"):
        chapter_number += 1
        cut = plain_text(dual.get("cutoff_date"))
        k = dual.get("evaluated_subjects") or 0
        lines.extend([
            f"## {chapter_number}. 存量客群合规与风险时效分层",
            "",
            f"有效核查 {k} 家企业，时间切分点 `{cut}`（当前存续/近12个月新增 vs 12个月前/已移出历史记录）。",
            "",
            "| 风险时效分层 | 企业数与占比 | 判定口径 | 代表企业 | 处置建议 |",
            "| --- | --- | --- | --- | --- |",
        ])
        for tier in dual.get("tiers") or ():
            if not isinstance(tier, Mapping):
                continue
            reps = "、".join(tier.get("representatives") or ()) or "—"
            lines.append(
                f"| {tier.get('tier_label')} | {tier.get('count')} 家（{tier.get('share_pct')}%） "
                f"| {tier.get('criteria')} | {reps} | {tier.get('action_hint')} |"
            )
        lines.append("")

    if view.distributions:
        chapter_number += 1
        lines.append(f"## {chapter_number}. 基础画像分布")
        lines.append("")
        lines.append(
            "口径：N 名单独立主体；A 专题适用；K 可判断；H 命中，H≤K≤A≤N。"
            "未披露、不适用（N/A）、未查、错误与真实零分别保留；分母为 0 时比例显示 —。"
        )
        lines.append("")
        lines.append(
            _md_table(
                view,
                _sorted_distributions(view),
                _columns_subset(
                    COMPARISON_COLUMNS,
                    ["dimension", "value", "N", "A", "K", "H", "ratio_ka", "ratio_hk", "ratio_hn", "unknown_count"],
                ),
                caption="基础画像分布与有效分母",
                source=f"公开企业基础证据与本地名单统计{(' · ' + view.period) if view.period else ''}",
                note="业务关键词按覆盖企业数计；多标签逐值计算，合计可大于 N。",
                limit=800,
                counter=counter,
            )
        )

    if view.other_crosses:
        chapter_number += 1
        lines.append(f"## {chapter_number}. 交叉与群间比较")
        lines.append("")
        lines.append(
            _md_table(
                view,
                view.other_crosses,
                _columns_subset(
                    COMPARISON_COLUMNS,
                    ["dimension", "value", "N", "A", "K", "H", "ratio_ka", "ratio_hk", "ratio_hn", "unknown_count"],
                ),
                caption="实际交叉表与群间比较",
                source="同一名单、同一期间的实际交叉计数",
                note="未知单列，不以 0 填充；共现不等于因果。",
                limit=600,
                counter=counter,
            )
        )

    if view.topics:
        chapter_number += 1
        lines.append(f"## {chapter_number}. 专题发现")
        lines.append("")
        if view.topic_summary:
            lines.append(
                _md_table(
                    view,
                    view.topic_summary,
                    _columns_subset(
                        TOPIC_COLUMNS,
                        ["cohort_key", "topic", "product_name", "metric", "value", "unit", "N", "A", "K", "H", "ratio_ka", "ratio_hk", "ratio_hn", "evidence_ids"],
                    ),
                    caption="专题汇总：指标、分母与来源",
                    source="专题计划与已取得公开专题证据",
                    note="缺报为未知，不是零；历史快照不写成实时意向。",
                    limit=400,
                    counter=counter,
                )
            )
        if view.topic_details:
            lines.append(
                _md_table(
                    view,
                    view.topic_details,
                    _columns_subset(
                        TOPIC_COLUMNS,
                        ["cohort_key", "topic", "enterprise_name", "metric", "value", "unit", "denominator", "evidence_ids"],
                    ),
                    caption=f"企业级专题指标（共 {len(view.topic_details)} 条）",
                    source="已取得专题证据；逐条保留来源字段与证据 ID",
                    note="完整明细见同批次工作簿或冻结报告 JSON。",
                    limit=200,
                    counter=counter,
                )
            )

    if view.insights:
        chapter_number += 1
        lines.append(f"## {chapter_number}. 结构化洞察")
        lines.append("")
        for insight in view.insights[:60]:
            lines.append(f"### {insight['title'] or '业务发现'}")
            lines.append("")
            meta = [insight["claim_type"]]
            if insight["cohort_key"]:
                meta.append(f"客群：{insight['cohort_key']}")
            lines.append(f"- {'；'.join(meta)}")
            if insight["finding"]:
                lines.append(f"- 发现：{insight['finding']}")
            if insight["interpretation"]:
                lines.append(f"- 业务含义：{insight['interpretation']}")
            if insight["counterexample"]:
                lines.append(f"- 反例/不符合：{insight['counterexample']}")
            if insight["limitation"]:
                lines.append(f"- 局限：{insight['limitation']}")
            if insight["evidence_ids"]:
                lines.append(f"- 证据：{'、'.join(insight['evidence_ids'])}")
            lines.append("")

    if view.models:
        chapter_number += 1
        lines.append(f"## {chapter_number}. 建模验证")
        lines.append("")
        lines.append(
            _md_table(
                view,
                view.models,
                MODEL_HTML_COLUMNS,
                caption="模型状态、对照与验证",
                source="建模评估输出；仅启动建模时出现",
                note="未通过验证不输出逐企估值、类别判定或高价值排名。",
                limit=100,
                counter=counter,
            )
        )
        if view.model_assignments:
            lines.append(
                _md_table(
                    view,
                    view.model_assignments,
                    MODEL_GROUP_HTML_COLUMNS,
                    caption="稳定的探索/验证模型逐企簇（不覆盖用户与规则）",
                    source="建模 assignments；仅列仅探索/通过验证且未标记不稳定的主体",
                    note="模型簇是观察线索；不覆盖用户分组或规则分群，未归群不填。",
                    limit=800,
                    counter=counter,
                )
            )

    if view.recommendations:
        chapter_number += 1
        lines.append(f"## {chapter_number}. 下一步可执行的业务问题")
        lines.append("")
        for recommendation in view.recommendations:
            lines.append(f"### {recommendation['question'] or '建议的业务问题'}")
            lines.append("")
            lines.append(f"- 客群：{recommendation['cohort_key'] or UNKNOWN}")
            lines.append(f"- 专题：{recommendation['topic'] or UNKNOWN}")
            lines.append(f"- 主体数：{recommendation['subject_count']}")
            if recommendation["reason"]:
                lines.append(f"- 理由：{recommendation['reason']}")
            if recommendation["product_names"]:
                lines.append(f"- 预填数据产品：{'、'.join(recommendation['product_names'])}")
            if recommendation["subject_ids"]:
                lines.append(f"- 预填主体：{'、'.join(recommendation['subject_ids'][:20])}")
            lines.append("")
        lines.append("> 范围建议，不代表已执行、已取数或已报价。")
        lines.append("")

    evidence_display = _collect_evidence_ids(view)
    if evidence_display or view.coverage:
        chapter_number += 1
        lines.append('<a id="证据与覆盖索引"></a>')
        lines.append("")
        lines.append(f"## {chapter_number}. 证据与覆盖索引")
        lines.append("")
        if evidence_display:
            rows = [view.evidence_by_id[evidence_id] for evidence_id in evidence_display if evidence_id in view.evidence_by_id]
            lines.append(
                _md_table(
                    view,
                    rows,
                    EVIDENCE_HTML_COLUMNS,
                    caption="证据索引",
                    source="冻结快照的证据视图",
                    note="状态区分已观测、真实零、未披露、未查询、不适用、截断和错误。",
                    limit=300,
                    counter=counter,
                )
            )
        if view.coverage:
            lines.append(
                _md_table(
                    view,
                    view.coverage,
                    COVERAGE_HTML_COLUMNS,
                    caption="逐主体 × 产品覆盖",
                    source="冻结快照的覆盖视图",
                    note="未查、不适用、错误不进 K/A 有效分母。",
                    limit=500,
                    counter=counter,
                )
            )

    chapter_number += 1
    lines.append(f"## {chapter_number}. 数据来源与口径")
    lines.append("")
    source_pairs = view.source_pairs()
    if source_pairs:
        lines.extend(f"- **{label}**：{value}" for label, value in source_pairs)
    for label, value in view.caliber_pairs():
        lines.append(f"- **口径 · {label}**：{value}")
    source_labels = {label for label, _value in source_pairs}
    lines.append(f"- **报告内容摘要**：`{view.digest}`")
    if "生成时间" not in source_labels:
        lines.append(f"- **生成时间**：{view.generated_display or view.generated_at or UNKNOWN}")
    if "完整性" not in source_labels:
        lines.append(f"- **完整性**：{'完整' if view.complete is True else ('部分覆盖' if view.complete is False else UNKNOWN)}")
    if with_workbook:
        lines.append("- **配套工作簿**：同批次《客户画像明细与分群依据》Excel 由同一冻结报告生成。")
    lines.append("")
    return scrub_public_copy("\n".join(lines).rstrip() + "\n")


# --------------------------------------------------------------------------- #
# PDF
# --------------------------------------------------------------------------- #


_PDF_FOOTER = (
    '<div style="width:100%;font-size:8px;color:#64748b;padding:0 12mm;'
    'font-family:-apple-system,BlinkMacSystemFont,Segoe UI,PingFang SC,Microsoft YaHei,sans-serif;">'
    '<span style="float:left">存量客户群体全景画像报告</span>'
    '<span style="float:right">第 <span class="pageNumber"></span> / <span class="totalPages"></span> 页</span></div>'
)
_PDF_FOOTER_BASIC = (
    '<div style="width:100%;font-size:8px;color:#64748b;padding:0 12mm;'
    'font-family:-apple-system,BlinkMacSystemFont,Segoe UI,PingFang SC,Microsoft YaHei,sans-serif;">'
    f'<span style="float:left">{BASIC_BRAND_TITLE}</span>'
    '<span style="float:right">第 <span class="pageNumber"></span> / <span class="totalPages"></span> 页</span></div>'
)


def _existing_browser() -> str | None:
    for name in (
        "PORTRAIT_CHROMIUM_PATH",
        "PORTRAIT_CHROME_PATH",
        "CHROME_PATH",
        "CHROMIUM_PATH",
        "GOOGLE_CHROME_PATH",
    ):
        value = os.environ.get(name)
        if value and Path(value).is_file():
            return value
    for command in (
        "chromium",
        "chromium-browser",
        "google-chrome",
        "google-chrome-stable",
        "microsoft-edge",
    ):
        found = shutil.which(command)
        if found:
            return found
    candidates = (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
        "/usr/bin/chromium",
        "/usr/bin/google-chrome",
    )
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    return None


def _pdf_with_playwright(document: str, target: Path) -> bool:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".writing-", suffix=".pdf")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        with sync_playwright() as playwright:
            launch_kwargs = {"args": ["--no-sandbox"]}
            system_browser = _existing_browser()
            if system_browser:
                # Use the explicitly configured / installed local browser;
                # Playwright's bundled Chromium may not be installed.
                launch_kwargs["executable_path"] = system_browser
            browser = playwright.chromium.launch(**launch_kwargs)
            try:
                page = browser.new_page(viewport={"width": 1240, "height": 1754})
                page.set_content(document, wait_until="load", timeout=90_000)
                page.emulate_media(media="print")
                try:
                    page.evaluate("() => (document.fonts && document.fonts.ready) ? document.fonts.ready.then(() => true) : true")
                except Exception:
                    pass
                page.wait_for_timeout(500)
                article = 'class="page portfolio-edition portfolio-article"' in document
                # The question edition may carry its own frozen title; its
                # visual-edition shell still belongs to the basic footer.
                basic_edition = (
                    f"<title>{BASIC_TITLE}</title>" in document
                    or 'class="page visual-edition"' in document
                )
                legacy_options = {} if article else {
                    "header_template": "<span></span>",
                    "footer_template": (_PDF_FOOTER_BASIC if basic_edition
                                        else _PDF_FOOTER),
                    "margin": {"top": "10mm", "bottom": "14mm", "left": "0mm", "right": "0mm"},
                }
                page.pdf(
                    path=str(tmp),
                    format="A4",
                    print_background=True,
                    prefer_css_page_size=article,
                    display_header_footer=not article,
                    **legacy_options,
                )
            finally:
                browser.close()
        if not tmp.exists() or tmp.stat().st_size == 0:
            return False
        os.replace(tmp, target)
        return True
    except Exception:
        return False
    finally:
        tmp.unlink(missing_ok=True)


def _pdf_with_browser(document: str, target: Path) -> bool:
    browser = _existing_browser()
    if not browser:
        return False
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".writing-", suffix=".pdf")
    os.close(fd)
    tmp = Path(tmp_name)
    workdir = Path(tempfile.mkdtemp(prefix=".printing-", dir=target.parent))
    html_file = workdir / "report.html"
    try:
        html_file.write_text(document, encoding="utf-8")
        command = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--allow-file-access-from-files",
            "--run-all-compositor-stages-before-draw",
            "--virtual-time-budget=5000",
            "--no-pdf-header-footer",
            f"--print-to-pdf={tmp}",
            html_file.resolve().as_uri(),
        ]
        completed = subprocess.run(command, capture_output=True, timeout=120)
        if completed.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
            return False
        os.replace(tmp, target)
        return True
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        tmp.unlink(missing_ok=True)
        shutil.rmtree(workdir, ignore_errors=True)


def html_to_pdf(document: str, target: Path) -> None:
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if _pdf_with_playwright(document, target):
        return
    if _pdf_with_browser(document, target):
        return
    raise SkillError(
        "生成 PDF 需要本机可用的 Playwright Chromium 或 Chrome/Chromium；当前未找到可用浏览器。"
        "可先生成 HTML 后用浏览器打印，或改用 --markdown-only。"
    )


# --------------------------------------------------------------------------- #
# Public publish API
# --------------------------------------------------------------------------- #


def _target_path(path: Any, suffix: str, label: str) -> Path | None:
    if path is None:
        return None
    raw = Path(path).expanduser()
    if not raw.is_absolute():
        raw = OUTPUT / raw
    resolved = output_path(raw)
    if resolved.is_dir():
        raise SkillError(f"{label}输出路径是目录，必须提供文件名：{resolved}")
    if resolved.suffix.lower() != suffix:
        raise SkillError(f"{label}输出必须使用 {suffix} 扩展名：{resolved.name}")
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return resolved


def _write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".writing-")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def publish(
    report: Mapping[str, Any],
    html_path: Any = None,
    md_path: Any = None,
    xlsx_path: Any = None,
    pdf_path: Any = None,
    docx_path: Any = None,
) -> dict[str, str | None]:
    """Generate only the requested formats from one frozen report.

    Paths are restricted to this Skill's ``output/`` directory. Relative paths
    are resolved under ``OUTPUT``; absolute paths must already be inside it.
    """
    if not isinstance(report, Mapping):
        raise SkillError("报告必须是冻结报告 JSON 对象；未生成任何文件。")
    targets = {
        "html": _target_path(html_path, ".html", "HTML"),
        "docx": _target_path(docx_path, ".docx", "Word"),
        "markdown": _target_path(md_path, ".md", "Markdown"),
        "xlsx": _target_path(xlsx_path, ".xlsx", "Excel"),
        "pdf": _target_path(pdf_path, ".pdf", "PDF"),
    }
    if not any(targets.values()):
        raise SkillError("未指定任何输出格式；至少提供 html_path、docx_path、md_path、xlsx_path 或 pdf_path。")

    try:
        view = ReportView(report)
    except (TypeError, ValueError) as exc:
        raise SkillError("无法规范化冻结报告；请检查 JSON 中是否有非法数值。") from exc

    with_workbook = targets["xlsx"] is not None
    workbook_href = None
    if targets["html"] and targets["xlsx"] and targets["html"].parent == targets["xlsx"].parent:
        workbook_href = quote(targets["xlsx"].name)
    markdown_workbook_href = None
    if (
        targets["markdown"]
        and targets["xlsx"]
        and targets["markdown"].parent == targets["xlsx"].parent
    ):
        markdown_workbook_href = quote(targets["xlsx"].name)
    generated: dict[str, str | None] = {key: None for key in targets}

    # Build the HTML once when HTML, DOCX, or PDF is requested, so every visual
    # deliverable shares the exact same static ECharts SVGs and option specs.
    html_document = None
    if targets["html"] or targets["docx"] or targets["pdf"]:
        html_document = build_html(
            view,
            with_workbook=with_workbook,
            with_pdf=targets["pdf"] is not None,
            workbook_href=workbook_href,
        )

    if targets["markdown"]:
        _write_text_atomic(
            targets["markdown"],
            render_markdown(
                view,
                with_workbook=with_workbook,
                workbook_href=markdown_workbook_href,
            ),
        )
        generated["markdown"] = str(targets["markdown"])

    if targets["xlsx"]:
        write_workbook(view, targets["xlsx"])
        generated["xlsx"] = str(targets["xlsx"])

    if targets["html"]:
        assert html_document is not None
        _write_text_atomic(targets["html"], html_document)
        generated["html"] = str(targets["html"])

    if targets["docx"]:
        from portfolio_docx import build_cohort_docx

        build_cohort_docx(report, targets["docx"], html_document=html_document)
        generated["docx"] = str(targets["docx"])

    if targets["pdf"]:
        assert html_document is not None
        html_to_pdf(html_document, targets["pdf"])
        generated["pdf"] = str(targets["pdf"])

    return generated


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _cli_path(value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    return path


def _cli_out_dir(value: str) -> Path:
    path = output_path(_cli_path(value))
    path.mkdir(parents=True, exist_ok=True)
    return path


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="由一份冻结的存量客户群体画像报告生成 V3 默认交付物（HTML 看板 + Word 专报 .docx），也支持按需显式指定单格式。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python scripts/render_report.py report.json --out-dir output/run-01\n"
            "  python scripts/render_report.py report.json --html output/run-01/report.html "
            "--docx output/run-01/report.docx\n"
            "所有产物只能写入本 Skill 的 output/ 目录；--markdown-only 不启动 Node。"
        ),
    )
    parser.add_argument("report", nargs="?", help="冻结报告 JSON 路径；也可用 --input 或 stdin")
    parser.add_argument("--input", dest="input_path", help="冻结报告 JSON 路径（与 positional 二选一）")
    parser.add_argument("--html", dest="html_path", help="HTML 看板输出路径")
    parser.add_argument("--docx", "--word", dest="docx_path", help="Word 专报输出路径（.docx）")
    parser.add_argument("--markdown", "--md", dest="md_path", help="Markdown 输出路径（兼容模式，默认不生成）")
    parser.add_argument("--xlsx", "--excel", dest="xlsx_path", help="Excel 输出路径（兼容模式，默认不生成）")
    parser.add_argument("--pdf", dest="pdf_path", help="PDF 输出路径（兼容模式，默认不生成）")
    parser.add_argument("--out-dir", help="批次输出目录；默认写入 HTML 看板与 Word 专报 (.docx)")
    parser.add_argument(
        "--markdown-only",
        action="store_true",
        help="只生成 Markdown；不读取 ECharts、不启动 Node，也不接受其他格式参数",
    )
    args = parser.parse_args(argv)

    if args.report and args.input_path:
        parser.error("请只提供 positional 报告路径或 --input，不要同时提供。")
    input_path = args.input_path or args.report
    if not input_path:
        parser.error("需要报告 JSON 路径；传 '-' 从 stdin 读取。")
    if args.markdown_only and any((args.html_path, args.docx_path, args.xlsx_path, args.pdf_path)):
        parser.error("--markdown-only 不能与 --html / --docx / --xlsx / --pdf 同时使用。")

    try:
        out_dir = _cli_out_dir(args.out_dir) if args.out_dir else None
    except SkillError as exc:
        print(f"渲染失败：{exc}", file=sys.stderr)
        return 2
    stem = "cohort-report"
    if input_path != "-":
        stem = re.sub(r"[^0-9A-Za-z_.\-\u4e00-\u9fff]+", "-", Path(input_path).stem).strip("-") or stem

    html_path = _cli_path(args.html_path) if args.html_path else None
    docx_path = _cli_path(args.docx_path) if args.docx_path else None
    md_path = _cli_path(args.md_path) if args.md_path else None
    xlsx_path = _cli_path(args.xlsx_path) if args.xlsx_path else None
    pdf_path = _cli_path(args.pdf_path) if args.pdf_path else None

    if args.markdown_only:
        if not md_path and out_dir:
            md_path = out_dir / f"{stem}.md"
        if not md_path:
            parser.error("--markdown-only 需要 --markdown 路径或 --out-dir。")
    elif out_dir:
        html_path = html_path or out_dir / f"{stem}.html"
        docx_path = docx_path or out_dir / f"{stem}.docx"
    elif not any((html_path, docx_path, md_path, xlsx_path, pdf_path)):
        parser.error("未指定输出；请提供 --out-dir 或至少一个格式路径。")

    try:
        if input_path == "-":
            try:
                report = json.load(sys.stdin)
            except (json.JSONDecodeError, UnicodeError):
                raise SkillError("stdin 不是合法的冻结报告 JSON。") from None
        else:
            report = read_json(_cli_path(input_path))
        generated = publish(
            report,
            html_path=html_path,
            docx_path=docx_path,
            md_path=md_path,
            xlsx_path=xlsx_path,
            pdf_path=pdf_path,
        )
    except SkillError as exc:
        print(f"渲染失败：{exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"渲染失败：无法写入输出文件（{exc.__class__.__name__}）。", file=sys.stderr)
        return 2
    print(json.dumps(generated, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
