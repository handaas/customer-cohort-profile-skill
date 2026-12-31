"""Working Excel workbook for the frozen cohort report.

Rules enforced here:
* untrusted values are written only with ``write_string`` (never ``write``),
  so a leading ``=``, ``+``, ``-`` or ``@`` cannot become a formula;
* every original roster row keeps one visible row, and every confirmed
  enterprise keeps one profile row;
* ratios are optional formulas over the N/A/K/H cells with cached numeric
  results, and a zero denominator is written as ``—`` instead of a fake rate;
* no local/CRM/token field is ever projected into the workbook.
"""
from __future__ import annotations

import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

try:  # Optional dependency, reported with an actionable message when missing.
    import xlsxwriter
    from xlsxwriter.utility import quote_sheetname, xl_rowcol_to_cell
except ImportError:  # pragma: no cover - exercised only on incomplete installs
    xlsxwriter = None
    quote_sheetname = None
    xl_rowcol_to_cell = None

from common import SkillError
from report_model import (
    scrub_public_copy,
    BASE_PORTRAIT_TITLES,
    MISSING,
    NA,
    PORTRAIT_PANEL_SECTIONS,
    UNKNOWN,
    ReportView,
    as_list,
    base_portrait_dimension_allowed,
    baseline_dimension_label,
    compact_json,
    count_text,
    cross_dimension_key,
    count_value,
    comparison_rate,
    dimension_label,
    evidence_status_label,
    flatten_items,
    has_value,
    mode_label,
    key_label,
    number,
    period_text,
    plain_text,
    private_key,
    ratio_number,
    scrub_public_copy,
    topic_label,
    unique_texts,
    value_text,
)

SHEET_NOTE = "说明"
SHEET_BRIEF = "客户三问"
SHEET_HIGHLIGHTS = "画像要点"
SHEET_MAPPING = "原名单映射"
SHEET_CANDIDATES = "候选核实"
SHEET_PROFILES = "企业画像"
SHEET_COHORTS = "客群定义"
SHEET_MEMBERS = "客群成员"
SHEET_COMPARISONS = "分布与交叉"
SHEET_BASE_COMPARISONS = "基础分布与交叉"
SHEET_PORTRAIT_PANELS = "画像图据"
SHEET_OFFER_EVIDENCE = "业务对照明细"
SHEET_TOPICS = "专题证据"
SHEET_EVIDENCE = "证据索引"
SHEET_COVERAGE = "口径与覆盖"
SHEET_MODELS = "模型验证"
SHEET_MODEL_GROUPS = "模型分群"
SHEET_RECOMMENDATIONS = "建议范围"
SHEET_DISCOVERY = "补充发现"

MAX_CELL = 32_000
ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

BASIC_WORKBOOK_TITLE = "我的客户基础画像"
BASIC_WORKBOOK_LABEL = "客户三问明细与来源"
BASIC_FOOTER = "客户三问明细与来源"
OVERVIEW_FOOTER = "客户画像明细与来源"


# --------------------------------------------------------------------------- #
# Strings and cell writers
# --------------------------------------------------------------------------- #


def _clean(value: Any) -> str:
    text = value_text(value, unknown="") if not isinstance(value, str) else value.strip()
    text = scrub_public_copy(ILLEGAL_XML.sub("", text))
    if len(text) > MAX_CELL:
        text = text[: MAX_CELL - 20] + " …（长文本已截断）"
    return text


