#!/usr/bin/env python3
"""Editorial seven-chapter publication for the portfolio report edition.

This module is selected only when ``core_analysis.portfolio_chapters`` is a
list.  The historical three-question renderers in ``render_report.py`` remain
untouched for frozen reports that do not carry that key, so older published
HTML/Markdown keeps the behaviour it was generated with.

The edition is deliberately read-first rather than API-first:

* the cover states scope, business, period and data date;
* each chapter keeps the frozen title and, when supplied, its question, then
  presents the evidence panels; hypothesis panels are marked once as
  ``业务假设 · 待核实``;
* each panel has at most one visual, with table fallback when a count or
  composition cannot be charted;
* every measured row can be expanded to member names and exact
  ``product_id + source_field`` provenance;
* chapters with no evidence are listed in the appendix instead of being
  rendered as empty shells.

Charts reuse the report's existing offline ECharts contract: the static SVG is
rendered at publish time by ``static_charts.embed_static_charts`` and the
browser bootstrap only takes over after the interactive canvas has real
geometry.  No count, subject, product or conclusion is invented here.
"""
from __future__ import annotations

import hashlib
import html
import json
import math
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from common import SkillError
from portfolio_visuals import plan_visual
from risk_time_split import render_risk_dual_track_html
from report_model import (
    ReportView,
    UNKNOWN,
    display_datetime,
    mode_label,
    plain_text,
    product_name,
    scrub_public_copy,
    value_text,
)


PORTFOLIO_TITLE = "存量客户组合与客群洞察报告"

TITLE_FALLBACKS = {
    "overview": "客户组合总览与关键发现",
    "business": "业务版图与供需角色",
    "organization": "经营体量与组织形态",
    "geography": "经营空间与市场连接",
    "operations": "经营模式与能力特征",
    "history": "历史变化专题",
    "segments": "典型客群及差异画像",
    "applications": "对本业务的意义与验证路径",
    "validation": "优质客户共性验证",
}
_DISPLAY_TYPES = {"bar", "matrix", "scatter", "table", "text", "pie", "radar"}
_WORKBOOK_LABEL = "客户画像明细与分群依据"


# --------------------------------------------------------------------------- #
# Small, defensive readers
# --------------------------------------------------------------------------- #


def _e(value: Any) -> str:
    return html.escape(scrub_public_copy(plain_text(value)), quote=True)


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip() or default
    if isinstance(value, Mapping):
        return plain_text(value) or default
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        parts = [_text(item) for item in value]
        return "；".join(part for part in parts if part) or default
    return plain_text(value) or default


def _slug(value: Any) -> str:
    raw = plain_text(value)
    safe = re.sub(r"[^0-9A-Za-z_-]+", "-", raw).strip("-").lower()
    if safe:
        return safe
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]
    return f"x-{digest}"


