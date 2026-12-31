"""Dedicated workbook for the B2B portfolio report edition.

The historical ``workbook.py`` path remains untouched.  This module is used
only when ``core_analysis.portfolio_chapters`` is present, so an older frozen
report keeps its exact, already-accepted workbook layout.

Design rules
------------
* Every count is taken from the frozen chapter panel row; this module does not
  re-count a row from display text.
* Long member / known / scope lists are exploded into one filterable row per
  panel row and subject.  They are never buried in a comma-joined cell.
* Source IDs and exact source fields travel with the panel.  Clickable entries
  point at the subject profile, the panel-source row and the exact evidence
  row where the frozen snapshot supports it.
* The new edition deliberately omits old acquisition labels, old
  ``recommendations`` ranges and every local/CRM field.
* Business identification and similarity sheets are emitted only when the
  frozen report carries ``core_analysis.business_similarity``; an older
  portfolio edition keeps its already-accepted workbook unchanged.
"""
from __future__ import annotations

import os
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

from common import SkillError
from report_model import (
    MISSING,
    UNKNOWN,
    as_list,
    comparison_rate,
    count_value,
    has_value,
    number,
    plain_text,
    unique_texts,
    value_text,
)
from workbook import (
    COVERAGE_BASE_COLUMNS,
    EVIDENCE_BASE_COLUMNS,
    MAPPING_COLUMNS,
    _Formats,
    _RESERVED_COVERAGE_KEYS,
    _RESERVED_EVIDENCE_KEYS,
    _clean,
    _extra_columns,
    _finish_table,
    _joined,
    _set_widths,
    _setup_sheet,
    _write_count,
    _write_data_sheet,
    _write_decimal,
    _write_extra_sheet,
    _write_header,
    _write_ratio_formula,
    _write_text,
    quote_sheetname,
    xl_rowcol_to_cell,
    xlsxwriter,
)

SHEET_NOTE = "说明"
SHEET_INDEX = "章节索引"
SHEET_FACTS = "图据数据"
SHEET_CELLS = "图据成员"
SHEET_SOURCES = "面板来源"
SHEET_PROFILES = "企业画像"
SHEET_COHORTS = "客群定义"
SHEET_COHORT_MEMBERS = "客群归属"
SHEET_OVERLAP = "客群重叠"
SHEET_MAPPING = "原名单映射"
SHEET_TOPICS = "专题事实"
SHEET_BUSINESS = "逐企业务"
SHEET_BUSINESS_EVIDENCE = "业务证据"
SHEET_BUSINESS_PAIRS = "业务相似对"
SHEET_RISK_DUAL = "风险时效分层"
SHEET_EVIDENCE = "证据索引"
SHEET_COVERAGE = "口径与覆盖"

FIRST_DATA_ROW = 4
TITLE = "存量客户组合与客群洞察 · 明细工作簿"
SUBTITLE = "按章节找数字，按企业查名单和来源。"

DISPLAY_LABELS = {
    "text": "文本要点",
    "bar": "条形比较",
    "matrix": "交叉矩阵",
    "scatter": "散点图",
    "table": "明细表",
}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def _addr(sheet: str, row: int, col: int = 0) -> str:
    return f"internal:{quote_sheetname(sheet)}!{xl_rowcol_to_cell(row, col)}"


def _first_count(*values: Any) -> int | None:
    for value in values:
        parsed = count_value(value)
        if parsed is not None:
            return parsed
    return None


def _mapping_list(value: Any) -> list[Mapping[str, Any]]:
    return [item for item in as_list(value) if isinstance(item, Mapping)]