def _joined(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return "、".join(_clean(v) for v in value if has_value(v))
    return _clean(value)


def _note(value: Any) -> str:
    return _clean(value)


def _decimal(value: Any) -> float | int | None:
    parsed = number(value)
    if parsed is None:
        return None
    if isinstance(parsed, float) and not math.isfinite(parsed):
        return None
    return parsed


class _Formats:
    def __init__(self, workbook: Any):
        self.workbook = workbook
        self.title = workbook.add_format(
            {
                "bold": True,
                "font_size": 18,
                "font_color": "#ffffff",
                "bg_color": "#102a43",
                "align": "left",
                "valign": "vcenter",
                "border": 0,
            }
        )
        self.subtitle = workbook.add_format(
            {
                "font_size": 10,
                "font_color": "#475569",
                "bg_color": "#eef4fa",
                "align": "left",
                "valign": "vcenter",
                "text_wrap": True,
                "border": 1,
                "border_color": "#d8e2ec",
            }
        )
        self.section = workbook.add_format(
            {
                "bold": True,
                "font_size": 11,
                "font_color": "#ffffff",
                "bg_color": "#0f766e",
                "align": "left",
                "valign": "vcenter",
                "border": 0,
            }
        )
        self.label = workbook.add_format(
            {
                "bold": True,
                "font_size": 10,
                "font_color": "#102a43",
                "bg_color": "#f1f5f9",
                "border": 1,
                "border_color": "#d8e2ec",
                "valign": "top",
                "text_wrap": True,
            }
        )
        self.value = workbook.add_format(
            {
                "font_size": 10,
                "font_color": "#26364a",
                "border": 1,
                "border_color": "#e2e8f0",
                "valign": "top",
                "text_wrap": True,
            }
        )
        self.header = workbook.add_format(
            {
                "bold": True,
                "font_size": 10,
                "font_color": "#ffffff",
                "bg_color": "#173f5f",
                "align": "center",
                "valign": "vcenter",
                "text_wrap": True,
                "border": 1,
                "border_color": "#173f5f",
            }
        )
        self.cell = workbook.add_format(
            {
                "font_size": 10,
                "font_color": "#26364a",
                "border": 1,
                "border_color": "#dfe7ef",
                "valign": "top",
                "text_wrap": True,
            }
        )
        self.cell_left = workbook.add_format(
            {
                "font_size": 10,
                "font_color": "#26364a",
                "border": 1,
                "border_color": "#dfe7ef",
                "valign": "top",
                "align": "left",
                "text_wrap": True,
            }
        )
        self.number = workbook.add_format(
            {
                "font_size": 10,
                "font_color": "#26364a",
                "border": 1,
                "border_color": "#dfe7ef",
                "num_format": "#,##0",
                "align": "right",
                "valign": "top",
            }
        )
        self.decimal = workbook.add_format(
            {
                "font_size": 10,
                "font_color": "#26364a",
                "border": 1,
                "border_color": "#dfe7ef",
                "num_format": "#,##0.00",
                "align": "right",
                "valign": "top",
            }
        )
        self.percent = workbook.add_format(
            {
                "font_size": 10,
                "font_color": "#0b3768",
                "border": 1,
                "border_color": "#dfe7ef",
                "num_format": "0.0%",
                "align": "center",
                "valign": "top",
            }
        )
        self.unknown = workbook.add_format(
            {
                "font_size": 10,
                "font_color": "#7c8796",
                "italic": True,
                "bg_color": "#f7f9fb",
                "border": 1,
                "border_color": "#dfe7ef",
                "valign": "top",
                "text_wrap": True,
            }
        )
        self.warning = workbook.add_format(
            {
                "font_size": 10,
                "font_color": "#9a3412",
                "bg_color": "#fff7ed",
                "border": 1,
                "border_color": "#fed7aa",
                "valign": "top",
                "text_wrap": True,
            }
        )
        self.error = workbook.add_format(
            {
                "font_size": 10,
                "font_color": "#991b1b",
                "bg_color": "#fef2f2",
                "border": 1,
                "border_color": "#fecaca",
                "valign": "top",
                "text_wrap": True,
            }
        )
        self.link = workbook.add_format(
            {
                "font_size": 10,
                "font_color": "#0b5ca8",
                "underline": 1,
                "border": 1,
                "border_color": "#dfe7ef",
                "valign": "top",
                "text_wrap": True,
            }
        )
        self.small = workbook.add_format(
            {
                "font_size": 9,
                "font_color": "#64748b",
                "italic": True,
                "text_wrap": True,
                "valign": "top",
            }
        )
        self.metric_label = workbook.add_format(
            {
                "font_size": 9,
                "font_color": "#64748b",
                "bg_color": "#f8fafc",
                "border": 1,
                "border_color": "#e2e8f0",
                "valign": "vcenter",
            }
        )
        self.metric_value = workbook.add_format(
            {
                "bold": True,
                "font_size": 16,
                "font_color": "#0b3768",
                "bg_color": "#ffffff",
                "border": 1,
                "border_color": "#e2e8f0",
                "align": "center",
                "valign": "vcenter",
            }
        )
        self.metric_value_text = workbook.add_format(
            {
                "bold": True,
                "font_size": 14,
                "font_color": "#0b3768",
                "bg_color": "#ffffff",
                "border": 1,
                "border_color": "#e2e8f0",
                "align": "center",
                "valign": "vcenter",
                "text_wrap": True,
            }
        )

    def for_text(self, text: str) -> Any:
        if text in {UNKNOWN, MISSING, NA}:
            return self.unknown
        if "错误" in text or "未匹配" in text:
            return self.error
        if "截断" in text or "部分覆盖" in text:
            return self.warning
        return self.cell


def _write_text(sheet: Any, row: int, col: int, value: Any, formats: _Formats, *, fmt: Any = None) -> None:
    text = scrub_public_copy(_clean(value))
    if not text:
        target = fmt or formats.unknown
        sheet.write_string(row, col, UNKNOWN, target)
        return
    target = fmt or formats.for_text(text)
    # write_string is the injection barrier: no leading =/+/-/@ is interpreted.
    sheet.write_string(row, col, text, target)


def _write_note(sheet: Any, row: int, col: int, value: Any, formats: _Formats) -> None:
    sheet.write_string(row, col, _note(value), formats.small)


def _write_count(sheet: Any, row: int, col: int, value: Any, formats: _Formats) -> None:
    parsed = count_value(value)
    if parsed is None:
        _write_text(sheet, row, col, UNKNOWN, formats, fmt=formats.unknown)
    else:
        sheet.write_number(row, col, parsed, formats.number)


def _write_decimal(sheet: Any, row: int, col: int, value: Any, formats: _Formats) -> None:
    parsed = _decimal(value)
    if parsed is None:
        _write_text(sheet, row, col, UNKNOWN, formats, fmt=formats.unknown)
    else:
        sheet.write_number(row, col, parsed, formats.decimal)


def _write_ratio_formula(
    sheet: Any,
    row: int,
    col: int,
    numerator_col: int,
    denominator_col: int,
    numerator: Any,
    denominator: Any,
    formats: _Formats,
) -> None:
    top, bottom = number(numerator), number(denominator)
    if top is None or bottom is None:
        _write_text(sheet, row, col, UNKNOWN, formats, fmt=formats.unknown)
        return
    if bottom <= 0:
        _write_text(sheet, row, col, MISSING, formats, fmt=formats.unknown)
        return
    num_cell = xl_rowcol_to_cell(row, numerator_col)
    den_cell = xl_rowcol_to_cell(row, denominator_col)
    cached = top / bottom
    # Cached numeric makes ratios visible without recalculation; Excel keeps
    # the formula so every percentage is reproducible from its own row.
    sheet.write_formula(
        row,
        col,
        f"=IFERROR({num_cell}/{den_cell},\"\")",
        formats.percent,
        cached,
    )


# --------------------------------------------------------------------------- #
# Sheet scaffolding
# --------------------------------------------------------------------------- #


def _setup_sheet(
    sheet: Any,
    title: str,
    note: str,
    width: int,
    formats: _Formats,
    *,
    footer: str | None = None,
) -> int:
    sheet.hide_gridlines(2)
    sheet.set_zoom(90)
    sheet.set_landscape()
    sheet.set_paper(9)  # A4
    sheet.set_margins(0.35, 0.35, 0.5, 0.5)
    sheet.fit_to_pages(1, 0)
    sheet.set_header("&L" + _clean(title)[:80])
    footer_text = _clean(footer) if footer else "客户画像明细与分群依据"
    sheet.set_footer(f"&L{footer_text}&C第 &P 页 / 共 &N 页&R数据以冻结报告为准")
    sheet.set_row(0, 30)
    sheet.merge_range(0, 0, 0, max(0, width - 1), _clean(title), formats.title)
    sheet.set_row(1, 34)
    sheet.merge_range(1, 0, 1, max(0, width - 1), _clean(note), formats.subtitle)
    return 3


def _write_header(sheet: Any, row: int, columns: Sequence[dict[str, Any]], formats: _Formats) -> None:
    sheet.set_row(row, 30)
    for col, item in enumerate(columns):
        sheet.write_string(row, col, item["label"], formats.header)


def _set_widths(sheet: Any, columns: Sequence[dict[str, Any]], rows: Sequence[Mapping[str, Any]]) -> None:
    for col, item in enumerate(columns):
        hint = item.get("width")
        if hint:
            sheet.set_column(col, col, hint, None, {"hidden": False})
            continue
        max_len = 8
        for row in rows[:80]:
            value = _cell_text(item, row)
            if not value:
                continue
            visual = sum(2 if ord(ch) > 127 else 1 for ch in value[:80])
            max_len = max(max_len, visual)
        width = min(44, max(10, max_len * 1.1 + 2))
        sheet.set_column(col, col, width)


def _cell_text(item: Mapping[str, Any], row: Mapping[str, Any]) -> str:
    kind = item.get("kind")
    if kind == "evidence":
        return "、".join(unique_texts(row.get("evidence_ids")))
    if kind in {"subject", "subject_id"}:
        if kind == "subject_id":
            return plain_text(row.get("subject_id"))
        return plain_text(row.get("enterprise_name") or row.get("subject_id"))
    if kind == "list":
        return "、".join(unique_texts(row.get(item["key"])))
    if kind == "ratio":
        return "比例"
    if kind == "value":
        return plain_text(row.get("value"))
    value = row.get(item["key"])
    if isinstance(value, (list, tuple)):
        return "、".join(plain_text(v) for v in value if has_value(v))
    return plain_text(value)


def _finish_table(
    sheet: Any,
    first_row: int,
    columns: Sequence[dict[str, Any]],
    row_count: int,
    *,
    autofilter: bool = True,
) -> None:
    last_col = max(0, len(columns) - 1)
    last_row = first_row + row_count
    if autofilter and row_count:
        sheet.autofilter(first_row, 0, last_row, last_col)
    sheet.freeze_panes(first_row + 1, 1)
    sheet.set_print_scale(78)
    sheet.repeat_rows(0, first_row)


def _write_data_sheet(
    workbook: Any,
    name: str,
    title: str,
    note: str,
    columns: Sequence[dict[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    formats: _Formats,
    *,
    tab_color: str = "#173f5f",
    evidence_cells: Mapping[str, tuple[str, int, int]] | None = None,
    profile_cells: Mapping[str, tuple[str, int, int]] | None = None,
    footer: str | None = None,
) -> None:
    sheet = workbook.add_worksheet(name)
    sheet.set_tab_color(tab_color)
    width = max(1, len(columns))
    header_row = _setup_sheet(sheet, title, note, width, formats, footer=footer)
    _write_header(sheet, header_row, columns, formats)
    if columns:
        _set_widths(sheet, columns, rows)

    column_by_key = {item.get("key"): index for index, item in enumerate(columns)}
    for index, record in enumerate(rows):
        excel_row = header_row + 1 + index
        for col, item in enumerate(columns):
            kind = item.get("kind", "text")
            key = item.get("key", "")
            if kind == "evidence":
                ids = unique_texts(record.get("evidence_ids"))
                if not ids:
                    _write_text(sheet, excel_row, col, "", formats)
                elif evidence_cells and ids[0] in evidence_cells:
                    target_sheet, target_row, target_col = evidence_cells[ids[0]]
                    label = ids[0] if len(ids) == 1 else f"{ids[0]} 等 {len(ids)} 条"
                    sheet.write_url(
                        excel_row,
                        col,
                        f"internal:{quote_sheetname(target_sheet)}!{xl_rowcol_to_cell(target_row, target_col)}",
                        formats.link,
                        _clean(label),
                    )
                else:
                    _write_text(sheet, excel_row, col, "、".join(ids), formats)
                continue
            if kind in {"subject", "subject_id"}:
                subject_id = plain_text(record.get("subject_id"))
                label = subject_id if kind == "subject_id" else (plain_text(record.get("enterprise_name")) or subject_id)
                if subject_id and profile_cells and subject_id in profile_cells:
                    target_sheet, target_row, target_col = profile_cells[subject_id]
                    sheet.write_url(
                        excel_row,
                        col,
                        f"internal:{quote_sheetname(target_sheet)}!{xl_rowcol_to_cell(target_row, target_col)}",
                        formats.link,
                        _clean(label or subject_id),
                    )
                else:
                    _write_text(sheet, excel_row, col, label, formats)
                continue
            if kind == "ratio":
                numerator_key = item["numerator"]
                denominator_key = item["denominator"]
                if comparison_rate(record, numerator_key, denominator_key) == MISSING:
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
            value = record.get(key)
            if kind == "count":
                _write_count(sheet, excel_row, col, value, formats)
            elif kind == "value":
                raw_value = record.get("_value_raw")
                parsed = number(raw_value) if not isinstance(raw_value, bool) else None
                if parsed is None:
                    _write_text(sheet, excel_row, col, value, formats)
                elif isinstance(parsed, float):
                    sheet.write_number(excel_row, col, parsed, formats.decimal)
                else:
                    sheet.write_number(excel_row, col, parsed, formats.number)
            elif kind == "number":
                _write_decimal(sheet, excel_row, col, value, formats)
            elif kind == "list":
                _write_text(sheet, excel_row, col, _joined(value), formats)
            else:
                _write_text(sheet, excel_row, col, value, formats)

    _finish_table(sheet, header_row, columns, len(rows))


# --------------------------------------------------------------------------- #
# Column definitions
# --------------------------------------------------------------------------- #

MAPPING_COLUMNS = [
    {"key": "row_id", "label": "名单行 ID", "kind": "text", "width": 14},
    {"key": "source_row_number", "label": "原表行号", "kind": "count", "width": 10},
    {"key": "enterprise_name", "label": "名单企业名称（原文）", "kind": "text", "width": 28},
    {"key": "social_credit_code", "label": "信用代码（原文）", "kind": "text", "width": 22},
    {"key": "outcome", "label": "去向", "kind": "text", "width": 18},
    {"key": "subject_id", "label": "已匹配主体", "kind": "subject_id", "width": 22},
    {"key": "counted_in_N", "label": "计入 N", "kind": "text", "width": 9},
    {"key": "duplicate", "label": "重复关系", "kind": "text", "width": 20},
    {"key": "match_basis", "label": "匹配/核实依据", "kind": "text", "width": 26},
    {"key": "reason", "label": "说明 / 未解决原因", "kind": "text", "width": 38},
    {"key": "candidate_ids", "label": "候选记录", "kind": "list", "width": 22},
    {"key": "evidence_ids", "label": "证据", "kind": "evidence", "width": 24},
]

CANDIDATE_COLUMNS = [
    {"key": "candidate_id", "label": "候选 ID", "kind": "text", "width": 22},
    {"key": "candidate_name", "label": "候选企业名称", "kind": "text", "width": 30},
    {"key": "row_id", "label": "对应名单行", "kind": "text", "width": 14},
    {"key": "credit_code", "label": "信用代码", "kind": "text", "width": 22},
    {"key": "status", "label": "状态", "kind": "text", "width": 18},
    {"key": "match_basis", "label": "匹配依据", "kind": "text", "width": 24},
    {"key": "reason", "label": "说明", "kind": "text", "width": 34},
    {"key": "evidence_ids", "label": "证据", "kind": "evidence", "width": 24},
]

PROFILE_COLUMNS = [
    {"key": "subject_id", "label": "主体 ID", "kind": "text", "width": 22},
    {"key": "enterprise_name", "label": "企业名称", "kind": "text", "width": 30},
    {"key": "social_credit_code", "label": "统一社会信用代码", "kind": "text", "width": 22},
    {"key": "industry", "label": "国标行业", "kind": "text", "width": 30},
    {"key": "size", "label": "规模", "kind": "text", "width": 10},
    {"key": "province", "label": "注册省份", "kind": "text", "width": 12},
    {"key": "city", "label": "注册城市", "kind": "text", "width": 12},
    {"key": "district", "label": "注册区县", "kind": "text", "width": 12},
    {"key": "keywords", "label": "业务关键词", "kind": "list", "width": 32},
    {"key": "user_groups", "label": "用户分组（已授权）", "kind": "list", "width": 20},
    {"key": "rule_groups", "label": "规则分群", "kind": "list", "width": 20},
    {"key": "group_id", "label": "首选分组 ID", "kind": "text", "width": 18},
    {"key": "source_row_ids", "label": "来源名单行", "kind": "list", "width": 22},
    {"key": "resolution_status", "label": "确权状态", "kind": "text", "width": 16},
    {"key": "found_time", "label": "成立时间", "kind": "text", "width": 12},
    {"key": "enterprise_type", "label": "企业类型", "kind": "text", "width": 18},
    {"key": "oper_status", "label": "经营状态", "kind": "text", "width": 12},
    {"key": "as_of", "label": "资料时点", "kind": "text", "width": 14},
    {"key": "evidence_count", "label": "证据数", "kind": "count", "width": 8},
    {"key": "evidence_ids", "label": "证据", "kind": "evidence", "width": 24},
]

# The baseline workbook keeps normalized profile facts only. User/rule
# groupings are not baseline answers, and the source headcount range is kept
# next to (never folded into) the canonical four-tier size.
PROFILE_BASIC_COLUMNS: list[dict[str, Any]] = []
for _profile_column in PROFILE_COLUMNS:
    if _profile_column["key"] in {"user_groups", "rule_groups", "group_id"}:
        continue
    if _profile_column["key"] == "industry":
        PROFILE_BASIC_COLUMNS.append({**_profile_column, "label": "国标行业（注册）", "width": 32})
        continue
    if _profile_column["key"] == "size":
        PROFILE_BASIC_COLUMNS.append({**_profile_column, "label": "规模档位（大中小微）", "width": 16})
        PROFILE_BASIC_COLUMNS.append(
            {"key": "headcount_band", "label": "人员数量（来源区间）", "kind": "text", "width": 20}
        )
        continue
    if _profile_column["key"] == "enterprise_type":
        PROFILE_BASIC_COLUMNS.append({**_profile_column, "label": "登记类型（明细）", "width": 20})
        continue
    if _profile_column["key"] == "oper_status":
        PROFILE_BASIC_COLUMNS.append(
            {"key": "legal_form", "label": "登记组织形式", "kind": "text", "width": 22}
        )
        PROFILE_BASIC_COLUMNS.append(_profile_column)
        continue
    PROFILE_BASIC_COLUMNS.append(_profile_column)
del _profile_column

COHORT_COLUMNS = [
    {"key": "cohort_key", "label": "客群键", "kind": "text", "width": 20},
    {"key": "title", "label": "客群名称", "kind": "text", "width": 24},
    {"key": "source", "label": "来源", "kind": "text", "width": 12},
    {"key": "N", "label": "N（主体数）", "kind": "count", "width": 10},
    {"key": "subject_count", "label": "成员数", "kind": "count", "width": 10},
    {"key": "description", "label": "群画像", "kind": "text", "width": 44},
    {"key": "rule", "label": "规则/定义", "kind": "text", "width": 34},
    {"key": "differences", "label": "与其他群的差异", "kind": "list", "width": 40},
    {"key": "counterexamples", "label": "反例/不符合", "kind": "list", "width": 36},
    {"key": "questions", "label": "下一次访谈问题", "kind": "list", "width": 40},
    {"key": "representative_names", "label": "代表企业", "kind": "list", "width": 24},
    {"key": "coverage_note", "label": "覆盖说明", "kind": "text", "width": 30},
    {"key": "subject_ids", "label": "成员主体 ID", "kind": "list", "width": 44},
    {"key": "evidence_ids", "label": "证据", "kind": "evidence", "width": 24},
]

MEMBER_COLUMNS = [
    {"key": "cohort_key", "label": "客群键", "kind": "text", "width": 20},
    {"key": "subject_id", "label": "主体 ID", "kind": "text", "width": 22},
    {"key": "enterprise_name", "label": "企业", "kind": "subject", "width": 30},
    {"key": "source", "label": "分群来源", "kind": "text", "width": 14},
    {"key": "cohort_source_label", "label": "来源标签", "kind": "text", "width": 22},
    {"key": "evidence_ids", "label": "证据", "kind": "evidence", "width": 24},
]

COMPARISON_COLUMNS = [
    {"key": "analysis_type", "label": "分析类型", "kind": "text", "width": 10},
    {"key": "cohort_key", "label": "客群", "kind": "text", "width": 18},
    {"key": "dimension", "label": "维度", "kind": "text", "width": 14},
    {"key": "value", "label": "取值", "kind": "text", "width": 26},
    {"key": "N", "label": "N", "kind": "count", "width": 8},
    {"key": "A", "label": "A", "kind": "count", "width": 8},
    {"key": "K", "label": "K", "kind": "count", "width": 8},
    {"key": "H", "label": "H", "kind": "count", "width": 8},
    {"key": "ratio_ka", "label": "覆盖 K/A", "kind": "ratio", "numerator": "K", "denominator": "A", "width": 11},
    {"key": "ratio_hk", "label": "已知命中 H/K", "kind": "ratio", "numerator": "H", "denominator": "K", "width": 13},
    {"key": "ratio_hn", "label": "全体已证实 H/N", "kind": "ratio", "numerator": "H", "denominator": "N", "width": 14},
    {"key": "unknown_count", "label": "未知/未披露", "kind": "count", "width": 12},
    {"key": "period", "label": "期间", "kind": "text", "width": 22},
    {"key": "source_fields", "label": "来源字段", "kind": "list", "width": 30},
    {"key": "note", "label": "说明", "kind": "text", "width": 32},
]

BASIC_COMPARISON_COLUMNS = [
    {**column, "label": label}
    if (label := {
        "analysis_type": "计数类型",
        "dimension": "维度",
        "value": "取值 / 组合",
        "N": "N（主体，家）",
        "A": "A（适用，家）",
        "K": "K（可判断，家）",
        "H": "H（客户数，家）",
        "unknown_count": "未知（家）",
    }.get(column["key"])) else column
    for column in COMPARISON_COLUMNS
    if column["key"] not in {"cohort_key", "ratio_hn"}
]

TOPIC_COLUMNS = [
    {"key": "row_kind_label", "label": "行类型", "kind": "text", "width": 10},
    {"key": "cohort_key", "label": "客群", "kind": "text", "width": 18},
    {"key": "topic", "label": "专题", "kind": "text", "width": 14},
    {"key": "subject_id", "label": "主体 ID", "kind": "text", "width": 22},
    {"key": "enterprise_name", "label": "企业", "kind": "subject", "width": 30},
    {"key": "product_name", "label": "数据产品", "kind": "text", "width": 22},
    {"key": "metric", "label": "指标", "kind": "text", "width": 24},
    {"key": "value", "label": "值", "kind": "value", "width": 14},
    {"key": "unit", "label": "单位", "kind": "text", "width": 10},
    {"key": "period", "label": "期间", "kind": "text", "width": 20},
    {"key": "N", "label": "N", "kind": "count", "width": 8},
    {"key": "A", "label": "A", "kind": "count", "width": 8},
    {"key": "K", "label": "K", "kind": "count", "width": 8},
    {"key": "H", "label": "H", "kind": "count", "width": 8},
    {"key": "ratio_ka", "label": "覆盖 K/A", "kind": "ratio", "numerator": "K", "denominator": "A", "width": 11},
    {"key": "ratio_hk", "label": "已知命中 H/K", "kind": "ratio", "numerator": "H", "denominator": "K", "width": 13},
    {"key": "ratio_hn", "label": "全体已证实 H/N", "kind": "ratio", "numerator": "H", "denominator": "N", "width": 14},
    {"key": "denominator", "label": "指标分母说明", "kind": "text", "width": 24},
    {"key": "source_field", "label": "来源字段", "kind": "text", "width": 28},
    {"key": "evidence_ids", "label": "证据", "kind": "evidence", "width": 24},
    {"key": "note", "label": "说明", "kind": "text", "width": 30},
]

EVIDENCE_BASE_COLUMNS = [
    {"key": "evidence_id", "label": "证据 ID", "kind": "text", "width": 24},
    {"key": "subject_id", "label": "主体 ID", "kind": "subject", "width": 22},
    {"key": "enterprise_name", "label": "企业", "kind": "subject", "width": 30},
    {"key": "topic", "label": "专题", "kind": "text", "width": 14},
    {"key": "product_name", "label": "数据产品", "kind": "text", "width": 22},
    {"key": "source_field", "label": "来源字段", "kind": "text", "width": 30},
    {"key": "source_record_id", "label": "来源记录 ID", "kind": "text", "width": 26},
    {"key": "display_value", "label": "显示值", "kind": "text", "width": 30},
    {"key": "raw_value", "label": "原始值（JSON）", "kind": "text", "width": 34},
    {"key": "unit", "label": "单位", "kind": "text", "width": 8},
    {"key": "status", "label": "状态", "kind": "text", "width": 16},
    {"key": "period", "label": "业务时间", "kind": "text", "width": 18},
    {"key": "acquired_at", "label": "取得时间", "kind": "text", "width": 20},
    {"key": "quality_flags", "label": "质量标记", "kind": "list", "width": 22},
    {"key": "note", "label": "备注", "kind": "text", "width": 26},
]

COVERAGE_BASE_COLUMNS = [
    {"key": "coverage_id", "label": "覆盖 ID", "kind": "text", "width": 24},
    {"key": "subject_id", "label": "主体 ID", "kind": "subject", "width": 22},
    {"key": "enterprise_name", "label": "企业", "kind": "subject", "width": 30},
    {"key": "topic", "label": "专题", "kind": "text", "width": 14},
    {"key": "product_name", "label": "数据产品", "kind": "text", "width": 22},
    {"key": "state", "label": "状态", "kind": "text", "width": 14},
    {"key": "record_count", "label": "记录数", "kind": "count", "width": 8},
    {"key": "denominator_eligible", "label": "可进入 K/A", "kind": "text", "width": 12},
    {"key": "reason", "label": "原因", "kind": "text", "width": 38},
]

MODEL_COLUMNS = [
    {"key": "status", "label": "状态", "kind": "text", "width": 14},
    {"key": "task", "label": "任务", "kind": "text", "width": 16},
    {"key": "method", "label": "方法", "kind": "text", "width": 24},
    {"key": "target", "label": "目标/标签", "kind": "text", "width": 24},
    {"key": "sample", "label": "有效样本", "kind": "text", "width": 24},
    {"key": "holdout", "label": "留出/验证", "kind": "text", "width": 22},
    {"key": "metrics", "label": "指标与误差", "kind": "text", "width": 36},
    {"key": "validation", "label": "验证详情（含留出/稳定性）", "kind": "text", "width": 46},
    {"key": "warnings", "label": "警示", "kind": "text", "width": 36},
    {"key": "limits", "label": "适用限制", "kind": "text", "width": 36},
    {"key": "gates", "label": "门槛检查", "kind": "text", "width": 40},
    {"key": "clusters", "label": "模型群摘要（探索）", "kind": "text", "width": 36},
    {"key": "stability", "label": "稳定性/复核", "kind": "text", "width": 28},
    {"key": "reason", "label": "采用/不采用理由", "kind": "text", "width": 40},
]

MODEL_GROUP_COLUMNS = [
    {"key": "subject_id", "label": "主体 ID", "kind": "text", "width": 22},
    {"key": "enterprise_name", "label": "企业", "kind": "subject", "width": 30},
    {"key": "cluster_id", "label": "模型簇 ID", "kind": "text", "width": 16},
    {"key": "method", "label": "模型方法", "kind": "text", "width": 22},
    {"key": "status", "label": "模型状态", "kind": "text", "width": 12},
]

RECOMMENDATION_COLUMNS = [
    {"key": "cohort_key", "label": "客群", "kind": "text", "width": 18},
    {"key": "topic", "label": "建议专题", "kind": "text", "width": 14},
    {"key": "subject_count", "label": "主体数", "kind": "count", "width": 9},
    {"key": "question", "label": "建议业务问题", "kind": "text", "width": 44},
    {"key": "reason", "label": "理由", "kind": "text", "width": 40},
    {"key": "product_names", "label": "涉及数据产品", "kind": "list", "width": 32},
    {"key": "product_ids", "label": "产品 ID", "kind": "list", "width": 34},
    {"key": "subject_ids", "label": "预填主体 ID", "kind": "list", "width": 46},
]

DISCOVERY_COLUMNS = [
    {"key": "title", "label": "发现标题", "kind": "text", "width": 26},
    {"key": "H", "label": "命中 H", "kind": "count", "width": 9},
    {"key": "K", "label": "范围内可判断 K", "kind": "count", "width": 16},
    {"key": "N", "label": "独立企业 N", "kind": "count", "width": 11},
    {"key": "subject_count", "label": "涉及主体数", "kind": "count", "width": 10},
    {"key": "subject_labels", "label": "涉及主体（名称/ID）", "kind": "list", "width": 44},
    {"key": "subject_ids", "label": "主体 ID", "kind": "list", "width": 38},
    {"key": "finding", "label": "发现（现有证据）", "kind": "text", "width": 56},
    {"key": "question", "label": "业务复核问题", "kind": "text", "width": 46},
    {"key": "evidence_ids", "label": "证据 ID", "kind": "list", "width": 42},
    {"key": "limit", "label": "边界", "kind": "text", "width": 42},
]


# --------------------------------------------------------------------------- #
# 说明 sheet
# --------------------------------------------------------------------------- #


def _summary_sheet(workbook: Any, view: ReportView, formats: _Formats, index_rows: Sequence[Mapping[str, Any]]) -> None:
    sheet = workbook.add_worksheet(SHEET_NOTE)
    sheet.set_tab_color("#0f766e")
    sheet.hide_gridlines(2)
    sheet.set_zoom(100)
    sheet.set_landscape()
    sheet.set_paper(9)
    sheet.set_margins(0.4, 0.4, 0.5, 0.5)
    sheet.fit_to_pages(1, 0)
    sheet.set_column("A:A", 24)
    sheet.set_column("B:B", 46)
    sheet.set_column("C:C", 26)
    sheet.set_column("D:D", 48)
    sheet.set_column("E:E", 26)
    sheet.set_row(0, 38)
    sheet.merge_range("A1:E1", _clean(view.title), formats.title)
    sheet.set_row(1, 34)
    sheet.merge_range(
        "A2:E2",
        "客户画像明细与分群依据 · 同批次 HTML / Markdown / PDF / Excel 由同一份冻结报告生成，不含示例数据",
        formats.subtitle,
    )

    def section(row: int, text: str) -> int:
        sheet.set_row(row, 24)
        sheet.merge_range(row, 0, row, 4, text, formats.section)
        return row + 1

    def pair(row: int, label: str, value: Any) -> int:
        sheet.write_string(row, 0, label, formats.label)
        sheet.merge_range(row, 1, row, 4, _clean(value), formats.value)
        return row + 1

    row = 3
    row = section(row, "一、本次范围与业务摘要")
    overview = [
        ("分析对象", view.business or view.list_label or "存量客户名单"),
        ("业务目标", view.goal or UNKNOWN),
        ("观察期", view.period or UNKNOWN),
        ("运行模式", mode_label(view.mode) if view.mode else UNKNOWN),
        ("数据完整性", "完整" if view.complete is True else ("部分覆盖" if view.complete is False else UNKNOWN)),
        ("生成时间", view.generated_display or view.generated_at or UNKNOWN),
        ("运行批次", view.run_key or UNKNOWN),
        ("结果快照", view.snapshot_id or UNKNOWN),
        ("报告内容摘要", view.digest),
    ]
    for label, value in overview:
        row = pair(row, label, value)
    abstract = view.abstract or view.summary
    if abstract:
        row = section(row, "业务摘要")
        sheet.merge_range(row, 0, row + 1, 4, _clean(abstract), formats.value)
        row += 2
    if view.executive:
        sheet.write_string(row, 0, "管理层要点", formats.label)
        sheet.merge_range(row, 1, row, 4, "；".join(view.executive), formats.value)
        row += 1
    if not view.has_any_data:
        row = section(row, "无可发布数据")
        reason = (
            "本次为试运行：只确认业务范围和口径，未取得企业画像数据。本工作簿不含示例企业、虚构统计或空图。"
            if view.is_dry_run
            else "冻结报告中没有可发布的画像行；未生成示例企业或虚构统计。"
        )
        sheet.merge_range(row, 0, row + 1, 4, reason, formats.warning)
        row += 2

    row += 1
    row = section(row, "二、工作簿索引")
    index_header = row
    headers = ("工作表", "内容", "数据行", "取数范围 / 说明", "链接")
    sheet.set_row(row, 26)
    for col, label in enumerate(headers):
        sheet.write_string(row, col, label, formats.header)
    row += 1
    index_first = row
    for item in index_rows:
        sheet.write_string(row, 0, item["sheet"], formats.cell_left)
        sheet.write_string(row, 1, item["content"], formats.cell)
        if item["rows"] is None:
            sheet.write_string(row, 2, "—", formats.unknown)
        else:
            sheet.write_number(row, 2, item["rows"], formats.number)
        sheet.write_string(row, 3, item["note"], formats.cell)
        sheet.write_url(
            row,
            4,
            f"internal:{quote_sheetname(item['sheet'])}!A1",
            formats.link,
            "打开工作表",
        )
        row += 1
    if index_rows:
        sheet.autofilter(index_header, 0, row - 1, 4)
    else:
        for col in range(5):
            sheet.write_string(row, col, "", formats.cell)
        row += 1

    row += 1
    row = section(row, "三、N / A / K / H 与空值口径")
    definitions = [
        ("N", "名单内独立主体数；重复名单行共享主体不重复计入。"),
        ("A", "该专题适用且经用户确认可查的主体数；不等于名单主体数。"),
        ("K", "在该专题中实际可判断的主体数；未查、不适用、错误不进入 K。"),
        ("H", "命中该取值的主体数，满足 H ≤ K ≤ A ≤ N；多标签维度逐值计算。"),
        ("K/A", "专题覆盖率，仅在 A > 0 时计算。"),
        ("H/K", "已知样本中的命中率，仅在 K > 0 时计算。"),
        ("H/N", "全体名单主体中已证实命中的比例，仅在 N > 0 时计算；不等于市场占有率。"),
        ("真实零", "公开来源明确返回零且状态为 zero，保留为 0，不等于未披露。"),
        ("未披露 / N/A / 未查", "未披露、不适用（N/A）、未查询、请求未返回、截断和错误分别标注，不以 0 填充。"),
        ("—", "分母为 0 时不计算比例；也用于该字段对本行不适用的结构位置。"),
        ("未披露", "字段应存在但本次未取得或未返回；不等于零，也不等于不适用。"),
    ]
    for label, value in definitions:
        sheet.write_string(row, 0, label, formats.label)
        sheet.merge_range(row, 1, row, 4, value, formats.value)
        row += 1

    row += 1
    row = section(row, "四、数据来源与质量")
    source_pairs = view.source_pairs()
    if source_pairs:
        for label, value in source_pairs:
            row = pair(row, label, value)
    else:
        row = pair(row, "来源", "冻结报告未提供结构化来源字段；请以报告 JSON 为准。")
    for label, value in view.caliber_pairs():
        row = pair(row, f"口径 · {label}", value)

    row += 1
    row = section(row, "五、隐私与使用边界")
    boundaries = [
        "本工作簿只投影分析确认后的字段；不包含未授权的本地 CRM 列、金额、联系人、备注或凭证。",
        "用户自报、规则分群和模型推断的分群来源分列；不把推断写成公开工商事实。",
        "所有文本按字符串写入，公式只出现在由 N/A/K/H 复算的比例列。",
        "建议范围只是下一步取数方案，不代表已执行、已取数或已报价。",
    ]
    for text in boundaries:
        sheet.merge_range(row, 0, row, 4, text, formats.value)
        sheet.set_row(row, max(18, 16 * (len(text) // 60 + 1)))
        row += 1


def _basic_question_entries(view: ReportView, portrait: Mapping[str, Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw in portrait.get("dimensions") or ():
        if not base_portrait_dimension_allowed(raw):
            continue
        facts = view.portrait_dimension(raw)
        marker = ("dimension", facts["raw"])
        if marker in seen or not facts["raw"]:
            continue
        seen.add(marker)
        entries.append({"kind": "维度", "label": facts["label"], "facts": facts})
    # The scoped district values already include the city. Showing the
    # city×district intersection as well would repeat the same combinations;
    # keep that intersection in the audit sheet only.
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
        entries.append({"kind": "交叉", "label": f"交叉 · {facts['label']}", "facts": facts})
    return entries


def _basic_display_value(value: Any, kind: str) -> str:
    text = plain_text(value)
    return text.replace(" / ", " · ") if kind in {"交叉", "district"} else text


def _basic_top_text(facts: Mapping[str, Any], kind: str, limit: int = 5) -> str:
    rows = list(facts.get("rows") or [])[:limit]
    if not rows:
        return "本批未取得可判断记录；不推算"
    display_kind = "district" if facts.get("raw") == "district" else kind
    text = "、".join(
        f"{_basic_display_value(row.get('value'), display_kind)}（{count_text(row.get('H'))}）"
        for row in rows
    )
    total = int(facts.get("total_values") or 0)
    if total > len(rows):
        text += f"；另 {total - len(rows)} 个取值见「{SHEET_BASE_COMPARISONS}」"
    return text


def _basic_filtered_caliber_pairs(view: ReportView) -> list[tuple[str, str]]:
    pairs = []
    for label, value in view.caliber_pairs():
        if any(token in label for token in ("模型", "建模", "业务目标", "业务/产品")):
            continue
        if any(token in value for token in ("建模结果", "模型判断")):
            continue
        pairs.append((label, value))
    return pairs


def _visual_coverage_text(view: ReportView, panel: Mapping[str, Any]) -> str:
    known = panel.get("known")
    qualifier = "有行业和业务词记录" if panel.get("positive_only") else "可判断"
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


def _visual_summary_sheet(
    workbook: Any,
    view: ReportView,
    formats: _Formats,
    index_rows: Sequence[Mapping[str, Any]],
) -> None:
    """First workbook sheet for the visual edition: reads, not a table wall.

    Every panel keeps its written interpretation and its coverage/source/limit
    here; the numeric row values live once in ``画像图据`` and the full
    distributions stay in the existing drill-down sheet.
    """
    selected = view.overview_questions
    new = selected is not None
    has_ledger = any(row["sheet"] == SHEET_PORTRAIT_PANELS for row in index_rows)
    subtitle = "本批画像要点" if new else "三个问题 · 分析已确定的图据面板"
    if has_ledger or not new:
        subtitle += " · 逐行数值见「画像图据」"
    sheet = workbook.add_worksheet(SHEET_HIGHLIGHTS if new else SHEET_BRIEF)
    sheet.set_tab_color("#0f766e")
    sheet.set_column("A:A", 20)
    sheet.set_column("B:B", 30)
    sheet.set_column("C:C", 10)
    sheet.set_column("D:D", 24)
    sheet.set_column("E:E", 24)
    sheet.set_column("F:F", 24)
    row = _setup_sheet(
        sheet,
        view.title if new else BASIC_WORKBOOK_TITLE,
        subtitle,
        6,
        formats,
        footer=OVERVIEW_FOOTER if new else BASIC_FOOTER,
    )

    def section(text: str) -> None:
        nonlocal row
        sheet.set_row(row, 24)
        sheet.merge_range(row, 0, row, 5, text, formats.section)
        row += 1

    def paragraph(text: str) -> None:
        nonlocal row
        sheet.merge_range(row, 0, row, 5, _clean(text), formats.value)
        sheet.set_row(row, max(30, 16 * (len(text) // 62 + 1)))
        row += 1

    if new:
        if view.abstract:
            section("结论摘要")
            paragraph(view.abstract)
            row += 1
    elif view.is_dry_run:
        paragraph(
            "本次为试运行：只确认名单与范围，不生成示例图据、空图或虚构统计。"
        )
        row += 1
    elif not view.confirmed_subjects:
        paragraph(
            "名单尚未确认可发布的企业主体；三个问题按空状态呈现，不补造企业、分类或比例。"
        )
        row += 1

    sections = (
        ((q["title"], q["panels"]) for q in selected)
        if selected is not None
        else ((BASE_PORTRAIT_TITLES[key], view.portrait_panels_by_section.get(key) or ())
              for key in PORTRAIT_PANEL_SECTIONS)
    )
    for title, panels in sections:
        section(title)
        if view.is_dry_run or not view.confirmed_subjects:
            paragraph("本问题暂无可统计事实。")
            row += 1
            continue
        if not panels:
            paragraph("本次冻结报告未提供该问题的图据面板；不补充未查询的分类或比例。")
            row += 1
            continue
        for panel in panels:
            title = plain_text(panel.get("title")) or plain_text(panel.get("key")) or "图据"
            summary = plain_text(panel.get("summary")) or "本图据只列已取得的计数；不补造解读。"
            paragraph(f"{title}：{summary}")
            meta = [f"覆盖：{_visual_coverage_text(view, panel)}"]
            if panel.get("relation") in {"rates", "paired"} or any(
                item.get("sector_known") is not None or item.get("denom") is not None
                for item in panel.get("rows") or ()
            ):
                meta.append("逐项分母见图据")
            if panel.get("source"):
                meta.append(f"来源：{panel['source']}")
            if panel.get("limit"):
                meta.append(f"读法：{panel['limit']}")
            paragraph("；".join(meta))
        row += 1

    section("附：范围与口径")
    scope_rows = [
        ("统计主体", "企业（按已确认独立主体去重）"),
        ("已确认主体", f"{view.confirmed_subjects} 家"),
        ("原名单", f"{view.input_rows} 行"),
        ("名单", view.list_label or UNKNOWN),
        ("观察期", view.period or UNKNOWN),
        ("完整性", "完整" if view.complete is True else ("部分覆盖" if view.complete is False else UNKNOWN)),
        ("生成时间", view.generated_display or view.generated_at or UNKNOWN),
    ]
    for label, value in scope_rows:
        sheet.write_string(row, 0, label, formats.label)
        sheet.merge_range(row, 1, row, 5, _clean(value), formats.value)
        row += 1
    paragraph(
        "计数口径：N=本批已确认独立主体；K=能判断该图据的主体；H=图据行客户数；"
        "多标签逐值计企业数，不求和；未知单列，不按 0 计。已知占比只在 K>0 时计算。"
        "注册省市为登记地址，不是实际经营、销售或项目所在地；交叉为同一主体同时具备两项记录的实际计数，不代表因果。"
        + ("每一行图据数值、x/y 坐标与逐项分母见「画像图据」；完整分布与交叉见「基础分布与交叉」。"
           if has_ledger or not new else "已有资料请按下方工作表索引核对。")
    )
    paragraph(
        (f"原始证据按来源字段保留在「{SHEET_EVIDENCE}」；"
         if view.evidence or not new else "本批未提供逐条原始证据；")
        + "本页只写分析已确定的解读与覆盖面，不重算、不补造缺失取值。"
    )
    row += 1

    section("后续工作表")
    headers = ("工作表", "内容", "数据行", "说明 / 口径")
    sheet.set_row(row, 26)
    for col, label in enumerate(headers[:3]):
        sheet.write_string(row, col, label, formats.header)
    sheet.merge_range(row, 3, row, 5, headers[3], formats.header)
    row += 1
    for item in index_rows:
        sheet.write_url(
            row,
            0,
            f"internal:{quote_sheetname(item['sheet'])}!A1",
            formats.link,
            _clean(item["sheet"]),
        )
        sheet.write_string(row, 1, item["content"], formats.cell)
        if item["rows"] is None:
            sheet.write_string(row, 2, "—", formats.unknown)
        else:
            sheet.write_number(row, 2, item["rows"], formats.number)
        sheet.merge_range(row, 3, row, 5, _clean(item["note"]), formats.cell)
        visual_width = sum(
            2 if ord(ch) > 127 else 1
            for ch in f"{item['content']}{item['note']}"
        )
        if new:
            content_width = sum(2 if ord(ch) > 127 else 1 for ch in item["content"])
            visual_width = max(visual_width, 90 * (content_width // 27 + 1))
        sheet.set_row(row, max(20, 13 * (visual_width // 90 + 1)))
        row += 1
    sheet.set_print_scale(78)
    sheet.repeat_rows(0, 1)


def _basic_summary_sheet(
    workbook: Any,
    view: ReportView,
    formats: _Formats,
    index_rows: Sequence[Mapping[str, Any]],
) -> None:
    """First workbook sheet: frozen overview questions, else the historical brief."""
    if view.has_portrait_panels or view.overview_questions is not None:
        _visual_summary_sheet(workbook, view, formats, index_rows)
        return
    sheet = workbook.add_worksheet(SHEET_BRIEF)
    sheet.set_tab_color("#0f766e")
    sheet.hide_gridlines(2)
    sheet.set_zoom(100)
    sheet.set_landscape()
    sheet.set_paper(9)
    sheet.set_margins(0.4, 0.4, 0.5, 0.5)
    sheet.fit_to_pages(1, 0)
    sheet.set_footer(f"&L{BASIC_FOOTER}&C第 &P 页 / 共 &N 页&R数据以冻结报告为准")
    sheet.set_column("A:A", 31)
    sheet.set_column("B:B", 66)
    sheet.set_column("C:C", 9)
    sheet.set_column("D:D", 11)
    sheet.set_column("E:E", 9)
    sheet.set_column("F:F", 10)
    sheet.set_row(0, 38)
    sheet.merge_range("A1:F1", BASIC_WORKBOOK_TITLE, formats.title)
    sheet.set_row(1, 30)
    sheet.merge_range(
        "A2:F2",
        "三个问题 · 本批已确认主体 · 原始证据与归一化计数分表保留",
        formats.subtitle,
    )
    row = 3

    def section(text: str) -> None:
        nonlocal row
        sheet.set_row(row, 24)
        sheet.merge_range(row, 0, row, 5, text, formats.section)
        row += 1

    def paragraph(text: str) -> None:
        nonlocal row
        sheet.merge_range(row, 0, row, 5, _clean(text), formats.value)
        sheet.set_row(row, max(30, 16 * (len(text) // 62 + 1)))
        row += 1

    for portrait in view.base_portrait:
        section(portrait["title"])
        if portrait.get("summary"):
            paragraph(portrait["summary"])
        else:
            paragraph("本批未提供该问题的文字摘要；下面只列已取得的事实计数，不作推断。")
        if not view.confirmed_subjects:
            paragraph("名单尚未确认可发布的企业主体，本问题暂无可统计事实；不补造企业、分类或比例。")
            row += 1
            continue
        entries = _basic_question_entries(view, portrait)
        if not entries:
            paragraph("本批未配置该问题的基础维度；不补充未查询的分类。")
            row += 1
            continue
        headers = (
            "维度 / 组合",
            "主要取值（客户数 H，单位：家，前 5 项）",
            "取值数（类）",
            "可判断 K（家）",
            "未知（家）",
            "主体 N（家）",
        )
        sheet.set_row(row, 30)
        for col, label in enumerate(headers):
            sheet.write_string(row, col, label, formats.header)
        row += 1
        for entry in entries:
            facts = entry["facts"]
            kind = entry["kind"]
            ks = {item.get("K") for item in facts["rows"]}
            unknowns = {item.get("unknown_count") for item in facts["rows"]}
            ns = {item.get("N") for item in facts["rows"]}
            if facts["raw"] == "qualification" and (len(ks) > 1 or len(unknowns) > 1 or len(ns) > 1):
                # Each source-backed qualification flag has its own K/unknown.
                # Expand the top flags instead of presenting one false common K.
                for item in facts["rows"][:5]:
                    label_text = f"{entry['label']}：{_basic_display_value(item.get('value'), kind)}"
                    _write_text(sheet, row, 0, label_text, formats, fmt=formats.label)
                    _write_text(sheet, row, 1, "单项标记，独立分母", formats, fmt=formats.cell)
                    visual_width = sum(2 if ord(ch) > 127 else 1 for ch in label_text)
                    sheet.set_row(row, max(20, 13 * (visual_width // 28 + 1)))
                    sheet.write_number(row, 2, 1, formats.number)
                    _write_count(sheet, row, 3, item.get("K"), formats)
                    _write_count(sheet, row, 4, item.get("unknown_count"), formats)
                    _write_count(sheet, row, 5, item.get("N"), formats)
                    row += 1
                if facts["total_values"] > 5:
                    sheet.merge_range(
                        row,
                        0,
                        row,
                        5,
                        f"另 {facts['total_values'] - 5} 项资质标记见「{SHEET_BASE_COMPARISONS}」。",
                        formats.small,
                    )
                    row += 1
                continue
            _write_text(sheet, row, 0, entry["label"], formats, fmt=formats.label)
            top_text = _basic_top_text(facts, kind)
            _write_text(sheet, row, 1, top_text, formats, fmt=formats.cell)
            visual_width = sum(2 if ord(ch) > 127 else 1 for ch in top_text)
            sheet.set_row(row, max(20, 13 * (visual_width // 62 + 1)))
            if facts["total_values"]:
                sheet.write_number(row, 2, facts["total_values"], formats.number)
            else:
                _write_text(sheet, row, 2, MISSING, formats, fmt=formats.unknown)
            _write_count(sheet, row, 3, facts.get("K"), formats)
            _write_count(sheet, row, 4, facts.get("unknown"), formats)
            _write_count(sheet, row, 5, facts.get("N"), formats)
            row += 1
        row += 1

    section("附：范围与口径")
    scope_rows = [
        ("统计主体", "企业（按已确认独立主体去重）"),
        ("已确认主体", f"{view.confirmed_subjects} 家"),
        ("原名单", f"{view.input_rows} 行"),
        ("名单", view.list_label or UNKNOWN),
        ("观察期", view.period or UNKNOWN),
        ("完整性", "完整" if view.complete is True else ("部分覆盖" if view.complete is False else UNKNOWN)),
        ("生成时间", view.generated_display or view.generated_at or UNKNOWN),
    ]
    for label, value in scope_rows:
        sheet.write_string(row, 0, label, formats.label)
        sheet.merge_range(row, 1, row, 5, _clean(value), formats.value)
        row += 1
    paragraph(
        "计数口径：N=本批已确认独立主体；K=能判断该维度或组合的主体；H=客户数命中；"
        "未知单列，不按 0 计。已知占比只在 K>0 时计算。A（适用）与未查/不适用状态在明细表保留。"
        "注册省市为登记地址，不是实际经营、销售或项目所在地。"
        "表内按客户数从多到少列出前 5 项（并列按取值排序），不代表整体占比、优劣或主导地位；"
        "多标签关键词不求和，资质标记逐项使用各自分母。分项 H/K 占比按行见「基础分布与交叉」。"
        "交叉为同一主体同时具备两项记录的实际计数，不代表因果。"
    )
    paragraph(
        f"原始证据按来源字段保留在「{SHEET_EVIDENCE}」；本页与「{SHEET_BASE_COMPARISONS}」是归一化计数。"
        "完整分布、交叉与名单映射均不删行。"
    )
    row += 1

    section("后续工作表")
    headers = ("工作表", "内容", "数据行", "说明 / 口径")
    sheet.set_row(row, 26)
    for col, label in enumerate(headers[:3]):
        sheet.write_string(row, col, label, formats.header)
    sheet.merge_range(row, 3, row, 5, headers[3], formats.header)
    row += 1
    for item in index_rows:
        sheet.write_url(
            row,
            0,
            f"internal:{quote_sheetname(item['sheet'])}!A1",
            formats.link,
            _clean(item["sheet"]),
        )
        sheet.write_string(row, 1, item["content"], formats.cell)
        if item["rows"] is None:
            sheet.write_string(row, 2, "—", formats.unknown)
        else:
            sheet.write_number(row, 2, item["rows"], formats.number)
        sheet.merge_range(row, 3, row, 5, _clean(item["note"]), formats.cell)
        visual_width = sum(
            2 if ord(ch) > 127 else 1
            for ch in f"{item['content']}{item['note']}"
        )
        sheet.set_row(row, max(20, 13 * (visual_width // 90 + 1)))
        row += 1
    sheet.set_print_scale(78)
    sheet.repeat_rows(0, 1)


# --------------------------------------------------------------------------- #
# Evidence / coverage dynamic columns
# --------------------------------------------------------------------------- #

_RESERVED_EVIDENCE_KEYS = {
    "evidence_id",
    "entity_id",
    "subject_id",
    "enterprise_name",
    "product_id",
    "product_name",
    "topic",
    "source_field",
    "source_record_id",
    "display_value",
    "raw_value",
    "unit",
    "status",
    "business_time",
    "period",
    "acquired_at",
    "quality_flags",
    "note",
}

_RESERVED_COVERAGE_KEYS = {
    "coverage_id",
    "subject_id",
    "enterprise_name",
    "product_id",
    "product_name",
    "topic",
    "state",
    "record_count",
    "denominator_eligible",
    "reason",
}


def _extra_columns(rows: Sequence[Mapping[str, Any]], reserved: set[str]) -> list[dict[str, Any]]:
    seen: list[str] = []
    for row in rows:
        for key in (row.get("_raw") or {}):
            if key in reserved or private_key(key) or key.startswith("_"):
                continue
            if key not in seen:
                seen.append(key)
    return [
        {"key": f"_extra:{key}", "label": key_label(key), "kind": "text", "width": 24, "extra_key": key}
        for key in seen
    ]


def _extra_value(record: Mapping[str, Any], extra_key: str) -> str:
    raw = (record.get("_raw") or {}).get(extra_key)
    if isinstance(raw, (dict, list)):
        return compact_json(raw, limit=900)
    if isinstance(raw, bool):
        return "是" if raw else "否"
    return _clean(raw)


def _write_extra_sheet(
    workbook: Any,
    name: str,
    title: str,
    note: str,
    columns: Sequence[dict[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    formats: _Formats,
    *,
    tab_color: str,
    profile_cells: Mapping[str, tuple[str, int, int]] | None = None,
    footer: str | None = None,
) -> None:
    sheet = workbook.add_worksheet(name)
    sheet.set_tab_color(tab_color)
    header_row = _setup_sheet(sheet, title, note, len(columns), formats, footer=footer)
    _write_header(sheet, header_row, columns, formats)
    if columns:
        _set_widths(sheet, columns, rows)
    for index, record in enumerate(rows):
        excel_row = header_row + 1 + index
        for col, item in enumerate(columns):
            extra_key = item.get("extra_key")
            if extra_key:
                _write_text(sheet, excel_row, col, _extra_value(record, extra_key), formats)
                continue
            kind = item.get("kind", "text")
            if kind in {"subject", "subject_id"}:
                subject_id = plain_text(record.get("subject_id"))
                label = subject_id if kind == "subject_id" else (plain_text(record.get("enterprise_name")) or subject_id)
                if subject_id and profile_cells and subject_id in profile_cells:
                    target_sheet, target_row, target_col = profile_cells[subject_id]
                    sheet.write_url(
                        excel_row,
                        col,
                        f"internal:{quote_sheetname(target_sheet)}!{xl_rowcol_to_cell(target_row, target_col)}",
                        formats.link,
                        _clean(label or subject_id),
                    )
                else:
                    _write_text(sheet, excel_row, col, label, formats)
                continue
            if kind == "count":
                _write_count(sheet, excel_row, col, record.get(item["key"]), formats)
            elif kind == "list":
                _write_text(sheet, excel_row, col, _joined(record.get(item["key"])), formats)
            else:
                _write_text(sheet, excel_row, col, record.get(item["key"]), formats)
    _finish_table(sheet, header_row, columns, len(rows))


# --------------------------------------------------------------------------- #
# Visual portrait panel sheet
# --------------------------------------------------------------------------- #

PORTRAIT_PANEL_COLUMNS = [
    {"key": "section", "label": "章节", "kind": "text", "width": 14},
    {"key": "panel", "label": "图题", "kind": "text", "width": 30},
    {"key": "relation", "label": "视角", "kind": "text", "width": 10},
    {"key": "label", "label": "行标签", "kind": "text", "width": 24},
    {"key": "column", "label": "列标签（矩阵）", "kind": "text", "width": 18},
    {"key": "x", "label": "x", "kind": "number", "width": 10},
    {"key": "y", "label": "y", "kind": "decimal", "width": 10},
    {"key": "H", "label": "H（客户数，家）", "kind": "count", "width": 12},
    {"key": "K", "label": "K（可判断，家）", "kind": "count", "width": 12},
    {"key": "ratio", "label": "H/K", "kind": "ratio", "numerator": "H", "denominator": "K", "width": 8},
    {"key": "N", "label": "N（已确认主体，家）", "kind": "count", "width": 13},
    {"key": "x_label", "label": "x 轴 / 单位", "kind": "text", "width": 18},
    {"key": "y_label", "label": "y 轴 / 单位", "kind": "text", "width": 18},
    {"key": "source", "label": "来源字段", "kind": "text", "width": 30},
    {"key": "limit", "label": "读法 / 口径", "kind": "text", "width": 30},
]


def _portrait_panel_sheet(workbook: Any, view: ReportView, formats: _Formats) -> None:
    overview = view.overview_questions is not None
    chapters = {panel["key"]: q["title"]
                for q in view.overview_questions or () for panel in q["panels"]}
    records: list[dict[str, Any]] = []
    for panel in view.portrait_panels:
        known = panel.get("known")
        total = panel.get("total")
        if total is None:
            total = view.confirmed_subjects or None
        for row in panel.get("rows") or ():
            relation = panel.get("relation")
            if relation in {"rates", "paired"}:
                denominator = row.get("denom")
            elif row.get("sector_known") is not None:
                denominator = row.get("sector_known")
            else:
                denominator = known
            positive_only = bool(panel.get("positive_only")) or bool(
                row.get("positive_only")
            )
            record = {
                "section": (
                    chapters.get(panel["key"], "备查")
                    if overview
                    else panel.get("section_label")
                ),
                "panel": panel.get("title") or panel.get("key"),
                "relation": panel.get("relation_label") or relation,
                "label": row.get("label"),
                "column": row.get("column"),
                "x": row.get("x"),
                "y": row.get("y"),
                "y_percent": plain_text(panel.get("y_scale")) in {"fraction", "ratio", "proportion"},
                "H": row.get("value"),
                "K": None if positive_only else denominator,
                "N": total,
                "positive_only": positive_only,
                "x_label": panel.get("x_label"),
                "y_label": panel.get("y_label"),
                "source": panel.get("source"),
                "limit": panel.get("limit"),
            }
            for key in ("sector", "term", "term_total", "sector_known"):
                if key in row:
                    record[key] = row.get(key)
            records.append(record)
    if not records:
        return
    columns = [dict(column) for column in PORTRAIT_PANEL_COLUMNS]
    for key, column in (
        ("sector", {"key": "sector", "label": "所属行业", "kind": "text", "width": 18}),
        ("term", {"key": "term", "label": "行业词汇", "kind": "text", "width": 18}),
        ("term_total", {"key": "term_total", "label": "词项全行业命中（家）", "kind": "count", "width": 16}),
        ("sector_known", {"key": "sector_known", "label": "行业可判断（家）", "kind": "count", "width": 14}),
    ):
        if any(key in record for record in records):
            columns.append(dict(column))

    sheet = workbook.add_worksheet(SHEET_PORTRAIT_PANELS)
    sheet.set_tab_color("#0284c7")
    panel_title = (
        "画像图据 · 要点逐行数值与备查图据"
        if overview
        else "画像图据 · 一行一个分析已确定的面板取值"
    )
    panel_note = (
        "章节列：要点标题表示该图据被该要点选入；备查表示未选入但仍保留的完整图据。"
        "H/K/N 为面板原始计数；x/y 为面板原始坐标，单位见 x 轴 / y 轴列。"
        "完整分布与交叉见「基础分布与交叉」，不在此重复。"
        if overview
        else "H/K/N 为面板原始计数；x/y 为面板原始坐标，单位见 x 轴 / y 轴列。"
        "完整分布与交叉见「基础分布与交叉」，不在此重复。"
    )
    if any(record.get("positive_only") for record in records):
        panel_note += (
            "仅正向词项图据的 K 与 H/K 留空（不适用）；N 与 H 保留面板原始计数。"
        )
    header_row = _setup_sheet(
        sheet,
        panel_title,
        panel_note,
        len(columns),
        formats,
        footer=OVERVIEW_FOOTER if overview else BASIC_FOOTER,
    )
    _write_header(sheet, header_row, columns, formats)
    _set_widths(sheet, columns, records)
    column_by_key = {item.get("key"): index for index, item in enumerate(columns)}
    for index, record in enumerate(records):
        excel_row = header_row + 1 + index
        for col, item in enumerate(columns):
            kind = item.get("kind", "text")
            key = item.get("key", "")
            if kind == "count":
                if key == "K" and record.get("positive_only"):
                    # No known-negative denominator exists for the exact tag;
                    # leave the cell unset rather than reporting "unknown".
                    continue
                if key in {"term_total", "sector_known"} and record.get(key) is None:
                    _write_text(sheet, excel_row, col, MISSING, formats, fmt=formats.unknown)
                else:
                    _write_count(sheet, excel_row, col, record.get(key), formats)
            elif kind == "ratio":
                numerator_key = item["numerator"]
                denominator_key = item["denominator"]
                if record.get("positive_only"):
                    continue
                if comparison_rate(record, numerator_key, denominator_key) == MISSING:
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
            elif kind in {"number", "decimal"}:
                parsed = number(record.get(key))
                if parsed is None:
                    _write_text(sheet, excel_row, col, MISSING, formats, fmt=formats.unknown)
                elif key == "y" and record.get("y_percent"):
                    sheet.write_number(excel_row, col, parsed, formats.percent)
                elif isinstance(parsed, float):
                    sheet.write_number(excel_row, col, parsed, formats.decimal)
                else:
                    sheet.write_number(excel_row, col, parsed, formats.number)
            elif key in {"column", "x_label", "y_label", "sector", "term", "term_total", "sector_known"}:
                # These fields only exist on some relations. A dash means
                # "not applicable to this row", never "field was not disclosed".
                value = record.get(key)
                if value in (None, ""):
                    _write_text(sheet, excel_row, col, MISSING, formats, fmt=formats.unknown)
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    sheet.write_number(excel_row, col, value, formats.number)
                else:
                    _write_text(sheet, excel_row, col, value, formats)
            else:
                _write_text(sheet, excel_row, col, record.get(key), formats)
    _finish_table(sheet, header_row, columns, len(records))


def _offer_evidence_rows(view: ReportView) -> list[dict[str, Any]]:
    comparison = view.core.get("offer_roster")
    if not isinstance(comparison, Mapping):
        return []
    rows = []
    for group in comparison.get("rows", ()):
        members = set(group["subject_ids"])
        for eid in group["evidence_ids"]:
            record = view.evidence_by_id.get(eid)
            if record and record["subject_id"] in members:
                rows.append({
                    "label": group["label"], "subject_id": record["subject_id"],
                    "enterprise_name": record["enterprise_name"], "product_name": record["product_name"],
                    "source_field": record["source_field"], "evidence_ids": [eid],
                })
    return sorted(rows, key=lambda r: (r["label"], r["enterprise_name"], r["evidence_ids"]))


_OFFER_EVIDENCE_COLUMNS = (
    {"key": "label", "label": "对照项", "kind": "text", "width": 34},
    {"key": "enterprise_name", "label": "企业名称", "kind": "subject", "width": 29},
    {"key": "subject_id", "label": "主体 ID", "kind": "text", "width": 40},
    {"key": "product_name", "label": "来源产品", "kind": "text", "width": 16},
    {"key": "source_field", "label": "原始字段", "kind": "text", "width": 23},
    {"key": "evidence_ids", "label": "证据 ID", "kind": "evidence", "width": 44},
)


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #


def write_workbook(view: ReportView, path: Path) -> None:
    """Write one workbook atomically to an already-approved output path."""
    if xlsxwriter is None:
        raise SkillError(
            "生成 Excel 需要 Python 依赖 xlsxwriter；请先安装 requirements 中的 xlsxwriter 后重试。"
        )
    if isinstance(view.core.get("portfolio_chapters"), list):
        from portfolio_workbook import write_portfolio_workbook

        return write_portfolio_workbook(view, path)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".writing-", suffix=".xlsx")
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
        new_overview = view.overview_questions is not None
        basic = view.has_base_portrait or view.has_portrait_panels or new_overview
        basic_footer = OVERVIEW_FOOTER if new_overview else BASIC_FOOTER
        workbook_title = (
            (view.title or BASIC_WORKBOOK_TITLE)
            if new_overview
            else (BASIC_WORKBOOK_TITLE if basic else view.title)
        )
        workbook.set_properties(
            {
                "title": workbook_title,
                "subject": "存量客户基础画像" if basic else "存量客户群体画像",
                "author": "HandaaS 存量客户群体画像研究",
                "company": "HandaaS",
                "comments": "Generated from one frozen cohort report; no sample enterprises.",
            }
        )
        formats = _Formats(workbook)
        offer_evidence = _offer_evidence_rows(view) if new_overview else []
        if basic:
            index_rows = _basic_index_rows(view)
            if offer_evidence:
                index_rows.insert(1, {
                    "sheet": SHEET_OFFER_EVIDENCE, "content": "对照项、成员和原证据",
                    "rows": len(offer_evidence), "note": "每行一条证据，企业数按主体去重",
                })
            _basic_summary_sheet(workbook, view, formats, index_rows)
            if view.has_portrait_panels:
                _portrait_panel_sheet(workbook, view, formats)
        else:
            index_rows = _index_rows(view)
            _summary_sheet(workbook, view, formats, index_rows)

        # Row maps are created before writing so internal links never point
        # at a guessed row.
        evidence_cells: dict[str, tuple[str, int, int]] = {}
        profile_cells: dict[str, tuple[str, int, int]] = {}
        if view.profiles:
            for index, row in enumerate(view.profiles):
                if row["subject_id"]:
                    profile_cells[row["subject_id"]] = (SHEET_PROFILES, 4 + index, 0)
        if view.evidence:
            for index, row in enumerate(view.evidence):
                if row["evidence_id"]:
                    evidence_cells[row["evidence_id"]] = (SHEET_EVIDENCE, 4 + index, 0)

        if offer_evidence:
            _write_data_sheet(
                workbook, SHEET_OFFER_EVIDENCE, "业务对照 · 名单成员与来源",
                "按对照项筛选；家数按主体去重。一家可以有多条证据，点击证据 ID 查看原值。",
                _OFFER_EVIDENCE_COLUMNS, offer_evidence, formats, footer=basic_footer,
                profile_cells=profile_cells, evidence_cells=evidence_cells,
            )

        if view.has_discovery and not basic:
            if view.discovery_patterns:
                _write_data_sheet(
                    workbook,
                    SHEET_DISCOVERY,
                    "补充发现 · 现有证据中的其他差异（观察，不是预测）",
                    "来源：已取得快照的 dimension_discovery。H/K/N 与主体、证据 ID 可回链；可继续追问不代表已查询，待确认口径请填回确认单 01，不触发取数。",
                    DISCOVERY_COLUMNS,
                    view.discovery_patterns,
                    formats,
                    tab_color="#0f766e",
                    evidence_cells=evidence_cells,
                    profile_cells=profile_cells,
                )
            if view.discovery_questions:
                if view.discovery_patterns:
                    sheet = workbook.get_worksheet_by_name(SHEET_DISCOVERY)
                    row = 4 + len(view.discovery_patterns) + 1
                    sheet.merge_range(
                        row,
                        0,
                        row,
                        min(7, len(DISCOVERY_COLUMNS) - 1),
                        "仍需确认的业务口径（请在范围确认单 01 补充；不是取数请求）",
                        formats.section,
                    )
                    row += 1
                    for index, question in enumerate(view.discovery_questions, start=1):
                        sheet.merge_range(
                            row,
                            0,
                            row,
                            min(7, len(DISCOVERY_COLUMNS) - 1),
                            f"{index}. {question}",
                            formats.value,
                        )
                        row += 1
                else:
                    sheet = workbook.add_worksheet(SHEET_DISCOVERY)
                    sheet.set_tab_color("#0f766e")
                    columns = [
                        {"key": "question", "label": "待确认业务口径", "kind": "text", "width": 60},
                        {"key": "how", "label": "如何补充", "kind": "text", "width": 36},
                    ]
                    header_row = _setup_sheet(
                        sheet,
                        "补充发现 · 待确认业务口径",
                        "现有快照无法回答这些口径；它们是澄清问题，不是取数请求。",
                        2,
                        formats,
                    )
                    _write_header(sheet, header_row, columns, formats)
                    for index, question in enumerate(view.discovery_questions):
                        _write_text(sheet, header_row + 1 + index, 0, question, formats)
                        _write_text(
                            sheet,
                            header_row + 1 + index,
                            1,
                            "范围确认单 01「这次想弄清什么」",
                            formats,
                        )
                    _finish_table(sheet, header_row, columns, len(view.discovery_questions), autofilter=False)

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
                evidence_cells=evidence_cells,
                profile_cells=profile_cells,
                footer=basic_footer if basic else None,
            )
        if view.candidates:
            candidate_note = "来源：确权快照的候选视图。候选不等于已确权主体；未选中的候选不进入企业画像或专题分母。"
            if basic:
                candidate_note = "来源：确权快照的候选视图。候选不等于已确权主体；未选中的候选不进入企业画像或基础计数。"
            _write_data_sheet(
                workbook,
                SHEET_CANDIDATES,
                "候选核实记录",
                candidate_note,
                CANDIDATE_COLUMNS,
                view.candidates,
                formats,
                tab_color="#92400e",
                evidence_cells=evidence_cells,
                footer=basic_footer if basic else None,
            )
        if view.profiles:
            profile_note = "来源：已确权主体与基础画像快照。同主体多名单行已合并；不展示未授权的本地 CRM 字段。"
            if basic:
                profile_note += (
                    " 规模档位与人员数量来源区间分列，登记组织形式与登记类型明细分列；"
                    "原值保留在证据索引与冻结 JSON。"
                )
            _write_data_sheet(
                workbook,
                SHEET_PROFILES,
                "企业画像 · 一企一行",
                profile_note,
                PROFILE_BASIC_COLUMNS if basic else PROFILE_COLUMNS,
                view.profiles,
                formats,
                tab_color="#0b5ca8",
                evidence_cells=evidence_cells,
                footer=basic_footer if basic else None,
            )
        if view.cohorts and not basic:
            _write_data_sheet(
                workbook,
                SHEET_COHORTS,
                "客群定义 · 用户分组与规则分群分列",
                "来源：用户确认分组 + 分析规则。客群成员不超出已确权主体；差异为同名单可比群的描述统计，不是因果。",
                COHORT_COLUMNS,
                view.cohorts,
                formats,
                tab_color="#0f766e",
                evidence_cells=evidence_cells,
                profile_cells=profile_cells,
            )
        if view.members and not basic:
            _write_data_sheet(
                workbook,
                SHEET_MEMBERS,
                "客群成员 · 客群键 + 主体",
                "来源：成员表。一个主体可属于多个客群；分群来源单列，不把规则分群写成用户标签。",
                MEMBER_COLUMNS,
                view.members,
                formats,
                tab_color="#0f766e",
                evidence_cells=evidence_cells,
                profile_cells=profile_cells,
            )
        comparison_rows: list[dict[str, Any]] = []
        for row in view.distributions:
            item = dict(row)
            item["analysis_type"] = "分布"
            if basic:
                item["dimension"] = baseline_dimension_label(item.get("dimension_raw"))
                if item.get("dimension_raw") == "district":
                    item["value"] = plain_text(item.get("value")).replace(" / ", " · ")
            comparison_rows.append(item)
        for row in view.crosses:
            if basic and row["cohort_key"]:
                continue
            item = dict(row)
            item["analysis_type"] = "交叉"
            if basic:
                item["dimension"] = baseline_dimension_label(item.get("dimension_raw"))
                item["value"] = plain_text(item.get("value")).replace(" / ", " · ")
            comparison_rows.append(item)
        if comparison_rows:
            if basic:
                comparison_note = (
                    "按企业去重；覆盖率为可判断数/适用数，已知占比为客户数/可判断数。"
                    "分母为零或未知时不报百分比；多标签逐项统计，不可相加。"
                )
            else:
                comparison_note = "比例列按本行 K/A、H/K、H/N 计算并带缓存值；分母为零时不报百分比。"
            _write_data_sheet(
                workbook,
                SHEET_BASE_COMPARISONS if basic else SHEET_COMPARISONS,
                "基础分布与交叉 · 归一化计数"
                if basic
                else "分布与交叉 · 分子、分母、期间可按行复算",
                comparison_note,
                BASIC_COMPARISON_COLUMNS if basic else COMPARISON_COLUMNS,
                comparison_rows,
                formats,
                tab_color="#0284c7",
                evidence_cells=evidence_cells,
                footer=basic_footer if basic else None,
            )
            if new_overview:
                workbook.get_worksheet_by_name(SHEET_BASE_COMPARISONS).set_row(3, 42)
        if view.topics and not basic:
            _write_data_sheet(
                workbook,
                SHEET_TOPICS,
                "专题发现 · 汇总行与企业明细行",
                "来源：专题方案与公开专题证据。汇总行的 N/A/K/H 是覆盖计数；企业明细只描述已取得快照，不写实时意向。",
                TOPIC_COLUMNS,
                view.topics,
                formats,
                tab_color="#7c3aed",
                evidence_cells=evidence_cells,
                profile_cells=profile_cells,
            )
        if view.evidence:
            extra = _extra_columns(view.evidence, _RESERVED_EVIDENCE_KEYS)
            _write_extra_sheet(
                workbook,
                SHEET_EVIDENCE,
                "证据索引 · 每条结论可回到来源字段",
                "来源：冻结快照的证据视图。状态区分已观测、真实零、未披露、未查询、不适用、截断与错误。",
                [*EVIDENCE_BASE_COLUMNS, *extra],
                view.evidence,
                formats,
                tab_color="#334155",
                profile_cells=profile_cells,
                footer=basic_footer if basic else None,
            )
        caliber_pairs = _basic_filtered_caliber_pairs(view) if basic else view.caliber_pairs()
        coverage_present = view.coverage or caliber_pairs
        if coverage_present:
            extra = _extra_columns(view.coverage, _RESERVED_COVERAGE_KEYS) if view.coverage else []
            columns = [*COVERAGE_BASE_COLUMNS, *extra] if view.coverage else [
                {"key": "label", "label": "口径项", "kind": "text", "width": 26},
                {"key": "value", "label": "内容", "kind": "text", "width": 80},
            ]
            if view.coverage:
                _write_extra_sheet(
                    workbook,
                    SHEET_COVERAGE,
                    "口径与覆盖 · 未查、不适用、错误不进有效分母",
                    "来源：冻结快照的覆盖视图 + 报告口径。coverage 的 state 与 denominator_eligible 必须同时看；部分覆盖不冒充全量。",
                    columns,
                    view.coverage,
                    formats,
                    tab_color="#475569",
                    profile_cells=profile_cells,
                    footer=basic_footer if basic else None,
                )
                # Caliber is appended below the coverage table, not mixed into
                # its filter range.
                sheet = workbook.get_worksheet_by_name(SHEET_COVERAGE)
                row = 4 + len(view.coverage) + 2
                sheet.merge_range(row, 0, row, min(8, max(0, len(columns) - 1)), "报告口径说明", formats.section)
                row += 1
                for label, value in caliber_pairs:
                    sheet.write_string(row, 0, label, formats.label)
                    sheet.merge_range(row, 1, row, min(8, max(1, len(columns) - 1)), value, formats.value)
                    if new_overview:
                        sheet.set_row(row, max(30, 16 * (len(value) // 96 + 1)))
                    row += 1
            else:
                sheet = workbook.add_worksheet(SHEET_COVERAGE)
                sheet.set_tab_color("#475569")
                sheet.set_column(0, 0, 26)
                sheet.set_column(1, 1, 80)
                header_row = _setup_sheet(
                    sheet,
                    "口径与覆盖 · 报告声明",
                    "报告未返回逐主体覆盖记录，下面列出已声明的口径。",
                    2,
                    formats,
                    footer=basic_footer if basic else None,
                )
                _write_header(sheet, header_row, columns, formats)
                for index, (label, value) in enumerate(caliber_pairs):
                    _write_text(sheet, header_row + 1 + index, 0, label, formats)
                    _write_text(sheet, header_row + 1 + index, 1, value, formats)
                _finish_table(sheet, header_row, columns, len(caliber_pairs), autofilter=False)
        if view.models and not basic:
            # MODEL_COLUMNS are already normalized; keep raw model fields as
            # additional trace columns without duplicating known keys.
            reserved = {
                "status",
                "task",
                "method",
                "target",
                "sample",
                "holdout",
                "metrics",
                "evaluation",
                "validation",
                "warnings",
                "limits",
                "gates",
                "clusters",
                "stability",
                "reason",
                "note",
                "assignments",
                "method_label",
                "seed",
                "stable",
                "adoptable",
            }
            extra = _extra_columns(view.models, reserved)
            _write_extra_sheet(
                workbook,
                SHEET_MODELS,
                "模型验证 · 只在启动建模时出现",
                "来源：建模评估输出。记录未运行/仅探索/通过验证/不采用；未通过验证不给逐企估值或类别排名。",
                [*MODEL_COLUMNS, *extra],
                view.models,
                formats,
                tab_color="#be123c",
            )
        if view.model_assignments and not basic:
            _write_data_sheet(
                workbook,
                SHEET_MODEL_GROUPS,
                "模型分群 · 稳定的探索/验证聚类（不覆盖用户与规则）",
                "来源：建模 assignments。只列状态为仅探索/通过验证且未标记不稳定的逐企簇；用户分组与规则分群保持原样，未归群不填。",
                MODEL_GROUP_COLUMNS,
                view.model_assignments,
                formats,
                tab_color="#7c3aed",
                profile_cells=profile_cells,
            )
        if view.recommendations and not basic:
            _write_data_sheet(
                workbook,
                SHEET_RECOMMENDATIONS,
                "建议的下一步取数范围 · 待用户确认",
                "来源：冻结报告 recommendations。范围不含价格确认；主体与产品以预填 ID 为准，不能由客群规则自行扩大。",
                RECOMMENDATION_COLUMNS,
                view.recommendations,
                formats,
                tab_color="#0b5ca8",
            )

        workbook.close()
        if not tmp.exists() or tmp.stat().st_size == 0:
            raise SkillError("Excel 生成失败：工作簿为空。")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _basic_index_rows(view: ReportView) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def add(sheet: str, content: str, count: int | None, note: str) -> None:
        rows.append({"sheet": sheet, "content": content, "rows": count, "note": note})

    panel_row_count = sum(len(panel.get("rows") or ()) for panel in view.portrait_panels)
    if view.has_portrait_panels and panel_row_count:
        if view.overview_questions is not None:
            add(
                SHEET_PORTRAIT_PANELS,
                "本批要点与备查图据的逐行数据：行标签、矩阵列、x/y、H/K/N、来源与读法",
                panel_row_count,
                "章节列按要点标题标注选入项，未选入项为备查；完整分布见「基础分布与交叉」",
            )
        else:
            add(
                SHEET_PORTRAIT_PANELS,
                "三个问题的图据行：行标签、矩阵列、x/y、H/K/N、来源与读法",
                panel_row_count,
                "与 HTML / Markdown 同一分析面板；完整分布见「基础分布与交叉」",
            )
    if view.mappings:
        add(SHEET_MAPPING, "每行名单的去向、主体、是否计入 N、原因", len(view.mappings), "原始名单与主体去重对账")
    if view.candidates:
        add(SHEET_CANDIDATES, "候选、匹配依据与核实状态", len(view.candidates), "候选不自动落客户")
    if view.profiles:
        add(
            SHEET_PROFILES,
            "一企一行基础画像；规模档位与人员数量来源区间分列",
            len(view.profiles),
            "原值见证据索引与冻结 JSON",
        )
    comparisons = len(view.distributions) + sum(1 for row in view.crosses if not row["cohort_key"])
    if comparisons:
        add(
            SHEET_BASE_COMPARISONS,
            "基础分布与交叉的 N/A/K/H、未知与来源字段",
            comparisons,
            "归一化计数；不按展示文本重算",
        )
    if view.evidence:
        add(SHEET_EVIDENCE, "来源字段、显示值与原始值", len(view.evidence), "来源原文，与计数表分表")
    caliber_pairs = _basic_filtered_caliber_pairs(view)
    if view.coverage or caliber_pairs:
        add(
            SHEET_COVERAGE,
            "逐主体覆盖状态与基础口径",
            len(view.coverage) if view.coverage else None,
            "未查/不适用/错误不进分母",
        )
    return rows


def _index_rows(view: ReportView) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def add(sheet: str, content: str, count: int | None, note: str) -> None:
        rows.append({"sheet": sheet, "content": content, "rows": count, "note": note})

    add(SHEET_NOTE, "封面、范围、索引、N/A/K/H 口径、来源与使用边界", None, "先读本页")
    if view.has_discovery:
        add(
            SHEET_DISCOVERY,
            "现有证据中的补充差异（H/K/N、主体与证据 ID）与待确认口径",
            len(view.discovery_patterns) or None,
            "观察，不是预测或质量评分；待确认口径请填回确认单，不触发取数",
        )
    if view.mappings:
        add(SHEET_MAPPING, "每行名单的去向、主体、是否计入 N、原因", len(view.mappings), "对账原名单行")
    if view.candidates:
        add(SHEET_CANDIDATES, "候选、匹配依据与核实状态", len(view.candidates), "候选中不自动落客户")
    if view.profiles:
        add(SHEET_PROFILES, "一企一行基础画像与证据数", len(view.profiles), "独立主体口径")
    if view.cohorts:
        add(SHEET_COHORTS, "客群定义、群体差异、反例与访谈问题", len(view.cohorts), "规则/用户分组分列")
    if view.members:
        add(SHEET_MEMBERS, "客群键 + 主体的成员关系", len(view.members), "一企可属多群")
    comparisons = len(view.distributions) + len(view.crosses)
    if comparisons:
        add(SHEET_COMPARISONS, "分布与交叉的 N/A/K/H、比例与期间", comparisons, "比例可按行复算")
    if view.topics:
        add(SHEET_TOPICS, "专题汇总与企业级明细", len(view.topics), "只描述已取得快照")
    if view.evidence:
        add(SHEET_EVIDENCE, "产品证据原文、字段、时间、状态与质量标记", len(view.evidence), "结论回链来源")
    if view.coverage or view.caliber_pairs():
        add(
            SHEET_COVERAGE,
            "逐主体覆盖状态与报告口径" if view.coverage else "报告口径",
            len(view.coverage) if view.coverage else None,
            "未查/不适用/错误不进分母",
        )
    if view.models:
        add(SHEET_MODELS, "建模状态、方法、对照、误差与采用理由", len(view.models), "仅建模时出现")
    if view.model_assignments:
        add(
            SHEET_MODEL_GROUPS,
            "稳定探索/验证模型的逐企簇；不覆盖用户分组或规则分群",
            len(view.model_assignments),
            "筛选查看，未归群不填",
        )
    if view.recommendations:
        add(SHEET_RECOMMENDATIONS, "预填客群、主体、产品与业务问题", len(view.recommendations), "范围建议，非报价")
    return rows