def _count(value: Any) -> int | None:
    """A non-negative count-like integer; strings are never coerced."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return None


def _metric_text(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        if not math.isfinite(value):
            return "—"
        return f"{value:g}"
    if isinstance(value, int):
        return str(value)
    return value_text(value)


def _date_only(value: Any) -> str:
    text = plain_text(value)
    match = re.match(r"(\d{4}-\d{2}-\d{2})", text)
    return match.group(1) if match else text


def _date_range(start: Any, end: Any) -> str:
    first, last = _date_only(start), _date_only(end)
    if first and last and first != last:
        return f"{first} 至 {last}"
    return first or last


def _ratio_text(numerator: Any, denominator: Any) -> str:
    top, bottom = _count(numerator), _count(denominator)
    if top is None or bottom is None or bottom <= 0:
        return "—"
    return f"{top / bottom * 100:.1f}%"


def _ids(value: Any) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    raw_items = value if isinstance(value, (list, tuple)) else ([value] if value else [])
    for item in raw_items:
        if isinstance(item, Mapping):
            item = item.get("subject_id") or item.get("id")
        text = plain_text(item)
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _label_text(label: Any) -> str:
    text = plain_text(label)
    return text or "未命名行"


def _subject_anchor(subject_id: Any) -> str:
    return "subject-" + _slug(subject_id)


def _cohort_anchor(cohort_key: Any) -> str:
    return "cohort-" + _slug(cohort_key)


def _panel_anchor(panel_key: Any) -> str:
    return "panel-" + _slug(panel_key)


def _proof_anchor(panel_key: Any) -> str:
    return "proof-" + _slug(panel_key)


# --------------------------------------------------------------------------- #
# Normalisation
# --------------------------------------------------------------------------- #


def _normalise_sources(panel: Mapping[str, Any]) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    raw_sources = panel.get("sources")
    items = raw_sources if isinstance(raw_sources, (list, tuple)) else []
    for item in items:
        product_id = source_field = name = ""
        if isinstance(item, Mapping):
            product_id = _text(item.get("product_id"))
            source_field = _text(item.get("source_field"))
            name = _text(item.get("product_name"))
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            product_id, source_field = _text(item[0]), _text(item[1])
        elif isinstance(item, str):
            product_id = _text(item)
        if not product_id and not source_field:
            continue
        key = (product_id, source_field)
        if key in seen:
            continue
        seen.add(key)
        resolved = product_name(product_id, name) if product_id else name
        result.append(
            {
                "product_id": product_id,
                "source_field": source_field,
                "product_name": resolved or product_id,
            }
        )
    return result


def _normalise_rows(panel: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw_rows = panel.get("rows")
    items = raw_rows if isinstance(raw_rows, (list, tuple)) else []
    rows: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        if not isinstance(item, Mapping):
            continue
        value = item.get("value")
        rows.append(
            {
                "label": _label_text(item.get("label")),
                "column": _text(item.get("column")),
                "N": _count(item.get("N")),
                "A": _count(item.get("A")),
                "K": _count(item.get("K")),
                "H": _count(item.get("H")),
                "subject_ids": _ids(item.get("subject_ids")),
                "known_ids": _ids(item.get("known_ids")),
                "scope_ids": _ids(item.get("scope_ids")),
                "note": _text(item.get("note")),
                "value": value,
                "value_text": _metric_text(value) if value is not None else "",
                "unit": _text(item.get("unit")),
                "ordinal": index + 1,
            }
        )
    return rows


def _normalise_panel(raw: Mapping[str, Any], chapter_key: str, index: int) -> dict[str, Any] | None:
    raw_key = _text(raw.get("key")) or f"{chapter_key}-{index + 1}"
    rows = _normalise_rows(raw)
    sources = _normalise_sources(raw)
    finding = _text(raw.get("finding")) or _text(raw.get("summary"))
    display = _text(raw.get("display")).lower()
    if display not in _DISPLAY_TYPES:
        has_column = any(row["column"] for row in rows)
        display = "matrix" if has_column and len(rows) >= 3 else ("bar" if rows else "text")
    ref = _text(raw.get("ref")).lstrip("#")
    cohort_key = _text(raw.get("cohort_key"))
    panel = {
        "raw_key": raw_key,
        "key": _slug(raw_key),
        "title": _text(raw.get("title")) or "未命名项",
        "finding": finding,
        "rows": rows,
        "sources": sources,
        "period": _text(raw.get("period")),
        "limit": _text(raw.get("limit")),
        "interpretation": _text(raw.get("interpretation")),
        "display": display,
        "kind": _text(raw.get("kind")) or "名单统计",
        "ref": ref,
        "summary_ref": bool(ref and not rows and not sources),
        "cohort_key": cohort_key,
        "exclusive": bool(raw.get("exclusive")),
        "axes": raw.get("axes") or [],
        "series": raw.get("series") or [],
        "row_label": _text(raw.get("row_label")) or _text(raw.get("y_label")),
        "column_label": _text(raw.get("column_label")) or _text(raw.get("x_label")),
        "value_label": _text(raw.get("value_label")),
        "ordinal": 0,
        "has_evidence": bool(finding or rows or sources or ref or cohort_key),
        "chapter_key": chapter_key,
    }
    return panel


def _normalise_chapters(view: ReportView) -> list[dict[str, Any]]:
    raw_chapters = view.core.get("portfolio_chapters")
    if not isinstance(raw_chapters, list):
        return []
    chapters: list[dict[str, Any]] = []
    used_keys: set[str] = set()
    for index, item in enumerate(raw_chapters):
        if not isinstance(item, Mapping):
            continue
        raw_key = _text(item.get("key")) or f"chapter-{index + 1}"
        key = _slug(raw_key)
        if key in used_keys:
            key = f"{key}-{index + 1}"
        used_keys.add(key)
        panels: list[dict[str, Any]] = []
        raw_panels = item.get("panels")
        if isinstance(raw_panels, (list, tuple)):
            for panel_index, raw_panel in enumerate(raw_panels):
                if isinstance(raw_panel, Mapping):
                    panel = _normalise_panel(raw_panel, key, panel_index)
                    if panel is not None:
                        panels.append(panel)
        chapters.append(
            {
                "key": key,
                "raw_key": raw_key,
                "title": _text(item.get("title")) or TITLE_FALLBACKS.get(raw_key, raw_key),
                "question": _text(item.get("question")),
                "intro": _text(item.get("intro")) or _text(item.get("lede")),
                "panels": panels,
                "number": 0,
            }
        )
    return chapters


def _evidence_index(view: ReportView) -> dict[str, dict[tuple[str, str], dict[str, Any]]]:
    """Aggregate field-level evidence counts per subject, never raw values."""
    index: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    for record in view.evidence:
        subject_id = plain_text(record.get("subject_id"))
        if not subject_id:
            continue
        product_id = plain_text(record.get("product_id"))
        source_field = plain_text(record.get("source_field"))
        key = (product_id, source_field)
        bucket = index.setdefault(subject_id, {})
        item = bucket.setdefault(
            key,
            {
                "product_id": product_id,
                "product_name": plain_text(record.get("product_name")) or product_name(product_id),
                "source_field": source_field,
                "total": 0,
                "observed": 0,
            },
        )
        item["total"] += 1
        raw = record.get("_raw")
        if isinstance(raw, Mapping) and plain_text(raw.get("status")).lower() == "observed":
            item["observed"] += 1
    return index


def _prepare(view: ReportView) -> dict[str, Any]:
    chapters = _normalise_chapters(view)
    published: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    placeholder_panels: list[dict[str, Any]] = []
    for chapter in chapters:
        active: list[dict[str, Any]] = []
        for panel in chapter["panels"]:
            if panel["has_evidence"]:
                active.append(panel)
            else:
                placeholder_panels.append(panel)
        chapter["panels"] = active
        if active:
            published.append(chapter)
        else:
            skipped.append(chapter)
    ordinal = 0
    for number, chapter in enumerate(published, start=1):
        chapter["number"] = number
        for panel in chapter["panels"]:
            ordinal += 1
            panel["ordinal"] = ordinal

    raw_cohorts: dict[str, dict[str, Any]] = {}
    for item in view.core.get("cohorts") or []:
        if isinstance(item, Mapping):
            key = plain_text(item.get("cohort_key"))
            if key and key not in raw_cohorts:
                raw_cohorts[key] = item
    cohort_by_key: dict[str, dict[str, Any]] = {}
    for cohort in view.cohorts:
        key = plain_text(cohort.get("cohort_key"))
        if key and key not in cohort_by_key:
            enriched = dict(cohort)
            raw = raw_cohorts.get(key)
            if raw and isinstance(raw.get("representatives"), list):
                enriched["representatives_detail"] = raw["representatives"]
            if raw and isinstance(raw.get("sources"), list):
                enriched["card_sources"] = raw["sources"]
            cohort_by_key[key] = enriched

    panel_lookup: dict[str, dict[str, Any]] = {}
    chapter_lookup: dict[str, dict[str, Any]] = {}
    for chapter in chapters:
        chapter_lookup.setdefault(chapter["key"], chapter)
        chapter_lookup.setdefault(chapter["raw_key"], chapter)
        for panel in chapter["panels"]:
            panel_lookup.setdefault(panel["key"], {"panel": panel, "chapter": chapter})
            panel_lookup.setdefault(panel["raw_key"], {"panel": panel, "chapter": chapter})

    unresolved_refs: list[tuple[dict[str, Any], str]] = []
    for chapter in published:
        for panel in chapter["panels"]:
            if panel["ref"] and panel["ref"] not in panel_lookup and panel["ref"] not in chapter_lookup:
                unresolved_refs.append((panel, panel["ref"]))

    used_cohort_keys = {
        panel["cohort_key"]
        for chapter in published
        for panel in chapter["panels"]
        if panel["cohort_key"]
        and not panel["summary_ref"]
        and (chapter["key"] == "segments" or chapter["key"] != "overview")
    }
    segments_cohort_keys = {
        panel["cohort_key"]
        for chapter in published
        if chapter["key"] == "segments"
        for panel in chapter["panels"]
        if panel["cohort_key"] and not panel["summary_ref"]
    }
    all_cohort_keys = {
        panel["cohort_key"]
        for chapter in published
        for panel in chapter["panels"]
        if panel["cohort_key"]
    }
    missing_cohorts = sorted(key for key in all_cohort_keys if key not in cohort_by_key)
    source_gaps = [
        panel
        for chapter in published
        for panel in chapter["panels"]
        if not panel["sources"] and not panel["summary_ref"]
    ]

    name_by_id: dict[str, str] = {}
    profile_by_id: dict[str, dict[str, Any]] = {}
    for profile in view.profiles:
        subject_id = plain_text(profile.get("subject_id"))
        if not subject_id:
            continue
        profile_by_id[subject_id] = profile
        name = plain_text(profile.get("enterprise_name"))
        if name:
            name_by_id[subject_id] = name
    for record in view.evidence:
        subject_id = plain_text(record.get("subject_id"))
        name = plain_text(record.get("enterprise_name"))
        if subject_id and name and subject_id not in name_by_id:
            name_by_id[subject_id] = name
    for cohort in cohort_by_key.values():
        for entry in cohort.get("representatives") or []:
            if isinstance(entry, Mapping):
                subject_id = plain_text(entry.get("subject_id"))
                name = plain_text(entry.get("enterprise_name"))
                if subject_id and name and subject_id not in name_by_id:
                    name_by_id[subject_id] = name

    referenced_ids: set[str] = set(profile_by_id)
    for chapter in published:
        for panel in chapter["panels"]:
            for row in panel["rows"]:
                referenced_ids.update(row["subject_ids"])
                referenced_ids.update(row["known_ids"])
            if panel["cohort_key"] in cohort_by_key:
                cohort = cohort_by_key[panel["cohort_key"]]
                referenced_ids.update(_ids(cohort.get("subject_ids")))
                for entry in cohort.get("representatives") or []:
                    if isinstance(entry, Mapping):
                        referenced_ids.add(plain_text(entry.get("subject_id")))
    referenced_ids.discard("")

    cohort_memberships: dict[str, list[dict[str, Any]]] = {}
    for key in used_cohort_keys:
        cohort = cohort_by_key.get(key)
        if not cohort:
            continue
        for subject_id in _ids(cohort.get("subject_ids")):
            cohort_memberships.setdefault(subject_id, []).append(cohort)
            referenced_ids.add(subject_id)

    subject_order = [
        plain_text(profile.get("subject_id"))
        for profile in view.profiles
        if plain_text(profile.get("subject_id"))
    ]
    subject_order.extend(sorted(referenced_ids - set(subject_order)))
    seen_subjects: set[str] = set()
    deduped: list[str] = []
    for subject_id in subject_order:
        if subject_id and subject_id not in seen_subjects:
            seen_subjects.add(subject_id)
            deduped.append(subject_id)
    subject_order = deduped

    segments_present = any(chapter["key"] == "segments" for chapter in published)
    return {
        "view": view,
        "chapters": chapters,
        "published": published,
        "skipped": skipped,
        "placeholder_panels": placeholder_panels,
        "panel_lookup": panel_lookup,
        "chapter_lookup": chapter_lookup,
        "cohort_by_key": cohort_by_key,
        "used_cohort_keys": used_cohort_keys,
        "all_cohort_keys": all_cohort_keys,
        "rendered_cohorts": set(),
        "missing_cohorts": missing_cohorts,
        "unresolved_refs": unresolved_refs,
        "source_gaps": source_gaps,
        "segments_present": segments_present,
        "segments_cohort_keys": segments_cohort_keys,
        "name_by_id": name_by_id,
        "profile_by_id": profile_by_id,
        "referenced_ids": referenced_ids,
        "subject_order": subject_order,
        "evidence_index": _evidence_index(view),
        "cohort_memberships": cohort_memberships,
    }


# --------------------------------------------------------------------------- #
# Shared HTML fragments
# --------------------------------------------------------------------------- #


def _source_names(panel: Mapping[str, Any]) -> str:
    names: list[str] = []
    seen: set[str] = set()
    for source in panel["sources"]:
        name = plain_text(source.get("product_name")) or plain_text(source.get("product_id"))
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return "、".join(names)


def _source_line(panel: Mapping[str, Any]) -> str:
    if not panel["rows"] and not panel["sources"]:
        return ""
    print_bits: list[str] = []
    names = _source_names(panel)
    if names:
        print_bits.append(f"来源：{names}")
    if panel["period"]:
        print_bits.append(f"期间：{panel['period']}")
    if not print_bits:
        return ""
    return (
        '<p class="panel-source-line print-only">'
        + _e("；".join(print_bits))
        + "</p>"
    )


def _source_list(sources: Sequence[Mapping[str, str]]) -> str:
    if not sources:
        return (
            '<p class="proof-warning">本项未附字段来源，不能作为可复核事实引用；'
            "缺口见附录。</p>"
        )
    items = []
    for source in sources:
        product = plain_text(source.get("product_name")) or plain_text(source.get("product_id")) or "未标注产品"
        product_id = plain_text(source.get("product_id"))
        field = plain_text(source.get("source_field")) or "未标注字段"
        id_html = f' <code class="source-id">{_e(product_id)}</code>' if product_id else ""
        items.append(
            f'<li><span class="source-product">{_e(product)}</span>{id_html}'
            f'<span class="source-field">{_e(field)}</span></li>'
        )
    return f'<ul class="source-list">{"".join(items)}</ul>'


def _subject_link(ctx: Mapping[str, Any], subject_id: Any, label: Any = None) -> str:
    raw_id = plain_text(subject_id)
    if not raw_id:
        return ""
    name = _text(label) or ctx["name_by_id"].get(raw_id) or raw_id
    return (
        f'<a class="member-link" href="#{_e(_subject_anchor(raw_id))}" '
        f'title="主体 {_e(raw_id)}">{_e(name)}</a>'
    )


def _member_list(ctx: Mapping[str, Any], ids: Sequence[str]) -> str:
    if not ids:
        return '<p class="empty-line">本行未随冻结报告提供成员 ID；不按名称补造。</p>'
    items = "".join(f"<li>{_subject_link(ctx, subject_id)}</li>" for subject_id in ids)
    return f'<ul class="member-list">{items}</ul>'


def _row_members(ctx: Mapping[str, Any], row: Mapping[str, Any]) -> str:
    member_ids = list(row["subject_ids"])
    label = f"成员 {len(member_ids)} 家"
    warning = ""
    if not member_ids:
        member_ids = list(row["known_ids"])
        label = f"可判断主体 {len(member_ids)} 家（含未满足条件者）"
    if not member_ids:
        return ""
    h_count = row["H"]
    if row["subject_ids"] and h_count is not None and h_count != len(row["subject_ids"]):
        warning = (
            f'<p class="proof-warning">该行计数为 {h_count} 家，冻结名单为 '
            f'{len(row["subject_ids"])} 家；按名单原样展示，不补造。</p>'
        )
    return (
        f'<details class="row-members"><summary>{_e(row["label"])} · {_e(label)}</summary>'
        f"{warning}{_member_list(ctx, member_ids)}</details>"
    )


def _rows_table(
    rows: Sequence[Mapping[str, Any]],
    *,
    caption: str,
    concise: bool = False,
    limit: int | None = None,
) -> str:
    if not rows:
        return ""
    shown = rows if limit is None else rows[:limit]
    if not shown:
        return ""
    has_column = any(row["column"] for row in shown)
    has_value = any(row["value"] is not None for row in shown)
    has_note = not concise and any(row["note"] for row in shown)
    headers = ["项目"] if concise else ["行 / 取值"]
    if has_column:
        headers.append("类别" if concise else "列")
    if concise:
        count_columns = [("H", "企业数")]
        if any(row["K"] is not None and row["K"] != row["H"] for row in shown):
            count_columns.append(("K", "有可用资料"))
        if len({row["A"] for row in shown}) > 1:
            count_columns.append(("A", "本项范围"))
    else:
        count_columns = [("H", "H 命中"), ("K", "K 可判断"), ("A", "A 适用"), ("N", "N 名单")]
    headers.extend(label for _, label in count_columns)
    if not concise:
        headers.append("H / K")
    if has_value:
        headers.append("数值")
    if has_note:
        headers.append("备注")
    head = "".join(f"<th>{_e(label)}</th>" for label in headers)
    body: list[str] = []
    for row in shown:
        cells = [f'<td>{_e(row["label"])}</td>']
        if has_column:
            cells.append(f'<td>{_e(row["column"] or "—")}</td>')
        for key, _ in count_columns:
            value = row[key]
            cells.append(f'<td class="num">{_e("—" if value is None else value)}</td>')
        if not concise:
            cells.append(f'<td class="num">{_e(_ratio_text(row["H"], row["K"]))}</td>')
        if has_value:
            value = row["value_text"] or "—"
            unit = row["unit"]
            cells.append(f'<td class="num">{_e(value)}{(" " + _e(unit)) if unit else ""}</td>')
        if has_note:
            cells.append(f'<td>{_e(row["note"] or "—")}</td>')
        body.append("<tr>" + "".join(cells) + "</tr>")
    omitted = len(rows) - len(shown)
    footnote = (
        f'<p class="table-note">先列 {len(shown)} 项，其余见数据与成员。</p>'
        if omitted > 0
        else ""
    )
    return (
        '<div class="table-block">'
        '<div class="table-wrap"><table>'
        f'<caption class="sr-only">{_e(caption)}</caption>'
        f"<thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table></div>"
        f"{footnote}</div>"
    )


def _additional_note(panel: Mapping[str, Any]) -> str:
    interpretation = panel["interpretation"]
    return interpretation if panel["limit"] and interpretation != panel["limit"] else ""


def _proof(ctx: Mapping[str, Any], panel: Mapping[str, Any]) -> str:
    rows = panel["rows"]
    extra_note = _additional_note(panel)
    if not rows and not panel["sources"] and not extra_note:
        return ""
    table = _rows_table(rows, caption="逐行计数与分母（H ≤ K ≤ A ≤ N）")
    note_html = f'<p class="proof-period">{_e(extra_note)}</p>' if extra_note else ""
    member_blocks = "".join(_row_members(ctx, row) for row in rows if row["subject_ids"] or row["known_ids"])
    missing_members = [
        row for row in rows if (row["H"] or 0) > 0 and not row["subject_ids"] and not row["known_ids"]
    ]
    member_warning = (
        f'<p class="proof-warning">{len(missing_members)} 行有计数但没有成员 ID；'
        "不能用名称补造成员。</p>"
        if missing_members
        else ""
    )
    period = (
        f'<p class="proof-period"><b>期间</b>：{_e(panel["period"])}</p>'
        if panel["period"]
        else '<p class="proof-period"><b>期间</b>：本项未单独标注；不同字段的观察时点见冻结报告。</p>'
    )
    if rows:
        summary = f"数据与成员（{len(rows)} 行）"
    elif panel["sources"]:
        summary = "字段来源"
    else:
        summary = "补充说明"
    return (
        f'<details class="proof" id="{_e(_proof_anchor(panel["key"]))}">'
        f'<summary>{_e(summary)}</summary>'
        f'<div class="proof-body">{note_html}{table}{member_blocks}{member_warning}'
        '<div class="proof-section"><h4>字段来源（product_id + source_field）</h4>'
        f'{_source_list(panel["sources"])}{period}</div>'
        "</div></details>"
    )


# --------------------------------------------------------------------------- #
# Chart planning: one honest visual per panel
# --------------------------------------------------------------------------- #


def _chart_figure(panel: Mapping[str, Any], spec: Mapping[str, Any]) -> str:
    slug = _slug(panel["key"])
    note_id = f"chart-{slug}-note"
    chart_type = spec["type"]
    spec_json = _e(json.dumps(spec, ensure_ascii=False, separators=(",", ":")))
    title = _e(panel["title"])
    box = (
        f'<div class="chart-box chart-box-{chart_type}" role="img" aria-label="{title}" '
        f'aria-describedby="{note_id}">'
        f'<div class="chart-canvas" data-chart="{chart_type}" data-spec="{spec_json}"></div></div>'
    )
    hint = scale = ""
    if chart_type == "heatmap":
        width, _, compact = spec["frame"]
        responsive = ' chart-scroll-compact' if compact is not None else ''
        hint_class = ' chart-swipe-compact' if compact is not None else ''
        size = f'--matrix-width:{width}px'
        if compact is not None:
            size += f';--matrix-compact-width:{compact}px'
        box = (f'<div class="chart-scroll{responsive}" tabindex="0" role="region" '
               f'aria-label="{title}" style="{size}">{box}</div>')
        hint = f'<span class="chart-swipe{hint_class}">左右滑动看全图</span>'
        low, high = spec["value_domain"]
        colors = _e(",".join(spec["colors"]))
        scale = (f'<div class="chart-scale"><span>{low} 家</span>'
                 f'<span aria-hidden="true" style="background:linear-gradient(90deg,{colors})"></span>'
                 f'<span>{high} 家</span></div>')
    return (
        f'<figure class="portfolio-chart" id="figure-{slug}">'
        f'<figcaption>{hint}<a class="chart-link" href="#{_e(_proof_anchor(panel["key"]))}">'
        '查看数据与名单</a></figcaption>'
        f'{box}{scale}<p class="chart-note" id="{note_id}">{_e(spec["note"])}</p></figure>'
    )


def _visual(panel: Mapping[str, Any]) -> str:
    display = panel["display"]
    if display not in {"bar", "matrix", "table", "pie", "radar"}:
        return ""
    spec = plan_visual(panel)
    if spec is not None:
        return _chart_figure(panel, spec)
    return _rows_table(panel["rows"], caption=panel["title"], concise=True,
                       limit=None if display == "table" else 10)


# --------------------------------------------------------------------------- #
# Panel and cohort cards
# --------------------------------------------------------------------------- #


def _cohort_link(ctx: Mapping[str, Any], cohort_key: str, *, label: str = "查看客群") -> str:
    cohort = ctx["cohort_by_key"].get(cohort_key)
    if not cohort or cohort_key not in ctx["used_cohort_keys"]:
        return ""
    return (
        f'<a class="member-link" href="#{_e(_cohort_anchor(cohort_key))}">{_e(label)}</a>'
    )


def _cohort_title(ctx: Mapping[str, Any], cohort_key: str) -> str:
    cohort = ctx["cohort_by_key"].get(cohort_key)
    return plain_text(cohort.get("title")) if cohort else ""


def _cohort_description(cohort: Mapping[str, Any]) -> str:
    description = plain_text(cohort.get("description"))
    rule = plain_text(cohort.get("rule"))
    if description and rule:
        removed = False
        for prefix in (f"规则：{rule}", rule):
            if prefix in description:
                description = description.replace(prefix, "", 1)
                removed = True
                break
        if not removed and description.startswith("规则："):
            tail = description[len("规则："):]
            cuts = [index for index in (tail.find("；"), tail.find("。")) if index != -1]
            if cuts:
                description = tail[min(cuts) + 1:]
        description = description.strip("；。 ")
    return description


def _cohort_definition_sources(cohort: Mapping[str, Any]) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    raw = cohort.get("card_sources")
    if not isinstance(raw, list) or not raw:
        raw = cohort.get("sources")
    for source in raw or []:
        if not isinstance(source, Mapping):
            continue
        pid = plain_text(source.get("product_id"))
        field = plain_text(source.get("source_field"))
        key = (pid, field)
        if (pid or field) and key not in seen:
            seen.add(key)
            result.append(
                {
                    "product_id": pid,
                    "source_field": field,
                    "product_name": product_name(pid) if pid else "",
                }
            )
    return result


def _cohort_representative_whys(cohort: Mapping[str, Any]) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    seen: set[str] = set()
    candidates = list(cohort.get("representatives_detail") or [])
    candidates.extend(cohort.get("representatives") or [])
    for entry in candidates:
        if not isinstance(entry, Mapping):
            continue
        why = plain_text(entry.get("why"))
        name = plain_text(entry.get("enterprise_name")) or plain_text(entry.get("subject_id"))
        if why and name and name not in seen:
            seen.add(name)
            result.append((name, why))
    return result


def _render_cohort_card(ctx: Mapping[str, Any], panel: Mapping[str, Any], cohort: Mapping[str, Any]) -> str:
    title = plain_text(cohort.get("title")) or panel["title"] or "未命名客群"
    members = _ids(cohort.get("subject_ids"))
    n_count = cohort.get("N")
    if _count(n_count) is None and isinstance(n_count, str) and n_count.strip().isdigit():
        n_count = int(n_count.strip())
    if _count(n_count) is None:
        n_count = len(members)
    definitions: list[str] = []
    rule = plain_text(cohort.get("rule"))
    description = _cohort_description(cohort)
    if rule:
        definitions.append(f'<p class="cohort-def"><b>识别规则</b>：{_e(rule)}</p>')
    if description:
        definitions.append(f'<p class="cohort-def"><b>群画像</b>：{_e(description)}</p>')
    if not definitions:
        definitions.append(
            '<p class="cohort-def">冻结报告未提供该群的识别规则或群画像。</p>'
        )

    differences = [text for text in cohort.get("differences") or [] if plain_text(text)]
    if differences:
        diff_html = (
            '<div class="cohort-section"><h4>与其余可比企业的差异</h4><ul>'
            + "".join(f"<li>{_e(item)}</li>" for item in differences)
            + "</ul></div>"
        )
    else:
        diff_html = (
            '<p class="cohort-note">本次没有提供不参与定义、可与其余企业比较的差异。</p>'
        )

    representatives = cohort.get("representatives") or []
    rep_html = ""
    if representatives:
        links = []
        for entry in representatives:
            if isinstance(entry, Mapping):
                subject_id = plain_text(entry.get("subject_id"))
                name = plain_text(entry.get("enterprise_name"))
                if subject_id:
                    links.append(_subject_link(ctx, subject_id, name))
        if links:
            why_items = [
                f"<li><b>{_e(name)}</b>：{_e(why)}</li>"
                for name, why in _cohort_representative_whys(cohort)
            ]
            why_html = (
                '<details class="cohort-rep-why"><summary>代表企业说明（'
                + str(len(why_items))
                + "）</summary><ul>"
                + "".join(why_items)
                + "</ul></details>"
                if why_items
                else ""
            )
            rep_html = (
                '<div class="cohort-section"><h4>代表企业</h4>'
                '<p class="cohort-reps">' + "、".join(links) + "</p>"
                + why_html
                + '<p class="cohort-note">代表用于说明群内可见特征，不按体量或记录数挑选。</p></div>'
            )

    counterexamples = [text for text in cohort.get("counterexamples") or [] if plain_text(text)]
    counter_html = ""
    if counterexamples:
        counter_html = (
            '<div class="cohort-section"><h4>反例与边界</h4><ul>'
            + "".join(f"<li>{_e(item)}</li>" for item in counterexamples)
            + "</ul></div>"
        )

    questions = [text for text in cohort.get("questions") or [] if plain_text(text)]
    question_html = ""
    if questions:
        question_html = (
            '<details class="cohort-questions"><summary>待核实（'
            + str(len(questions))
            + "）</summary><ul>"
            + "".join(f"<li>{_e(item)}</li>" for item in questions)
            + "</ul></details>"
        )

    coverage = plain_text(cohort.get("coverage_note"))
    coverage_html = f'<p class="cohort-coverage">{_e(coverage)}</p>' if coverage else ""
    definition_sources = _cohort_definition_sources(cohort)
    source_type = plain_text(cohort.get("source"))
    source_meta = (
        f'<p class="cohort-meta">分群方式：{_e(source_type)}</p>'
        if source_type
        else ""
    )
    source_html = (
        '<details class="cohort-def-source"><summary>识别依据（'
        + str(len(definition_sources))
        + " 个字段）</summary>"
        + source_meta
        + _source_list(definition_sources)
        + "</details>"
        if definition_sources
        else ""
    )
    members_html = (
        '<details class="cohort-members"><summary>成员 '
        + str(len(members))
        + " 家 · 链接到企业明细</summary>"
        + _member_list(ctx, members)
        + "</details>"
        if members
        else '<p class="empty-line">该群未提供成员 ID；不按名称补造。</p>'
    )
    return (
        f'<section class="cohort-card" id="{_e(_cohort_anchor(panel["cohort_key"]))}" '
        f'aria-labelledby="cohort-title-{_e(_slug(panel["cohort_key"]))}">'
        f'<div class="cohort-head"><div>'
        f'<h4 id="cohort-title-{_e(_slug(panel["cohort_key"]))}">{_e(title)}</h4></div>'
        f'<span class="badge teal">{_e(n_count)} 家</span></div>'
        f'{"".join(definitions)}'
        f"{source_html}{diff_html}{rep_html}{counter_html}{question_html}{coverage_html}{members_html}"
        "</section>"
    )


def _render_ref_panel(ctx: Mapping[str, Any], panel: Mapping[str, Any], chapter: Mapping[str, Any]) -> str:
    target_key = panel["ref"]
    target = ctx["panel_lookup"].get(target_key)
    chapter_target = ctx["chapter_lookup"].get(target_key)
    jump = ""
    if target:
        target_panel = target["panel"]
        number = target["chapter"].get("number")
        label = f"第 {number} 章" if number else target_panel["title"]
        jump = (
            f'<p class="panel-jump">详见 '
            f'<a href="#{_e(_panel_anchor(target_panel["key"]))}">{_e(label)}</a>。</p>'
        )
    elif chapter_target and chapter_target.get("number"):
        jump = (
            f'<p class="panel-jump">详见 '
            f'<a href="#chapter-{_e(chapter_target["key"])}">第 {chapter_target["number"]} 章</a>。</p>'
        )
    else:
        jump = (
            '<p class="panel-jump gap">引用的分析不在本次发布中，缺口见附录。</p>'
        )
    cohort_link = (
        _cohort_link(
            ctx,
            panel["cohort_key"],
            label=_cohort_title(ctx, panel["cohort_key"]) or "查看客群",
        )
        if panel["cohort_key"]
        else ""
    )
    cohort_hint = (
        f'<p class="panel-jump">客群：{cohort_link}</p>' if cohort_link else ""
    )
    finding_html = (
        f'<p class="panel-finding">{_e(panel["finding"])}</p>'
        if panel["finding"]
        else ""
    )
    return (
        f'<article class="portfolio-panel panel-summary" id="{_e(_panel_anchor(panel["key"]))}">'
        f'<header class="panel-head"><div><h3>{_e(panel["title"])}</h3></div></header>'
        f"{finding_html}{cohort_hint}{jump}</article>"
    )


def _related_ref_html(ctx: Mapping[str, Any], panel: Mapping[str, Any]) -> str:
    if not panel["ref"] or panel["summary_ref"]:
        return ""
    target = ctx["panel_lookup"].get(panel["ref"])
    if target:
        target_panel = target["panel"]
        number = target["chapter"].get("number")
        prefix = f"第 {number} 章 · " if number else ""
        return (
            '<p class="panel-jump">相关分布见 '
            f'<a href="#{_e(_panel_anchor(target_panel["key"]))}">'
            f'{_e(prefix + target_panel["title"])}</a>。</p>'
        )
    chapter_target = ctx["chapter_lookup"].get(panel["ref"])
    if chapter_target and chapter_target.get("number"):
        return (
            '<p class="panel-jump">相关分布见 '
            f'<a href="#chapter-{_e(chapter_target["key"])}">第 {chapter_target["number"]} 章 · '
            f'{_e(chapter_target["title"])}</a>。</p>'
        )
    return ""


def _render_panel(ctx: Mapping[str, Any], panel: Mapping[str, Any], chapter: Mapping[str, Any]) -> str:
    if panel["summary_ref"]:
        return _render_ref_panel(ctx, panel, chapter)
    kind_html = ""
    if panel["kind"] and panel["kind"] != "名单统计":
        label = "业务假设 · 待核实" if panel["kind"] == "业务假设" else panel["kind"]
        kind_html = f'<p class="panel-eyebrow">{_e(label)}</p>'
    finding_html = (
        f'<p class="panel-finding">{_e(panel["finding"])}</p>'
        if panel["finding"]
        else ""
    )
    note = panel["limit"] or panel["interpretation"]
    note_html = f'<p class="panel-limit">{_e(note)}</p>' if note else ""
    visual_html = _visual(panel)
    card_html = ""
    cohort_key = panel["cohort_key"]
    if cohort_key and cohort_key not in ctx["rendered_cohorts"]:
        cohort = ctx["cohort_by_key"].get(cohort_key)
        segments_keys = ctx["segments_cohort_keys"]
        card_allowed = chapter["key"] == "segments" or (
            cohort_key not in segments_keys and chapter["key"] != "overview"
        )
        if cohort and card_allowed:
            card_html = _render_cohort_card(ctx, panel, cohort)
            ctx["rendered_cohorts"].add(cohort_key)
    if panel["cohort_key"] and panel["cohort_key"] not in ctx["cohort_by_key"]:
        card_html = (
            '<p class="panel-gap">冻结报告没有该客群的核心元数据；只保留图据，不补写群定义。</p>'
        )
    cohort_link = (
        _cohort_link(
            ctx,
            panel["cohort_key"],
            label=_cohort_title(ctx, panel["cohort_key"]) or "查看客群",
        )
        if panel["cohort_key"] and not card_html
        else ""
    )
    cohort_hint = (
        f'<p class="panel-jump">客群：{cohort_link}</p>' if cohort_link else ""
    )
    proof_html = _proof(ctx, panel)
    return (
        f'<article class="portfolio-panel" id="{_e(_panel_anchor(panel["key"]))}">'
        f'<header class="panel-head"><div>{kind_html}<h3>{_e(panel["title"])}</h3></div></header>'
        f"{finding_html}{_related_ref_html(ctx, panel)}{visual_html}{note_html}"
        f"{_source_line(panel)}{proof_html}{cohort_hint}{card_html}"
        "</article>"
    )


# --------------------------------------------------------------------------- #
# Cover, navigation, chapters, appendix
# --------------------------------------------------------------------------- #


def _cover_abstract(view: ReportView) -> str:
    for value in (view.abstract, view.summary):
        text = plain_text(value)
        if text:
            return text
    if view.confirmed_subjects:
        return (
            f"本报告覆盖 {view.confirmed_subjects} 家独立主体，"
            "用同一份冻结资料说明客户组合、经营差异、可识别客群和业务验证路径。"
        )
    return "本次冻结报告没有可发布的独立主体，不展示示例企业、空图或推断比例。"


def _scope_items(view: ReportView) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    if view.business:
        items.append(("业务 / 产品", view.business))
    if view.goal:
        items.append(("研究目标", view.goal))
    return items


def _cover_html(ctx: Mapping[str, Any]) -> str:
    view = ctx["view"]
    mode_badge = (
        f'<span class="cover-mode {"live" if view.mode == "live" and not view.is_dry_run else ""}">'
        f"{_e('历史数据' if view.mode == 'live' and not view.is_dry_run else mode_label(view.mode))}</span>"
    )
    as_of = plain_text(view.subject.get("as_of"))
    evidence_start = _date_only(view.source.get("evidence_acquired_from"))
    evidence_end = _date_only(view.source.get("evidence_acquired_to"))
    evidence_range = _date_range(evidence_start, evidence_end)
    chips = []
    if view.confirmed_subjects:
        chips.append(("企业数", f"{view.confirmed_subjects} 家"))
    if view.list_label:
        chips.append(("名单", view.list_label))
    if view.period:
        chips.append(("有日期记录的观察期", view.period))
    if as_of and as_of not in plain_text(view.period):
        chips.append(("资料截至", as_of))
    if evidence_range and evidence_range != as_of:
        chips.append(("证据取得", evidence_range))
    chip_html = "".join(
        f'<span class="chip"><em>{_e(label)}</em><strong>{_e(value)}</strong></span>'
        for label, value in chips
    )
    scope_html = "".join(
        f"<div><span>{_e(label)}</span><strong>{_e(value)}</strong></div>"
        for label, value in _scope_items(view)
    )
    meta_block = f'<div class="cover-meta">{chip_html}</div>' if chip_html else ""
    scope_block = f'<div class="cover-scope">{scope_html}</div>' if scope_html else ""
    return (
        '<section class="cover portfolio-cover">'
        f'<div class="cover-top">{mode_badge}</div>'
        f'<div class="cover-main"><h1>{_e(PORTFOLIO_TITLE)}</h1>'
        f'<p class="cover-lead">{_e(_cover_abstract(view))}</p>'
        f"{meta_block}"
        f"{scope_block}"
        "</div></section>"
    )


def _notices_html(ctx: Mapping[str, Any]) -> str:
    view = ctx["view"]
    notices: list[str] = []
    if view.is_dry_run:
        notices.append(
            '<div class="notice"><span class="notice-title">试运行，不含取数结果</span>'
            "本页只确认范围、口径与版式。</div>"
        )
    if view.confirmed_subjects == 0:
        notices.append(
            '<div class="notice danger"><span class="notice-title">尚未确认可发布主体</span>'
            "本次不生成企业、分类、比例或交叉。</div>"
        )
    elif not ctx["published"]:
        notices.append(
            '<div class="notice"><span class="notice-title">没有可发布的章节证据</span>'
            "章节面板没有结论、计数或来源；未覆盖项见附录。</div>"
        )
    if view.complete is False:
        notices.append(
            '<div class="notice"><span class="notice-title">部分覆盖</span>'
            "部分字段存在分页、未查或上游未返回。报告中的未知、未查、空返回与 0 分别标注，"
            "不互相替代。</div>"
        )
    return "".join(notices)


def _nav_html(ctx: Mapping[str, Any]) -> str:
    links = "".join(
        f'<a href="#chapter-{_e(chapter["key"])}">{chapter["number"]:02d} {_e(chapter["title"])}</a>'
        for chapter in ctx["published"]
    )
    return (
        '<nav class="report-nav no-print" aria-label="报告章节导航">'
        '<span class="nav-label">章节</span>'
        f"{links}"
        '<a href="#appendix">附录：方法与证据</a>'
        '<a class="nav-top" href="#main-content">回到顶部</a>'
        "</nav>"
    )


def _chapter_html(ctx: Mapping[str, Any], chapter: Mapping[str, Any]) -> str:
    question = (
        f'<p class="chapter-question">{_e(chapter["question"])}</p>'
        if chapter["question"]
        else ""
    )
    intro = f'<p class="chapter-lead">{_e(chapter["intro"])}</p>' if chapter["intro"] else ""
    panels = "".join(
        _render_panel(ctx, panel, chapter) for panel in chapter["panels"]
    )
    return (
        f'<section class="chapter portfolio-chapter" id="chapter-{_e(chapter["key"])}">'
        '<div class="chapter-head">'
        f'<span class="chapter-no">{chapter["number"]:02d}</span>'
        f'<div><h2>{_e(chapter["title"])}</h2>{question}</div></div>'
        f"{intro}{panels}</section>"
    )


def _gaps_html(ctx: Mapping[str, Any]) -> str:
    items: list[str] = []
    for chapter in ctx["skipped"]:
        question = f"：{_e(chapter['question'])}" if chapter["question"] else ""
        items.append(
            f"<li><b>{_e(chapter['title'])}</b>{question}。没有可用证据，未写入正文。</li>"
        )
    for panel in ctx["placeholder_panels"]:
        items.append(
            f"<li><b>{_e(panel['title'])}</b>：没有结论、计数或来源，未进入正文。</li>"
        )
    for panel, target in ctx["unresolved_refs"]:
        items.append(
            f"<li><b>{_e(panel['title'])}</b>：引用项（{_e(target)}）不在本次发布中。</li>"
        )
    for key in ctx["missing_cohorts"]:
        items.append(f"<li>客群引用（{_e(key)}）在冻结报告中不存在。</li>")
    for panel in ctx["source_gaps"]:
        items.append(
            f"<li><b>{_e(panel['title'])}</b>：没有字段来源，结论不能作为可复核事实引用。</li>"
        )
    if not items:
        return (
            '<div class="appendix-section"><h3 id="appendix-gaps">未覆盖与口径缺口</h3>'
            "<p>各章均有可用证据；字段级未知与未查见各面板数据表及冻结覆盖记录。</p></div>"
        )
    return (
        '<div class="appendix-section"><h3 id="appendix-gaps">未覆盖与口径缺口</h3>'
        f'<ul class="gap-list">{"".join(items)}</ul></div>'
    )


def _method_rows(view: ReportView) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    if view.confirmed_subjects:
        rows.append(("独立主体 N", f"{view.confirmed_subjects} 家（按主体去重）"))
    if view.input_rows:
        rows.append(("原名单行", f"{view.input_rows} 行；重复行不重复计入 N"))
    if view.list_label:
        rows.append(("名单性质", view.list_label))
    if view.business:
        rows.append(("业务 / 产品", view.business))
    if view.goal:
        rows.append(("研究目标", view.goal))
    if view.period:
        rows.append(("观察期", view.period))
    as_of = plain_text(view.subject.get("as_of"))
    if as_of:
        rows.append(("资料截至", as_of))
    evidence_range = _date_range(
        view.source.get("evidence_acquired_from"),
        view.source.get("evidence_acquired_to"),
    )
    if evidence_range:
        rows.append(("证据取得", evidence_range))
    if view.generated_display or view.generated_at:
        rows.append(("编制时间", view.generated_display or view.generated_at))
    source_generated = plain_text(view.source.get("source_generated_at"))
    if source_generated and source_generated != plain_text(view.generated_at):
        rows.append(("原稿冻结时间", display_datetime(source_generated)))
    analysis_mode = plain_text(view.source.get("analysis_mode"))
    if analysis_mode:
        rows.append(("分析模式", analysis_mode))
    if view.snapshot_id:
        rows.append(("结果快照", view.snapshot_id))
    if view.run_key:
        rows.append(("运行批次", view.run_key))
    if plain_text(view.title) and plain_text(view.title) != PORTFOLIO_TITLE:
        rows.append(("原报告标题", plain_text(view.title)))
    edition = plain_text(view.source.get("analysis_edition"))
    if edition:
        rows.append(("分析版本", edition))
    source_sha = plain_text(view.source.get("source_file_sha256"))
    if source_sha:
        rows.append(("源文件摘要", source_sha))
    if view.digest:
        rows.append(("冻结内容摘要", view.digest))
    if view.complete is not None:
        rows.append(
            ("完整性", "完整" if view.complete is True else ("部分覆盖" if view.complete is False else UNKNOWN))
        )
    return rows


def _method_html(view: ReportView) -> str:
    rows = _method_rows(view)
    body = "".join(
        f"<div>{_e(label)}</div><div>{_e(value)}</div>" for label, value in rows
    )
    return (
        '<div class="appendix-section"><h3 id="appendix-method">方法与统计口径</h3>'
        '<p class="appendix-lead">N 是本批独立主体数；A 是该项适用主体数；K 是字段可判断主体数；'
        "H 是满足条件的企业数，H≤K≤A≤N。多标签逐值计企业数，不求和；"
        "未知、未查、空返回与真实零分列，没有分母不报比例。"
        "注册地是登记信息，不等于实际经营、销售或项目地点。</p>"
        f'<div class="kv">{body}</div></div>'
    )


def _unique_sources(ctx: Mapping[str, Any]) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for chapter in ctx["published"]:
        for panel in chapter["panels"]:
            for source in panel["sources"]:
                key = (source.get("product_id", ""), source.get("source_field", ""))
                if key in seen:
                    continue
                seen.add(key)
                result.append(source)
    return result


def _sources_html(ctx: Mapping[str, Any]) -> str:
    sources = _unique_sources(ctx)
    body = _source_list(sources) if sources else (
        '<p class="empty-line">正文没有可列的字段来源；不补造产品名或字段。</p>'
    )
    return (
        '<div class="appendix-section"><h3 id="appendix-sources">正文引用的字段来源</h3>'
        '<p class="appendix-lead">按产品与字段去重，只列正文实际引用的来源。</p>'
        f"{body}</div>"
    )


def _evidence_table(ctx: Mapping[str, Any], subject_id: str) -> str:
    bucket = ctx["evidence_index"].get(subject_id) or {}
    if not bucket:
        return '<p class="empty-line">本主体在冻结报告中没有字段级证据记录。</p>'
    rows = sorted(
        bucket.values(),
        key=lambda item: (-int(item["total"]), item["product_name"], item["source_field"]),
    )
    body = "".join(
        "<tr>"
        f'<td>{_e(item["product_name"])}<br><code class="source-id">{_e(item["product_id"])}</code></td>'
        f'<td>{_e(item["source_field"] or "未标注")}</td>'
        f'<td class="num">{_e(item["total"])}</td>'
        f'<td class="num">{_e(item["observed"])}</td>'
        "</tr>"
        for item in rows
    )
    return (
        '<div class="table-block"><div class="table-caption"><span class="table-no">字段</span>'
        '<span class="table-title">字段级证据汇总（按产品 + 字段）</span></div>'
        '<div class="table-wrap"><table>'
        '<caption class="sr-only">字段级证据汇总</caption>'
        "<thead><tr><th>产品</th><th>字段</th><th>记录数</th><th>状态为已观察</th></tr></thead>"
        f"<tbody>{body}</tbody></table></div></div>"
    )


def _subject_cards_html(ctx: Mapping[str, Any]) -> str:
    view = ctx["view"]
    risk_dual_root = view.core.get("risk_dual_track")
    risk_by_sid = {
        plain_text(item.get("subject_id")): item
        for item in ((risk_dual_root.get("enterprises") or ()) if isinstance(risk_dual_root, Mapping) else ())
        if isinstance(item, Mapping) and plain_text(item.get("subject_id"))
    }
    cards: list[str] = []
    for subject_id in ctx["subject_order"]:
        profile = ctx["profile_by_id"].get(subject_id, {})
        name = ctx["name_by_id"].get(subject_id) or subject_id
        industry = plain_text(profile.get("industry")) or UNKNOWN
        size = plain_text(profile.get("size")) or UNKNOWN
        location = plain_text(profile.get("location")) or UNKNOWN
        meta_parts = [industry, size, location]
        meta = " · ".join(part for part in meta_parts if part and part != UNKNOWN)
        details: list[tuple[str, str]] = [
            ("主体 ID", subject_id),
            ("登记行业", industry),
            ("规模（enterpriseSize）", size),
        ]
        headcount = plain_text(profile.get("headcount_band"))
        if headcount:
            details.append(("人员区间", headcount))
        details.append(("注册地", location))
        classification = plain_text(profile.get("enterprise_classification"))
        if classification:
            details.append(("来源分类", classification))
        found_time = plain_text(profile.get("found_time"))
        if found_time:
            details.append(("成立时间", found_time))
        keywords = [text for text in profile.get("keywords") or [] if plain_text(text)]
        if keywords:
            details.append(("业务关键词（来源原词）", "；".join(keywords[:12]) + (" 等" if len(keywords) > 12 else "")))
        evidence_count = _count(profile.get("evidence_count"))
        if evidence_count is not None:
            details.append(("画像证据记录", f"{evidence_count} 条"))
        risk_dual = risk_by_sid.get(subject_id) or (
            profile.get("risk_dual_track") if isinstance(profile, Mapping) else None
        )
        risk_dual_html = ""
        if isinstance(risk_dual, Mapping) and risk_dual.get("evaluated"):
            tier_label = plain_text(risk_dual.get("tier_label"))
            if tier_label:
                details.append(("风险时效分层", tier_label))
            risk_dual_html = render_risk_dual_track_html(risk_dual)
        kv = "".join(
            f"<div>{_e(label)}</div><div>{_e(value)}</div>" for label, value in details
        )
        memberships = []
        for cohort in ctx["cohort_memberships"].get(subject_id, []):
            key = plain_text(cohort.get("cohort_key"))
            title = plain_text(cohort.get("title")) or key
            if key:
                memberships.append(
                    f'<a href="#{_e(_cohort_anchor(key))}">{_e(title)}</a>'
                )
        membership_html = (
            '<p class="subject-cohorts"><b>所在客群</b>：'
            + "、".join(memberships)
            + "</p>"
            if memberships
            else ""
        )
        stub = (
            '<p class="proof-warning">该主体只在证据或客群列表中出现，冻结画像没有企业档案；'
            "不补写行业、规模或地点。</p>"
            if not profile
            else ""
        )
        cards.append(
            f'<details class="subject-card" id="{_e(_subject_anchor(subject_id))}">'
            f'<summary><span class="subject-name">{_e(name)}</span>'
            f'<span class="subject-meta">{_e(meta or "画像字段未提供")}</span></summary>'
            f'<div class="subject-body">{stub}<div class="kv">{kv}</div>'
            f'{risk_dual_html}{membership_html}<div class="subject-evidence"><h4>字段证据索引</h4>'
            f'{_evidence_table(ctx, subject_id)}</div></div></details>'
        )
    if not cards:
        return (
            '<div class="appendix-section"><h3 id="appendix-subjects">企业明细与字段证据</h3>'
            '<p class="empty-line">本次没有可索引的独立主体。</p></div>'
        )
    return (
        f'<div class="appendix-section"><h3 id="appendix-subjects">企业明细与字段证据（{len(cards)} 家）</h3>'
        '<p class="appendix-lead">展开可看画像字段与证据索引；业务词是来源原词，'
        "未列出的词不代表不存在。完整原值、业务时间与状态见冻结报告。</p>"
        f'<div class="subject-roster">{"".join(cards)}</div></div>'
    )


def _privacy_html() -> str:
    return (
        '<div class="appendix-section"><h3 id="appendix-privacy">来源、隐私与使用边界</h3>'
        '<ul class="gap-list">'
        "<li>只使用授权名单内企业的公开字段、主体 ID 与冻结统计，不含联系人、"
        "CRM 金额、备注、凭证、账户或交易流水。</li>"
        "<li>企业名称与主体 ID 仅用于回到字段证据，不构成对外披露授权；"
        "结论不涉及采购、资金归属、余额或成交概率，也不构成授信或信用评分。</li>"
        "<li>本页由同一份冻结 JSON 渲染，不发起上游请求，不重新取数。</li>"
        "</ul></div>"
    )


def _appendix_html(ctx: Mapping[str, Any]) -> str:
    view = ctx["view"]
    return (
        '<section class="appendix" id="appendix">'
        '<div class="appendix-head"><span class="appendix-no">附录</span>'
        "<div><h2>方法与证据</h2>"
        '<p class="chapter-question">复核正文结论、统计口径与字段来源。</p>'
        "</div></div>"
        f'{_gaps_html(ctx)}{_method_html(view)}{_sources_html(ctx)}'
        f'{_subject_cards_html(ctx)}{_privacy_html()}'
        "</section>"
    )


def _footer_html(ctx: Mapping[str, Any], *, workbook_href: str | None) -> str:
    view = ctx["view"]
    pieces = [
        '<footer class="portfolio-footer">',
    ]
    if workbook_href:
        pieces.append(
            f'<p class="basic-foot">配套明细：<a href="{_e(workbook_href)}">'
            f"《{_e(_WORKBOOK_LABEL)}》Excel</a></p>"
        )
    else:
        pieces.append(
            '<p class="basic-foot">本次未生成配套 Excel；逐行数据、成员与字段证据见本页展开项'
            "与冻结报告 JSON。</p>"
        )
    if view.digest:
        pieces.append(
            f'<p class="basic-foot">冻结内容摘要：<span class="digest">{_e(view.digest)}</span></p>'
        )
    print_targets = "电子版"
    if workbook_href:
        print_targets += "、配套 Excel"
    print_targets += " 或冻结报告 JSON"
    pieces.append(
        '<p class="print-only table-note">打印版保留结论、图表与来源摘要；'
        f"逐行数据、成员与字段证据见{print_targets}。</p>"
    )
    pieces.append("</footer>")
    return "".join(pieces)


# --------------------------------------------------------------------------- #
# HTML document
# --------------------------------------------------------------------------- #


PORTFOLIO_CSS = r"""
.skip-link{position:absolute;left:-9999px;top:0;background:#102a43;color:#fff;padding:8px 12px;z-index:100}
.skip-link:focus{left:12px}
a:focus-visible,summary:focus-visible{outline:2px solid #0b5ca8;outline-offset:2px}
.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
.portfolio-edition{width:min(210mm,calc(100% - 30px))}
.portfolio-cover .cover-main{padding-top:20mm}
.portfolio-cover .cover-top{justify-content:flex-end}
.cover-scope{margin-top:14px}
.report-nav{display:flex;flex-wrap:wrap;gap:4px 14px;align-items:baseline;margin:18px 0 4px;padding:9px 12px;
  border:1px solid var(--line);border-top:3px solid var(--navy);background:#fbfdff;
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-size:11px;line-height:1.6}
.report-nav .nav-label{color:var(--teal);font-weight:800;letter-spacing:.08em}
.report-nav a{color:#334155}
.report-nav .nav-top{margin-left:auto;color:var(--muted)}
.chapter-question{color:#475569;font-size:12.5px;line-height:1.7;margin:4px 0 0}
.chapter-lead{font-size:13.5px;line-height:1.9;margin:0 0 14px;text-align:justify}
.portfolio-chapter [id],.appendix [id]{scroll-margin-top:70px}
.portfolio-panel{border-top:1px solid var(--line);padding:16px 0 6px;margin:6px 0 0;break-inside:auto}
.portfolio-panel:first-of-type{border-top:0}
.panel-head{display:flex;justify-content:space-between;gap:12px;align-items:flex-start;margin:0 0 6px}
.panel-eyebrow{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-size:9.5px;font-weight:800;letter-spacing:.1em;color:var(--teal);margin:0 0 2px}
.panel-head h3{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--navy);font-size:17px;line-height:1.45;margin:0;font-weight:800}
.panel-finding{font-size:15px;line-height:1.8;margin:3px 0 8px;color:#173f5f;font-weight:600}
.panel-limit{font-size:12px;line-height:1.7;color:#475569;margin:7px 0}
.portfolio-chart{border:1px solid var(--line);background:#fbfdff;padding:10px 12px 7px;margin:8px 0 8px;break-inside:avoid}
.portfolio-chart figcaption{display:flex;justify-content:flex-end;gap:12px;align-items:baseline;margin:0 0 4px}
.portfolio-chart .chart-link{font-size:12px;color:var(--blue);white-space:nowrap}
.portfolio-chart .chart-note{font-size:12px;line-height:1.6;color:#475569;margin:6px 0 0}
.chart-box{height:auto}
.chart-scroll{min-width:0;overflow-x:auto;overscroll-behavior-inline:contain;touch-action:pan-x pan-y}
.chart-scroll:focus-visible{outline:2px solid var(--blue);outline-offset:1px}
.chart-scroll .chart-box{min-width:var(--matrix-width)}
.chart-scroll .chart-canvas *{touch-action:pan-x pan-y !important}
.chart-scale{display:flex;align-items:center;justify-content:center;gap:8px;margin:9px 0 4px;color:#334155;font-size:12px}
.chart-scale [aria-hidden]{width:96px;height:9px;border:1px solid #c5d9ea;print-color-adjust:exact}
.chart-swipe{display:none;margin-right:auto;color:#475569;font-size:12px}
@media screen and (max-width:860px){.chart-swipe{display:inline}}
@media screen and (max-width:620px){
  .chart-scroll-compact .chart-box{min-width:var(--matrix-compact-width)}
}
@media screen and (min-width:390px) and (max-width:620px){
  .chart-swipe-compact{display:none}
}
.panel-source-line{font-size:10.3px;line-height:1.65;color:var(--muted);margin:6px 0 0;overflow-wrap:anywhere}
.proof{margin:8px 0 4px;border:1px solid #dbe7f3;background:#f8fbfe;padding:7px 10px;font-size:10.5px}
.proof>summary{cursor:pointer;color:var(--blue);font-weight:700;font-size:10.8px;
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.proof-body{padding-top:7px}
.proof .table-block{margin:4px 0 9px}
.proof .table-caption{display:none}
.proof .table-wrap{border-color:#cdd9e6}
.proof table{font-size:9.4px}
.proof thead th{padding:4px 4px}
.proof tbody td{padding:3px 4px}
.proof-section{margin:8px 0 0;border-top:1px solid #dbe7f3;padding-top:7px}
.proof-section h4,.subject-evidence h4{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--teal);font-size:10.5px;margin:0 0 5px;font-weight:800}
.source-list{list-style:none;padding:0;margin:0;display:grid;grid-template-columns:1fr;gap:3px}
.source-list li{border-bottom:1px solid #e6eef6;padding:3px 0;font-size:10.2px;line-height:1.6;overflow-wrap:anywhere}
.source-product{font-weight:700;color:var(--navy)}
.source-id{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:8.7px;color:#64748b;margin-left:5px}
.source-field{display:inline-block;margin-left:7px;color:#334155;background:#eef4fa;padding:0 4px}
.proof-warning{font-size:10.2px;line-height:1.6;color:#7c4a03;background:#fff8eb;border-left:3px solid var(--gold);
  padding:5px 8px;margin:6px 0}
.proof-period{font-size:10px;color:#475569;margin:5px 0 0;line-height:1.6}
.row-members{margin:4px 0;border-top:1px dotted #cbd5e1;padding-top:4px}
.row-members>summary{cursor:pointer;color:#334155;font-size:10.3px;line-height:1.55}
.member-list{list-style:none;padding:3px 0 0 0;margin:0;display:flex;flex-wrap:wrap;gap:3px 11px}
.member-list li{font-size:10.2px;line-height:1.55;max-width:100%}
.member-link{color:var(--blue);text-decoration:none;border-bottom:1px dotted #9dc3e6;overflow-wrap:anywhere}
.panel-jump{font-size:12px;line-height:1.7;margin:6px 0 0;color:#334155}
.panel-jump a{font-weight:700}
.panel-jump.gap{color:#7c4a03;background:#fff8eb;border-left:3px solid var(--gold);padding:5px 8px}
.panel-summary{border-left:4px solid var(--teal);padding-left:12px}
.panel-gap{font-size:10.5px;color:#7c4a03;background:#fff8eb;padding:5px 8px;margin:6px 0}
.cohort-card{border:1px solid #b9e6d7;border-top:4px solid var(--teal);background:#fbfffd;padding:16px 18px;margin:16px 0;
  break-inside:avoid}
.cohort-head{display:flex;justify-content:space-between;gap:12px;align-items:flex-start;margin:0 0 6px}
.cohort-kicker{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-size:9.5px;font-weight:800;letter-spacing:.1em;color:var(--teal);margin:0 0 2px}
.cohort-head h4{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--navy);font-size:17px;line-height:1.45;margin:0;font-weight:800}
.cohort-def{font-size:12.3px;line-height:1.8;margin:5px 0;color:#334155}
.cohort-def b{color:var(--navy)}
.cohort-meta{font-size:10.5px;color:var(--muted);margin:5px 0 0;line-height:1.6}
.cohort-note{font-size:10.8px;line-height:1.7;color:#475569;margin:5px 0 0}
.cohort-section{margin:9px 0 0;border-top:1px solid #d7efe7;padding-top:7px}
.cohort-section h4{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--teal);font-size:10.5px;margin:0 0 4px;font-weight:800}
.cohort-section ul,.cohort-questions ul{margin:3px 0 0;padding-left:16px}
.cohort-section li,.cohort-questions li{font-size:11px;line-height:1.7;margin:2px 0;color:#334155}
.cohort-reps{font-size:11.3px;line-height:1.75;margin:2px 0 0}
.cohort-rep-why{margin:4px 0 0;font-size:10.5px}
.cohort-rep-why summary{cursor:pointer;color:var(--blue);font-weight:700}
.cohort-rep-why ul{margin:3px 0 0;padding-left:16px}
.cohort-rep-why li{font-size:10.5px;line-height:1.7;color:#334155}
.cohort-questions{margin:8px 0 0;border-top:1px solid #d7efe7;padding-top:5px;font-size:10.8px}
.cohort-questions summary{cursor:pointer;color:var(--blue);font-weight:700}
.cohort-def-source{margin:5px 0 0;font-size:10.2px}
.cohort-def-source summary{cursor:pointer;color:var(--blue);font-weight:700}
.cohort-def-source .source-list{margin-top:3px}
.cohort-coverage{font-size:10.5px;color:var(--muted);line-height:1.65;margin:7px 0 0}
.cohort-members{margin:8px 0 0;border-top:1px solid #d7efe7;padding-top:5px;font-size:10.8px}
.cohort-members summary{cursor:pointer;color:var(--blue);font-weight:700}
.appendix{margin:32px 0 0;padding-top:8px;border-top:4px solid var(--navy)}
.appendix-head{display:flex;gap:12px;align-items:flex-start;border-bottom:2px solid var(--navy);padding-bottom:8px;margin-bottom:12px}
.appendix-no{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:#fff;background:var(--navy2);font-size:10px;font-weight:800;line-height:1.6;padding:2px 7px;white-space:nowrap}
.appendix-head h2{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--navy);font-size:21px;line-height:1.35;margin:0;font-weight:800}
.appendix-section{margin:18px 0 0}
.appendix-section h3{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--navy);font-size:14.5px;line-height:1.5;margin:0 0 6px;font-weight:800;border-left:4px solid var(--teal);padding-left:8px}
.appendix-lead{font-size:11.5px;line-height:1.75;color:#475569;margin:0 0 8px}
.gap-list{margin:5px 0 0;padding-left:18px}
.gap-list li{font-size:11.4px;line-height:1.75;margin:3px 0;color:#334155}
.subject-roster{display:grid;grid-template-columns:1fr;gap:5px}
.subject-card{border:1px solid var(--line);background:#fbfdff;padding:6px 9px;break-inside:auto}
.subject-card>summary{cursor:pointer;display:flex;justify-content:space-between;gap:10px;align-items:baseline}
.subject-name{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-weight:800;color:var(--navy);font-size:11.8px;line-height:1.55}
.subject-meta{font-size:10px;color:var(--muted);line-height:1.5;text-align:right;overflow-wrap:anywhere}
.subject-body{padding-top:6px}
.subject-body .kv div{font-size:10px;padding:4px 7px}
.subject-cohorts{font-size:10.5px;line-height:1.7;color:#334155;margin:6px 0 0}
.subject-note{font-size:9.8px;line-height:1.6;color:var(--muted);margin:5px 0 0}
.subject-evidence{margin:8px 0 0}
.portfolio-footer{margin:28px 0 0;padding-top:10px;border-top:1px solid var(--line)}
@media screen{
  .portfolio-edition.page{width:min(980px,calc(100% - 32px));padding:36px clamp(18px,5vw,64px) 48px}
  .portfolio-edition .cover{min-height:0;padding-bottom:0}
  .portfolio-edition .cover-main{padding-top:24px}
  .portfolio-edition .cover-foot{margin-top:18px}
  .portfolio-edition .panel-finding{font-size:15px}
  .portfolio-edition .report-nav{position:sticky;top:0;z-index:20;box-shadow:0 4px 10px rgba(16,42,67,.06)}
  .portfolio-edition .member-list li{font-size:11px}
}
@media screen and (max-width:700px){
  .portfolio-edition.page{width:100%;margin:0;padding:18px 14px 32px;border:0;border-radius:0;box-shadow:none}
  .panel-head{display:block}
  .subject-card>summary{display:block}
  .subject-meta{display:block;text-align:left}
}
@media print{
  .portfolio-edition{width:auto}
  .report-nav,.skip-link,.download-link{display:none !important}
  .portfolio-cover{break-after:page}
  .portfolio-panel{break-inside:auto}
  .panel-finding{font-size:10.5pt}
  .panel-head h3{font-size:13pt}
  .portfolio-chart,.cohort-card,.panel-limit{break-inside:avoid}
  .proof,.chart-link,.chart-swipe{display:none !important}
  .chart-scroll{overflow:visible}
  .chart-scroll .chart-box{min-width:0}
  .portfolio-chart .chart-note{font-size:8.5pt}
  .panel-source-line{display:block !important;font-size:8pt;color:#475569}
  .subject-roster{display:block}
  .subject-card{break-inside:avoid;margin:2mm 0}
  .subject-evidence,.subject-body .table-block,.subject-cohorts{display:none !important}
  .cohort-card{background:#fff}
  .appendix{break-before:page}
  .print-source-note{display:block !important}
}
.print-source-note{display:none}
"""


def _strings(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, Mapping):
        text = _text(value)
        return [text] if text else []
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        result: list[str] = []
        for item in value:
            text = _text(item)
            if text:
                result.append(text)
        return result
    text = _text(value)
    return [text] if text else []


def _score_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def _score_text(value: Any) -> str:
    number = _score_number(value)
    if number is None:
        return "未提供分数"
    text = str(int(number)) if number.is_integer() else f"{number:.3f}".rstrip("0").rstrip(".")
    return f"{text} / 100"


_STATUS_LABELS = {
    "observed": "已记录业务资料",
    "available": "已记录业务资料",
    "complete": "业务资料完整",
    "partial": "业务资料不完整",
    "no_data": "无可用业务资料",
    "not_recorded": "未记录业务资料",
    "not_found": "未查到业务资料",
    "insufficient": "资料不足",
    "insufficient_data": "资料不足",
    "unknown": "状态未知",
}


def _business_status(profile: Mapping[str, Any]) -> str:
    raw = plain_text(profile.get("status"))
    if raw:
        return _STATUS_LABELS.get(raw.casefold(), raw)
    return "已记录业务资料" if _business_profile_has_content(profile) else "无可用业务资料"


def _business_profile_has_content(profile: Mapping[str, Any]) -> bool:
    return any(
        profile.get(key)
        for key in ("overview", "directions", "features", "evidence")
    )


_EMPTY_BUSINESS_STATUSES = {
    "未识别出具体业务",
    "无可用业务资料",
    "未记录业务资料",
    "未查到业务资料",
    "资料不足",
    "未发布业务识别记录",
}


def _business_is_empty(profile: Mapping[str, Any] | None) -> bool:
    if profile is None:
        return True
    return (_business_status(profile) in _EMPTY_BUSINESS_STATUSES
            or not _business_profile_has_content(profile))


def _business_profile_anchor(subject_id: Any) -> str:
    return "business-profile-" + _slug(subject_id)


def _business_list_block(title: str, values: Sequence[str], empty: str) -> str:
    if values:
        body = '<ul>' + "".join(f"<li>{_e(value)}</li>" for value in values) + "</ul>"
    else:
        body = f'<p class="business-ledger-empty">{_e(empty)}</p>'
    return f'<div class="business-ledger-block"><h5>{_e(title)}</h5>{body}</div>'


def _business_evidence_html(profile: Mapping[str, Any]) -> str:
    items = profile.get("evidence")
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        items = []
    if not items:
        return (
            '<div class="business-ledger-block"><h5>逐条证据</h5>'
            '<p class="business-ledger-empty">没有逐条证据片段；空列表表示本批未记录，'
            '不代表企业没有业务。</p></div>'
        )
    blocks = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        feature = _text(item.get("feature")) or "未标注特征"
        source = _text(item.get("source"))
        date = _date_only(item.get("date"))
        quote = _text(item.get("quote"))
        ids = _ids(item.get("evidence_ids"))
        ids_text = ""
        if ids:
            shown_ids = ids[:4]
            ids_text = "、".join(_e(eid) for eid in shown_ids)
            if len(ids) > len(shown_ids):
                ids_text += f' 等 {len(ids)} 条'
        included = item.get("included")
        state = ("计入相似度" if included is True
                 else "未计入相似度" if included is False else "计入状态未标注")
        meta = [f'<span class="business-evidence-feature">{_e(feature)}</span>']
        if source:
            meta.append(f'<span>来源：{_e(source)}</span>')
        if date:
            meta.append(f'<span>日期：{_e(date)}</span>')
        meta.append(f'<span>{_e(state)}</span>')
        quote_html = f'<blockquote class="business-evidence-quote">{_e(quote)}</blockquote>' if quote else ""
        ids_html = (
            f'<p class="business-evidence-ids">证据编号：{ids_text}</p>' if ids_text else ""
        )
        blocks.append(
            '<li class="business-evidence-item">'
            f'<div class="business-evidence-head">{"".join(meta)}</div>'
            f'{quote_html}{ids_html}</li>'
        )
    if not blocks:
        return (
            '<div class="business-ledger-block"><h5>逐条证据</h5>'
            '<p class="business-ledger-empty">证据记录格式无法识别，未在页面补造。</p></div>'
        )
    return (
        '<div class="business-ledger-block"><h5>逐条证据</h5>'
        f'<ul class="business-evidence-list">{"".join(blocks)}</ul></div>'
    )


def _business_neighbors_html(
    ctx: Mapping[str, Any],
    profile: Mapping[str, Any],
    ledger_ids: set[str],
) -> str:
    items = profile.get("neighbors")
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        items = []
    parsed = []
    seen: set[tuple[str, str]] = set()
    for index, item in enumerate(items):
        if not isinstance(item, Mapping):
            continue
        subject_id = plain_text(item.get("subject_id"))
        pair_id = _text(item.get("pair_id"))
        key = (subject_id, pair_id)
        if key in seen:
            continue
        seen.add(key)
        parsed.append((_score_number(item.get("score")), index, item))
    parsed.sort(key=lambda entry: (-(entry[0] if entry[0] is not None else float("-inf")), entry[1]))
    if not parsed:
        return (
            '<div class="business-ledger-block"><h5>最相近的名单内企业</h5>'
            '<p class="business-ledger-empty">没有已确认的相似企业记录；空列表只说明本批未记录，'
            '不等于与所有企业都不相似。</p></div>'
        )
    blocks = []
    for _, _, item in parsed:
        subject_id = plain_text(item.get("subject_id"))
        name = (_text(item.get("enterprise_name")) or ctx["name_by_id"].get(subject_id)
                or subject_id or "未标注主体")
        if subject_id and subject_id in ledger_ids:
            anchor = _business_profile_anchor(subject_id)
        elif subject_id and subject_id in ctx["profile_by_id"]:
            anchor = _subject_anchor(subject_id)
        else:
            anchor = ""
        if anchor:
            name_html = (f'<a class="business-neighbor-link" href="#{_e(anchor)}" '
                         f'title="主体 {_e(subject_id)}">{_e(name)}</a>')
        else:
            name_html = f'<span>{_e(name)}</span>'
        shared = _strings(item.get("shared"))
        level = _text(item.get("evidence_level"))
        pair_id = _text(item.get("pair_id"))
        score_number = _score_number(item.get("score"))
        score_attr = (f' data-score="{_e(repr(score_number))}"'
                      if score_number is not None else "")
        meta = [f'共同特征：{_e("、".join(shared) or "未提供")}',
                f'证据级别：{_e(level or "未标注")}']
        if pair_id:
            meta.append(f'配对：{_e(pair_id)}')
        blocks.append(
            "<li>"
            f'<div class="business-neighbor-main">{name_html}'
            f'<span class="business-neighbor-score"{score_attr}>'
            f'相似度 {_e(_score_text(item.get("score")))}</span></div>'
            f'<span class="business-neighbor-meta">{"；".join(meta)}</span></li>'
        )
    return (
        '<div class="business-ledger-block"><h5>最相近的名单内企业（按分数排序）</h5>'
        f'<ol class="business-neighbor-list" role="list">{"".join(blocks)}</ol></div>'
    )


def _business_profile_body(
    ctx: Mapping[str, Any],
    profile: Mapping[str, Any] | None,
    ledger_ids: set[str],
    subject_id: str,
) -> str:
    body_subject = plain_text(profile.get("subject_id")) if profile else subject_id
    body_subject = body_subject or subject_id or "未标注"
    evidence_link = (
        f'<a class="article-ref" href="#{_e(_subject_anchor(body_subject))}">'
        '企业画像与字段证据</a>'
        if body_subject != "未标注" else ""
    )
    meta = ('<p class="business-ledger-hint">主体 ID：'
            f'<code>{_e(body_subject)}</code>{("　" + evidence_link) if evidence_link else ""}</p>')
    if profile is None:
        return (
            '<div class="business-ledger-body">'
            f'{meta}'
            '<p class="business-ledger-empty">本企业未发布业务识别记录。空记录不等于没有业务，'
            '也不参与相似度比较；不能把资料缺口当作与所有企业都不相似。</p></div>'
        )
    overview = _text(profile.get("overview"))
    directions = _strings(profile.get("directions"))
    features = _strings(profile.get("features"))
    alternatives = _strings(profile.get("alternatives"))
    source_notes = _strings(profile.get("source_notes"))
    parts = [
        '<div class="business-ledger-body">',
        meta,
    ]
    parts.append(
        '<div class="business-ledger-block"><h5>业务概览</h5>'
        f'<p>{_e(overview) if overview else "未记录业务概览；空值表示本批未记录，不代表企业没有业务。"}</p></div>'
    )
    parts.append(_business_list_block(
        "业务方向", directions,
        "未记录可识别的业务方向；不补造产品、服务或经营模式。",
    ))
    parts.append(_business_list_block(
        "用于相似度比较的特征", features,
        "没有可参与相似度比较的特征；不给出相似分，也不把空列表当作与所有企业都不相似。",
    ))
    parts.append(_business_evidence_html(profile))
    parts.append(_business_list_block(
        "其他已观察但未计分的字段", alternatives,
        "没有记录其他已观察但未计分的字段。",
    ))
    parts.append(_business_list_block(
        "来源说明", source_notes,
        "未记录来源说明；具体字段与原文见配套 Excel 和冻结证据。",
    ))
    parts.append(_business_neighbors_html(ctx, profile, ledger_ids))
    parts.append("</div>")
    return "".join(parts)


def _business_ledger_html(ctx: Mapping[str, Any], workbook_href: str | None) -> str:
    raw = ctx["view"].core.get("business_similarity")
    if not isinstance(raw, Mapping):
        return ""
    raw_profiles = raw.get("profiles")
    if not isinstance(raw_profiles, Sequence) or isinstance(raw_profiles, (str, bytes)):
        raw_profiles = []
    profile_by_subject: dict[str, dict[str, Any]] = {}
    for item in raw_profiles:
        if not isinstance(item, Mapping):
            continue
        subject_id = plain_text(item.get("subject_id"))
        if subject_id and subject_id not in profile_by_subject:
            profile_by_subject[subject_id] = dict(item)
    subject_ids = [
        subject_id for subject_id in ctx["subject_order"]
        if subject_id in ctx["profile_by_id"]
    ]
    ledger_ids = set(subject_ids)
    rows = []
    for subject_id in subject_ids:
        profile = profile_by_subject.get(subject_id)
        name = ctx["name_by_id"].get(subject_id) or subject_id
        if profile is None:
            status = "未发布业务识别记录"
            brief = "未记录业务方向与相似客户；空记录不等于没有业务"
        else:
            status = _business_status(profile)
            directions = _strings(profile.get("directions"))
            features = _strings(profile.get("features"))
            brief = "未记录业务方向"
            if directions:
                shown = "、".join(directions[:3])
                brief = ("业务方向：" + shown +
                         (f" 等 {len(directions)} 项" if len(directions) > 3 else ""))
            brief += (f"；计分特征 {len(features)} 项" if features else "；无计分特征")
        empty_class = " is-empty" if _business_is_empty(profile) else ""
        rows.append(
            f'<li><details class="business-ledger-row{empty_class}" '
            f'id="{_e(_business_profile_anchor(subject_id))}" '
            f'data-subject-id="{_e(subject_id)}">'
            f'<summary><span class="business-ledger-name">{_e(name)}</span>'
            f'<span class="business-ledger-status">{_e(status)}</span>'
            f'<span class="business-ledger-brief">{_e(brief)}</span></summary>'
            f'{_business_profile_body(ctx, profile, ledger_ids, subject_id)}'
            "</details></li>"
        )
    excel = ""
    if workbook_href:
        file_name = workbook_href.rsplit("/", 1)[-1] or workbook_href
        excel = (f'完整原始记录、全部证据编号与邻居配对可在<a href="{_e(workbook_href)}">'
                 f'配套 Excel（{_e(file_name)}）</a>的「逐企业务」「业务相似对」工作表中复核。')
    else:
        excel = ("完整原始记录、全部证据编号与全部相似配对已留存于同目录冻结结构化数据（report.json）中，"
                 "核心汇总已同步收录于配套 Word 专报；本附录不重新取数。")
    empty_count = sum(
        1 for subject_id in subject_ids
        if _business_is_empty(profile_by_subject.get(subject_id))
    )
    hint = (
        f'共 {len(subject_ids)} 家，默认只显示一行摘要；展开可看业务概览、业务方向、'
        '用于比较的特征、逐条证据片段、其他已观察字段、来源说明与相似客户。'
        f'其中 {empty_count} 家按当前资料未能识别具体业务，仍各占一行；'
        '空记录不等于没有业务，也不参与相似度比较。'
        '相似度按共享项 ÷ 两家合计的不同项 × 100 排列，只表示已观察计分特征的重合，'
        '不代表需求、交易或价值；证据级别只描述佐证来源，不参与分数。'
        '企业名、方向、特征和证据摘要都是页面正文，可直接用浏览器页内查找（Ctrl+F / ⌘F）。'
    )
    empty = (
        '<p class="business-ledger-empty">冻结名单中没有可索引的独立主体。</p>'
        if not subject_ids else ""
    )
    return (
        '<details class="article-evidence-group business-ledger-group">'
        f'<summary>逐企业务与相似客户（{len(subject_ids)} 家）</summary>'
        '<div class="appendix-section">'
        '<div class="business-ledger" id="business-profile-ledger">'
        f'<p class="business-ledger-hint">{_e(hint)}</p>'
        f'<p class="business-ledger-hint">{excel}</p>{empty}'
        f'<ol class="business-ledger-list" role="list">{"".join(rows)}</ol>'
        "</div></div></details>"
    )


def _article_evidence(
    ctx: Mapping[str, Any],
    *,
    workbook_href: str | None = None,
) -> tuple[str, set[str]]:
    groups = []
    anchors = set()
    rendered_cohorts = set()
    for chapter in ctx["published"]:
        entries = []
        business_chapter = chapter["key"] in {"business-identification", "business-similarity"}
        for panel in chapter["panels"]:
            if panel["summary_ref"]:
                continue
            proof = _proof(ctx, panel)
            has_table = business_chapter and bool(panel.get("proof_table"))
            if proof or has_table:
                anchors.add(_proof_anchor(panel["key"]))
            card = ""
            key = panel["cohort_key"]
            cohort = ctx["cohort_by_key"].get(key)
            if cohort and key not in rendered_cohorts:
                card = _render_cohort_card(ctx, panel, cohort)
                rendered_cohorts.add(key)
            if proof or card or has_table:
                prose = "".join(f"<p>{_e(panel[k])}</p>" for k in ("finding", "limit") if panel[k])
                table_note = (
                    '<p class="article-source">该面板的核对表已随正文列示；此处保留结论、'
                    '成员与边界，不重复发表。</p>'
                    if has_table and not proof else ""
                )
                if has_table and not proof:
                    proof = (
                        f'<details class="proof" id="{_e(_proof_anchor(panel["key"]))}">'
                        '<summary>数据与成员</summary><div class="proof-body">'
                        '<p class="proof-period">核对表已随正文列示；完整成员、字段来源与'
                        '导出记录见企业明细及配套 Excel。</p></div></details>'
                    )
                    table_note = ""
                entries.append(
                    f'<div><h4>{_e(panel["title"])}</h4>{prose}{table_note}{proof}{card}</div>'
                )
        if entries:
            groups.append(
                f'<details class="article-evidence-group"><summary>{_e(chapter["title"])}</summary>'
                f'{"".join(entries)}</details>'
            )
    method = (
        '<details class="article-evidence-group"><summary>统计口径与资料来源</summary>'
        f'{_method_html(ctx["view"])}{_sources_html(ctx)}{_gaps_html(ctx)}{_privacy_html()}</details>'
    )
    ledger = _business_ledger_html(ctx, workbook_href)
    roster = (
        '<details class="article-evidence-group"><summary>企业名录和字段证据</summary>'
        f'{_subject_cards_html(ctx)}</details>'
    )
    return "".join(groups) + ledger + method + roster, anchors


def _article_figure(ctx: Mapping[str, Any], key: str) -> str:
    entry = ctx["panel_lookup"].get(key)
    if not entry:
        return ""
    panel = entry["panel"]
    spec = plan_visual(panel)
    if spec is None:
        return ""
    names = _source_names(panel)
    source = f'<p class="article-source">来源：{_e(names)}</p>' if names else ""
    return _chart_figure(panel, spec) + source


_ARTICLE_ANCHORS = """
(function () {
  function reveal(hash) {
    if (!hash) return false;
    var target = document.getElementById(hash.slice(1));
    if (!target) return false;
    var node = target;
    while (node) {
      var details = node.closest('details');
      if (!details) break;
      details.open = true;
      node = details.parentElement;
    }
    return true;
  }
  function setActive(secId) {
    var navLinks = document.querySelectorAll('.article-side-list a[data-section]');
    navLinks.forEach(function (a) {
      a.classList.toggle('is-active', a.getAttribute('data-section') === secId);
    });
  }
  function updateScrollSpy() {
    var secs = document.querySelectorAll('.article-main .article-section[id^="article-"]');
    var current = '';
    for (var i = 0; i < secs.length; i++) {
      var rect = secs[i].getBoundingClientRect();
      if (rect.top <= 140) current = secs[i].id.replace(/^article-/, '');
    }
    if (!current && secs.length) current = secs[0].id.replace(/^article-/, '');
    if (current) setActive(current);
  }
  document.addEventListener('click', function (event) {
    var link = event.target.closest('a[href^="#"]');
    if (link) {
      reveal(link.hash);
      if (link.hash && link.hash.indexOf('#article-') === 0) {
        setActive(link.hash.slice('#article-'.length));
      }
    }
  });
  function revealLocation() {
    if (reveal(location.hash)) {
      document.getElementById(location.hash.slice(1)).scrollIntoView();
    }
    updateScrollSpy();
  }
  window.addEventListener('hashchange', revealLocation);
  window.addEventListener('DOMContentLoaded', revealLocation);
  window.addEventListener('scroll', updateScrollSpy, {passive: true});
}());
"""


def build_portfolio_html(
    view: ReportView,
    *,
    with_workbook: bool = False,
    with_pdf: bool = False,
    workbook_href: str | None = None,
    css: str,
    chart_bootstrap: str,
    load_vendor: Callable[[], str],
    anchor_script: str,
    vendor_path: Path,
) -> str:
    """Build an offline manuscript or render the original chapter-first layout.

    Chart specs are planned here in pure Python; the actual static SVG is
    embedded by the shared ``static_charts`` module, so Markdown never needs
    Node and the HTML keeps a viewable chart when JavaScript is unavailable.
    """
    ctx = _prepare(view)
    story = view.core.get("portfolio_article")
    article_class = article_css = ""
    title = view.title if story else PORTFOLIO_TITLE
    if story:
        from portfolio_article_html import ARTICLE_CSS, article_html

        appendix, anchors = _article_evidence(ctx, workbook_href=workbook_href)

        def proof_link(key: str) -> tuple[str, str] | None:
            anchor = _proof_anchor(key)
            if anchor in anchors:
                return anchor, ctx["panel_lookup"][key]["panel"]["title"]
            return None

        body = article_html(
            title, story,
            render_figure=lambda key: _article_figure(ctx, key),
            proof_link=proof_link,
            appendix=appendix, workbook_href=workbook_href, with_pdf=with_pdf,
        )
        article_class, article_css = " portfolio-article", ARTICLE_CSS
        anchor_script = _ARTICLE_ANCHORS
    else:
        chapters_html = "".join(_chapter_html(ctx, chapter) for chapter in ctx["published"])
        body = (_cover_html(ctx) + _notices_html(ctx) + _nav_html(ctx) + chapters_html
                + _appendix_html(ctx) + _footer_html(ctx, workbook_href=workbook_href))
    has_charts = 'class="chart-canvas"' in body
    scripts = ""
    if has_charts:
        scripts = f"<script>{load_vendor()}</script><script>{chart_bootstrap}</script>"
    scripts += f"<script>{anchor_script}</script>"
    styles = css + PORTFOLIO_CSS + article_css
    document = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<link rel="icon" href="data:,">'
        f"<title>{_e(title)}</title>"
        f"<style>{styles}</style>"
        "</head><body>"
        '<a class="skip-link" href="#main-content">跳到正文</a>'
        f'<main class="page portfolio-edition{article_class}" id="main-content">'
        f"{body}</main>{scripts}</body></html>"
    )
    try:
        from static_charts import embed_static_charts
    except ImportError as exc:  # pragma: no cover
        raise SkillError(
            "缺少本地静态图表模块 scripts/static_charts.py；不能生成图表 HTML。"
        ) from exc
    try:
        return embed_static_charts(document, vendor_path)
    except RuntimeError as exc:
        raise SkillError(str(exc)) from None


# --------------------------------------------------------------------------- #
# Markdown: same conclusions, compact evidence
# --------------------------------------------------------------------------- #


def _md_cell(value: Any) -> str:
    text = _text(value) or "—"
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")


def _md_table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    if not rows:
        return ""
    head = "| " + " | ".join(headers) + " |"
    rule = "| " + " | ".join("---" for _ in headers) + " |"
    body = [
        "| " + " | ".join(_md_cell(cell) for cell in row) + " |" for row in rows
    ]
    return "\n".join([head, rule, *body])


def _md_panel_rows(panel: Mapping[str, Any]) -> str:
    rows = panel["rows"]
    if not rows:
        return ""
    has_column = any(row["column"] for row in rows)
    headers = ["行 / 取值"]
    if has_column:
        headers.append("列")
    headers.extend(["企业数", "可判断", "适用", "名单", "占可判断"])
    has_value = any(row["value"] is not None for row in rows)
    if has_value:
        headers.append("数值")
    table_rows = []
    for row in rows:
        values: list[Any] = [row["label"]]
        if has_column:
            values.append(row["column"] or "—")
        values.extend(
            [
                "—" if row["H"] is None else row["H"],
                "—" if row["K"] is None else row["K"],
                "—" if row["A"] is None else row["A"],
                "—" if row["N"] is None else row["N"],
                _ratio_text(row["H"], row["K"]),
            ]
        )
        if has_value:
            value = row["value_text"] or "—"
            values.append(value + (f" {row['unit']}" if row["unit"] else ""))
        table_rows.append(values)
    return _md_table(headers, table_rows)


def _md_sources(panel: Mapping[str, Any]) -> str:
    if not panel["sources"]:
        return "来源未随冻结报告标注；不能作为可复核事实引用。"
    items = []
    for source in panel["sources"]:
        product = plain_text(source.get("product_name")) or plain_text(source.get("product_id")) or "未标注产品"
        product_id = plain_text(source.get("product_id"))
        field = plain_text(source.get("source_field")) or "未标注字段"
        suffix = f"（{product_id}）" if product_id else ""
        items.append(f"{product}{suffix} · {field}")
    return "；".join(items)


def _md_subject_link(ctx: Mapping[str, Any], subject_id: Any, label: Any = None) -> str:
    raw_id = plain_text(subject_id)
    if not raw_id:
        return ""
    name = _text(label) or ctx["name_by_id"].get(raw_id) or raw_id
    safe = name.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
    return f"[{safe}](#{_subject_anchor(raw_id)})"


def _md_panel_target(ctx: Mapping[str, Any], ref: str) -> str:
    target = ctx["panel_lookup"].get(ref)
    if target:
        target_panel = target["panel"]
        number = target["chapter"].get("number")
        prefix = f"第 {number} 章 · " if number else ""
        return (
            f"[{prefix}{target_panel['title']}](#{_panel_anchor(target_panel['key'])})"
        )
    chapter_target = ctx["chapter_lookup"].get(ref)
    if chapter_target and chapter_target.get("number"):
        return (
            f"[第 {chapter_target['number']} 章 · {chapter_target['title']}]"
            f"(#chapter-{chapter_target['key']})"
        )
    return ""


def _md_panel(panel: Mapping[str, Any], ctx: Mapping[str, Any], chapter: Mapping[str, Any]) -> str:
    lines: list[str] = [
        f'<a id="{_panel_anchor(panel["key"])}"></a>',
        "",
        f"### {panel['title']}",
        "",
    ]
    if panel["summary_ref"]:
        if panel["finding"]:
            lines.extend([panel["finding"], ""])
        target = ctx["panel_lookup"].get(panel["ref"])
        chapter_target = ctx["chapter_lookup"].get(panel["ref"])
        if target:
            number = target["chapter"].get("number")
            label = f"第 {number} 章" if number else target["panel"]["title"]
            lines.extend(
                [
                    f"详见 [{label}](#{_panel_anchor(target['panel']['key'])})。",
                    "",
                ]
            )
        elif chapter_target and chapter_target.get("number"):
            lines.extend(
                [
                    f"详见 [第 {chapter_target['number']} 章](#chapter-{chapter_target['key']})。",
                    "",
                ]
            )
        else:
            lines.extend(["引用的分析不在本次发布中，缺口见附录。", ""])
        return "\n".join(lines)
    if panel["kind"] and panel["kind"] != "名单统计":
        label = "业务假设，待核实" if panel["kind"] == "业务假设" else panel["kind"]
        lines.extend([f"**{label}**", ""])
    if panel["finding"]:
        lines.extend([panel["finding"], ""])
    cohort_key = panel["cohort_key"]
    if (
        cohort_key
        and cohort_key in ctx["used_cohort_keys"]
        and chapter["key"] != "segments"
    ):
        cohort = ctx["cohort_by_key"][cohort_key]
        title = plain_text(cohort.get("title")) or cohort_key
        lines.extend([f"群定义：[{title}](#{_cohort_anchor(cohort_key)})", ""])
    note = panel["limit"] or panel["interpretation"]
    if note:
        lines.extend([f"> {note}", ""])
    if panel["rows"] or panel["sources"] or _additional_note(panel):
        lines.extend([f"[明细](#data-{panel['key']})", ""])
    if panel["ref"] and not panel["summary_ref"]:
        target = _md_panel_target(ctx, panel["ref"])
        if target:
            lines.extend([f"相关分布见 {target}。", ""])
    return "\n".join(lines)


def _md_cohort_lines(ctx: Mapping[str, Any], cohort: Mapping[str, Any]) -> list[str]:
    members = _ids(cohort.get("subject_ids"))
    title = plain_text(cohort.get("title")) or "未命名客群"
    n_count = cohort.get("N")
    if _count(n_count) is None and isinstance(n_count, str) and n_count.strip().isdigit():
        n_count = int(n_count.strip())
    if _count(n_count) is None:
        n_count = len(members)
    lines: list[str] = [
        f'<a id="{_cohort_anchor(cohort.get("cohort_key"))}"></a>',
        "",
        f"#### 客群：{title}（{n_count} 家）",
        "",
    ]
    rule = plain_text(cohort.get("rule"))
    if rule:
        lines.extend([f"识别规则：{rule}", ""])
    description = _cohort_description(cohort)
    if description:
        lines.extend([f"群画像：{description}", ""])
    definition_sources = _cohort_definition_sources(cohort)
    if definition_sources:
        fields = "；".join(
            f"{plain_text(source.get('product_name')) or plain_text(source.get('product_id'))}"
            f" · {plain_text(source.get('source_field')) or '未标注字段'}"
            for source in definition_sources
        )
        lines.extend([f"识别字段：{fields}", ""])
    differences = [plain_text(item) for item in cohort.get("differences") or [] if plain_text(item)]
    if differences:
        lines.extend(["与其余可比企业的差异：", ""])
        lines.extend(f"- {item}" for item in differences)
        lines.append("")
    else:
        lines.extend(["本次没有提供不参与定义、可与其余企业比较的差异。", ""])

    representative_links: list[str] = []
    representative_names: set[str] = set()
    for entry in cohort.get("representatives") or []:
        if not isinstance(entry, Mapping):
            continue
        subject_id = plain_text(entry.get("subject_id"))
        name = plain_text(entry.get("enterprise_name"))
        if subject_id:
            representative_links.append(_md_subject_link(ctx, subject_id, name))
            if name:
                representative_names.add(name)
    if representative_links:
        lines.extend(["代表企业：" + "、".join(representative_links), ""])
        whys = [
            (name, why)
            for name, why in _cohort_representative_whys(cohort)
            if not representative_names or name in representative_names
        ]
        if whys:
            lines.extend(["代表企业说明：", ""])
            lines.extend(f"- {name}：{why}" for name, why in whys)
            lines.append("")
        lines.extend(["代表用于说明群内可见特征，不按体量或记录数挑选。", ""])

    counterexamples = [
        plain_text(item) for item in cohort.get("counterexamples") or [] if plain_text(item)
    ]
    if counterexamples:
        lines.extend(["反例与边界：", ""])
        lines.extend(f"- {item}" for item in counterexamples)
        lines.append("")
    questions = [plain_text(item) for item in cohort.get("questions") or [] if plain_text(item)]
    if questions:
        lines.extend(["待核实：", ""])
        lines.extend(f"- {item}" for item in questions)
        lines.append("")
    coverage = plain_text(cohort.get("coverage_note"))
    if coverage:
        lines.extend([f"覆盖：{coverage}", ""])
    if members:
        lines.extend([f"<details><summary>成员（{len(members)} 家）</summary>", ""])
        lines.extend(
            f"- {_md_subject_link(ctx, subject_id)}" for subject_id in members
        )
        lines.extend(["", "</details>", ""])
    else:
        lines.extend(["该群未提供成员 ID；不按名称补造。", ""])
    return lines


def _md_cover_meta(view: ReportView) -> list[tuple[str, str]]:
    wanted = {
        "独立主体 N",
        "名单性质",
        "业务 / 产品",
        "研究目标",
        "观察期",
        "资料截至",
        "证据取得",
    }
    rows: list[tuple[str, str]] = []
    for label, value in _method_rows(view):
        if label not in wanted:
            continue
        rows.append(("企业数" if label == "独立主体 N" else label, value))
    period = next((value for label, value in rows if label == "观察期"), "")
    as_of = next((value for label, value in rows if label == "资料截至"), "")
    result: list[tuple[str, str]] = []
    for label, value in rows:
        if label == "资料截至" and value and value in period:
            continue
        if label == "证据取得" and value and value == as_of:
            continue
        result.append(("有日期记录的观察期" if label == "观察期" else label, value))
    return result


def _md_panel_data(chapter: Mapping[str, Any], panel: Mapping[str, Any]) -> list[str]:
    lines = [
        f'<a id="data-{panel["key"]}"></a>',
        "",
        f"#### B-{panel['ordinal']:02d} · 第 {chapter['number']} 章 · {panel['title']}",
        "",
    ]
    if panel["rows"]:
        lines.extend([_md_panel_rows(panel), ""])
    else:
        lines.extend(["本项只有结论句，没有逐行计数。", ""])
    lines.extend([f"字段来源：{_md_sources(panel)}", ""])
    if panel["period"]:
        lines.extend([f"期间：{panel['period']}", ""])
    note = _additional_note(panel)
    if note:
        lines.extend([note, ""])
    missing = [
        row for row in panel["rows"]
        if (row["H"] or 0) > 0 and not row["subject_ids"] and not row["known_ids"]
    ]
    if missing:
        lines.extend(
            ["- " + "；".join(f"{row['label']}：有计数但未提供成员 ID" for row in missing), ""]
        )
    return lines


def _md_subject_index(ctx: Mapping[str, Any]) -> list[str]:
    subjects = ctx["subject_order"]
    if not subjects:
        return []
    lines = [
        f"### 企业索引（{len(subjects)} 家）",
        "",
        "行业、规模与注册地来自画像字段；成员链接回到此处。",
        "",
    ]
    for subject_id in subjects:
        profile = ctx["profile_by_id"].get(subject_id, {})
        name = ctx["name_by_id"].get(subject_id) or subject_id
        meta = [
            plain_text(profile.get("industry")),
            plain_text(profile.get("size")),
            plain_text(profile.get("location")),
        ]
        meta_text = " · ".join(item for item in meta if item and item != UNKNOWN)
        lines.append(
            f'<a id="{_subject_anchor(subject_id)}"></a> **{name}**'
            f"（`{subject_id}`）" + (f" · {meta_text}" if meta_text else "")
        )
    lines.append("")
    return lines


def _article_markdown(ctx: Mapping[str, Any], story: Mapping[str, Any], workbook_href: str | None) -> str:
    lines = [f"# {ctx['view'].title}", "", story["subtitle"], ""]
    if takeaway := story.get("cover_takeaway"):
        lines.extend([f"> **核心洞察**：{takeaway}", ""])
    for label, value in story["cover_facts"]:
        lines.append(f"- **{label}**：{value}")
    if kpi_strip := story.get("kpi_strip"):
        lines.extend(["", "**关键指标速览**：" + " ｜ ".join(f"{k['label']} **{k['value']}**（{k['note']}）" for k in kpi_strip)])
    lines.extend(["", "## 目录", ""])
    for index, section in enumerate(story["sections"], start=1):
        lines.append(f"{index}. [{section['title']}](#article-{section['key']})")
    lines.extend(["", "## 研究问题", ""])
    for block in story["intro"]:
        for paragraph in block["paragraphs"]:
            lines.extend([paragraph, ""])

    from portfolio_article_html import render_cohort_data_insights_md
    if ins_md := render_cohort_data_insights_md(story):
        lines.extend([ins_md.rstrip(), ""])

    figure_number = table_number = 0
    cited = {}
    for index, section in enumerate(story["sections"], start=1):
        lines.extend([f'<a id="article-{section["key"]}"></a>', "",
                      f"## {index}. {section['title']}", ""])
        if section.get("lead"):
            lines.extend([section["lead"], ""])
        for number, block in enumerate(section["subsections"], start=1):
            lines.extend([f"### {index}.{number} {block['title']}", ""])
            for paragraph in block["paragraphs"]:
                lines.extend([paragraph, ""])
            if table := block.get("table"):
                table_number += 1
                lines.extend([f"**表 {table_number}　{table['title']}**", "",
                              _md_table(table["columns"], table["rows"]), ""])
            if figure := block.get("figure"):
                entry = ctx["panel_lookup"].get(figure["panel"])
                if entry and plan_visual(entry["panel"]):
                    panel = entry["panel"]
                    figure_number += 1
                    cited[panel["key"]] = panel
                    lines.extend([f"**图 {figure_number}　{figure['title']}（[数据](#data-{panel['key']})）**", "",
                                  figure["caption"], ""])
            links = []
            for ref in dict.fromkeys(block.get("refs", ())):
                entry = ctx["panel_lookup"].get(ref)
                if entry and (entry["panel"]["rows"] or entry["panel"]["sources"]):
                    panel = entry["panel"]
                    cited[panel["key"]] = panel
                    links.append(f"[{panel['title']}](#data-{panel['key']})")
            if links:
                lines.extend(["备查：" + "、".join(links), ""])
    if story.get("business_similarity"):
        count = story.get("business_subject_count")
        label = f"{count} 家" if isinstance(count, int) and count > 0 else "全部企业"
        note = (f"逐企业务与相似客户：HTML 版附录可逐家展开 {label} 的业务方向、"
                "证据片段、相似度分数与共同特征。")
        if workbook_href:
            note += ("完整原始记录、备选字段与全部配对见[配套 Excel]"
                     f"({workbook_href})的「逐企业务」「业务相似对」工作表。")
        else:
            note += "完整原始记录、备选字段与全部配对见配套 Excel 的「逐企业务」「业务相似对」工作表或冻结报告。"
        lines.extend([note, ""])
    lines.extend(["## 附录：数据与来源", ""])
    if workbook_href:
        lines.extend([f"[企业名单、成员与逐行证据（Excel）]({workbook_href})", ""])
    lines.extend(["以下保留正文引用的统计和字段。完整成员与原始证据见冻结报告 JSON。", ""])
    for key, panel in cited.items():
        lines.extend([f'<a id="data-{key}"></a>', "", f"### {panel['title']}", ""])
        if panel["rows"]:
            lines.extend([_md_panel_rows(panel), ""])
        if panel["sources"]:
            lines.extend([f"来源：{_md_sources(panel)}", ""])
        if panel["period"]:
            lines.extend([f"资料期：{panel['period']}", ""])
    if ctx["view"].snapshot_id:
        lines.extend([f"资料快照：`{ctx['view'].snapshot_id}`", ""])
    return scrub_public_copy("\n".join(lines).rstrip() + "\n")


def render_portfolio_markdown(
    view: ReportView,
    *,
    with_workbook: bool = False,
    workbook_href: str | None = None,
) -> str:
    """Readable brief plus appendix data; no raw report dump."""
    ctx = _prepare(view)
    if story := view.core.get("portfolio_article"):
        return scrub_public_copy(_article_markdown(ctx, story, workbook_href if with_workbook else None))
    lines: list[str] = [f"# {PORTFOLIO_TITLE}", ""]
    abstract = _cover_abstract(view)
    if abstract:
        lines.extend([f"> {abstract}", ""])
    for label, value in _md_cover_meta(view):
        lines.append(f"- **{label}**：{value}")
    lines.append("")
    if view.is_dry_run:
        lines.extend(["> **试运行，不含取数结果。** 本页只确认范围、口径与版式。", ""])
    if view.confirmed_subjects == 0:
        lines.extend(["> **尚未确认可发布主体。** 本次不生成企业、分类、比例或交叉。", ""])
    elif not ctx["published"]:
        lines.extend(["> **没有可发布的章节证据。** 未覆盖项见附录。", ""])
    if view.complete is False:
        lines.extend(
            [
                "> **部分覆盖。** 部分字段存在分页、未查或上游未返回；"
                "未知、未查、空返回与 0 分别标注。",
                "",
            ]
        )
    if with_workbook and workbook_href:
        lines.extend([f"配套明细：[{_WORKBOOK_LABEL}]({workbook_href})", ""])
    rendered_cohorts: set[str] = set()
    for chapter in ctx["published"]:
        lines.extend(
            [
                f'<a id="chapter-{chapter["key"]}"></a>',
                "",
                f"## {chapter['number']}. {chapter['title']}",
                "",
            ]
        )
        if chapter["question"]:
            lines.extend([f"*{chapter['question']}*", ""])
        if chapter["intro"]:
            lines.extend([chapter["intro"], ""])
        for panel in chapter["panels"]:
            lines.append(_md_panel(panel, ctx, chapter))
            cohort_key = panel["cohort_key"]
            if (
                cohort_key
                and cohort_key not in rendered_cohorts
                and cohort_key in ctx["cohort_by_key"]
            ):
                allowed = chapter["key"] == "segments" or (
                    cohort_key not in ctx["segments_cohort_keys"]
                    and chapter["key"] != "overview"
                )
                if allowed:
                    lines.extend(_md_cohort_lines(ctx, ctx["cohort_by_key"][cohort_key]))
                    rendered_cohorts.add(cohort_key)
    lines.extend(["## 附录：方法与证据", ""])
    if ctx["skipped"] or ctx["placeholder_panels"] or ctx["unresolved_refs"] or ctx["missing_cohorts"] or ctx["source_gaps"]:
        lines.extend(["### 未覆盖与口径缺口", ""])
        for chapter in ctx["skipped"]:
            question = f"（{chapter['question']}）" if chapter["question"] else ""
            lines.append(f"- **{chapter['title']}**{question}：没有可用证据，未写入正文。")
        for panel in ctx["placeholder_panels"]:
            lines.append(f"- **{panel['title']}**：没有结论、计数或来源，未进入正文。")
        for panel, target in ctx["unresolved_refs"]:
            lines.append(f"- **{panel['title']}**：引用项 `{target}` 不在本次发布中。")
        for key in ctx["missing_cohorts"]:
            lines.append(f"- 客群引用 `{key}` 在冻结报告中不存在。")
        for panel in ctx["source_gaps"]:
            lines.append(f"- **{panel['title']}**：没有字段来源，不能作为可复核事实引用。")
        lines.append("")
    else:
        lines.extend(
            ["### 未覆盖与口径缺口", "", "各章均有可用证据；字段级未知与未查见附录数据表与冻结覆盖记录。", ""]
        )
    lines.extend(["### 方法与统计口径", ""])
    for label, value in _method_rows(view):
        lines.append(f"- **{label}**：{value}")
    lines.append("")
    lines.append(
        "明细表保留企业数 H、可判断数 K、适用数 A、名单数 N。"
        "没有可判断数时，家数只表示至少观察到的结果，不计算占比。多标签分别计数，不相加。"
        "没查、没返回和明确为零分开记录。"
    )
    lines.append("")
    lines.extend(["### 统计明细", ""])
    member_locations = "HTML 展开明细"
    if with_workbook and workbook_href:
        member_locations += "、配套 Excel"
    member_locations += " 或冻结 JSON"
    lines.append(
        f"完整成员名单见 {member_locations}。"
    )
    lines.append("")
    for chapter in ctx["published"]:
        for panel in chapter["panels"]:
            if panel["summary_ref"] or not (panel["rows"] or panel["sources"] or _additional_note(panel)):
                continue
            lines.extend(_md_panel_data(chapter, panel))
    lines.extend(_md_subject_index(ctx))
    lines.extend(["### 正文引用的字段来源", ""])
    sources = _unique_sources(ctx)
    if sources:
        for source in sources:
            product = plain_text(source.get("product_name")) or plain_text(source.get("product_id"))
            product_id = plain_text(source.get("product_id"))
            field = plain_text(source.get("source_field")) or "未标注字段"
            suffix = f"（{product_id}）" if product_id else ""
            lines.append(f"- {product}{suffix} · {field}")
    else:
        lines.append("- 正文没有可列的字段来源。")
    lines.append("")
    lines.extend(["### 来源、隐私与版本", ""])
    lines.append(
        "本简报由同一份冻结 JSON 渲染，只使用授权名单内企业的公开字段、主体 ID 与冻结统计；"
        "不含联系人、CRM 金额、备注、凭证、账户或交易流水。"
        "企业名称与主体 ID 仅用于回到证据，不构成对外披露授权。"
    )
    lines.append("")
    if view.digest:
        lines.append(f"- 冻结内容摘要：`{view.digest}`")
    if view.generated_display or view.generated_at:
        lines.append(f"- 编制时间：{view.generated_display or view.generated_at}")
    if view.snapshot_id:
        lines.append(f"- 结果快照：`{view.snapshot_id}`")
    lines.append("")
    if ctx["subject_order"]:
        lines.append(
            f"逐户字段证据索引见 HTML 版（若生成）或冻结报告 JSON；"
            f"本简报保留 {len(ctx['subject_order'])} 家企业的索引与面板逐行数据。"
        )
        lines.append("")
    return scrub_public_copy("\n".join(lines).rstrip() + "\n")