def _source_pairs(panel: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Normalize a panel's declared sources without inventing one."""
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in as_list(panel.get("sources")):
        product_id = ""
        source_field = ""
        if isinstance(item, Mapping):
            product_id = plain_text(item.get("product_id"))
            source_field = plain_text(item.get("source_field"))
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            product_id = plain_text(item[0])
            source_field = plain_text(item[1])
        elif isinstance(item, str):
            text = item.strip()
            if ":" in text:
                product_id, source_field = (part.strip() for part in text.split(":", 1))
            else:
                source_field = text
        if product_id and source_field:
            key = (product_id, source_field)
            if key not in seen:
                seen.add(key)
                pairs.append(key)
    return pairs


def _edition_info(view: Any) -> dict[str, Any]:
    """Read optional edition metadata from the places the publisher may use."""
    merged: dict[str, Any] = {}
    candidates = (
        view.core.get("portfolio"),
        view.core.get("portfolio_edition"),
        view.core.get("edition"),
        view.report.get("portfolio"),
        view.report.get("edition"),
    )
    for candidate in candidates:
        if isinstance(candidate, Mapping):
            merged.update(candidate)

    def pick(*keys: str) -> Any:
        for key in keys:
            value = merged.get(key)
            if has_value(value):
                return value
        return None

    return {
        "title": plain_text(pick("title", "report_title", "label")) or "存量客户组合与客群洞察报告",
        "label": plain_text(pick("edition_label", "label", "title")),
        "list_nature": plain_text(pick("list_nature", "list_type", "name")),
        "business": plain_text(pick("business")) or view.business,
        "goal": plain_text(pick("goal", "objective")) or view.goal,
        "period": plain_text(pick("period")) or view.period,
        "as_of": plain_text(pick("as_of", "data_as_of", "observation_cutoff"))
        or plain_text(view.subject.get("as_of")),
        "snapshot_id": plain_text(pick("snapshot_id")) or view.snapshot_id,
        "generated_at": plain_text(pick("generated_at")) or view.generated_at,
        "complete": merged.get("complete", view.complete),
        "overview": plain_text(pick("overview", "portrait", "abstract"))
        or view.abstract
        or view.summary,
        "n": pick("enterprise_count", "n", "N"),
    }


def _evidence_status(item: Mapping[str, Any]) -> str:
    raw = item.get("_raw")
    if isinstance(raw, Mapping):
        return plain_text(raw.get("status"))
    return plain_text(item.get("status"))


def _is_observed_evidence(item: Mapping[str, Any]) -> bool:
    return _evidence_status(item) in {"observed", "zero"}


def _subject_name(view: Any, subject_id: str) -> str:
    profile = view.profile_by_subject.get(subject_id)
    if isinstance(profile, Mapping):
        return plain_text(profile.get("enterprise_name")) or subject_id
    return view.subject_name(subject_id) or subject_id


# --------------------------------------------------------------------------- #
# Generic safe table writer
# --------------------------------------------------------------------------- #


def _write_table(
    workbook: Any,
    name: str,
    title: str,
    note: str,
    columns: Sequence[Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
    formats: _Formats,
    *,
    tab_color: str = "#173f5f",
    profile_cells: Mapping[str, tuple[str, int, int]] | None = None,
    evidence_cells: Mapping[str, tuple[str, int, int]] | None = None,
    cohort_cells: Mapping[str, tuple[str, int, int]] | None = None,
    footer: str | None = None,
) -> None:
    sheet = workbook.add_worksheet(name)
    sheet.set_tab_color(tab_color)
    width = max(1, len(columns))
    header_row = _setup_sheet(sheet, title, note, width, formats, footer=footer)
    _write_header(sheet, header_row, columns, formats)
    if columns:
        _set_widths(sheet, columns, records)
    column_by_key = {item.get("key"): index for index, item in enumerate(columns)}
    url_count = 0

    def _try_write_url(excel_row: int, col: int, url: str, label_text: str) -> bool:
        nonlocal url_count
        if url_count >= 65000:
            return False
        sheet.write_url(excel_row, col, url, formats.link, _clean(label_text))
        url_count += 1
        return True

    for index, record in enumerate(records):
        excel_row = header_row + 1 + index
        for col, item in enumerate(columns):
            kind = item.get("kind", "text")
            key = item.get("key", "")
            value = record.get(key)
            dash = bool(item.get("dash"))

            if kind in {"subject", "subject_id"}:
                subject_id = plain_text(record.get("subject_id") or (value if kind == "subject_id" else ""))
                if kind == "subject":
                    label = plain_text(record.get("enterprise_name")) or _subject_name_key(record, subject_id)
                else:
                    label = subject_id
                if subject_id and profile_cells and subject_id in profile_cells:
                    target_sheet, target_row, target_col = profile_cells[subject_id]
                    if not _try_write_url(
                        excel_row,
                        col,
                        _addr(target_sheet, target_row, target_col),
                        label or subject_id,
                    ):
                        _write_text(sheet, excel_row, col, label or subject_id, formats)
                else:
                    _write_text(sheet, excel_row, col, label or subject_id, formats)
                continue

            if kind == "subject_ref":
                subject_id = plain_text(record.get(item.get("subject_key") or "subject_id"))
                label = plain_text(record.get(item.get("name_key") or "enterprise_name")) or subject_id
                if subject_id and profile_cells and subject_id in profile_cells:
                    target_sheet, target_row, target_col = profile_cells[subject_id]
                    if not _try_write_url(
                        excel_row,
                        col,
                        _addr(target_sheet, target_row, target_col),
                        label or subject_id,
                    ):
                        _write_text(sheet, excel_row, col, label or (MISSING if dash else ""), formats)
                else:
                    _write_text(sheet, excel_row, col, label or (MISSING if dash else ""), formats)
                continue

            if kind == "evidence":
                ids = unique_texts(value if isinstance(value, (list, tuple)) else record.get("evidence_ids"))
                if not ids:
                    _write_text(sheet, excel_row, col, MISSING if dash else "", formats)
                elif evidence_cells and ids[0] in evidence_cells:
                    target_sheet, target_row, target_col = evidence_cells[ids[0]]
                    label = ids[0] if len(ids) == 1 else f"{ids[0]} 等 {len(ids)} 条"
                    if not _try_write_url(
                        excel_row,
                        col,
                        _addr(target_sheet, target_row, target_col),
                        label,
                    ):
                        _write_text(sheet, excel_row, col, "、".join(ids), formats)
                else:
                    _write_text(sheet, excel_row, col, "、".join(ids), formats)
                continue

            if kind == "cohort":
                cohort_key = plain_text(value)
                if cohort_key and cohort_cells and cohort_key in cohort_cells:
                    target_sheet, target_row, target_col = cohort_cells[cohort_key]
                    if not _try_write_url(
                        excel_row,
                        col,
                        _addr(target_sheet, target_row, target_col),
                        cohort_key,
                    ):
                        _write_text(sheet, excel_row, col, cohort_key or (MISSING if dash else ""), formats)
                else:
                    _write_text(sheet, excel_row, col, cohort_key or (MISSING if dash else ""), formats)
                continue

            if kind == "url":
                url = record.get(item.get("url_key", "_url"))
                label = record.get(item.get("label_key", "_url_label")) or "打开"
                if url:
                    if not _try_write_url(excel_row, col, url, label):
                        _write_text(sheet, excel_row, col, url, formats)
                else:
                    _write_text(sheet, excel_row, col, MISSING, formats, fmt=formats.unknown)
                continue

            if kind == "count":
                if value is None and dash:
                    _write_text(sheet, excel_row, col, MISSING, formats, fmt=formats.unknown)
                else:
                    _write_count(sheet, excel_row, col, value, formats)
                continue

            if kind == "ratio":
                numerator_key = item["numerator"]
                denominator_key = item["denominator"]
                top_value = number(record.get(numerator_key))
                bottom_value = number(record.get(denominator_key))
                if count_value(record.get("K")) == 0:
                    _write_text(sheet, excel_row, col, MISSING, formats, fmt=formats.unknown)
                elif top_value is None or bottom_value is None or bottom_value <= 0:
                    _write_text(sheet, excel_row, col, MISSING, formats, fmt=formats.unknown)
                elif comparison_rate(record, numerator_key, denominator_key) == MISSING:
                    _write_text(sheet, excel_row, col, MISSING, formats, fmt=formats.unknown)
                else:
                    _write_ratio_formula(
                        sheet,
                        excel_row,
                        col,
                        column_by_key[numerator_key],
                        column_by_key[denominator_key],
                        record.get(numerator_key),
                        record.get(denominator_key),
                        formats,
                    )
                continue

            if kind == "number":
                if value is None and dash:
                    _write_text(sheet, excel_row, col, MISSING, formats, fmt=formats.unknown)
                else:
                    _write_decimal(sheet, excel_row, col, value, formats)
                continue

            if kind == "value":
                if not has_value(value):
                    _write_text(sheet, excel_row, col, MISSING if dash else "", formats)
                    continue
                raw_value = record.get("_value_raw")
                parsed = number(raw_value) if not isinstance(raw_value, bool) else None
                if parsed is None:
                    _write_text(sheet, excel_row, col, value, formats)
                elif isinstance(parsed, float):
                    sheet.write_number(excel_row, col, parsed, formats.decimal)
                else:
                    sheet.write_number(excel_row, col, parsed, formats.number)
                continue

            if kind == "list":
                if not has_value(value):
                    _write_text(sheet, excel_row, col, MISSING if dash else "", formats)
                else:
                    _write_text(sheet, excel_row, col, _joined(value), formats)
                continue

            if not has_value(value):
                _write_text(sheet, excel_row, col, MISSING if dash else "", formats)
            else:
                _write_text(sheet, excel_row, col, value, formats)

    _finish_table(sheet, header_row, columns, len(records))


def _subject_name_key(record: Mapping[str, Any], subject_id: str) -> str:
    return plain_text(record.get("enterprise_name")) or subject_id


INDEX_COLUMNS = [
    {"key": "chapter_order", "label": "章序", "kind": "count", "width": 7},
    {"key": "chapter_title", "label": "章节", "kind": "text", "width": 22},
    {"key": "chapter_question", "label": "本章问题", "kind": "text", "width": 40},
    {"key": "chapter_key", "label": "章节键", "kind": "text", "width": 14},
    {"key": "panel_order", "label": "图序", "kind": "count", "width": 7},
    {"key": "panel_key", "label": "面板键", "kind": "text", "width": 20},
    {"key": "panel_title", "label": "图题", "kind": "text", "width": 34},
    {"key": "panel_finding", "label": "分析发现", "kind": "text", "width": 54},
    {"key": "display_label", "label": "表达", "kind": "text", "width": 12},
    {"key": "row_count", "label": "图据行数", "kind": "count", "width": 10},
    {"key": "sources", "label": "来源产品:字段", "kind": "list", "width": 40},
    {"key": "period", "label": "期间", "kind": "text", "width": 24},
    {"key": "limit", "label": "读法 / 限制", "kind": "text", "width": 40},
    {"key": "interpretation", "label": "业务解释", "kind": "text", "width": 44},
    {"key": "cohort_key", "label": "关联客群", "kind": "cohort", "width": 18, "dash": True},
    {"key": "ref", "label": "引用面板", "kind": "url", "url_key": "_ref_url", "label_key": "ref", "width": 18},
    {"key": "facts_entry", "label": "图据入口", "kind": "url", "url_key": "_facts_url", "width": 12},
    {"key": "cells_entry", "label": "成员入口", "kind": "url", "url_key": "_cells_url", "width": 12},
    {"key": "source_entry", "label": "来源入口", "kind": "url", "url_key": "_source_url", "width": 12},
    {"key": "evidence_entry", "label": "证据入口", "kind": "url", "url_key": "_evidence_url", "width": 12},
]

FACT_COLUMNS = [
    {"key": "chapter_order", "label": "章序", "kind": "count", "width": 7},
    {"key": "chapter_title", "label": "章节", "kind": "text", "width": 20},
    {"key": "chapter_question", "label": "本章问题", "kind": "text", "width": 36},
    {"key": "panel_key", "label": "面板键", "kind": "text", "width": 20},
    {"key": "panel_title", "label": "图题", "kind": "text", "width": 32},
    {"key": "panel_finding", "label": "分析发现", "kind": "text", "width": 50},
    {"key": "display_label", "label": "表达", "kind": "text", "width": 10},
    {"key": "row_index", "label": "行序", "kind": "count", "width": 7},
    {"key": "row_label", "label": "行标签", "kind": "text", "width": 26},
    {"key": "column", "label": "列标签（矩阵）", "kind": "text", "width": 20, "dash": True},
    {"key": "N", "label": "N（独立主体）", "kind": "count", "width": 12},
    {"key": "A", "label": "A（适用）", "kind": "count", "width": 10},
    {"key": "K", "label": "K（可判断）", "kind": "count", "width": 11, "dash": True},
    {"key": "H", "label": "H（成员/命中）", "kind": "count", "width": 13},
    {"key": "ratio_hk", "label": "H/K（仅 K 可判时）", "kind": "ratio", "numerator": "H", "denominator": "K", "width": 11},
    {"key": "ratio_ha", "label": "H/A（K 未知时仅为观察下限）", "kind": "ratio", "numerator": "H", "denominator": "A", "width": 16},
    {"key": "ratio_hn", "label": "H/N（K 未知时仅为观察下限）", "kind": "ratio", "numerator": "H", "denominator": "N", "width": 16},
    {"key": "K_note", "label": "K 口径", "kind": "text", "width": 26},
    {"key": "ratio_note", "label": "比率口径", "kind": "text", "width": 34},
    {"key": "value", "label": "数值 / 测量值", "kind": "value", "width": 16, "dash": True},
    {"key": "unit", "label": "单位", "kind": "text", "width": 10, "dash": True},
    {"key": "period", "label": "期间", "kind": "text", "width": 22, "dash": True},
    {"key": "limit", "label": "读法 / 限制", "kind": "text", "width": 38, "dash": True},
    {"key": "sources", "label": "来源产品:字段", "kind": "list", "width": 38, "dash": True},
    {"key": "note", "label": "行说明", "kind": "text", "width": 30, "dash": True},
    {"key": "cells_entry", "label": "成员入口", "kind": "url", "url_key": "_cells_url", "width": 12},
    {"key": "source_entry", "label": "来源入口", "kind": "url", "url_key": "_source_url", "width": 12},
    {"key": "evidence_entry", "label": "证据入口", "kind": "url", "url_key": "_evidence_url", "width": 12},
    {"key": "cohort_key", "label": "关联客群", "kind": "cohort", "width": 18, "dash": True},
]

CELL_COLUMNS = [
    {"key": "chapter_title", "label": "章节", "kind": "text", "width": 18},
    {"key": "panel_key", "label": "面板键", "kind": "text", "width": 20},
    {"key": "panel_title", "label": "图题", "kind": "text", "width": 30},
    {"key": "row_index", "label": "行序", "kind": "count", "width": 7},
    {"key": "row_label", "label": "行标签", "kind": "text", "width": 24},
    {"key": "column", "label": "列标签（矩阵）", "kind": "text", "width": 18, "dash": True},
    {"key": "subject_id", "label": "主体 ID", "kind": "subject_id", "width": 22},
    {"key": "enterprise_name", "label": "企业", "kind": "subject", "width": 30},
    {"key": "role", "label": "身份 / 依据", "kind": "text", "width": 24},
    {"key": "member_flag", "label": "成员 H", "kind": "text", "width": 9},
    {"key": "known_flag", "label": "可判断 K", "kind": "text", "width": 10},
    {"key": "scope_flag", "label": "适用 A", "kind": "text", "width": 9},
    {"key": "evidence_count", "label": "来源记录数（含未返回）", "kind": "count", "width": 13},
    {"key": "observed_count", "label": "其中已观测/零", "kind": "count", "width": 12},
    {"key": "sources", "label": "来源产品:字段", "kind": "list", "width": 34},
    {"key": "exact_evidence_ids", "label": "入格证据 ID", "kind": "list", "width": 34, "dash": True},
    {"key": "note", "label": "行说明", "kind": "text", "width": 28, "dash": True},
    {"key": "evidence_entry", "label": "证据入口", "kind": "url", "url_key": "_evidence_url", "width": 12},
]

SOURCE_COLUMNS = [
    {"key": "chapter_title", "label": "章节", "kind": "text", "width": 18},
    {"key": "panel_key", "label": "面板键", "kind": "text", "width": 20},
    {"key": "panel_title", "label": "图题", "kind": "text", "width": 30},
    {"key": "source_index", "label": "来源序", "kind": "count", "width": 7},
    {"key": "product_id", "label": "产品 ID", "kind": "text", "width": 26},
    {"key": "source_field", "label": "精确来源字段", "kind": "text", "width": 30},
    {"key": "evidence_count", "label": "字段证据条数", "kind": "count", "width": 10},
    {"key": "observed_count", "label": "其中已观测/零", "kind": "count", "width": 12},
    {"key": "subject_count", "label": "字段有证据主体（≠可判 K）", "kind": "count", "width": 14},
    {"key": "observed_subject_count", "label": "字段已观测/零主体", "kind": "count", "width": 14},
    {"key": "coverage", "label": "产品查询覆盖（≠字段可判）", "kind": "text", "width": 34},
    {"key": "judge_note", "label": "字段可判看哪里", "kind": "text", "width": 34},
    {"key": "first_subject", "label": "首条证据主体", "kind": "subject", "width": 26},
    {"key": "evidence_entry", "label": "首条证据", "kind": "url", "url_key": "_evidence_url", "width": 12},
    {"key": "note", "label": "说明（字段有证据 ≠ 企业可判）", "kind": "text", "width": 34, "dash": True},
]

PROFILE_COLUMNS = [
    {"key": "subject_id", "label": "主体 ID", "kind": "subject_id", "width": 22},
    {"key": "enterprise_name", "label": "企业名称", "kind": "subject", "width": 30},
    {"key": "social_credit_code", "label": "统一社会信用代码", "kind": "text", "width": 22},
    {"key": "industry_l2", "label": "二级行业", "kind": "text", "width": 24},
    {"key": "industry_l1", "label": "一级行业", "kind": "text", "width": 20},
    {"key": "size", "label": "规模档位（企业指标）", "kind": "text", "width": 16},
    {"key": "headcount_band", "label": "人员数量（来源区间）", "kind": "text", "width": 20, "dash": True},
    {"key": "enterprise_classification", "label": "企业分类", "kind": "text", "width": 16, "dash": True},
    {"key": "enterprise_type", "label": "登记类型", "kind": "text", "width": 24, "dash": True},
    {"key": "legal_form", "label": "登记组织形式", "kind": "text", "width": 22, "dash": True},
    {"key": "oper_status", "label": "经营状态", "kind": "text", "width": 12, "dash": True},
    {"key": "city", "label": "注册城市", "kind": "text", "width": 12, "dash": True},
    {"key": "district", "label": "注册区县", "kind": "text", "width": 12, "dash": True},
    {"key": "found_time", "label": "成立时间", "kind": "text", "width": 12, "dash": True},
    {"key": "age_years", "label": "成立年限", "kind": "count", "width": 9, "dash": True},
    {"key": "keywords", "label": "业务关键词（来源原词）", "kind": "list", "width": 48},
    {"key": "keyword_sources", "label": "关键词来源", "kind": "list", "width": 24, "dash": True},
    {"key": "keywords_complete", "label": "词表完整", "kind": "text", "width": 10},
    {"key": "keywords_truncated", "label": "词表截断", "kind": "text", "width": 10},
    {"key": "keyword_note", "label": "关键词说明", "kind": "text", "width": 30, "dash": True},
    {"key": "tags", "label": "企业标签", "kind": "list", "width": 34, "dash": True},
    {"key": "cohort_keys", "label": "本次客群键", "kind": "list", "width": 34, "dash": True},
    {"key": "cohort_count", "label": "客群数", "kind": "count", "width": 8},
    {"key": "source_row_ids", "label": "来源名单行", "kind": "list", "width": 18},
    {"key": "as_of", "label": "资料时点", "kind": "text", "width": 14, "dash": True},
    {"key": "evidence_count", "label": "证据数", "kind": "count", "width": 8},
    {"key": "evidence_ids", "label": "证据", "kind": "evidence", "width": 22},
]

MATERIAL_PROFILE_COLUMNS = [
    {"key": "materials", "label": "可核对的具体材料", "kind": "list", "width": 28, "dash": True},
    {"key": "operations", "label": "经营环节记录", "kind": "list", "width": 28, "dash": True},
    {"key": "offer_fit", "label": "改性或工程塑料线索", "kind": "list", "width": 26, "dash": True},
    {"key": "materials_evidence", "label": "材料与环节证据", "kind": "evidence", "width": 23},
]

COHORT_COLUMNS = [
    {"key": "order", "label": "群序", "kind": "count", "width": 7},
    {"key": "cohort_key", "label": "客群键", "kind": "cohort", "width": 24},
    {"key": "title", "label": "客群名称", "kind": "text", "width": 26},
    {"key": "source", "label": "来源", "kind": "text", "width": 12},
    {"key": "rule", "label": "规则 / 定义", "kind": "text", "width": 40},
    {"key": "N", "label": "N", "kind": "count", "width": 8},
    {"key": "subject_count", "label": "成员数", "kind": "count", "width": 9},
    {"key": "overlap_count", "label": "与其他群重叠主体", "kind": "count", "width": 15},
    {"key": "description", "label": "群体画像", "kind": "text", "width": 46},
    {"key": "differences", "label": "与可比其余客户的差异", "kind": "list", "width": 44},
    {"key": "counterexamples", "label": "反例 / 边界", "kind": "list", "width": 36},
    {"key": "representative_names", "label": "代表企业", "kind": "list", "width": 24},
    {"key": "coverage_note", "label": "覆盖说明", "kind": "text", "width": 32},
    {"key": "questions", "label": "待验证问题", "kind": "list", "width": 40},
    {"key": "member_entry", "label": "成员入口", "kind": "url", "url_key": "_member_url", "width": 12},
    {"key": "evidence_ids", "label": "群证据", "kind": "evidence", "width": 24},
]

MEMBER_COLUMNS = [
    {"key": "cohort_key", "label": "客群键", "kind": "cohort", "width": 24},
    {"key": "title", "label": "客群名称", "kind": "text", "width": 24},
    {"key": "subject_id", "label": "主体 ID", "kind": "subject_id", "width": 22},
    {"key": "enterprise_name", "label": "企业", "kind": "subject", "width": 30},
    {"key": "source", "label": "归属来源", "kind": "text", "width": 12},
    {"key": "subject_cohort_count", "label": "同主体客群数", "kind": "count", "width": 12},
    {"key": "subject_cohorts", "label": "同主体其他客群键", "kind": "list", "width": 44, "dash": True},
    {"key": "representative", "label": "代表企业", "kind": "text", "width": 9},
    {"key": "evidence_ids", "label": "群证据", "kind": "evidence", "width": 22},
]

OVERLAP_COLUMNS = [
    {"key": "cohort_a", "label": "客群 A", "kind": "cohort", "width": 24},
    {"key": "cohort_b", "label": "客群 B", "kind": "cohort", "width": 24},
    {"key": "a_count", "label": "A 成员数", "kind": "count", "width": 9},
    {"key": "b_count", "label": "B 成员数", "kind": "count", "width": 9},
    {"key": "both", "label": "A ∩ B", "kind": "count", "width": 9},
    {"key": "only_a", "label": "仅 A", "kind": "count", "width": 8},
    {"key": "only_b", "label": "仅 B", "kind": "count", "width": 8},
    {"key": "union", "label": "A ∪ B", "kind": "count", "width": 9},
    {"key": "jaccard", "label": "交集 / 并集", "kind": "ratio", "numerator": "both", "denominator": "union", "width": 11},
    {"key": "a_entry", "label": "A 定义入口", "kind": "url", "url_key": "_a_url", "width": 12},
    {"key": "b_entry", "label": "B 定义入口", "kind": "url", "url_key": "_b_url", "width": 12},
    {"key": "member_entry", "label": "重叠成员入口", "kind": "url", "url_key": "_members_url", "width": 14},
    {"key": "note", "label": "说明", "kind": "text", "width": 36, "dash": True},
]

TOPIC_COLUMNS = [
    {"key": "topic", "label": "专题", "kind": "text", "width": 14},
    {"key": "subject_id", "label": "主体 ID", "kind": "subject_id", "width": 22},
    {"key": "enterprise_name", "label": "企业", "kind": "subject", "width": 30},
    {"key": "product_id", "label": "产品 ID", "kind": "text", "width": 26},
    {"key": "product_name", "label": "数据产品", "kind": "text", "width": 22},
    {"key": "metric", "label": "指标", "kind": "text", "width": 26},
    {"key": "value", "label": "值", "kind": "value", "width": 18, "dash": True},
    {"key": "unit", "label": "单位", "kind": "text", "width": 10, "dash": True},
    {"key": "period", "label": "期间", "kind": "text", "width": 22, "dash": True},
    {"key": "source_field", "label": "精确来源字段", "kind": "text", "width": 30},
    {"key": "evidence_ids", "label": "证据", "kind": "evidence", "width": 24},
    {"key": "note", "label": "说明", "kind": "text", "width": 34, "dash": True},
]

BUSINESS_COLUMNS = [
    {"key": "subject_id", "label": "主体 ID", "kind": "subject_id", "width": 22},
    {"key": "enterprise_name", "label": "企业", "kind": "subject", "width": 30},
    {"key": "status", "label": "识别状态", "kind": "text", "width": 16},
    {"key": "overview", "label": "业务概览", "kind": "text", "width": 46},
    {"key": "directions", "label": "业务方向（证据归纳）", "kind": "list", "width": 42},
    {"key": "features", "label": "相似特征（计分）", "kind": "list", "width": 38},
    {"key": "alternatives", "label": "其他观察（未计分）", "kind": "list", "width": 36},
    {"key": "source_notes", "label": "来源、缺口与矛盾说明", "kind": "list", "width": 48},
    {"key": "neighbor_count", "label": "相似企业数", "kind": "count", "width": 10},
    {"key": "evidence_count", "label": "业务证据条数", "kind": "count", "width": 10},
    {"key": "nearest_peers", "label": "最近相似企业（分数；对 ID）", "kind": "text", "width": 52},
    {"key": "pair_entry", "label": "相似对入口", "kind": "url", "url_key": "_pair_url", "width": 12},
    {
        "key": "business_evidence_entry",
        "label": "业务证据入口",
        "kind": "url",
        "url_key": "_business_evidence_url",
        "width": 12,
    },
    {"key": "evidence_ids", "label": "画像证据", "kind": "evidence", "width": 22},
]

BUSINESS_EVIDENCE_COLUMNS = [
    {"key": "subject_id", "label": "主体 ID", "kind": "subject_id", "width": 22},
    {"key": "enterprise_name", "label": "企业", "kind": "subject", "width": 30},
    {"key": "feature", "label": "业务特征", "kind": "text", "width": 26},
    {"key": "included", "label": "用于相似度", "kind": "text", "width": 10},
    {"key": "source", "label": "来源", "kind": "text", "width": 30},
    {"key": "quote", "label": "证据摘录", "kind": "text", "width": 60},
    {"key": "date", "label": "日期", "kind": "text", "width": 14},
    {"key": "evidence_ids", "label": "证据索引", "kind": "evidence", "width": 24, "dash": True},
]

BUSINESS_PAIR_COLUMNS = [
    {"key": "pair_id", "label": "对 ID", "kind": "text", "width": 16},
    {"key": "left_id", "label": "左主体 ID", "kind": "text", "width": 22},
    {
        "key": "left_name",
        "label": "左企业",
        "kind": "subject_ref",
        "subject_key": "left_id",
        "name_key": "left_name",
        "width": 30,
    },
    {"key": "right_id", "label": "右主体 ID", "kind": "text", "width": 22},
    {
        "key": "right_name",
        "label": "右企业",
        "kind": "subject_ref",
        "subject_key": "right_id",
        "name_key": "right_name",
        "width": 30,
    },
    {"key": "score", "label": "相似度（0–100）", "kind": "number", "width": 12, "dash": True},
    {
        "key": "jaccard",
        "label": "交集/并集（复算）",
        "kind": "ratio",
        "numerator": "overlap_count",
        "denominator": "union_count",
        "width": 12,
    },
    {"key": "shared", "label": "共享特征", "kind": "list", "width": 42},
    {"key": "left_only", "label": "仅左企业", "kind": "list", "width": 34, "dash": True},
    {"key": "right_only", "label": "仅右企业", "kind": "list", "width": 34, "dash": True},
    {"key": "overlap_count", "label": "共享特征数", "kind": "count", "width": 11},
    {"key": "union_count", "label": "并集特征数", "kind": "count", "width": 11},
    {"key": "evidence_level", "label": "证据强度（佐证等级）", "kind": "text", "width": 18},
    {"key": "relation", "label": "行业关系", "kind": "text", "width": 16},
    {"key": "left_business_entry", "label": "左企业务", "kind": "url", "url_key": "_left_business_url", "width": 10},
    {"key": "right_business_entry", "label": "右企业务", "kind": "url", "url_key": "_right_business_url", "width": 10},
]

RISK_DUAL_COLUMNS = [
    {"key": "subject_id", "label": "主体 ID", "kind": "subject_id", "width": 22},
    {"key": "enterprise_name", "label": "企业", "kind": "subject", "width": 30},
    {"key": "tier_label", "label": "风险时效分层", "kind": "text", "width": 28},
    {"key": "evaluated_label", "label": "核查状态", "kind": "text", "width": 14},
    {"key": "cutoff_date", "label": "时间切分点", "kind": "text", "width": 14},
    {"key": "current_count", "label": "当前/近12月风险项数", "kind": "count", "width": 12},
    {"key": "current_summary", "label": "当前存续 / 近12个月新增（优先核验）", "kind": "text", "width": 52},
    {"key": "historical_count", "label": "历史已结风险项数", "kind": "count", "width": 12},
    {"key": "historical_summary", "label": "历史已结 / 12个月前记录（背景参考）", "kind": "text", "width": 50},
    {"key": "enf_current", "label": "近12月被执行", "kind": "count", "width": 12, "dash": True},
    {"key": "enf_total", "label": "累计被执行", "kind": "count", "width": 12, "dash": True},
    {"key": "anom_active", "label": "当前在列经营异常", "kind": "count", "width": 14, "dash": True},
    {"key": "anom_removed", "label": "历史已移出经营异常", "kind": "count", "width": 14, "dash": True},
    {"key": "verdict", "label": "时效分层研判结论", "kind": "text", "width": 44},
    {"key": "action_hint", "label": "客群处置建议", "kind": "text", "width": 46},
    {"key": "evidence_ids", "label": "风险证据", "kind": "evidence", "width": 24, "dash": True},
]


# --------------------------------------------------------------------------- #
# Plan builder
# --------------------------------------------------------------------------- #


class _Plan:
    def __init__(self, view: Any):
        self.view = view
        self.core = view.core
        raw_business = self.core.get("business_similarity")
        self.business = raw_business if isinstance(raw_business, Mapping) else None
        self.has_business = self.business is not None
        self.business_notes: list[str] = []
        self.chapters = [
            item for item in as_list(self.core.get("portfolio_chapters")) if isinstance(item, Mapping)
        ]
        self.edition = _edition_info(view)
        self.profile_raw = {
            plain_text(item.get("subject_id")): item
            for item in _mapping_list(self.core.get("profiles"))
            if plain_text(item.get("subject_id"))
        }
        self.cohorts = [dict(item) for item in view.cohorts]
        self.cohort_by_key = {
            plain_text(item.get("cohort_key")): item
            for item in self.cohorts
            if plain_text(item.get("cohort_key"))
        }
        self.cohort_order = {
            plain_text(item.get("cohort_key")): index
            for index, item in enumerate(self.cohorts)
            if plain_text(item.get("cohort_key"))
        }
        self.all_ids = self._all_subject_ids()
        self.N = (
            _first_count(self.edition.get("n"), view.confirmed_subjects, view.subject.get("enterprise_count"))
            or len(self.all_ids)
        )

        self.evidence_by_field: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
        self.evidence_by_subject_field: dict[tuple[str, str, str], list[Mapping[str, Any]]] = defaultdict(list)
        for item in view.evidence:
            product_id = plain_text(item.get("product_id"))
            source_field = plain_text(item.get("source_field"))
            subject_id = plain_text(item.get("subject_id") or item.get("entity_id"))
            if product_id and source_field:
                self.evidence_by_field[(product_id, source_field)].append(item)
            if product_id and source_field and subject_id:
                self.evidence_by_subject_field[(subject_id, product_id, source_field)].append(item)

        self.coverage_by_product: dict[str, Counter[str]] = defaultdict(Counter)
        for item in view.coverage:
            product_id = plain_text(item.get("product_id"))
            if product_id:
                self.coverage_by_product[product_id][plain_text(item.get("state")) or UNKNOWN] += 1

        self.panel_rows: list[dict[str, Any]] = []
        self.index_rows: list[dict[str, Any]] = []
        self.panel_by_key: dict[str, dict[str, Any]] = {}
        self._build_chapters()
        self.panel_sources: list[dict[str, Any]] = []
        self._build_sources()
        self.fact_rows: list[dict[str, Any]] = []
        self._build_facts()
        self.cell_rows: list[dict[str, Any]] = []
        self._build_cells()

        self.profile_rows = self._build_profiles()
        self.business_rows = self._build_business_profiles()
        self.business_evidence_rows = self._build_business_evidence()
        self.business_pair_rows = self._build_business_pairs()
        self.cohort_rows = self._build_cohorts()
        self.member_rows = self._build_members()
        self.overlap_rows = self._build_overlap()
        self.topic_rows = self._build_topics()
        self.risk_dual_rows = self._build_risk_dual_rows()
        self._row_maps()

    # -- identifiers ----------------------------------------------------- #

    def _all_subject_ids(self) -> set[str]:
        profile_ids: set[str] = set()
        for profile in self.view.profiles:
            subject_id = plain_text(profile.get("subject_id"))
            if subject_id:
                profile_ids.add(subject_id)
        for item in _mapping_list(self.core.get("profiles")):
            subject_id = plain_text(item.get("subject_id"))
            if subject_id:
                profile_ids.add(subject_id)
        if profile_ids:
            # The publisher guarantees one row per confirmed subject.  Use
            # that roster as N; mapping/cohort IDs cannot add a profile row.
            return profile_ids
        ids: set[str] = set()
        for item in self.view.mappings:
            subject_id = plain_text(item.get("subject_id"))
            if subject_id:
                ids.add(subject_id)
        for item in self.cohorts:
            ids.update(unique_texts(item.get("subject_ids")))
        return ids

    def _cohort_subjects(self, cohort: Mapping[str, Any]) -> list[str]:
        key = plain_text(cohort.get("cohort_key"))
        subjects = unique_texts(cohort.get("subject_ids"))
        if not subjects:
            subjects = unique_texts(
                item.get("subject_id")
                for item in self.view.members
                if plain_text(item.get("cohort_key")) == key
            )
        return subjects

    # -- chapters / panels ---------------------------------------------- #

    def _build_chapters(self) -> None:
        for chapter_index, chapter in enumerate(self.chapters):
            chapter_key = plain_text(chapter.get("key")) or f"chapter_{chapter_index + 1}"
            chapter_title = plain_text(chapter.get("title")) or chapter_key
            chapter_question = plain_text(chapter.get("question"))
            panels = [item for item in as_list(chapter.get("panels")) if isinstance(item, Mapping)]
            if not panels:
                self.index_rows.append(
                    {
                        "chapter_order": chapter_index + 1,
                        "chapter_title": chapter_title,
                        "chapter_question": chapter_question,
                        "chapter_key": chapter_key,
                        "panel_order": None,
                        "panel_key": "",
                        "panel_title": "（本章未发布图据面板）",
                        "panel_finding": "",
                        "display_label": MISSING,
                        "row_count": 0,
                        "sources": [],
                        "period": MISSING,
                        "limit": MISSING,
                        "interpretation": MISSING,
                        "cohort_key": "",
                        "cohort_title": "",
                        "ref": "",
                        "_facts_url": "",
                        "_cells_url": "",
                        "_source_url": "",
                        "_evidence_url": "",
                        "_row": None,
                    }
                )
                continue
            for panel_index, panel in enumerate(panels):
                panel_key = plain_text(panel.get("key")) or f"{chapter_key}:panel_{panel_index + 1}"
                sources = _source_pairs(panel)
                rows = [item for item in as_list(panel.get("rows")) if isinstance(item, Mapping)]
                entry = {
                    "chapter_index": chapter_index,
                    "chapter_order": chapter_index + 1,
                    "chapter_key": chapter_key,
                    "chapter_title": chapter_title,
                    "chapter_question": chapter_question,
                    "panel_index": panel_index,
                    "panel_order": panel_index + 1,
                    "panel_key": panel_key,
                    "panel": panel,
                    "panel_title": plain_text(panel.get("title")) or panel_key,
                    "panel_finding": plain_text(panel.get("finding")),
                    "display": plain_text(panel.get("display")),
                    "sources": sources,
                    "rows": rows,
                    "period": plain_text(panel.get("period")),
                    "limit": plain_text(panel.get("limit")),
                    "interpretation": plain_text(panel.get("interpretation")),
                    "cohort_key": plain_text(panel.get("cohort_key")),
                    "ref": plain_text(panel.get("ref")),
                }
                self.panel_rows.append(entry)
                if panel_key and panel_key not in self.panel_by_key:
                    self.panel_by_key[panel_key] = entry
                self.index_rows.append(
                    {
                        "chapter_order": chapter_index + 1,
                        "chapter_title": chapter_title,
                        "chapter_question": chapter_question,
                        "chapter_key": chapter_key,
                        "panel_order": panel_index + 1,
                        "panel_key": panel_key,
                        "panel_title": entry["panel_title"],
                        "panel_finding": entry["panel_finding"],
                        "display_label": DISPLAY_LABELS.get(entry["display"], entry["display"] or MISSING),
                        "row_count": len(rows),
                        "sources": [f"{pid}:{field}" for pid, field in sources],
                        "period": entry["period"] or MISSING,
                        "limit": entry["limit"] or MISSING,
                        "interpretation": entry["interpretation"] or MISSING,
                        "cohort_key": entry["cohort_key"],
                        "cohort_title": self._cohort_title(entry["cohort_key"]),
                        "ref": entry["ref"],
                        "_facts_url": "",
                        "_cells_url": "",
                        "_source_url": "",
                        "_evidence_url": "",
                        "_row": entry,
                    }
                )

    def _cohort_title(self, key: str) -> str:
        cohort = self.cohort_by_key.get(key)
        if cohort:
            return plain_text(cohort.get("title")) or key
        return key

    def _build_sources(self) -> None:
        for entry in self.panel_rows:
            for source_index, (product_id, source_field) in enumerate(entry["sources"], start=1):
                evidence = self.evidence_by_field.get((product_id, source_field), [])
                subject_ids = sorted(
                    {
                        plain_text(item.get("subject_id") or item.get("entity_id"))
                        for item in evidence
                        if plain_text(item.get("subject_id") or item.get("entity_id"))
                    }
                )
                observed_subject_ids = {
                    plain_text(item.get("subject_id") or item.get("entity_id"))
                    for item in evidence
                    if _is_observed_evidence(item)
                    and plain_text(item.get("subject_id") or item.get("entity_id"))
                }
                observed_first = next(
                    (
                        item
                        for item in evidence
                        if _is_observed_evidence(item)
                        and plain_text(item.get("subject_id") or item.get("entity_id"))
                    ),
                    None,
                )
                first = observed_first or next(
                    (
                        item
                        for item in evidence
                        if plain_text(item.get("subject_id") or item.get("entity_id"))
                    ),
                    {},
                )
                first_subject = plain_text(first.get("subject_id") or first.get("entity_id"))
                coverage = self.coverage_by_product.get(product_id)
                if coverage:
                    coverage_text = "；".join(f"{label} {count}" for label, count in sorted(coverage.items()))
                else:
                    coverage_text = MISSING
                self.panel_sources.append(
                    {
                        "chapter_title": entry["chapter_title"],
                        "chapter_key": entry["chapter_key"],
                        "panel_key": entry["panel_key"],
                        "panel_title": entry["panel_title"],
                        "source_index": source_index,
                        "product_id": product_id,
                        "source_field": source_field,
                        "evidence_count": len(evidence),
                        "observed_count": sum(1 for item in evidence if _is_observed_evidence(item)),
                        "subject_count": len(subject_ids),
                        "observed_subject_count": len(observed_subject_ids),
                        "coverage": coverage_text,
                        "judge_note": "字段可判看对应图据行的 K；本表只证明该产品字段在本批有返回记录",
                        "first_subject": first_subject,
                        "enterprise_name": _subject_name(self.view, first_subject) if first_subject else "",
                        "_evidence_url": "",
                        "note": (
                            "本批有返回记录"
                            if evidence
                            else "本批未返回该产品字段证据；这不是企业没有该事实"
                        ),
                    }
                )

    def _build_facts(self) -> None:
        for entry in self.panel_rows:
            sources_text = [f"{pid}:{field}" for pid, field in entry["sources"]]
            for row_index, row in enumerate(entry["rows"], start=1):
                members = unique_texts(row.get("subject_ids"))
                N = _first_count(row.get("N"), self.N)
                A = _first_count(row.get("A"), N)
                K = count_value(row.get("K"))
                H = _first_count(row.get("H"), len(members))
                k_note = (
                    "仅阳性观察；K 未判断，H 是下限"
                    if K is None
                    else ("K=0，本行无可用判断证据" if K == 0 else ("可判断" if A is not None and K >= A else "部分可判断"))
                )
                notes = [plain_text(row.get("note"))]
                scope_ids = row.get("scope_ids")
                if A is not None and N is not None and A < N and scope_ids is None:
                    notes.append(f"该行 A={A}<N，但面板未提供范围 ID")
                if H and not members:
                    notes.append("面板未提供成员 ID；H 只作为计数")
                self.fact_rows.append(
                    {
                        "chapter_order": entry["chapter_order"],
                        "chapter_title": entry["chapter_title"],
                        "chapter_question": entry["chapter_question"],
                        "panel_key": entry["panel_key"],
                        "panel_title": entry["panel_title"],
                        "panel_finding": entry["panel_finding"],
                        "display_label": DISPLAY_LABELS.get(entry["display"], entry["display"] or MISSING),
                        "row_index": row_index,
                        "row_label": plain_text(row.get("label")) or f"第 {row_index} 行",
                        "column": plain_text(row.get("column")),
                        "N": N,
                        "A": A,
                        "K": K,
                        "H": H,
                        "K_note": k_note,
                        "ratio_note": (
                            "K 未判断：H/K 不计算；H/A、H/N 仅为观察下限，不作总体比例"
                            if K is None
                            else (
                                "K=0：本行无可用判断证据，所有比例不计算"
                                if K == 0
                                else "K 可判断：H/K 为已知命中率；H/A、H/N 为名单覆盖比例"
                            )
                        ),
                        "value": value_text(row.get("value"), unknown=""),
                        "_value_raw": row.get("value"),
                        "unit": plain_text(row.get("unit")),
                        "period": plain_text(row.get("period")) or entry["period"],
                        "limit": entry["limit"],
                        "sources": sources_text,
                        "note": "；".join(text for text in notes if text),
                        "cohort_key": entry["cohort_key"],
                        "cohort_title": self._cohort_title(entry["cohort_key"]),
                        "_row": row,
                        "_entry": entry,
                        "_members": members,
                        "_cells_url": "",
                        "_source_url": "",
                        "_evidence_url": "",
                    }
                )

    def _build_cells(self) -> None:
        for fact in self.fact_rows:
            row = fact["_row"]
            entry = fact["_entry"]
            members = set(fact["_members"])
            N = fact["N"]
            A = fact["A"]
            K = fact["K"]
            all_ids = self.all_ids
            scope_ids_raw = row.get("scope_ids")
            known_ids_raw = row.get("known_ids")
            scope_set: set[str] | None
            if scope_ids_raw is not None:
                scope_set = set(unique_texts(scope_ids_raw))
            elif A is None or (N is not None and A == N):
                scope_set = set(all_ids)
            else:
                scope_set = None
            known_set: set[str] | None
            if known_ids_raw is not None:
                known_set = set(unique_texts(known_ids_raw))
            elif K is not None and A is not None and K == A and scope_set is not None:
                known_set = set(scope_set)
            else:
                known_set = None

            union = set(members)
            if known_set is not None:
                union |= known_set
            if scope_set is not None:
                union |= scope_set
            if not union:
                continue

            sources = entry["sources"]
            exact = None
            if isinstance(row.get("evidence_ids"), list):
                exact = defaultdict(list)
                for eid in row["evidence_ids"]:
                    item = self.view.evidence_by_id.get(eid)
                    if item:
                        exact[item["subject_id"]].append(item)
            for subject_id in sorted(union):
                in_member = subject_id in members
                in_known = None if known_set is None else subject_id in known_set
                in_scope = None if scope_set is None else subject_id in scope_set
                if in_member:
                    role = "成员（H）"
                elif in_known is True:
                    role = "可判断未命中（K−H）"
                elif in_known is False and in_scope is True:
                    role = "适用但未判断（A−K）"
                elif in_known is None and in_scope is True:
                    role = "适用；K 未判断"
                elif in_known is None:
                    role = "范围未声明；K 未判断"
                else:
                    role = "范围外"
                member_flag = "是" if in_member else ("否" if in_known is True else "未证实")
                evidence_ids: list[str] = []
                observed_ids: list[str] = []
                items = exact.get(subject_id, ()) if exact is not None else (
                    item for pid, field in sources
                    for item in self.evidence_by_subject_field.get((subject_id, pid, field), ())
                )
                for item in items:
                    evidence_id = plain_text(item.get("evidence_id"))
                    if evidence_id:
                        evidence_ids.append(evidence_id)
                        if _is_observed_evidence(item):
                            observed_ids.append(evidence_id)
                evidence_ids = list(dict.fromkeys(evidence_ids))
                observed_ids = list(dict.fromkeys(observed_ids))
                self.cell_rows.append(
                    {
                        "chapter_title": entry["chapter_title"],
                        "panel_key": entry["panel_key"],
                        "panel_title": entry["panel_title"],
                        "row_index": fact["row_index"],
                        "row_label": fact["row_label"],
                        "column": fact["column"],
                        "subject_id": subject_id,
                        "enterprise_name": _subject_name(self.view, subject_id),
                        "role": role,
                        "member_flag": member_flag,
                        "known_flag": "未知" if in_known is None else ("是" if in_known else "否"),
                        "scope_flag": "未知" if in_scope is None else ("是" if in_scope else "否"),
                        "evidence_count": len(evidence_ids),
                        "observed_count": len(observed_ids),
                        "sources": [f"{pid}:{field}" for pid, field in sources],
                        "exact_evidence_ids": evidence_ids if exact is not None else [],
                        "note": fact["note"],
                        "_evidence_url": "",
                        "_evidence_id": observed_ids[0] if observed_ids else (evidence_ids[0] if evidence_ids else ""),
                    }
                )

    # -- profiles -------------------------------------------------------- #

    def _build_profiles(self) -> list[dict[str, Any]]:
        cohort_keys_by_subject: dict[str, list[str]] = defaultdict(list)
        for cohort in self.cohorts:
            key = plain_text(cohort.get("cohort_key"))
            for subject_id in self._cohort_subjects(cohort):
                if key and key not in cohort_keys_by_subject[subject_id]:
                    cohort_keys_by_subject[subject_id].append(key)
        records: list[dict[str, Any]] = []
        for subject_id in sorted(self.all_ids):
            raw = self.profile_raw.get(subject_id, {})
            normal = self.view.profile_by_subject.get(subject_id, {})
            keywords = unique_texts(normal.get("keywords") or raw.get("keywords"))
            cohort_keys = cohort_keys_by_subject.get(subject_id, [])
            records.append(
                {
                    "subject_id": subject_id,
                    "enterprise_name": plain_text(raw.get("enterprise_name") or normal.get("enterprise_name")),
                    "social_credit_code": plain_text(
                        raw.get("social_credit_code") or normal.get("social_credit_code")
                    ),
                    "industry_l2": plain_text(raw.get("industry_l2") or normal.get("industry")),
                    "industry_l1": plain_text(raw.get("industry_l1")),
                    "size": value_text(raw.get("size") or normal.get("size"), unknown=""),
                    "headcount_band": value_text(
                        raw.get("headcount_band") or normal.get("headcount_band"), unknown=""
                    ),
                    "enterprise_classification": value_text(
                        raw.get("enterprise_classification") or normal.get("enterprise_classification"),
                        unknown="",
                    ),
                    "enterprise_type": value_text(
                        raw.get("enterprise_type") or normal.get("enterprise_type"), unknown=""
                    ),
                    "legal_form": value_text(raw.get("legal_form") or normal.get("legal_form"), unknown=""),
                    "oper_status": value_text(
                        raw.get("oper_status") or normal.get("oper_status"), unknown=""
                    ),
                    "city": value_text(raw.get("city") or normal.get("city"), unknown=""),
                    "district": value_text(raw.get("district") or normal.get("district"), unknown=""),
                    "found_time": value_text(
                        raw.get("found_time") or normal.get("found_time"), unknown=""
                    ),
                    "age_years": count_value(raw.get("age_years")),
                    "keywords": keywords,
                    "keyword_sources": unique_texts(raw.get("keyword_sources")),
                    "keywords_complete": (
                        "是" if raw.get("keywords_complete") is True else ("否" if raw.get("keywords_complete") is False else UNKNOWN)
                    ),
                    "keywords_truncated": (
                        "是" if raw.get("keywords_truncated") is True else ("否" if raw.get("keywords_truncated") is False else UNKNOWN)
                    ),
                    "keyword_note": plain_text(raw.get("keyword_note")),
                    "tags": unique_texts(raw.get("tags")),
                    "cohort_keys": cohort_keys,
                    "cohort_count": len(cohort_keys),
                    "source_row_ids": unique_texts(raw.get("source_row_ids") or normal.get("source_row_ids")),
                    "as_of": plain_text(raw.get("as_of") or normal.get("as_of")),
                    "evidence_count": count_value(raw.get("evidence_count") or normal.get("evidence_count")),
                    "evidence_ids": unique_texts(raw.get("evidence_ids") or normal.get("evidence_ids")),
                }
            )
        return records

    # -- business identification / similarity ---------------------------- #

    def _roster_subject_ids(self) -> list[str]:
        ids = [record["subject_id"] for record in self.profile_rows if record["subject_id"]]
        return ids or sorted(self.all_ids)

    def _neighbor_rows(self, item: Mapping[str, Any]) -> list[dict[str, Any]]:
        neighbors: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for order, raw in enumerate(_mapping_list(item.get("neighbors"))):
            subject_id = plain_text(raw.get("subject_id"))
            if not subject_id:
                continue
            pair_id = plain_text(raw.get("pair_id"))
            key = (subject_id, pair_id)
            if key in seen:
                continue
            seen.add(key)
            neighbors.append(
                {
                    "subject_id": subject_id,
                    "enterprise_name": _subject_name(self.view, subject_id),
                    "score": number(raw.get("score")),
                    "shared": unique_texts(raw.get("shared")),
                    "evidence_level": plain_text(raw.get("evidence_level")),
                    "pair_id": pair_id,
                    "_order": order,
                }
            )
        neighbors.sort(
            key=lambda entry: (
                -(entry["score"] if entry["score"] is not None else -1.0),
                entry["_order"],
            )
        )
        return neighbors

    @staticmethod
    def _nearest_peers_text(neighbors: Sequence[Mapping[str, Any]]) -> str:
        if not neighbors:
            return "未记录已确认的相似企业"
        parts: list[str] = []
        for entry in neighbors[:3]:
            label = plain_text(entry.get("enterprise_name")) or plain_text(entry.get("subject_id"))
            score = entry.get("score")
            score_text = f"{plain_text(score)} 分" if score is not None else "分数未披露"
            pair_id = plain_text(entry.get("pair_id"))
            suffix = f"，{pair_id}" if pair_id else ""
            parts.append(f"{label}（{score_text}{suffix}）")
        if len(neighbors) > 3:
            parts.append(f"另 {len(neighbors) - 3} 家见「业务相似对」")
        return "；".join(parts)

    def _build_business_profiles(self) -> list[dict[str, Any]]:
        if self.business is None:
            return []
        by_subject: dict[str, Mapping[str, Any]] = {}
        duplicate_count = 0
        missing_subject = 0
        for item in _mapping_list(self.business.get("profiles")):
            subject_id = plain_text(item.get("subject_id"))
            if not subject_id:
                missing_subject += 1
                continue
            if subject_id in by_subject:
                duplicate_count += 1
                continue
            by_subject[subject_id] = item
        roster = self._roster_subject_ids()
        roster_set = set(roster)
        extra = sorted(set(by_subject) - roster_set)
        if duplicate_count:
            self.business_notes.append(f"业务识别记录有 {duplicate_count} 条重复主体，已按首次记录保留")
        if missing_subject:
            self.business_notes.append(f"业务识别记录有 {missing_subject} 条缺少主体 ID，未列入")
        if extra:
            self.business_notes.append(f"业务识别记录有 {len(extra)} 个主体不在本次名单，未列入逐企业务")

        profile_evidence = {
            record["subject_id"]: unique_texts(record.get("evidence_ids"))
            for record in self.profile_rows
        }
        records: list[dict[str, Any]] = []
        stub_count = 0
        for subject_id in roster:
            raw = by_subject.get(subject_id)
            if raw is None:
                stub_count += 1
                records.append(
                    {
                        "subject_id": subject_id,
                        "enterprise_name": _subject_name(self.view, subject_id),
                        "status": "未发布业务识别记录",
                        "overview": "",
                        "directions": [],
                        "features": [],
                        "alternatives": [],
                        "source_notes": ["冻结报告缺少该主体的业务识别记录；空行不是「无业务」。"],
                        "neighbor_count": 0,
                        "evidence_count": 0,
                        "nearest_peers": "未记录已确认的相似企业",
                        "evidence_ids": profile_evidence.get(subject_id, []),
                        "_business_evidence": [],
                        "_top_pair_id": "",
                        "_pair_url": "",
                        "_business_evidence_url": "",
                    }
                )
                continue
            neighbors = [
                neighbor
                for neighbor in self._neighbor_rows(raw)
                if neighbor["subject_id"] != subject_id
            ]
            status = plain_text(raw.get("status"))
            if not status:
                status = (
                    "已记录业务资料"
                    if any(raw.get(key) for key in ("overview", "directions", "features", "evidence"))
                    else "无可用业务资料"
                )
            evidence_items = _mapping_list(raw.get("evidence"))
            records.append(
                {
                    "subject_id": subject_id,
                    "enterprise_name": _subject_name(self.view, subject_id),
                    "status": status,
                    "overview": plain_text(raw.get("overview")),
                    "directions": unique_texts(raw.get("directions")),
                    "features": unique_texts(raw.get("features")),
                    "alternatives": unique_texts(raw.get("alternatives")),
                    "source_notes": unique_texts(raw.get("source_notes")),
                    "neighbor_count": len(neighbors),
                    "evidence_count": len(evidence_items),
                    "nearest_peers": self._nearest_peers_text(neighbors),
                    "evidence_ids": profile_evidence.get(subject_id, []),
                    "_business_evidence": evidence_items,
                    "_top_pair_id": neighbors[0]["pair_id"] if neighbors else "",
                    "_pair_url": "",
                    "_business_evidence_url": "",
                }
            )
        if stub_count:
            self.business_notes.append(
                f"{stub_count} 家名单企业缺少逐企业务记录；已保留空行并标注，空行不代表没有业务"
            )
        return records

    def _build_business_evidence(self) -> list[dict[str, Any]]:
        if self.business is None:
            return []
        records: list[dict[str, Any]] = []
        skipped = 0
        for profile in self.business_rows:
            for item in profile.get("_business_evidence", []):
                feature = plain_text(item.get("feature"))
                source = plain_text(item.get("source"))
                quote = plain_text(item.get("quote"))
                if not (feature or source or quote):
                    skipped += 1
                    continue
                included_raw = item.get("included")
                included = "是" if included_raw is True else ("否" if included_raw is False else "未标注")
                records.append(
                    {
                        "subject_id": profile["subject_id"],
                        "enterprise_name": profile["enterprise_name"],
                        "feature": feature,
                        "included": included,
                        "source": source,
                        "quote": quote,
                        "date": plain_text(item.get("date")),
                        "evidence_ids": unique_texts(item.get("evidence_ids")),
                    }
                )
        if skipped:
            self.business_notes.append(f"业务证据有 {skipped} 条空记录，未列入业务证据表")
        return records

    def _build_business_pairs(self) -> list[dict[str, Any]]:
        if self.business is None:
            return []
        records: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        duplicate_count = 0
        invalid_count = 0
        non_positive_count = 0
        roster_set = set(self._roster_subject_ids())
        outside: set[str] = set()
        for item in _mapping_list(self.business.get("pairs")):
            pair_id = plain_text(item.get("pair_id"))
            left_id = plain_text(item.get("left_id"))
            right_id = plain_text(item.get("right_id"))
            if not pair_id or not left_id or not right_id or left_id == right_id:
                invalid_count += 1
                continue
            if pair_id in seen_ids:
                duplicate_count += 1
                continue
            shared = unique_texts(item.get("shared"))
            left_only = unique_texts(item.get("left_only"))
            right_only = unique_texts(item.get("right_only"))
            overlap = count_value(item.get("overlap_count"))
            if overlap is None:
                overlap = len(shared)
            union = count_value(item.get("union_count"))
            if union is None:
                union = len(set(shared) | set(left_only) | set(right_only))
            if overlap <= 0 and not shared:
                non_positive_count += 1
                continue
            seen_ids.add(pair_id)
            outside.update(sid for sid in (left_id, right_id) if sid not in roster_set)
            records.append(
                {
                    "pair_id": pair_id,
                    "left_id": left_id,
                    "left_name": _subject_name(self.view, left_id),
                    "right_id": right_id,
                    "right_name": _subject_name(self.view, right_id),
                    "score": number(item.get("score")),
                    "shared": shared,
                    "left_only": left_only,
                    "right_only": right_only,
                    "overlap_count": overlap,
                    "union_count": union,
                    "evidence_level": plain_text(item.get("evidence_level")),
                    "relation": plain_text(item.get("relation")),
                }
            )
        if duplicate_count:
            self.business_notes.append(f"业务相似对有 {duplicate_count} 条重复对 ID，已按首次记录保留")
        if invalid_count:
            self.business_notes.append(f"业务相似对有 {invalid_count} 条缺少对 ID/主体或左右相同，未列入")
        if non_positive_count:
            self.business_notes.append(
                f"业务相似对有 {non_positive_count} 条没有共享特征，未作为正向重叠列入"
            )
        if outside:
            self.business_notes.append(
                f"{len(outside)} 个配对企业主体不在本次名单；配对行保留，画像链接可能缺失"
            )
        records.sort(
            key=lambda entry: (
                -entry["overlap_count"],
                -(entry["score"] if entry["score"] is not None else -1.0),
                entry["pair_id"],
            )
        )
        return records

    # -- cohorts --------------------------------------------------------- #

    def _build_cohorts(self) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        for index, cohort in enumerate(self.cohorts, start=1):
            subject_ids = self._cohort_subjects(cohort)
            key = plain_text(cohort.get("cohort_key"))
            overlap_count = 0
            for subject_id in subject_ids:
                if sum(1 for other in self.cohorts if subject_id in set(self._cohort_subjects(other))) > 1:
                    overlap_count += 1
            records.append(
                {
                    "order": index,
                    "cohort_key": key,
                    "title": plain_text(cohort.get("title")) or key,
                    "source": plain_text(cohort.get("source")),
                    "rule": plain_text(cohort.get("rule")),
                    "N": count_value(cohort.get("N")),
                    "subject_count": len(subject_ids),
                    "overlap_count": overlap_count,
                    "description": plain_text(cohort.get("description")),
                    "differences": list(cohort.get("differences") or ()),
                    "counterexamples": list(cohort.get("counterexamples") or ()),
                    "representative_names": list(cohort.get("representative_names") or ()),
                    "coverage_note": plain_text(cohort.get("coverage_note")),
                    "questions": list(cohort.get("questions") or ()),
                    "evidence_ids": unique_texts(cohort.get("evidence_ids")),
                    "_member_url": "",
                }
            )
        return records

    def _build_members(self) -> list[dict[str, Any]]:
        cohort_keys_by_subject: dict[str, list[str]] = defaultdict(list)
        for cohort in self.cohorts:
            key = plain_text(cohort.get("cohort_key"))
            for subject_id in self._cohort_subjects(cohort):
                if key and key not in cohort_keys_by_subject[subject_id]:
                    cohort_keys_by_subject[subject_id].append(key)
        records: list[dict[str, Any]] = []
        for cohort in self.cohorts:
            key = plain_text(cohort.get("cohort_key"))
            title = plain_text(cohort.get("title")) or key
            representatives = {
                plain_text(item.get("subject_id"))
                for item in as_list(cohort.get("representatives"))
                if isinstance(item, Mapping) and plain_text(item.get("subject_id"))
            }
            for subject_id in self._cohort_subjects(cohort):
                others = [other for other in cohort_keys_by_subject.get(subject_id, []) if other != key]
                records.append(
                    {
                        "cohort_key": key,
                        "cohort_title": title,
                        "title": title,
                        "subject_id": subject_id,
                        "enterprise_name": _subject_name(self.view, subject_id),
                        "source": plain_text(cohort.get("source")),
                        "subject_cohort_count": len(cohort_keys_by_subject.get(subject_id, [])),
                        "subject_cohorts": others,
                        "representative": "是" if subject_id in representatives else "否",
                        "evidence_ids": unique_texts(cohort.get("evidence_ids")),
                    }
                )
        records.sort(
            key=lambda item: (
                self.cohort_order.get(item["cohort_key"], 9999),
                item["subject_id"],
            )
        )
        return records

    def _build_overlap(self) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        sets = [
            (plain_text(cohort.get("cohort_key")), set(self._cohort_subjects(cohort)))
            for cohort in self.cohorts
        ]
        for first in range(len(sets)):
            for second in range(first + 1, len(sets)):
                a_key, a_set = sets[first]
                b_key, b_set = sets[second]
                both = a_set & b_set
                union = a_set | b_set
                records.append(
                    {
                        "cohort_a": a_key,
                        "cohort_b": b_key,
                        "a_count": len(a_set),
                        "b_count": len(b_set),
                        "both": len(both),
                        "only_a": len(a_set - b_set),
                        "only_b": len(b_set - a_set),
                        "union": len(union),
                        "note": (
                            "交集按实际成员 ID 计算；在「客群归属」按客群键筛选可看具体主体"
                            if both
                            else "本次两群无共同成员"
                        ),
                        "_a_url": "",
                        "_b_url": "",
                        "_members_url": "",
                    }
                )
        return records

    # -- topics ---------------------------------------------------------- #

    def _build_topics(self) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        for item in self.view.topics:
            subject_id = plain_text(item.get("subject_id"))
            if not subject_id:
                continue
            kind = plain_text(item.get("row_kind"))
            if kind and kind not in {"subject"}:
                continue
            records.append(
                {
                    "topic": plain_text(item.get("topic")),
                    "subject_id": subject_id,
                    "enterprise_name": plain_text(item.get("enterprise_name"))
                    or _subject_name(self.view, subject_id),
                    "product_id": plain_text(item.get("product_id")),
                    "product_name": plain_text(item.get("product_name")),
                    "metric": plain_text(item.get("metric")),
                    "value": value_text(item.get("value"), unknown=""),
                    "_value_raw": item.get("_value_raw", item.get("value")),
                    "unit": plain_text(item.get("unit")),
                    "period": plain_text(item.get("period")),
                    "source_field": plain_text(item.get("source_field")),
                    "evidence_ids": unique_texts(item.get("evidence_ids")),
                    "note": plain_text(item.get("note")),
                }
            )
        return records

    def _build_risk_dual_rows(self) -> list[dict[str, Any]]:
        dual = self.core.get("risk_dual_track")
        if not isinstance(dual, Mapping):
            return []
        enterprises = [item for item in as_list(dual.get("enterprises")) if isinstance(item, Mapping)]
        if not enterprises:
            return []
        records: list[dict[str, Any]] = []
        for item in enterprises:
            sid = plain_text(item.get("subject_id"))
            dims = item.get("dimensions") if isinstance(item.get("dimensions"), Mapping) else {}
            enf = dims.get("enforcement") if isinstance(dims.get("enforcement"), Mapping) else {}
            anom = dims.get("anomalies") if isinstance(dims.get("anomalies"), Mapping) else {}
            cur_items = [x for x in as_list(item.get("current_items")) if isinstance(x, Mapping)]
            hist_items = [x for x in as_list(item.get("historical_items")) if isinstance(x, Mapping)]
            cur_text = (
                "；".join(plain_text(x.get("label") or x.get("category")) for x in cur_items if x)
                or ("当前及近12个月未检出新增实质风险" if item.get("evaluated") else "未核查")
            )
            hist_text = (
                "；".join(plain_text(x.get("label") or x.get("category")) for x in hist_items if x)
                or ("未检出12个月前历史风险记录" if item.get("evaluated") else "未核查")
            )
            records.append(
                {
                    "subject_id": sid,
                    "enterprise_name": plain_text(item.get("enterprise_name")) or _subject_name(self.view, sid),
                    "tier_label": plain_text(item.get("tier_label")),
                    "evaluated_label": "已核查" if item.get("evaluated") else "未核查/异常",
                    "cutoff_date": plain_text(item.get("cutoff_date") or dual.get("cutoff_date")),
                    "current_count": count_value(item.get("current_count")) if item.get("evaluated") else None,
                    "current_summary": cur_text,
                    "historical_count": count_value(item.get("historical_count")) if item.get("evaluated") else None,
                    "historical_summary": hist_text,
                    "enf_current": count_value(enf.get("current")) if enf else None,
                    "enf_total": count_value(enf.get("total")) if enf else None,
                    "anom_active": count_value(anom.get("active_in_list")) if anom else None,
                    "anom_removed": count_value(anom.get("removed")) if anom else None,
                    "verdict": plain_text(item.get("verdict")),
                    "action_hint": plain_text(item.get("action_hint")),
                    "evidence_ids": unique_texts(item.get("evidence_ids")),
                }
            )
        return records

    # -- row maps / links ------------------------------------------------ #

    def _row_maps(self) -> None:
        self.profile_cells = {
            record["subject_id"]: (SHEET_PROFILES, FIRST_DATA_ROW + index, 0)
            for index, record in enumerate(self.profile_rows)
            if record["subject_id"]
        }
        self.evidence_cells = {
            plain_text(item.get("evidence_id")): (SHEET_EVIDENCE, FIRST_DATA_ROW + index, 0)
            for index, item in enumerate(self.view.evidence)
            if plain_text(item.get("evidence_id"))
        }
        self.cohort_cells = {
            record["cohort_key"]: (SHEET_COHORTS, FIRST_DATA_ROW + index, 0)
            for index, record in enumerate(self.cohort_rows)
            if record["cohort_key"]
        }
        self.fact_cells = {
            (record["panel_key"], record["row_index"]): (SHEET_FACTS, FIRST_DATA_ROW + index, 0)
            for index, record in enumerate(self.fact_rows)
        }
        self.cell_first: dict[tuple[str, int], tuple[str, int, int]] = {}
        for index, record in enumerate(self.cell_rows):
            key = (record["panel_key"], record["row_index"])
            self.cell_first.setdefault(key, (SHEET_CELLS, FIRST_DATA_ROW + index, 0))
        self.source_first_by_panel: dict[str, tuple[str, int, int]] = {}
        for index, record in enumerate(self.panel_sources):
            self.source_first_by_panel.setdefault(record["panel_key"], (SHEET_SOURCES, FIRST_DATA_ROW + index, 0))
        self.chapter_first_index: dict[str, tuple[str, int, int]] = {}
        for index, record in enumerate(self.index_rows):
            self.chapter_first_index.setdefault(
                record["chapter_key"], (SHEET_INDEX, FIRST_DATA_ROW + index, 0)
            )
        self.cohort_member_first: dict[str, tuple[str, int, int]] = {}
        for index, record in enumerate(self.member_rows):
            self.cohort_member_first.setdefault(
                record["cohort_key"], (SHEET_COHORT_MEMBERS, FIRST_DATA_ROW + index, 0)
            )

        self.business_evidence_first: dict[str, tuple[str, int, int]] = {}
        for index, record in enumerate(self.business_evidence_rows):
            self.business_evidence_first.setdefault(
                record["subject_id"], (SHEET_BUSINESS_EVIDENCE, FIRST_DATA_ROW + index, 0)
            )
        self.business_profile_cells: dict[str, tuple[str, int, int]] = {
            record["subject_id"]: (SHEET_BUSINESS, FIRST_DATA_ROW + index, 0)
            for index, record in enumerate(self.business_rows)
            if record["subject_id"]
        }
        self.business_pair_first: dict[str, tuple[str, int, int]] = {}
        self.business_pair_cells: dict[str, tuple[str, int, int]] = {}
        for index, record in enumerate(self.business_pair_rows):
            cell = (SHEET_BUSINESS_PAIRS, FIRST_DATA_ROW + index, 0)
            self.business_pair_cells.setdefault(record["pair_id"], cell)
            for subject_id in (record["left_id"], record["right_id"]):
                self.business_pair_first.setdefault(subject_id, cell)

        for record in self.business_rows:
            top_pair = self.business_pair_cells.get(record.get("_top_pair_id") or "")
            record["_pair_url"] = self._addr_for(
                top_pair or self.business_pair_first.get(record["subject_id"])
            )
            record["_business_evidence_url"] = self._addr_for(
                self.business_evidence_first.get(record["subject_id"])
            )

        for record in self.business_pair_rows:
            record["_left_business_url"] = self._addr_for(
                self.business_profile_cells.get(record["left_id"])
            )
            record["_right_business_url"] = self._addr_for(
                self.business_profile_cells.get(record["right_id"])
            )

        for record in self.panel_sources:
            first_evidence = self._first_evidence_for_field(record["product_id"], record["source_field"])
            record["_evidence_url"] = self._evidence_url(first_evidence)

        for record in self.fact_rows:
            cells = self.cell_first.get((record["panel_key"], record["row_index"]))
            record["_cells_url"] = self._addr_for(cells)
            source = self.source_first_by_panel.get(record["panel_key"])
            record["_source_url"] = self._addr_for(source)
            ids = record["_row"].get("evidence_ids")
            first_evidence = (next(iter(ids), "") if isinstance(ids, list)
                              else self._first_evidence_for_entry(record["_entry"]))
            record["_evidence_url"] = self._evidence_url(first_evidence)

        for record in self.cell_rows:
            record["_evidence_url"] = self._evidence_url(record.get("_evidence_id") or "")

        for record in self.index_rows:
            row = record.get("_row")
            if not isinstance(row, Mapping):
                continue
            fact_cell = self.fact_cells.get((row["panel_key"], 1))
            cells = self.cell_first.get((row["panel_key"], 1))
            source = self.source_first_by_panel.get(row["panel_key"])
            evidence = self._first_evidence_for_entry(row)
            record["_facts_url"] = self._addr_for(fact_cell)
            record["_cells_url"] = self._addr_for(cells)
            record["_source_url"] = self._addr_for(source)
            record["_evidence_url"] = self._evidence_url(evidence)
            reference = self.panel_by_key.get(plain_text(row.get("ref")))
            record["_ref_url"] = self._addr_for(
                self.fact_cells.get((reference["panel_key"], 1)) if reference else None
            )

        for record in self.cohort_rows:
            member = self.cohort_member_first.get(record["cohort_key"])
            record["_member_url"] = self._addr_for(member)

        for record in self.overlap_rows:
            record["_a_url"] = self._addr_for(self.cohort_cells.get(record["cohort_a"]))
            record["_b_url"] = self._addr_for(self.cohort_cells.get(record["cohort_b"]))
            record["_members_url"] = self._addr_for(
                (SHEET_COHORT_MEMBERS, FIRST_DATA_ROW, 0) if self.member_rows else None
            )

    def _addr_for(self, cell: tuple[str, int, int] | None) -> str:
        if not cell:
            return ""
        return _addr(*cell)

    def _evidence_url(self, evidence_id: str) -> str:
        cell = self.evidence_cells.get(evidence_id)
        return self._addr_for(cell)

    def _first_evidence_for_field(self, product_id: str, source_field: str) -> str:
        evidence = self.evidence_by_field.get((product_id, source_field), ())
        for item in evidence:
            evidence_id = plain_text(item.get("evidence_id"))
            if evidence_id and _is_observed_evidence(item):
                return evidence_id
        for item in evidence:
            evidence_id = plain_text(item.get("evidence_id"))
            if evidence_id:
                return evidence_id
        return ""

    def _first_evidence_for_entry(self, entry: Mapping[str, Any]) -> str:
        for product_id, source_field in entry.get("sources") or ():
            evidence_id = self._first_evidence_for_field(product_id, source_field)
            if evidence_id:
                return evidence_id
        return ""


# --------------------------------------------------------------------------- #
# Summary (reading index)
# --------------------------------------------------------------------------- #


def _chapter_rows(plan: _Plan) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for record in plan.index_rows:
        key = record["chapter_key"]
        if key in seen:
            continue
        seen.add(key)
        chapter_records = [item for item in plan.index_rows if item["chapter_key"] == key]
        panel_records = [item for item in chapter_records if isinstance(item.get("_row"), Mapping)]
        rows.append(
            {
                "chapter_order": record["chapter_order"],
                "chapter_key": key,
                "chapter_title": record["chapter_title"],
                "chapter_question": record["chapter_question"],
                "panel_count": len(panel_records),
                "fact_count": sum(count_value(item.get("row_count")) or 0 for item in panel_records),
                "entry": plan.chapter_first_index.get(key),
            }
        )
    return rows


def _write_summary_sheet(
    sheet: Any,
    view: Any,
    plan: _Plan,
    formats: _Formats,
    written: Sequence[Mapping[str, Any]],
) -> None:
    edition = plan.edition
    sheet.set_tab_color("#0f766e")
    sheet.hide_gridlines(2)
    sheet.set_zoom(100)
    sheet.set_landscape()
    sheet.set_paper(9)
    sheet.set_margins(0.4, 0.4, 0.5, 0.5)
    sheet.fit_to_pages(1, 0)
    sheet.set_column("A:A", 24)
    sheet.set_column("B:B", 42)
    sheet.set_column("C:C", 26)
    sheet.set_column("D:D", 44)
    sheet.set_column("E:E", 28)
    sheet.set_column("F:F", 22)
    sheet.set_row(0, 38)
    sheet.merge_range(0, 0, 0, 5, _clean(edition["title"] or TITLE), formats.title)
    sheet.set_row(1, 38)
    sheet.merge_range(1, 0, 1, 5, _clean(SUBTITLE), formats.subtitle)

    def section(row: int, text: str) -> int:
        sheet.set_row(row, 24)
        sheet.merge_range(row, 0, row, 5, text, formats.section)
        return row + 1

    def pair(row: int, label: str, value: Any) -> int:
        sheet.write_string(row, 0, label, formats.label)
        sheet.merge_range(row, 1, row, 5, _clean(value), formats.value)
        return row + 1

    row = 3
    row = section(row, "一、名单与资料范围")
    complete_text = (
        "完整" if edition.get("complete") is True else ("部分覆盖" if edition.get("complete") is False else UNKNOWN)
    )
    scope_pairs = [
        ("报告版本", edition.get("label") or "B2B 存量客户组合与客群洞察"),
        ("业务", edition.get("business") or UNKNOWN),
        ("研究目标", edition.get("goal") or UNKNOWN),
        ("名单性质", edition.get("list_nature") or view.list_label or UNKNOWN),
        ("企业数（去重）", plan.N if plan.N is not None else UNKNOWN),
        ("资料截至", edition.get("as_of") or UNKNOWN),
        ("有日期记录的观察期", edition.get("period") or UNKNOWN),
        ("结果快照", edition.get("snapshot_id") or UNKNOWN),
        ("生成时间", edition.get("generated_at") or UNKNOWN),
        ("数据完整性", complete_text),
    ]
    for label, value in scope_pairs:
        row = pair(row, label, value)
    overview = plain_text(edition.get("overview"))
    if overview:
        row = section(row, "要点")
        sheet.merge_range(row, 0, row + 1, 5, _clean(overview), formats.value)
        row += 2

    row += 1
    row = section(row, "二、章节索引")
    chapter_rows = _chapter_rows(plan)
    headers = ("章序", "章节", "条目数", "数据行数", "链接")
    sheet.set_row(row, 26)
    for col, label in enumerate(headers):
        sheet.write_string(row, col, label, formats.header)
    row += 1
    for item in chapter_rows:
        sheet.write_number(row, 0, item["chapter_order"], formats.number)
        _write_text(sheet, row, 1, item["chapter_title"], formats)
        sheet.write_number(row, 2, item["panel_count"], formats.number)
        sheet.write_number(row, 3, item["fact_count"], formats.number)
        cell = item.get("entry")
        if cell:
            sheet.write_url(row, 4, _addr(*cell), formats.link, "进入本章")
        else:
            _write_text(sheet, row, 4, MISSING, formats, fmt=formats.unknown)
        row += 1
    if not chapter_rows:
        sheet.merge_range(row, 0, row, 5, "本次没有章节明细。", formats.warning)
        row += 1

    row += 1
    row = section(row, "三、工作簿索引")
    index_headers = ("工作表", "内容", "数据行", "取数范围 / 说明", "链接")
    sheet.set_row(row, 26)
    for col, label in enumerate(index_headers):
        sheet.write_string(row, col, label, formats.header)
    row += 1
    for item in written:
        sheet.write_string(row, 0, item["sheet"], formats.cell_left)
        sheet.write_string(row, 1, item["content"], formats.cell)
        if item.get("rows") is None:
            sheet.write_string(row, 2, "—", formats.unknown)
        else:
            sheet.write_number(row, 2, int(item["rows"]), formats.number)
        sheet.write_string(row, 3, item["note"], formats.cell)
        sheet.write_url(
            row,
            4,
            f"internal:{quote_sheetname(item['sheet'])}!A1",
            formats.link,
            "打开工作表",
        )
        row += 1
    if not written:
        for col in range(5):
            sheet.write_string(row, col, "", formats.cell)
        row += 1

    row += 1
    row = section(row, "四、N / A / K / H 与可判断口径")
    definitions = [
        ("N", "名单内独立主体数；重复名单行共享主体不重复计入。"),
        ("A", "该图据行适用且经确认可查的主体数；不等于名单主体数。"),
        ("K", "该图据行字段实际可作出判断的主体数；查询过产品但字段未返回、未查、不适用或错误，不进入 K。"),
        ("K 未判断", "仅有阳性观察时 K 为空；此时 H 只是至少观察到的下限，H/K 不计算，H/A 与 H/N 也仅为观察下限。"),
        ("H", "命中该取值的成员/记录主体数；H ≤ K ≤ A ≤ N（K 未知时 H ≤ A ≤ N）。"),
        ("H/K", "仅在 K 可判断时计算，是已知样本命中率；K 为空时写「—」。"),
        ("H/A、H/N", "名单覆盖比例；K 未知时只作观察下限，不能写成总体比例或市场渗透率。"),
        ("成员 H / 可判断 K / 适用 A", "「图据成员」三列分别标记；否不是事实上的不存在，未证实表示该字段或该取值尚未被证实。"),
        ("字段有证据 ≠ 可判", "「面板来源」的字段证据条数/字段有证据主体只说明该产品字段在本批有记录；是否对某家企业可判，看对应图据行的 K 与「图据成员」的 K 标记。"),
        ("产品覆盖 ≠ 字段可判", "coverage 的 covered/empty/not_queried 是产品取数状态；产品已查不等于每个字段对每家企业可判。"),
        ("真实零", "公开来源明确返回零且状态为 zero，保留为 0，不等于未披露。"),
        ("—", "分母为 0、K 未判断或该字段对本行不适用；不是零。"),
        ("未披露 / 未查", "字段未返回与未查询分别标注；不以 0 补空。"),
    ]
    for label, value in definitions:
        sheet.write_string(row, 0, label, formats.label)
        sheet.merge_range(row, 1, row, 5, value, formats.value)
        row += 1

    row += 1
    row = section(row, "五、来源与使用边界")
    boundaries = [
        "本工作簿只投影冻结报告中的公开画像字段、证据与覆盖；不含本地 CRM、联系人、金额、备注、凭证或未授权字段。",
        "新版本不读取旧版客群标签、旧「建议范围」或旧的取数专题名称；客群卡只来自本次章节发布的 cohort 定义与成员。",
        "图据数据中的 H/K/A/N 直接来自面板行，不由展示文本重新计数；比例只由本行单元格复算并带缓存值。",
        "「图据成员」一图据行 × 一主体一行，成员、可判断、适用分别标记；长名单不塞进单个单元格。",
        "「专题事实」是冻结快照的企业级事实，不等于实时意向、成交、余额或未来采购计划。",
        "外部公开记录不替代用户自己的交易、利润、存款或关系标签；没有授权结果就不排序优质、预算或成交概率。",
    ]
    if plan.has_business:
        boundaries.extend(plan.business_notes)
        boundaries.extend(
            [
                "「逐企业务」按已取得公开记录识别业务方向与计分特征；空记录、未收录和未披露都不表示企业没有业务。",
                "「业务相似对」只列至少共享 1 个已计分特征的正向配对；单一特征配对也列出，未列出的配对不能读成确证无关。",
                "「业务相似对」的相似度列取冻结值；交集/并集百分比由本行 overlap_count ÷ union_count 复算，两者并列供核对。",
                "「业务相似对」相似度为「—」表示报告未提供分数，不是 0 分；没有正向配对的空表也不表示企业都互不相似。",
                "「业务证据」的「用于相似度」为「未标注」表示报告未提供 included 标记，不是未使用。",
                "相似度只用于本批内部相对比较；证据强度是佐证等级，不是成交概率、信用评分或企业优劣。",
            ]
        )
    for text in boundaries:
        sheet.merge_range(row, 0, row, 5, text, formats.value)
        sheet.set_row(row, max(18, 16 * (len(text) // 48 + 1)))
        row += 1


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #


def write_portfolio_workbook(view: Any, path: Path) -> None:
    """Write the portfolio edition atomically; the historical path is separate."""
    if xlsxwriter is None:
        raise SkillError(
            "生成 Excel 需要 Python 依赖 xlsxwriter；请先安装 requirements 中的 xlsxwriter 后重试。"
        )
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".writing-portfolio-", suffix=".xlsx")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        workbook = xlsxwriter.Workbook(
            str(tmp),
            {
                "strings_to_numbers": False,
                "strings_to_formulas": False,
                "strings_to_urls": False,
                "nan_inf_to_errors": False,
            },
        )
        workbook.set_properties(
            {
                "title": f"{view.title} · 明细工作簿",
                "subject": view.title,
                "author": "HandaaS 存量客户群体画像研究",
                "company": "HandaaS",
                "comments": "Generated from one frozen portfolio report; no sample enterprises.",
            }
        )
        formats = _Formats(workbook)
        plan = _Plan(view)
        note_sheet = workbook.add_worksheet(SHEET_NOTE)
        written: list[dict[str, Any]] = []

        _write_table(
            workbook,
            SHEET_INDEX,
            "章节索引 · 图据入口",
            "每一行是一个已发布图据面板；发现、期间、读法、来源字段和入口同列保留。空章节只显示阅读位置，不生成虚构发现。",
            INDEX_COLUMNS,
            plan.index_rows,
            formats,
            tab_color="#0b5ca8",
            evidence_cells=plan.evidence_cells,
            cohort_cells=plan.cohort_cells,
        )
        written.append(
            {
                "sheet": SHEET_INDEX,
                "content": "章节、图题、发现、来源字段与图据/成员/证据入口",
                "rows": len(plan.index_rows),
                "note": "先按章序阅读；再进入图据数据或成员明细",
            }
        )

        _write_table(
            workbook,
            SHEET_FACTS,
            "图据数据 · 一行一个已确定的面板行值",
            "H/K/A/N 直接取面板行；比例按本行单元格复算并带缓存。K 为空时 H/K 留空，H/A、H/N 只作观察下限。",
            FACT_COLUMNS,
            plan.fact_rows,
            formats,
            tab_color="#0284c7",
            evidence_cells=plan.evidence_cells,
            cohort_cells=plan.cohort_cells,
        )
        written.append(
            {
                "sheet": SHEET_FACTS,
                "content": "章节/面板/图据行的 N/A/K/H、来源字段、期间、读法与入口",
                "rows": len(plan.fact_rows),
                "note": "同一个图据的数字与 HTML/Markdown 同源；不按图型重算",
            }
        )

        _write_table(
            workbook,
            SHEET_CELLS,
            "图据成员 · 图据行 × 主体，成员/可判断/适用分列",
            "一图据行 × 一主体一行。成员 H=是；未进入已证实成员但在未判断范围的写「未证实」，不把未知写成否。K 为空时不得把 H/K 当比例。",
            CELL_COLUMNS,
            plan.cell_rows,
            formats,
            tab_color="#0f766e",
            profile_cells=plan.profile_cells,
        )
        written.append(
            {
                "sheet": SHEET_CELLS,
                "content": "逐图据行、逐主体的成员/可判断/适用标记与来源证据数",
                "rows": len(plan.cell_rows),
                "note": "先筛选面板键/行序，再按主体回链画像与证据",
            }
        )

        _write_table(
            workbook,
            SHEET_SOURCES,
            "面板来源 · 每个面板的精确产品与字段",
            "一行一个面板来源。字段有证据不等于每家企业可判；产品覆盖状态也不等于字段可判。链接指向该产品+字段的首条证据。",
            SOURCE_COLUMNS,
            plan.panel_sources,
            formats,
            tab_color="#7c3aed",
            profile_cells=plan.profile_cells,
            evidence_cells=plan.evidence_cells,
        )
        written.append(
            {
                "sheet": SHEET_SOURCES,
                "content": "面板 → 产品 ID + 精确来源字段 → 证据条数与首条证据",
                "rows": len(plan.panel_sources),
                "note": "用于核对来源，不把字段证据条数写成客户数",
            }
        )

        if plan.profile_rows:
            profile_columns = PROFILE_COLUMNS
            profile_note = (
                "只使用公开画像字段与本次发布的客群成员；不使用旧版分组标签、建议范围或本地 CRM。"
                "关键词保留来源原词与截断状态。"
            )
            materials = plan.core.get("materials_profiles")
            if isinstance(materials, Mapping):
                profile_columns = [*PROFILE_COLUMNS[:2], *MATERIAL_PROFILE_COLUMNS, *PROFILE_COLUMNS[2:]]
                profile_note = (
                    "前三项业务列只列能从现有资料读到的具体材料、经营动作和改性线索。"
                    "空白不代表没有该业务；材料、工序同见不代表在同一产线或实际采购。"
                )
                for record in plan.profile_rows:
                    item = materials.get(record["subject_id"]) or {}
                    for key in ("materials", "operations", "offer_fit"):
                        record[key] = item.get(key)
                    record["materials_evidence"] = item.get("evidence_ids")
            _write_table(
                workbook,
                SHEET_PROFILES,
                "企业画像 · 一企一行",
                profile_note,
                profile_columns,
                plan.profile_rows,
                formats,
                tab_color="#0b5ca8",
                profile_cells=plan.profile_cells,
                evidence_cells=plan.evidence_cells,
            )
            written.append(
                {
                    "sheet": SHEET_PROFILES,
                    "content": "一企一行：材料/环节/来源证据" if materials else "一企一行：行业/规模/地区/关键词/本次客群键/证据",
                    "rows": len(plan.profile_rows),
                    "note": "企业级画像，不替代交易结果或采购角色",
                }
            )

        if plan.has_business:
            business_note = (
                "一企一行，来自 core_analysis.business_similarity.profiles；业务方向、计分特征、其他观察与来源缺口分列。"
                "空记录表示尚未确认收录，不代表企业没有业务。全部邻居见「业务相似对」，可按左/右主体 ID 筛选；"
                "相似对入口优先指向最高分邻居的配对行。"
            )
            if plan.business_notes:
                business_note += " " + "；".join(plan.business_notes) + "。"
            if not plan.business_rows:
                business_note += " 本名单没有可投影的独立主体行。"
            if not plan.business_pair_rows:
                business_note += " 本批无正向配对，相似对入口为空；空列表不代表企业都互不相似。"
            _write_table(
                workbook,
                SHEET_BUSINESS,
                "逐企业务 · 一企一行的业务识别与相似邻居",
                business_note,
                BUSINESS_COLUMNS,
                plan.business_rows,
                formats,
                tab_color="#0e7490",
                profile_cells=plan.profile_cells,
                evidence_cells=plan.evidence_cells,
                footer="业务识别与相似度明细",
            )
            written.append(
                {
                    "sheet": SHEET_BUSINESS,
                    "content": "一企一行：识别状态、业务方向/计分特征/其他观察、来源缺口、最近相似企业与入口",
                    "rows": len(plan.business_rows),
                    "note": (
                        "空记录不等于无业务；相似对入口优先指向最高分邻居的配对行"
                        if plan.business_pair_rows
                        else "空记录不等于无业务；本批无正向配对，相似对入口为空"
                    ),
                }
            )

            evidence_note = (
                "一条语义证据一行；是否用于相似度与证据摘录、来源、日期、证据索引同列。"
                "只列业务证据，不含联系人、金额或非业务私密文本；按主体 ID 筛选可看该企业全部证据行。"
            )
            if not plan.business_evidence_rows:
                evidence_note += " 本批未发布业务语义证据行；空表不是没有业务记录。"
            _write_table(
                workbook,
                SHEET_BUSINESS_EVIDENCE,
                "业务证据 · 一条业务语义证据一行",
                evidence_note,
                BUSINESS_EVIDENCE_COLUMNS,
                plan.business_evidence_rows,
                formats,
                tab_color="#0891b2",
                profile_cells=plan.profile_cells,
                evidence_cells=plan.evidence_cells,
                footer="业务识别与相似度明细",
            )
            written.append(
                {
                    "sheet": SHEET_BUSINESS_EVIDENCE,
                    "content": "企业 × 业务特征 × 是否计分 × 来源 × 证据摘录 × 日期 × 证据索引",
                    "rows": len(plan.business_evidence_rows),
                    "note": (
                        "用于相似度为「否」的证据仍保留，供核对未计分原因"
                        if plan.business_evidence_rows
                        else "本批无业务语义证据行；空表不是没有业务记录"
                    ),
                }
            )

            pair_note = (
                "一行一个至少共享 1 个已计分特征的正向配对；单一特征配对也列出。"
                "相似度取冻结 0–100 原值，单元格保留原精度、显示两位小数；"
                "交集/并集按本行 overlap_count ÷ union_count 复算并缓存。左右企业链接到企业画像，"
                "「左企业务」「右企业务」直达「逐企业务」对应行。"
                "行序按共享特征数降序、再按相似度降序、最后按对 ID 排序。"
            )
            if not plan.business_pair_rows:
                pair_note += " 本批没有正向业务相似对；空表不是「企业都互不相似」。"
            _write_table(
                workbook,
                SHEET_BUSINESS_PAIRS,
                "业务相似对 · 一行一个正向重叠配对",
                pair_note,
                BUSINESS_PAIR_COLUMNS,
                plan.business_pair_rows,
                formats,
                tab_color="#155e75",
                profile_cells=plan.profile_cells,
                footer="业务识别与相似度明细",
            )
            written.append(
                {
                    "sheet": SHEET_BUSINESS_PAIRS,
                    "content": "对 ID、左右企业与主体、相似度、交集/并集、共享与各自特征、证据强度、行业关系",
                    "rows": len(plan.business_pair_rows),
                    "note": (
                        "只列正向重叠；相似度为冻结值，交集/并集来自本行复算"
                        if plan.business_pair_rows
                        else "本批无正向重叠配对；空表不是「企业都互不相似」"
                    ),
                }
            )

        if plan.risk_dual_rows:
            rd_meta = plan.core.get("risk_dual_track") if isinstance(plan.core.get("risk_dual_track"), Mapping) else {}
            rd_cut = plain_text(rd_meta.get("cutoff_date"))
            rd_eval = count_value(rd_meta.get("evaluated_subjects")) or 0
            rd_note = (
                f"一企一行，按时间切分点 {rd_cut} 严格拆分「当前存续/近12个月新增」与「12个月前/已移出历史记录」；"
                f"有效核查 {rd_eval} 家，未核查主体不计入清洁分母。按风险紧迫度排序（优先介入 → 一般观察 → 仅存历史 → 全周期清洁）。"
            )
            _write_table(
                workbook,
                SHEET_RISK_DUAL,
                "风险时效分层 · 逐企当前存续 vs 历史已结双轨台账",
                rd_note,
                RISK_DUAL_COLUMNS,
                plan.risk_dual_rows,
                formats,
                tab_color="#b91c1c",
                profile_cells=plan.profile_cells,
                evidence_cells=plan.evidence_cells,
                footer="存量客群风险时效分层",
            )
            written.append(
                {
                    "sheet": SHEET_RISK_DUAL,
                    "content": "一企一行：四层风险时效分层、当前存续/近12月新增明细、历史已结明细与处置建议",
                    "rows": len(plan.risk_dual_rows),
                    "note": "隔离当前恶化回款预警与历史已结记录；未核查不按清洁计",
                }
            )

        if plan.cohort_rows:
            _write_table(
                workbook,
                SHEET_COHORTS,
                "客群定义 · 本次发布的可解释客群卡",
                "只使用本次章节发布的 cohort 定义、成员、差异、反例与覆盖说明；不把取数专题或旧优质标签当作客群。",
                COHORT_COLUMNS,
                plan.cohort_rows,
                formats,
                tab_color="#0f766e",
                evidence_cells=plan.evidence_cells,
                cohort_cells=plan.cohort_cells,
            )
            written.append(
                {
                    "sheet": SHEET_COHORTS,
                    "content": "客群定义、规则、成员数、重叠数、差异、反例与代表企业",
                    "rows": len(plan.cohort_rows),
                    "note": "成员入口链接到按群展开的成员行",
                }
            )

        if plan.member_rows:
            _write_table(
                workbook,
                SHEET_COHORT_MEMBERS,
                "客群归属 · 一客群 × 一主体",
                "成员来自实际 cohort 定义；同主体可属多群。该表同时用于核对群间重叠，不把成员数写成独立客户数。",
                MEMBER_COLUMNS,
                plan.member_rows,
                formats,
                tab_color="#0f766e",
                profile_cells=plan.profile_cells,
                evidence_cells=plan.evidence_cells,
                cohort_cells=plan.cohort_cells,
            )
            written.append(
                {
                    "sheet": SHEET_COHORT_MEMBERS,
                    "content": "客群键 × 主体，含同主体其他客群与代表标记",
                    "rows": len(plan.member_rows),
                    "note": "一企可属多群；按主体或客群键筛选",
                }
            )

        if plan.overlap_rows:
            _write_table(
                workbook,
                SHEET_OVERLAP,
                "客群重叠 · 实际成员交集与并集",
                "按实际成员 ID 计算两两交集；交集为 0 是真实无共同成员。重叠成员入口先打开「客群归属」，再按两个客群键筛选。",
                OVERLAP_COLUMNS,
                plan.overlap_rows,
                formats,
                tab_color="#0f766e",
                cohort_cells=plan.cohort_cells,
            )
            written.append(
                {
                    "sheet": SHEET_OVERLAP,
                    "content": "客群两两的成员交集、专属成员与并集",
                    "rows": len(plan.overlap_rows),
                    "note": "交集不是独立客户数；按成员 ID 计算",
                }
            )

        if view.mappings:
            _write_data_sheet(
                workbook,
                SHEET_MAPPING,
                "原名单映射 · 每行名单只有一个去向",
                "来源：本地名单 + 公开主体身份/候选快照。企业名与信用代码保留名单原文；N 只按独立主体计，重复行不重复计数。",
                MAPPING_COLUMNS,
                view.mappings,
                formats,
                tab_color="#b45309",
                evidence_cells=plan.evidence_cells,
                profile_cells=plan.profile_cells,
            )
            written.append(
                {
                    "sheet": SHEET_MAPPING,
                    "content": "每行原名单的去向、主体、是否计入 N 与原因",
                    "rows": len(view.mappings),
                    "note": "原始名单与主体去重对账",
                }
            )

        if plan.topic_rows:
            _write_table(
                workbook,
                SHEET_TOPICS,
                "专题事实 · 冻结快照的企业级事实",
                "只列企业级事实行；不展示旧客群键、旧建议范围或推断标签。每行保留产品 ID、精确来源字段与证据入口。",
                TOPIC_COLUMNS,
                plan.topic_rows,
                formats,
                tab_color="#7c3aed",
                profile_cells=plan.profile_cells,
                evidence_cells=plan.evidence_cells,
            )
            written.append(
                {
                    "sheet": SHEET_TOPICS,
                    "content": "专题 × 企业 × 产品 × 指标 × 精确来源字段 × 证据",
                    "rows": len(plan.topic_rows),
                    "note": "描述已取得快照，不写实时意向",
                }
            )

        if view.evidence:
            extra = _extra_columns(view.evidence, _RESERVED_EVIDENCE_KEYS)
            _write_extra_sheet(
                workbook,
                SHEET_EVIDENCE,
                "证据索引 · 每条结论可回到来源字段",
                "来源：冻结快照证据视图。状态区分已观测、真实零、未披露、未查询、不适用、截断与错误；原始值原样保留。",
                [*EVIDENCE_BASE_COLUMNS, *extra],
                view.evidence,
                formats,
                tab_color="#334155",
                profile_cells=plan.profile_cells,
            )
            written.append(
                {
                    "sheet": SHEET_EVIDENCE,
                    "content": "证据 ID、主体、产品、精确字段、原始值与状态",
                    "rows": len(view.evidence),
                    "note": "结论回链来源；未返回不等于企业没有该事实",
                }
            )

        caliber_pairs = view.caliber_pairs()
        tail_row: int | None = None
        if view.coverage or caliber_pairs:
            if view.coverage:
                extra = _extra_columns(view.coverage, _RESERVED_COVERAGE_KEYS)
                columns = [*COVERAGE_BASE_COLUMNS, *extra]
                _write_extra_sheet(
                    workbook,
                    SHEET_COVERAGE,
                    "口径与覆盖 · 未查、不适用、错误不进有效分母",
                    "来源：冻结快照的覆盖视图 + 报告口径。coverage 的 state 与 denominator_eligible 必须同时看；产品覆盖不等于字段可判。",
                    columns,
                    view.coverage,
                    formats,
                    tab_color="#475569",
                    profile_cells=plan.profile_cells,
                )
                sheet = workbook.get_worksheet_by_name(SHEET_COVERAGE)
                row = FIRST_DATA_ROW + len(view.coverage) + 2
                sheet.merge_range(row, 0, row, min(8, max(0, len(columns) - 1)), "报告口径说明", formats.section)
                row += 1
                for label, value in caliber_pairs:
                    sheet.write_string(row, 0, label, formats.label)
                    sheet.merge_range(row, 1, row, min(8, max(1, len(columns) - 1)), _clean(value), formats.value)
                    row += 1
                tail_row = row
            else:
                columns = [
                    {"key": "label", "label": "口径项", "kind": "text", "width": 26},
                    {"key": "value", "label": "内容", "kind": "text", "width": 80},
                ]
                sheet = workbook.add_worksheet(SHEET_COVERAGE)
                sheet.set_tab_color("#475569")
                header_row = _setup_sheet(
                    sheet,
                    "口径与覆盖 · 报告声明",
                    "报告未返回逐主体覆盖记录，下面列出已声明的口径。",
                    2,
                    formats,
                )
                _write_header(sheet, header_row, columns, formats)
                for index, (label, value) in enumerate(caliber_pairs):
                    _write_text(sheet, header_row + 1 + index, 0, label, formats)
                    _write_text(sheet, header_row + 1 + index, 1, value, formats)
                _finish_table(sheet, header_row, columns, len(caliber_pairs), autofilter=False)
                tail_row = header_row + 1 + len(caliber_pairs)

            sheet = workbook.get_worksheet_by_name(SHEET_COVERAGE)
            row = (tail_row if tail_row is not None else FIRST_DATA_ROW) + 2
            sheet.merge_range(row, 0, row, 5, "图据读法与限制（与章节索引一致）", formats.section)
            row += 1
            for entry in plan.panel_rows:
                text = " · ".join(
                    part
                    for part in (
                        entry["chapter_title"],
                        entry["panel_title"],
                        f"读法：{entry['limit']}" if entry["limit"] else "",
                        f"解释：{entry['interpretation']}" if entry["interpretation"] else "",
                    )
                    if part
                )
                if text:
                    sheet.merge_range(row, 0, row, 5, _clean(text), formats.value)
                    row += 1
            written.append(
                {
                    "sheet": SHEET_COVERAGE,
                    "content": "逐主体 coverage 状态、报告口径与图据读法",
                    "rows": len(view.coverage) if view.coverage else None,
                    "note": "未查/不适用/错误不进分母；字段可判另看 K",
                }
            )

        _write_summary_sheet(note_sheet, view, plan, formats, written)
        workbook.close()
        if not tmp.exists() or tmp.stat().st_size == 0:
            raise SkillError("Excel 生成失败：工作簿为空。")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)

