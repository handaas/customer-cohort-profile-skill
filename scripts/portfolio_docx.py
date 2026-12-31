#!/usr/bin/env python3
"""Institutional Word (.docx) generator for `customer-cohort-profile-skill` (V3).

Produces an executive-grade A4 Word special report directly from the frozen
cohort report JSON (and the pre-rendered HTML's embedded offline ECharts SVGs):

  - Page 1: Deep-navy (#0F2744) executive cover card, key takeaway banner,
    and Cohort Overview & Core Dimensions Matrix table.
  - Page 2 Top: Evidence-first one-sentence 「数据洞察」 rendered with native
    Word RGBColor semantic highlights matching the flagship HTML report.
  - High-DPI 2x Retina visual charts rasterized from the HTML report's embedded
    ECharts SVGs via Playwright Chromium (zero clipped labels, crisp scaling).
  - Institutional chapters & tables (repeating headers w:tblHeader, w:cantSplit,
    navy #0F3A6E headers, alternating zebra rows, EastAsia fonts):
      * Core Cohort Structure & Visual Charts
      * Consensus Trait Baseline & Target Cohort Archetypes
      * Enterprise Business Identification & Peer Business Similarity Matrix
      * Multi-Board B2B Portrait & Cohort Modeling (when present)
      * Dual-Track Risk Time-Split Stratification (when present)
      * Organization Network, IP & Intra-Roster Direct Links
      * Member Enterprise Roster & Representative Profiles
      * Cohort Screening Criteria & Action Recommendations (when present)
  - Strictly two bottom appendices:
      * 「附录一：口径与边界」(数据范围 · 覆盖率与参考依据 · 使用边界与缺口说明)
      * 「附录二：指标口径与专业术语注释」
    Zero internal/engineering jargon (no MCP, no *-skill, no 数据问题发现以及处理方式).
"""
from __future__ import annotations

import html as _html
import io
import os
import re
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import docx
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor

from portfolio_article_html import (
    _COHORT_HL_RE,
    _fuse_cohort_sentence,
    build_cohort_data_insights,
)
from report_model import ReportView, plain_text, scrub_public_copy

# --------------------------------------------------------------------------- #
# Institutional Visual Tokens
# --------------------------------------------------------------------------- #

_COVER_NAVY_HEX = "0F2744"
_NAVY_HEX = "0F3A6E"
_SUB_HEX = "1E5A9C"
_GOLD_HEX = "E2C17A"
_ZEBRA_HEX = "F4F8FD"
_CARD_BG_HEX = "F8FAFC"
_BORDER_HEX = "CBD5E1"
_INK_HEX = "0F172A"
_SLATE_HEX = "334155"
_MUTED_HEX = "64748B"
_POS_HEX = "047857"
_RISK_HEX = "B91C1C"
_WARN_HEX = "B45309"
_OPP_HEX = "0369A1"
_NUM_HEX = "1D4ED8"
_ENT_HEX = "312E81"

_FONT_EASTASIA = "微软雅黑"
_FONT_ASCII = "Calibri"
_CONTENT_WIDTH_CM = 17.0

_CN_NUMS = (
    "一", "二", "三", "四", "五", "六", "七", "八", "九", "十",
    "十一", "十二", "十三", "十四", "十五",
)

_TONE_STYLE: dict[str, tuple[str, str]] = {
    "positive": (_POS_HEX, "ECFDF5"),
    "ok": (_POS_HEX, "ECFDF5"),
    "risk": (_RISK_HEX, "FEF2F2"),
    "warn": (_WARN_HEX, "FFFBEB"),
    "opportunity": (_OPP_HEX, "F0F9FF"),
    "info": (_NAVY_HEX, "F4F8FD"),
    "navy": (_NAVY_HEX, "F4F8FD"),
}

_INSIGHT_TOKEN_COLORS: dict[str, tuple[RGBColor, bool]] = {
    "logic": (RGBColor(0x0F, 0x3A, 0x6E), True),
    "num": (RGBColor(0x1D, 0x4E, 0xD8), True),
    "ent": (RGBColor(0x31, 0x2E, 0x81), True),
    "pos": (RGBColor(0x04, 0x78, 0x57), True),
    "risk": (RGBColor(0xB9, 0x1C, 0x1C), True),
    "opp": (RGBColor(0x03, 0x69, 0xA1), True),
    "plain": (RGBColor(0x1E, 0x29, 0x3B), False),
}

_EXTRA_SANITIZE_SUBS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"数据问题发现以及处理方式", re.I), "口径核验与边界说明"),
    (re.compile(r"配套\s*Excel(?:\s*工作簿)?", re.I), "冻结结构化数据"),
    (re.compile(r"Excel\s*工作簿", re.I), "结构化数据归档"),
    (re.compile(r"(?<![A-Za-z0-9_])MCP(?![A-Za-z0-9_])", re.I), "公开企业数据服务"),
    (re.compile(r"[a-z0-9_-]+-mcp-server", re.I), "公开企业数据服务"),
    (re.compile(r"[a-z0-9_-]+-skill", re.I), "存量客户画像分析体系"),
    (re.compile(r"本\s*Skill|专项\s*Skill", re.I), "本分析报告"),
    (re.compile(r"--[a-z0-9-]+", re.I), ""),
)

_COHORT_GLOSSARY: list[tuple[str, str]] = [
    (
        "已确认独立主体（N）",
        "对原始客户名单按统一社会信用代码与工商全称完成核验并去重后的独立企业数量。同一企业在名单中多次出现或含多个分支机构记录时，均只计为 1 家独立主体，确保统计口径严格一企一行。",
    ),
    (
        "适用分母（A）与可判分母（K）",
        "A 表示本次核查范围内适用该维度的独立企业数（不含明确不适用主体）；K 表示该字段存在有效观测结果（含明确观测值与上游证实为零）的企业数。未查、失败或未披露主体不计入 K，且严禁将未知当作零。",
    ),
    (
        "命中家数（H）与已知占比（H/K）",
        "H 表示同时满足当前统计条件的去重企业数；已知占比以 H/K 计算并标注对应分母。多标签或跨业务项统计按去重企业逐项计数，同一企业可出现在多项，各行之和不强行相加为 100%。",
    ),
    (
        "高共识共性基线与泛化套话剥离",
        "在名单内比较成立年限、企业规模、注册资本、地区及实际业务。技术进出口、技术咨询等通用登记项单独识别。",
    ),
    (
        "目标客群层级原型（互斥四层 / 制造三梯队）",
        "基于工商经营、工厂实证、资质研发与实际业务线索将客户互斥划分为核心主力客群、垂直协同客群、延伸/长尾客群及外围噪声边界；当名单高度聚焦实体制造时进一步细分为互斥三梯队，各层之和严格等于 N。",
    ),
    (
        "逐企业务相似度（Jaccard 重合度）",
        "在排除主体错配与岗位要求噪声后，按“两家企业共享具体业务特征数 ÷ 两家合计不同具体业务特征数 × 100%”计算两两业务重合度，用于发现跨登记行业的同类业务实体；不代表交易关系、采购需求或合作概率。",
    ),
    (
        "证据佐证级别",
        "区分“同一业务项在双方均有非登记线索（简介/工厂/产品/招聘/中标）”“仅一方有非登记线索”与“仅工商经营范围线索”三级，辅助评估业务相似对的实证强度，不直接改变相似度公式本身。",
    ),
    (
        "存量客群风险时效双轨分层",
        "以资料截至日回溯 12 个月为切分点，严格隔离当前存续/近 12 个月新增司法与经营异常风险与 12 个月前/已移出历史记录，输出互斥四层：当前高危回款预警、近 12 月一般涉诉观察、仅存历史已结、全周期低风险清洁。",
    ),
    (
        "截断标记（truncated）与多板块覆盖",
        "部分来源字段因上游返回条数限制仅保留前段样本，报告中标为截断且不用于判定某项业务“不存在”；十板块多维画像以各板块有明确观测记录的企业数衡量覆盖广度，未查询板块单独标注不补零。",
    ),
]


def _has_cohort_risk_data(report: Mapping[str, Any] | None) -> bool:
    """Return True iff the risk topic was queried/archived or risk stratification data is populated."""
    if not isinstance(report, Mapping):
        return True
    core = report.get("core_analysis") if isinstance(report.get("core_analysis"), Mapping) else {}
    rd = core.get("risk_dual_track") or report.get("risk_dual_track")
    if isinstance(rd, Mapping) and (
        int(rd.get("evaluated_subjects") or 0) > 0
        or bool(rd.get("tiers"))
        or bool(rd.get("enterprises"))
    ):
        return True
    cs = core.get("confirmed_scope") if isinstance(core.get("confirmed_scope"), Mapping) else {}
    for sel in (cs.get("selections") or ()):
        if isinstance(sel, Mapping) and str(sel.get("topic") or "").strip().lower() == "risk":
            return True
    pa = core.get("portfolio_article") if isinstance(core.get("portfolio_article"), Mapping) else {}
    for sec in (pa.get("sections") or ()):
        if isinstance(sec, Mapping) and sec.get("key") == "compliance-risk-dual":
            return True
    for ch in (core.get("portfolio_chapters") or ()):
        if isinstance(ch, Mapping) and ch.get("key") == "compliance-risk-dual":
            return True
    return False


def _get_cohort_glossary(report: Mapping[str, Any] | None = None) -> list[tuple[str, str]]:
    """Return glossary aligned with topics present in report; preserves 100% default glossary when risk is present."""
    if report is None or _has_cohort_risk_data(report):
        return list(_COHORT_GLOSSARY)
    return [(term, desc) for term, desc in _COHORT_GLOSSARY if term != "存量客群风险时效双轨分层"]


# --------------------------------------------------------------------------- #
# Text Cleaning & Semantic Tokenization
# --------------------------------------------------------------------------- #


def _clean_text(value: Any, default: str = "-") -> str:
    if value in (None, "", [], {}):
        return default
    if isinstance(value, (list, tuple)):
        txt = "、".join(str(x).strip() for x in value if x not in (None, "", [], {}))
    else:
        txt = str(value)
    txt = _html.unescape(re.sub(r"<[^>]+>", "", txt))
    txt = scrub_public_copy(txt)
    for pat, repl in _EXTRA_SANITIZE_SUBS:
        txt = pat.sub(repl, txt)
    txt = txt.replace("外围/待清洗噪声", "外围非核心长尾").replace("待清洗噪声", "非核心长尾")
    txt = txt.replace("［", "【").replace("］", "】")
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt or default


def _rgb(hex_str: str) -> RGBColor:
    h = hex_str.lstrip("#")
    return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _tokenize_insight(sentence: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    for m in _COHORT_HL_RE.finditer(sentence):
        if m.start() > pos:
            tokens.append(("plain", sentence[pos : m.start()]))
        k = m.lastgroup or "plain"
        t = m.group(0)
        if k == "logic" and t and t[0] in "，,；;":
            tokens.append(("plain", t[0]))
            tokens.append(("logic", t[1:]))
        else:
            tokens.append((k, t))
        pos = m.end()
    if pos < len(sentence):
        tokens.append(("plain", sentence[pos:]))
    return tokens


# --------------------------------------------------------------------------- #
# Low-Level python-docx XML Helpers
# --------------------------------------------------------------------------- #


def _style_run(
    run,
    *,
    size: float = 9.2,
    bold: bool = False,
    italic: bool = False,
    color: str | RGBColor = _INK_HEX,
) -> Any:
    run.bold = bold
    run.italic = italic
    run.font.size = Pt(size)
    run.font.name = _FONT_EASTASIA
    run.font.color.rgb = color if isinstance(color, RGBColor) else _rgb(color)
    rpr = run._r.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:ascii"), _FONT_ASCII)
    rfonts.set(qn("w:hAnsi"), _FONT_ASCII)
    rfonts.set(qn("w:eastAsia"), _FONT_EASTASIA)
    rfonts.set(qn("w:cs"), _FONT_EASTASIA)
    return run


def _set_shading(cell, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    for old in tc_pr.findall(qn("w:shd")):
        tc_pr.remove(old)
    tc_pr.append(
        parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:color="auto" w:fill="{fill_hex}"/>')
    )


def _set_margins(cell, *, top: int = 65, bottom: int = 65, left: int = 90, right: int = 90) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    for old in tc_pr.findall(qn("w:tcMar")):
        tc_pr.remove(old)
    tc_pr.append(
        parse_xml(
            f'<w:tcMar {nsdecls("w")}>'
            f'<w:top w:w="{top}" w:type="dxa"/>'
            f'<w:bottom w:w="{bottom}" w:type="dxa"/>'
            f'<w:left w:w="{left}" w:type="dxa"/>'
            f'<w:right w:w="{right}" w:type="dxa"/>'
            f"</w:tcMar>"
        )
    )


def _set_cell_width(cell, width_cm: float) -> None:
    cell.width = Cm(width_cm)
    tc_pr = cell._tc.get_or_add_tcPr()
    for old in tc_pr.findall(qn("w:tcW")):
        tc_pr.remove(old)
    dxa = int(round(width_cm * 567))
    tc_pr.append(parse_xml(f'<w:tcW {nsdecls("w")} w:w="{dxa}" w:type="dxa"/>'))


def _set_table_grid(tbl, widths_cm: Sequence[float]) -> None:
    tbl_pr = tbl._tbl.tblPr
    for old in tbl_pr.findall(qn("w:tblW")):
        tbl_pr.remove(old)
    total_dxa = int(round(sum(widths_cm) * 567))
    tbl_pr.append(parse_xml(f'<w:tblW {nsdecls("w")} w:w="{total_dxa}" w:type="dxa"/>'))
    for old in tbl_pr.findall(qn("w:tblLayout")):
        tbl_pr.remove(old)
    tbl_pr.append(parse_xml(f'<w:tblLayout {nsdecls("w")} w:type="fixed"/>'))
    grid = tbl._tbl.tblGrid
    if grid is not None:
        for child in list(grid):
            grid.remove(child)
        for w in widths_cm:
            gc = OxmlElement("w:gridCol")
            gc.set(qn("w:w"), str(int(round(w * 567))))
            grid.append(gc)


def _set_table_borders(tbl, border_hex: str = _BORDER_HEX) -> None:
    tbl_pr = tbl._tbl.tblPr
    for old in tbl_pr.findall(qn("w:tblBorders")):
        tbl_pr.remove(old)
    tbl_pr.append(
        parse_xml(
            f'<w:tblBorders {nsdecls("w")}>'
            f'<w:top w:val="single" w:sz="6" w:space="0" w:color="{_NAVY_HEX}"/>'
            f'<w:bottom w:val="single" w:sz="6" w:space="0" w:color="{_NAVY_HEX}"/>'
            f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="{border_hex}"/>'
            f'<w:left w:val="none"/><w:right w:val="none"/>'
            f'<w:insideV w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
            f"</w:tblBorders>"
        )
    )


def _set_paragraph_bottom_border(p, color_hex: str = _NAVY_HEX, sz: int = 8) -> None:
    ppr = p._p.get_or_add_pPr()
    for old in ppr.findall(qn("w:pBdr")):
        ppr.remove(old)
    ppr.append(
        parse_xml(
            f'<w:pBdr {nsdecls("w")}>'
            f'<w:bottom w:val="single" w:sz="{sz}" w:space="4" w:color="{color_hex}"/>'
            f"</w:pBdr>"
        )
    )


def _add_page_number_footer(section) -> None:
    footer = section.footer
    p = footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.space_after = Pt(0)
    _style_run(p.add_run("第 "), size=8.0, color=_MUTED_HEX)
    for field in ("PAGE", " / ", "NUMPAGES"):
        if field == " / ":
            _style_run(p.add_run(" 页 / 共 "), size=8.0, color=_MUTED_HEX)
            continue
        r = p.add_run()
        _style_run(r, size=8.0, color=_MUTED_HEX)
        fld_begin = parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="begin"/>')
        instr = parse_xml(f'<w:instrText {nsdecls("w")} xml:space="preserve"> {field} </w:instrText>')
        fld_sep = parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="separate"/>')
        fld_end = parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="end"/>')
        r._r.append(fld_begin)
        r._r.append(instr)
        r._r.append(fld_sep)
        r._r.append(fld_end)
    _style_run(p.add_run(" 页"), size=8.0, color=_MUTED_HEX)


# --------------------------------------------------------------------------- #
# High-Level Institutional Block Builders
# --------------------------------------------------------------------------- #


def _init_doc(header_title: str) -> docx.Document:
    doc = docx.Document()
    normal = doc.styles["Normal"]
    normal.font.name = _FONT_EASTASIA
    normal.font.size = Pt(9.5)
    normal.font.color.rgb = _rgb(_SLATE_HEX)
    rpr = normal.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:ascii"), _FONT_ASCII)
    rfonts.set(qn("w:hAnsi"), _FONT_ASCII)
    rfonts.set(qn("w:eastAsia"), _FONT_EASTASIA)
    rfonts.set(qn("w:cs"), _FONT_EASTASIA)

    sec = doc.sections[0]
    sec.page_width = Cm(21.0)
    sec.page_height = Cm(29.7)
    sec.top_margin = Cm(1.8)
    sec.bottom_margin = Cm(1.8)
    sec.left_margin = Cm(2.0)
    sec.right_margin = Cm(2.0)
    sec.different_first_page_header_footer = True

    p_h = sec.header.paragraphs[0]
    p_h.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p_h.paragraph_format.space_after = Pt(2)
    _style_run(p_h.add_run(_clean_text(header_title)), size=8.0, color=_MUTED_HEX)
    _set_paragraph_bottom_border(p_h, color_hex="DCE4EE", sz=4)
    _add_page_number_footer(sec)
    return doc


def _add_section_heading(doc: docx.Document, title: str, subtitle: str = "") -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(12)
    p.paragraph_format.space_after = Pt(3 if subtitle else 6)
    p.paragraph_format.keep_with_next = True
    _set_paragraph_bottom_border(p, color_hex=_NAVY_HEX, sz=8)
    _style_run(p.add_run(_clean_text(title)), size=13.5, bold=True, color=_COVER_NAVY_HEX)
    if subtitle:
        ps = doc.add_paragraph()
        ps.paragraph_format.space_before = Pt(2)
        ps.paragraph_format.space_after = Pt(6)
        ps.paragraph_format.keep_with_next = True
        _style_run(ps.add_run(_clean_text(subtitle)), size=8.6, color=_MUTED_HEX)


def _add_subsection_heading(doc: docx.Document, title: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(8)
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.keep_with_next = True
    _style_run(p.add_run("▪ "), size=10.0, bold=True, color=_SUB_HEX)
    _style_run(p.add_run(_clean_text(title)), size=10.6, bold=True, color=_NAVY_HEX)


def _add_body_paragraph(doc: docx.Document, text: str, *, highlight: bool = True) -> None:
    clean = _clean_text(text, default="")
    if not clean:
        return
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(1)
    p.paragraph_format.space_after = Pt(4.5)
    p.paragraph_format.line_spacing = 1.32
    if not highlight:
        _style_run(p.add_run(clean), size=9.2, color=_SLATE_HEX)
        return
    for kind, tok in _tokenize_insight(clean):
        rgb, is_bold = _INSIGHT_TOKEN_COLORS.get(kind, (_rgb(_SLATE_HEX), False))
        # Soften logic-word highlighting in regular body prose so numbers/findings pop cleanly
        if kind == "logic":
            rgb, is_bold = _rgb(_SLATE_HEX), False
        _style_run(p.add_run(tok), size=9.2, bold=is_bold, color=rgb)


def _add_callout(
    doc: docx.Document,
    title: str,
    body: str,
    *,
    tone: str = "navy",
    highlight_body: bool = True,
) -> None:
    bd_hex, bg_hex = _TONE_STYLE.get(tone, (_NAVY_HEX, "F4F8FD"))
    tbl = doc.add_table(rows=1, cols=1)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    _set_table_grid(tbl, [_CONTENT_WIDTH_CM])
    tbl_pr = tbl._tbl.tblPr
    for old in tbl_pr.findall(qn("w:tblBorders")):
        tbl_pr.remove(old)
    tbl_pr.append(
        parse_xml(
            f'<w:tblBorders {nsdecls("w")}>'
            f'<w:left w:val="single" w:sz="24" w:space="0" w:color="{bd_hex}"/>'
            f'<w:top w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
            f'<w:bottom w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
            f'<w:right w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
            f"</w:tblBorders>"
        )
    )
    row = tbl.rows[0]
    row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    cell = row.cells[0]
    _set_cell_width(cell, _CONTENT_WIDTH_CM)
    _set_shading(cell, bg_hex)
    _set_margins(cell, top=85, bottom=85, left=140, right=120)

    p0 = cell.paragraphs[0]
    p0.paragraph_format.space_after = Pt(3)
    _style_run(p0.add_run(_clean_text(title)), size=9.4, bold=True, color=bd_hex)

    p1 = cell.add_paragraph()
    p1.paragraph_format.space_after = Pt(0)
    p1.paragraph_format.line_spacing = 1.32
    clean_body = _clean_text(body)
    if highlight_body:
        for kind, tok in _tokenize_insight(clean_body):
            rgb, is_bold = _INSIGHT_TOKEN_COLORS.get(kind, (_rgb(_SLATE_HEX), False))
            _style_run(p1.add_run(tok), size=9.0, bold=is_bold, color=rgb)
    else:
        _style_run(p1.add_run(clean_body), size=9.0, color=_SLATE_HEX)

    sp = doc.add_paragraph()
    sp.paragraph_format.space_after = Pt(3.5)


def _compute_col_widths(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[float]:
    ncols = len(headers)
    if ncols <= 0:
        return []
    weights: list[float] = []
    for ci in range(ncols):
        hlen = len(str(headers[ci]))
        sample_lens = [len(_clean_text(r[ci])) for r in rows[:20] if ci < len(r)]
        avg_len = (sum(sample_lens) / len(sample_lens)) if sample_lens else hlen
        w = max(hlen * 1.1, min(avg_len, 42.0))
        weights.append(max(w, 4.5))
    total = sum(weights) or 1.0
    raw = [_CONTENT_WIDTH_CM * (w / total) for w in weights]
    # Clamp minimum column width so headers never break single characters awkwardly
    min_w = 1.35 if ncols >= 6 else 1.8
    clamped = [max(min_w, x) for x in raw]
    scale = _CONTENT_WIDTH_CM / sum(clamped)
    return [round(x * scale, 2) for x in clamped]


def _add_styled_table(
    doc: docx.Document,
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
    widths_cm: Sequence[float] | None = None,
    *,
    caption: str = "",
    max_rows: int | None = None,
) -> bool:
    if not headers or not rows:
        return False
    display_rows = list(rows[:max_rows]) if max_rows else list(rows)
    widths = list(widths_cm) if widths_cm and len(widths_cm) == len(headers) else _compute_col_widths(headers, display_rows)
    if widths:
        diff = round(_CONTENT_WIDTH_CM - sum(widths), 2)
        if abs(diff) > 0.01:
            widths[-1] = round(max(1.2, widths[-1] + diff), 2)

    if caption:
        pc = doc.add_paragraph()
        pc.paragraph_format.space_before = Pt(4)
        pc.paragraph_format.space_after = Pt(3)
        pc.paragraph_format.keep_with_next = True
        _style_run(pc.add_run(_clean_text(caption)), size=9.0, bold=True, color=_NAVY_HEX)

    ncols = len(headers)
    tbl = doc.add_table(rows=1 + len(display_rows), cols=ncols)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    _set_table_grid(tbl, widths)
    _set_table_borders(tbl)

    hdr_row = tbl.rows[0]
    hdr_pr = hdr_row._tr.get_or_add_trPr()
    hdr_pr.append(OxmlElement("w:tblHeader"))
    hdr_pr.append(OxmlElement("w:cantSplit"))
    h_font = 8.0 if ncols >= 6 else 8.6
    for i, h in enumerate(headers):
        c = hdr_row.cells[i]
        _set_cell_width(c, widths[i])
        _set_shading(c, _NAVY_HEX)
        _set_margins(c, top=70, bottom=70, left=75, right=75)
        c.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        p = c.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        _style_run(p.add_run(_clean_text(h)), size=h_font, bold=True, color="FFFFFF")

    b_font = 7.8 if ncols >= 6 else 8.3
    for r_i, r_vals in enumerate(display_rows):
        row = tbl.rows[r_i + 1]
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        bg = _ZEBRA_HEX if r_i % 2 == 1 else "FFFFFF"
        for c_i in range(ncols):
            val = r_vals[c_i] if c_i < len(r_vals) else "-"
            c = row.cells[c_i]
            _set_cell_width(c, widths[c_i])
            _set_shading(c, bg)
            _set_margins(c, top=55, bottom=55, left=75, right=75)
            c.vertical_alignment = WD_ALIGN_VERTICAL.TOP
            p = c.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.22
            txt = _clean_text(val)
            color = _MUTED_HEX if txt in ("-", "—") else _INK_HEX
            if "高危" in txt or "红线" in txt:
                color = _RISK_HEX
            elif "近12月一般涉诉" in txt or "外围噪声" in txt or "待清洗" in txt:
                color = _WARN_HEX
            elif "全周期低风险清洁" in txt or "核心主力客群" in txt:
                color = _POS_HEX
            _style_run(p.add_run(txt), size=b_font, bold=(c_i == 0), color=color)

    if max_rows and len(rows) > max_rows:
        pn = doc.add_paragraph()
        pn.paragraph_format.space_before = Pt(2)
        pn.paragraph_format.space_after = Pt(4)
        _style_run(
            pn.add_run(f"注：本表展示前 {max_rows} 条代表记录（共 {len(rows)} 条），全量记录留存于同目录冻结结构化数据（report.json）。"),
            size=8.0,
            italic=True,
            color=_MUTED_HEX,
        )
    else:
        sp = doc.add_paragraph()
        sp.paragraph_format.space_after = Pt(4)
    return True


def _add_figure_block(
    doc: docx.Document,
    title: str,
    png_bytes: bytes,
    *,
    caption: str = "",
    width_cm: float = 15.6,
) -> None:
    tbl = doc.add_table(rows=2, cols=1)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    _set_table_grid(tbl, [_CONTENT_WIDTH_CM])
    _set_table_borders(tbl, border_hex="DCE4EE")

    r0 = tbl.rows[0]
    r0._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    c0 = r0.cells[0]
    _set_cell_width(c0, _CONTENT_WIDTH_CM)
    _set_shading(c0, _CARD_BG_HEX)
    _set_margins(c0, top=55, bottom=55, left=105, right=105)
    p0 = c0.paragraphs[0]
    p0.paragraph_format.space_after = Pt(0)
    p0.paragraph_format.keep_with_next = True
    _style_run(p0.add_run(_clean_text(title)), size=9.0, bold=True, color=_NAVY_HEX)

    r1 = tbl.rows[1]
    r1._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    c1 = r1.cells[0]
    _set_cell_width(c1, _CONTENT_WIDTH_CM)
    _set_shading(c1, "FFFFFF")
    _set_margins(c1, top=70, bottom=65, left=65, right=65)
    p1 = c1.paragraphs[0]
    p1.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p1.paragraph_format.space_after = Pt(4 if caption else 0)
    p1.add_run().add_picture(io.BytesIO(png_bytes), width=Cm(width_cm))
    if caption:
        p2 = c1.add_paragraph()
        p2.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p2.paragraph_format.space_after = Pt(0)
        _style_run(p2.add_run(_clean_text(caption)), size=8.0, color=_MUTED_HEX)

    sp = doc.add_paragraph()
    sp.paragraph_format.space_after = Pt(4.5)


# --------------------------------------------------------------------------- #
# HTML SVG Extraction & 2x Retina Playwright Rasterization
# --------------------------------------------------------------------------- #


def _svg_dimensions(svg: str) -> tuple[int, int]:
    vb = re.search(r'viewBox="[\d.\-]+\s+[\d.\-]+\s+([\d.]+)\s+([\d.]+)"', svg)
    if vb:
        return max(320, int(float(vb.group(1)))), max(140, int(float(vb.group(2))))
    mw = re.search(r'\bwidth="([\d.]+)"', svg)
    mh = re.search(r'\bheight="([\d.]+)"', svg)
    w = int(float(mw.group(1))) if mw else 828
    h = int(float(mh.group(1))) if mh else 280
    return max(320, w), max(140, h)


def _extract_preferred_svg(block_html: str) -> str | None:
    """Prefer wide desktop SVG inside a chart frame so Word never picks compact mobile SVGs."""
    for pat in (
        r'<div[^>]*class="[^"]*\bchart-static-wide\b[^"]*"[^>]*>[\s\S]*?(<svg\b[\s\S]*?</svg>)',
        r'<div[^>]*class="[^"]*\bchart-static\b(?![^"]*\bchart-static-compact\b)[^"]*"[^>]*>[\s\S]*?(<svg\b[\s\S]*?</svg>)',
        r'(<svg\b[\s\S]*?</svg>)',
    ):
        m = re.search(pat, block_html, flags=re.I)
        if m:
            return m.group(1)
    return None


def extract_svgs_from_cohort_html(html_document: str | None) -> list[dict[str, Any]]:
    """Extract embedded ECharts SVGs keyed by panel_key from cohort HTML (1:1 per chart-frame)."""
    if not html_document:
        return []
    items: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    # 1. Article-edition figure blocks
    art_pat = re.compile(
        r'<div class="article-figure-block">([\s\S]*?)'
        r'<p class="article-figure-caption">([\s\S]*?)</p></div>',
        flags=re.I,
    )
    for idx, m in enumerate(art_pat.finditer(html_document), start=1):
        inner, cap_html = m.group(1), m.group(2)
        svg_str = _extract_preferred_svg(inner)
        if not svg_str:
            continue
        id_m = re.search(r'id="figure-([^"]+)"', inner)
        panel_key = id_m.group(1) if id_m else f"figure_{idx}"
        if panel_key in seen_keys:
            continue
        seen_keys.add(panel_key)
        cap_plain = _clean_text(cap_html)
        cap_plain = re.sub(r"^图\s*\d+\s*", "", cap_plain).strip()
        if "。" in cap_plain:
            title, note = cap_plain.split("。", 1)
            title, note = title.strip(), note.strip()
        else:
            title, note = cap_plain or f"客群可视化图谱 {idx}", ""
        w, h = _svg_dimensions(svg_str)
        items.append({
            "key": panel_key,
            "title": title,
            "caption": note,
            "svg": svg_str,
            "width": w,
            "height": h,
        })

    # 2. Fallback for non-article / overview / visual-portrait HTML figures
    if not items:
        fig_pat = re.compile(r"<figure\b[^>]*>([\s\S]*?)</figure>", flags=re.I)
        for idx, m in enumerate(fig_pat.finditer(html_document), start=1):
            block = m.group(0)
            svg_str = _extract_preferred_svg(block)
            if not svg_str:
                continue
            w, h = _svg_dimensions(svg_str)
            if w < 220 or h < 100:
                continue
            id_m = re.search(r'id="(?:figure-)?([^"]+)"', block)
            panel_key = id_m.group(1) if id_m else f"chart_{idx}"
            if panel_key in seen_keys:
                continue
            seen_keys.add(panel_key)
            cap_m = re.search(r"<figcaption[^>]*>([\s\S]*?)</figcaption>", block, flags=re.I)
            title = _clean_text(cap_m.group(1)) if cap_m else f"客群可视化图谱 {idx}"
            items.append({
                "key": panel_key,
                "title": title,
                "caption": "",
                "svg": svg_str,
                "width": w,
                "height": h,
            })

    # 3. Safety net: capture any standalone .chart-box / .chart-frame blocks missed above
    if not items:
        box_pat = re.compile(
            r'<div[^>]*class="[^"]*\bchart-box\b[^"]*"[^>]*aria-label="([^"]*)"[^>]*>([\s\S]*?)'
            r'<div[^>]*class="[^"]*\bchart-canvas\b',
            flags=re.I,
        )
        for idx, m in enumerate(box_pat.finditer(html_document), start=1):
            label, inner = _clean_text(m.group(1)), m.group(2)
            svg_str = _extract_preferred_svg(inner)
            if not svg_str:
                continue
            panel_key = f"chart_box_{idx}"
            if panel_key in seen_keys:
                continue
            seen_keys.add(panel_key)
            w, h = _svg_dimensions(svg_str)
            items.append({
                "key": panel_key,
                "title": label or f"客群可视化图谱 {idx}",
                "caption": "",
                "svg": svg_str,
                "width": w,
                "height": h,
            })

    return items


def rasterize_svgs_png(svg_items: Sequence[Mapping[str, Any]]) -> dict[str, bytes]:
    """Rasterize SVGs to crisp 2x Retina PNGs via cross-platform multi-tier engine."""
    if not svg_items:
        return {}
    from docx_report_kit import rasterize_svgs_cross_platform

    batch: list[tuple[str, str, int]] = []
    for item in svg_items:
        w = int(item.get("width") or 828)
        render_w = min(max(w, 600), 900)
        batch.append((str(item["key"]), str(item.get("svg") or ""), render_w))
    return rasterize_svgs_cross_platform(batch)


# --------------------------------------------------------------------------- #
# Cohort Insight & Summary Data Extractors
# --------------------------------------------------------------------------- #


def _build_insights_for_docx(
    report: Mapping[str, Any],
    story: Mapping[str, Any],
) -> list[dict[str, str]]:
    """Build synchronized evidence-first insights for Word."""
    raw_items = build_cohort_data_insights(story) if story else []
    results: list[dict[str, str]] = []
    for idx, it in enumerate(raw_items):
        sent = _clean_text(_fuse_cohort_sentence(it["evidence"], it["conclusion"], idx))
        results.append({
            "index": it["index"],
            "topic": _clean_text(it["topic"]),
            "tag": _clean_text(it["tag"]),
            "tone": it.get("tone") or "info",
            "sentence": sent,
        })
    if results:
        return results

    # Fallback for non-article / overview reports
    fallback_lines: list[tuple[str, str, str]] = []
    for item in (report.get("insights") or [])[:4]:
        if isinstance(item, Mapping) and item.get("evidence"):
            topic = _clean_text(item.get("feature") or "客群核心特征")
            ev = _clean_text(item.get("evidence"))
            co = _clean_text(item.get("interpretation") or "可作为存量客群画像对照与筛客口径参考。")
            fallback_lines.append((topic, ev, co))
    if not fallback_lines:
        for i, line in enumerate((report.get("executive_summary") or [])[:4], start=1):
            txt = _clean_text(line, default="")
            if txt:
                fallback_lines.append((f"核心发现 {i}", txt, "建议结合企业明细与口径边界开展分层复核。"))
    for idx, (topic, ev, co) in enumerate(fallback_lines):
        results.append({
            "index": f"{idx + 1:02d}",
            "topic": topic,
            "tag": "数据洞察",
            "tone": "info",
            "sentence": _clean_text(_fuse_cohort_sentence(ev, co, idx)),
        })
    return results


def _build_overview_matrix_rows(
    report: Mapping[str, Any],
    story: Mapping[str, Any],
) -> list[list[str]]:
    subject = report.get("subject") or {}
    core = report.get("core_analysis") or {}
    ds = report.get("data_source") or {}
    profiles = [p for p in (core.get("profiles") or []) if isinstance(p, Mapping)]
    mappings = [m for m in (core.get("mappings") or []) if isinstance(m, Mapping)]
    bs = core.get("business_similarity") or {}
    bs_counts = bs.get("counts") or {}
    rd = core.get("risk_dual_track") or {}
    qr = ds.get("quality_report") or {}

    n_ent = int(subject.get("enterprise_count") or len(profiles))
    n_rows = int(subject.get("row_count") or len(mappings) or n_ent)
    rows: list[list[str]] = [
        [
            "名单规模与确权主体",
            f"{n_ent} 家独立企业（原名单 {n_rows} 行）",
            "按统一社会信用代码与工商全称去重确权，严格坚持一企一行统计口径",
        ]
    ]

    # Top industry & region snapshot
    ind_cnt = Counter(str(p.get("industry_l2") or p.get("industry") or "").strip() for p in profiles)
    ind_cnt.pop("", None)
    if ind_cnt:
        top_inds = "、".join(f"{k}({v}家)" for k, v in ind_cnt.most_common(3))
        rows.append([
            "登记行业聚集度",
            f"覆盖 {len(ind_cnt)} 个国标二级行业",
            f"头部行业：{top_inds}（可判 {sum(ind_cnt.values())}/{n_ent} 家）",
        ])

    prov_cnt = Counter(str(p.get("province") or "").strip() for p in profiles)
    prov_cnt.pop("", None)
    city_cnt = Counter(str(p.get("city") or "").strip() for p in profiles)
    city_cnt.pop("", None)
    if prov_cnt:
        top_p = "、".join(f"{k}({v}家)" for k, v in prov_cnt.most_common(3))
        rows.append([
            "区域空间分布",
            f"{len(prov_cnt)} 个省份 / {len(city_cnt)} 个城市",
            f"注册地主力集中于 {top_p}（注册地口径，非经营/项目地）",
        ])

    # Scale & tenure baseline
    size_cnt = Counter(str(p.get("size") or "").strip() for p in profiles)
    size_cnt.pop("", None)
    ages = [int(p["age_years"]) for p in profiles if isinstance(p.get("age_years"), (int, float))]
    scale_bits = [f"{k} {v} 家" for k, v in size_cnt.most_common(4)]
    age_note = f"成立年限 {min(ages)}–{max(ages)} 年（中位数约 {sorted(ages)[len(ages)//2]} 年）" if ages else "成立年限按工商快照核计"
    if scale_bits or ages:
        rows.append([
            "体量结构与成立年限",
            " / ".join(scale_bits[:3]) if scale_bits else f"可判年限 {len(ages)} 家",
            age_note,
        ])

    # Target cohort archetypes from KPI strip
    for item in (story.get("kpi_strip") or ()):
        lbl = str(item.get("label") or "")
        if any(k in lbl for k in ("目标客群", "核心客群", "高共识基线")):
            rows.append([lbl, str(item.get("value") or "-"), str(item.get("note") or "-")])

    # Business identification & similarity
    if bs_counts:
        rows.append([
            "逐企业务识别与相似度",
            f"识别 {bs_counts.get('profiled_count', 0)}/{n_ent} 家 · 重合对 {bs_counts.get('matched_pairs', 0)} 对",
            f"非登记线索佐证 {bs_counts.get('activity_count', 0)} 家；重合 ≥2 项特征 {bs_counts.get('multi_match_pairs', 0)} 对（跨行业 {bs_counts.get('cross_industry_pairs', 0)} 对）",
        ])

    # Risk dual-track stratification when present
    if isinstance(rd, Mapping) and rd.get("evaluated_subjects"):
        tiers_by_code = {t.get("tier_code"): t for t in (rd.get("tiers") or []) if isinstance(t, Mapping)}
        hi = int((tiers_by_code.get("current_high") or {}).get("count") or 0)
        wa = int((tiers_by_code.get("current_watch") or {}).get("count") or 0)
        ho = int((tiers_by_code.get("historical_only") or {}).get("count") or 0)
        cl = int((tiers_by_code.get("all_clean") or {}).get("count") or 0)
        rows.append([
            "风险时效双轨分层",
            f"当前高危 {hi} 家 / 近12月观察 {wa} 家 / 仅历史 {ho} 家 / 清洁 {cl} 家",
            f"有效核查 {rd.get('evaluated_subjects')} 家 · 时效切分点 {rd.get('cutoff_date') or '-'}",
        ])

    # Data coverage summary
    q_prods = ds.get("queried_product_count") or len([p for p in (ds.get("products") or []) if isinstance(p, Mapping) and p.get("used")])
    o_prods = ds.get("observed_product_count")
    cov_pct = qr.get("coverage_pct")
    if q_prods or cov_pct is not None:
        cov_val = f"章节覆盖率 {cov_pct}%" if cov_pct is not None else f"实采 {q_prods} 项数据维度"
        cov_hint = f"已核验 {q_prods} 项企业公开数据维度" + (f"（{o_prods} 项产生有效观测记录）" if o_prods else "")
        rows.append(["数据覆盖与核验深度", cov_val, cov_hint])

    return rows


def _panel_from_chapters(raw_report: Mapping[str, Any], panel_key: str) -> Mapping[str, Any]:
    core = raw_report.get("core_analysis") or {}
    for ch in (core.get("portfolio_chapters") or ()):
        if not isinstance(ch, Mapping):
            continue
        for pan in (ch.get("panels") or ()):
            if isinstance(pan, Mapping) and pan.get("key") == panel_key:
                return pan
    return {}


def _subject_archetype_map(raw_report: Mapping[str, Any]) -> dict[str, str]:
    """Map subject_id -> concise target cohort tier label from frozen cohort-target-archetypes."""
    pan = _panel_from_chapters(raw_report, "cohort-target-archetypes")
    mapping: dict[str, str] = {}
    for row in (pan.get("rows") or ()):
        if not isinstance(row, Mapping):
            continue
        label = _clean_text(row.get("label") or "", default="")
        if not label:
            continue
        short = label.replace("｜", "·")
        for sid in (row.get("subject_ids") or ()):
            if sid and str(sid) not in mapping:
                mapping[str(sid)] = short
    return mapping


def _build_recommendations_rows_for_docx(
    raw_report: Mapping[str, Any],
    sections_by_key: Mapping[str, Mapping[str, Any]],
) -> tuple[list[list[str]], str]:
    """Extract or synthesize evidence-bound screening criteria & action rows for Word.

    Ensures 「客群筛选口径与行动建议」 ALWAYS renders whenever action guidance or
    archetype/modeling screening criteria exist in the frozen report.json.
    """
    core = raw_report.get("core_analysis") or {}
    rec_rows: list[list[str]] = []

    # 1. Primary: frozen article recommendations section
    rec_sec = sections_by_key.get("recommendations")
    if rec_sec and rec_sec.get("subsections"):
        for sub in (rec_sec.get("subsections") or ()):
            if not isinstance(sub, Mapping):
                continue
            rtitle = _clean_text(sub.get("title") or "-")
            basis = action = verify = "-"
            for para in (sub.get("paragraphs") or ()):
                pt = _clean_text(para, default="")
                if pt.startswith("依据："):
                    basis = pt[3:].strip()
                elif pt.startswith("建议："):
                    action = pt[3:].strip()
                elif pt.startswith("需核实："):
                    verify = pt[4:].strip()
                elif basis == "-":
                    basis = pt
            rec_rows.append([rtitle, basis, action, verify])

    # 2. Secondary: portfolio_brief.recommendations
    if not rec_rows:
        pb = core.get("portfolio_brief") if isinstance(core.get("portfolio_brief"), Mapping) else {}
        for item in (pb.get("recommendations") or ()):
            if not isinstance(item, Mapping):
                continue
            rec_rows.append([
                _clean_text(item.get("title") or "-"),
                _clean_text(item.get("basis") or "-"),
                _clean_text(item.get("action") or "-"),
                _clean_text(item.get("verify") or "-"),
            ])

    # 3. Fallback for frozen reports whose archetype tiers (e.g., 核心细分客群1..4) carry
    #    explicit screening & action boundaries in cohort-target-archetypes / board-modeling
    if not rec_rows:
        arch_pan = _panel_from_chapters(raw_report, "cohort-target-archetypes")
        arch_tbl = arch_pan.get("proof_table") if isinstance(arch_pan.get("proof_table"), Mapping) else None
        if not arch_tbl:
            cd_sec = sections_by_key.get("cohort-discovery") or {}
            for sub in (cd_sec.get("subsections") or ()):
                if isinstance(sub, Mapping) and isinstance(sub.get("table"), Mapping):
                    cols = sub["table"].get("columns") or []
                    if any("客群筛选" in str(c) or "动作边界" in str(c) for c in cols):
                        arch_tbl = sub["table"]
                        break
        if isinstance(arch_tbl, Mapping):
            for row in (arch_tbl.get("rows") or ()):
                if not isinstance(row, Sequence) or len(row) < 5:
                    continue
                t_raw = _clean_text(row[0])
                cnt_part = _clean_text(row[1])
                prof_segs = [s.strip() for s in _clean_text(row[2], default="").split("；") if s.strip()]
                biz_segs = [s.strip() for s in _clean_text(row[3], default="").split("；") if s.strip()]
                picked = [cnt_part]
                if prof_segs:
                    picked.append(prof_segs[0])
                if biz_segs:
                    picked.append(biz_segs[0])
                if len(biz_segs) > 1 and ("持证" in biz_segs[-1] or "有记录" in biz_segs[-1]):
                    picked.append(biz_segs[-1])
                basis_txt = " ｜ ".join(picked) + "。"
                action_txt = _clean_text(row[4])
                if "其他配套" in t_raw or "三梯队" in t_raw:
                    rtitle = f"{t_raw}：按实证业务关键词二次分流与配套筛选"
                    verify_txt = "核验主营业务关键词与核心赛道工艺协同度，避免非核心配套混淆主客群口径。"
                elif "核心制造" in t_raw or "核心细分客群" in t_raw:
                    rtitle = f"{t_raw}：按细分赛道定制标杆案例与筛客口径"
                    verify_txt = "核验该细分赛道核心工艺参数、关键设备配套环节与高新/专利研发门槛。"
                elif "核心主力客群" in t_raw:
                    rtitle = f"{t_raw}：提炼标杆筛选口径并优先扩样"
                    verify_txt = "自产工艺等级、产品技术参数与高新/专利持证门槛。"
                elif "垂直协同客群" in t_raw:
                    rtitle = f"{t_raw}：区分渠道分销与技术配套服务定位"
                    verify_txt = "核验属于主赛道经销代理还是研发测试与系统集成配套方。"
                elif "待清洗" in t_raw or "外围" in t_raw:
                    rtitle = f"{t_raw}：先隔离非核心主体再固化筛客模型"
                    verify_txt = "核验是否确为关联保障主体、承运方或缺少主营线索的待补查样本。"
                else:
                    rtitle = f"{t_raw}：按实证特征分层制定筛客与拓展动作"
                    verify_txt = "核验目标主体实际业务角色、核心资质与主赛道匹配度。"
                rec_rows.append([rtitle, basis_txt, action_txt, verify_txt])

        # Multi-board homogeneity / track differentiation guidance
        hom_pan = _panel_from_chapters(raw_report, "board-homogeneity")
        if isinstance(hom_pan, Mapping) and hom_pan.get("finding"):
            rec_rows.append([
                "按细分行业和实际业务安排访谈",
                _clean_text(hom_pan.get("finding")),
                "围绕各业务赛道差异（专利深度、官网推广活跃度、组织网络）准备细分行业方案与访谈提纲，避免在高度同质名单内强行按静态属性切分高/低价值层。",
                "核验目标客户所属具体工艺赛道、核心设备/软件配套场景及采购决策链条。",
            ])

        # Risk dual-track action guidance if present
        rd = core.get("risk_dual_track") if isinstance(core.get("risk_dual_track"), Mapping) else {}
        if rd.get("evaluated_subjects"):
            tiers_map = {t.get("tier_code"): t for t in (rd.get("tiers") or ()) if isinstance(t, Mapping)}
            hi_cnt = int((tiers_map.get("current_high") or {}).get("count") or 0)
            hist_cnt = int((tiers_map.get("historical_only") or {}).get("count") or 0)
            eval_cnt = int(rd.get("evaluated_subjects") or 0)
            if hi_cnt > 0:
                reps = "、".join((tiers_map.get("current_high") or {}).get("representatives") or ())
                rec_rows.append([
                    "当前高危/恶化回款预警客群：优先启动资信复核与账期管控",
                    f"已核查 {eval_cnt} 家中，{hi_cnt} 家存在失信、限高、当前经营异常或近12个月新增被执行"
                    + (f"（如 {reps}）" if reps else "") + "。",
                    "对高危预警主体优先排查应收回款与执行标的，对仅存历史已结记录的客户保持正常跟进不误伤。",
                    "涉案原被告角色、执行标的金额占比及最新履行/和解进展。",
                ])
            elif hist_cnt > 0:
                rec_rows.append([
                    "风险时效隔离：当前无实质恶化红线，勿因历史已结记录误伤客群",
                    f"已核查 {eval_cnt} 家中，当前高危预警 0 家，{hist_cnt} 家仅存12个月前或已移出历史记录。",
                    "按常规合作策略推进，历史已结涉诉或已移出异常仅作合规留档参考。",
                    "历史案件是否确已履行完毕或移出异常名录。",
                ])

        # Unarchived board gap follow-up if any
        cov_pan = _panel_from_chapters(raw_report, "board-coverage-overview")
        cov_tbl = cov_pan.get("proof_table") if isinstance(cov_pan.get("proof_table"), Mapping) else {}
        unarchived = [
            _clean_text(r[0])
            for r in (cov_tbl.get("rows") or ())
            if isinstance(r, Sequence) and len(r) > 1 and "未归档" in str(r[1])
        ]
        if unarchived:
            rec_rows.append([
                "数据补齐建议：按需补查未归档板块以完善全维评估",
                f"未归档板块：{'、'.join(unarchived)}。",
                "补查上述板块后再对相应维度的活跃度或项目能力下定论，当前不将未查询视作零。",
                "补查覆盖范围、观察时间窗口与有效可判分母。",
            ])

    # Build concise high-consensus screening gate callout text from cohort-consensus-traits
    gate_bits: list[str] = []
    cons_pan = _panel_from_chapters(raw_report, "cohort-consensus-traits")
    cons_tbl = cons_pan.get("proof_table") if isinstance(cons_pan.get("proof_table"), Mapping) else {}
    for row in (cons_tbl.get("rows") or ())[:4]:
        if isinstance(row, Sequence) and len(row) >= 5:
            gate_bits.append(f"{_clean_text(row[0])}（{_clean_text(row[1])}，{_clean_text(row[4])}）")
    consensus_gate_summary = "；".join(gate_bits) + "。" if gate_bits else ""
    return rec_rows[:8], consensus_gate_summary


# --------------------------------------------------------------------------- #
# Main Document Builder
# --------------------------------------------------------------------------- #


def build_cohort_docx(
    report: Mapping[str, Any] | ReportView,
    output_path: Path | str,
    *,
    html_document: str | None = None,
) -> Path:
    """Build an institutional Word (.docx) cohort analysis report."""
    raw_report: Mapping[str, Any] = report.report if isinstance(report, ReportView) else report
    out_path = Path(output_path)
    subject = raw_report.get("subject") or {}
    core = raw_report.get("core_analysis") or {}
    caliber = raw_report.get("caliber") or {}
    ds = raw_report.get("data_source") or {}
    story = core.get("portfolio_article") or {}

    title = _clean_text(raw_report.get("title") or "存量客户多维度B2B画像与客群建模报告")
    run_key = _clean_text(subject.get("run_key") or "", default="")
    business = _clean_text(subject.get("business") or caliber.get("business") or "", default="")
    goal = _clean_text(subject.get("goal") or caliber.get("goal") or "", default="")
    as_of = _clean_text(subject.get("as_of") or ds.get("as_of") or "", default="")
    raw_gen = _clean_text(str(ds.get("generated_at") or "")[:10], default="")
    gen_date = max(raw_gen, as_of) if (raw_gen and as_of) else (raw_gen or as_of or "-")
    n_ent = int(subject.get("enterprise_count") or len(core.get("profiles") or []))
    period_raw = caliber.get("period") or subject.get("period") or ""
    if isinstance(period_raw, Mapping):
        period_txt = f"{period_raw.get('start_month', '')} 至 {period_raw.get('end_month', '')}".strip(" 至")
    else:
        period_txt = _clean_text(period_raw, default="")
        period_txt = re.sub(r"[（(]\s*资料截至[^）)]*[）)]", "", period_txt).strip()

    header_label = f"{run_key} · {title}" if run_key else title
    doc = _init_doc(header_label)

    # Extract & rasterize all HTML SVGs once at 2x Retina DPI
    svg_items = extract_svgs_from_cohort_html(html_document)
    png_map = rasterize_svgs_png(svg_items) if svg_items else {}
    svg_by_key = {str(it["key"]): it for it in svg_items}
    placed_fig_keys: set[str] = set()
    fig_counter = 0

    def _emit_figure(panel_key: str, override_title: str = "", override_caption: str = "") -> bool:
        nonlocal fig_counter
        if panel_key in placed_fig_keys or panel_key not in png_map:
            return False
        it = svg_by_key.get(panel_key) or {}
        fig_counter += 1
        ftitle = _clean_text(override_title or it.get("title") or f"可视化图谱 {fig_counter}")
        fcaption = _clean_text(override_caption or it.get("caption") or "", default="")
        w = int(it.get("width") or 828)
        h = int(it.get("height") or 260)
        # Keep taller or narrower matrices well-proportioned inside A4 page height
        aspect = w / max(h, 1)
        w_cm = 13.8 if aspect < 2.0 else 15.6
        _add_figure_block(doc, f"图 {fig_counter}：{ftitle}", png_map[panel_key], caption=fcaption, width_cm=w_cm)
        placed_fig_keys.add(panel_key)
        return True

    # ------------------------------------------------------------------ #
    # PAGE 1: Deep Navy Executive Cover Block + Overview Matrix Table
    # ------------------------------------------------------------------ #
    cov_tbl = doc.add_table(rows=1, cols=1)
    cov_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    cov_tbl.autofit = False
    _set_table_grid(cov_tbl, [_CONTENT_WIDTH_CM])
    cov_cell = cov_tbl.rows[0].cells[0]
    _set_cell_width(cov_cell, _CONTENT_WIDTH_CM)
    _set_shading(cov_cell, _COVER_NAVY_HEX)
    _set_margins(cov_cell, top=520, bottom=520, left=340, right=340)

    p_tag = cov_cell.paragraphs[0]
    p_tag.paragraph_format.space_after = Pt(12)
    _style_run(
        p_tag.add_run("存量客户多维度画像与客群建模 · 机构级专项分析报告"),
        size=10.2,
        bold=True,
        color=_GOLD_HEX,
    )

    p_title = cov_cell.add_paragraph()
    p_title.paragraph_format.space_after = Pt(10)
    full_cover_title = f"{run_key} · {title}" if run_key and run_key not in title else title
    t_size = 19.5 if len(full_cover_title) > 20 else 23.0
    _style_run(p_title.add_run(_clean_text(full_cover_title)), size=t_size, bold=True, color="FFFFFF")

    sub_parts = [f"覆盖 {n_ent} 家已确认独立主体"]
    if business:
        sub_parts.append(f"对照业务：{business}")
    elif goal:
        sub_parts.append(goal)
    if core.get("risk_dual_track"):
        sub_parts.append("含当前近12个月 vs 历史已结风险时效双轨分层")
    p_sub = cov_cell.add_paragraph()
    p_sub.paragraph_format.space_after = Pt(20)
    _style_run(p_sub.add_run(" × ".join(sub_parts)), size=10.3, color="BFDBFE")

    meta_bits = [f"名单规模：{n_ent} 家独立企业"]
    if as_of:
        meta_bits.append(f"资料截至：{as_of}")
    if period_txt:
        meta_bits.append(f"观察窗口：{period_txt}")
    meta_bits.append(f"编制日期：{gen_date}")
    p_meta = cov_cell.add_paragraph()
    p_meta.paragraph_format.space_after = Pt(2)
    _style_run(p_meta.add_run(" ｜ ".join(meta_bits)), size=8.8, color="CBD5E1")

    doc.add_paragraph().paragraph_format.space_after = Pt(4)

    # Note: Do NOT duplicate executive takeaway callout on Cover Page 1; Page 2 opens directly with colored one-sentence 「数据洞察」.
    overview_rows = _build_overview_matrix_rows(raw_report, story)
    _add_styled_table(
        doc,
        ["核心量化维度", "统计结果", "口径边界与业务解读"],
        overview_rows,
        [4.0, 4.6, 8.4],
        caption="表 1：存量客群总览与核心维度矩阵",
    )
    doc.add_page_break()

    # ------------------------------------------------------------------ #
    # PAGE 2 TOP: Unified Executive-Grade 2-Tier 「数据洞察」 Cards
    # ------------------------------------------------------------------ #
    insights = _build_insights_for_docx(raw_report, story)
    if insights:
        from report_layout_flow import render_docx_data_insights_section

        render_docx_data_insights_section(
            doc,
            insights,
            tokenizer=_tokenize_insight,
            subtitle="",
            content_width_cm=_CONTENT_WIDTH_CM,
        )

    # Dynamic chapter numbering helper
    chap_idx = 0

    def _next_chapter(chapter_title: str, subtitle: str = "") -> None:
        nonlocal chap_idx
        prefix = f"{_CN_NUMS[chap_idx]}、" if chap_idx < len(_CN_NUMS) else f"{chap_idx + 1}. "
        chap_idx += 1
        _add_section_heading(doc, f"{prefix}{chapter_title}", subtitle)

    sections_by_key = {
        str(s.get("key") or ""): s
        for s in (story.get("sections") or ())
        if isinstance(s, Mapping)
    }
    table_seq = 1  # 表 1 already used on cover

    def _next_tbl_caption(title_txt: str) -> str:
        nonlocal table_seq
        table_seq += 1
        return f"表 {table_seq}：{_clean_text(title_txt)}"

    # ------------------------------------------------------------------ #
    # CHAPTER 1: Core Structure & Conclusion Visual Figures
    # ------------------------------------------------------------------ #
    conc_sec = sections_by_key.get("conclusions")
    conc_fig_subs = [
        (sub, str((sub.get("figure") or {}).get("panel") or ""))
        for sub in (conc_sec.get("subsections") or () if conc_sec else ())
        if isinstance(sub, Mapping) and isinstance(sub.get("figure"), Mapping)
    ]
    conc_fig_subs = [(sub, fk) for sub, fk in conc_fig_subs if fk in png_map]
    if conc_fig_subs:
        _next_chapter(
            "客群结构总览与核心可视化图谱",
            "围绕行业分布、企业规模构成、客群层级定位与高频实质业务方向呈现客群全局画像",
        )
        for sub, fk in conc_fig_subs:
            sub_title = _clean_text(sub.get("title") or "", default="")
            if sub_title:
                _add_subsection_heading(doc, sub_title)
            for para in (sub.get("paragraphs") or ())[:1]:
                _add_body_paragraph(doc, para)
            _emit_figure(fk)

    # ------------------------------------------------------------------ #
    # Helper to render an article section cleanly with tables + figures
    # ------------------------------------------------------------------ #
    def _render_article_section(sec_key: str, *, custom_title: str = "", custom_sub: str = "") -> None:
        sec = sections_by_key.get(sec_key)
        if not sec:
            return
        _next_chapter(custom_title or str(sec.get("title") or sec_key), custom_sub or str(sec.get("lead") or ""))
        for sub in (sec.get("subsections") or ()):
            if not isinstance(sub, Mapping):
                continue
            _add_subsection_heading(doc, str(sub.get("title") or ""))
            for para in (sub.get("paragraphs") or ()):
                _add_body_paragraph(doc, para)

            # Risk dual-track summary banner when present
            rds = sub.get("risk_dual_summary")
            if isinstance(rds, Mapping) and rds.get("tiers"):
                tier_bits = [
                    f"{t.get('tier_label')} {t.get('count', 0)} 家（{float(t.get('share_pct') or 0):.1f}%）"
                    for t in rds.get("tiers") or ()
                    if isinstance(t, Mapping)
                ]
                has_hi = any(
                    t.get("tier_code") == "current_high" and int(t.get("count") or 0) > 0
                    for t in rds.get("tiers") or ()
                    if isinstance(t, Mapping)
                )
                _add_callout(
                    doc,
                    f"风险时效四层互斥总览（有效核查 {rds.get('evaluated_subjects', 0)} 家 · 切分点 {rds.get('cutoff_date') or '-'}）",
                    "；".join(tier_bits),
                    tone="risk" if has_hi else "positive",
                    highlight_body=True,
                )

            if isinstance(sub.get("table"), Mapping):
                tbl_data = sub["table"]
                cols = list(tbl_data.get("columns") or [])
                trows = list(tbl_data.get("rows") or [])
                if cols and trows:
                    _add_styled_table(
                        doc,
                        cols,
                        trows,
                        caption=_next_tbl_caption(str(tbl_data.get("title") or sub.get("title") or "统计明细表")),
                    )

            fig = sub.get("figure")
            if isinstance(fig, Mapping) and fig.get("panel"):
                _emit_figure(
                    str(fig["panel"]),
                    override_title=str(fig.get("title") or ""),
                    override_caption=str(fig.get("caption") or ""),
                )

    # ------------------------------------------------------------------ #
    # CHAPTER 2: Consensus Traits & Target Cohort Archetypes
    # ------------------------------------------------------------------ #
    _render_article_section(
        "cohort-discovery",
        custom_sub="提炼跨样本高共识硬特征基线，剥离泛化登记套话，明确互斥客群定位层级与筛客边界",
    )

    # ------------------------------------------------------------------ #
    # CHAPTER 3: Enterprise Business Identification & Peer Similarity Matrix
    # ------------------------------------------------------------------ #
    bs = core.get("business_similarity") if isinstance(core.get("business_similarity"), Mapping) else {}
    has_biz_sec = bool(
        sections_by_key.get("business-identification")
        or sections_by_key.get("business-similarity")
        or (bs.get("profiles") or bs.get("pairs"))
    )
    if has_biz_sec:
        _next_chapter(
            "逐企业务识别与同行业务相似度矩阵",
            "跨登记行业归并经营范围、业务标签、工厂工艺、外贸商品、知识产权及招投标线索，量化两两业务重合度",
        )
        for sk in ("business-identification", "business-similarity"):
            sec = sections_by_key.get(sk)
            if not sec:
                continue
            for sub in (sec.get("subsections") or ()):
                if not isinstance(sub, Mapping):
                    continue
                _add_subsection_heading(doc, str(sub.get("title") or ""))
                for para in (sub.get("paragraphs") or ()):
                    _add_body_paragraph(doc, para)
                if isinstance(sub.get("table"), Mapping):
                    tbl_data = sub["table"]
                    cols = list(tbl_data.get("columns") or [])
                    trows = list(tbl_data.get("rows") or [])
                    if cols and trows:
                        _add_styled_table(
                            doc,
                            cols,
                            trows,
                            caption=_next_tbl_caption(str(tbl_data.get("title") or sub.get("title") or "")),
                        )
                fig = sub.get("figure")
                if isinstance(fig, Mapping) and fig.get("panel"):
                    _emit_figure(
                        str(fig["panel"]),
                        override_title=str(fig.get("title") or ""),
                        override_caption=str(fig.get("caption") or ""),
                    )

        # Enriched Per-Enterprise Business Ledger & Top Similarity Pairs Matrix
        profiles_by_id = {
            str(p.get("subject_id") or ""): p
            for p in (core.get("profiles") or [])
            if isinstance(p, Mapping) and p.get("subject_id")
        }
        bs_profiles = [p for p in (bs.get("profiles") or []) if isinstance(p, Mapping)]
        if bs_profiles:
            _add_subsection_heading(doc, f"逐企业务方向与实证特征台账（{len(bs_profiles)} 家）")
            biz_rows: list[list[str]] = []
            for bp in bs_profiles:
                sid = str(bp.get("subject_id") or "")
                prof = profiles_by_id.get(sid) or {}
                ent_name = str(prof.get("enterprise_name") or sid)
                ind_l2 = str(prof.get("industry_l2") or prof.get("industry") or "-")
                dirs = "、".join(bp.get("directions") or []) or "-"
                feats = "、".join(bp.get("features") or []) or "-"
                corrob = "、".join(bp.get("corroborated_features") or []) or "仅登记线索"
                neighbors = bp.get("neighbors") or []
                top_nb = "-"
                if neighbors and isinstance(neighbors[0], Mapping):
                    nb0 = neighbors[0]
                    nb_name = str((profiles_by_id.get(str(nb0.get("subject_id") or "")) or {}).get("enterprise_name") or nb0.get("subject_id") or "")
                    nb_score = nb0.get("score")
                    score_str = f"{float(nb_score):.1f}%" if isinstance(nb_score, (int, float)) else "-"
                    top_nb = f"{nb_name}（{score_str}）"
                biz_rows.append([ent_name, ind_l2, dirs, feats, corrob, top_nb])
            _add_styled_table(
                doc,
                ["企业名称", "国标二级行业", "核心业务方向", "已识别具体业务特征", "非登记线索佐证", "最高相似同行"],
                biz_rows,
                [3.4, 2.2, 2.6, 3.4, 2.4, 3.0],
                caption=_next_tbl_caption(f"逐企业务识别与最相似同行台账（共 {len(biz_rows)} 家）"),
                max_rows=100,
            )

        bs_pairs = [pr for pr in (bs.get("pairs") or []) if isinstance(pr, Mapping)]
        if bs_pairs:
            sorted_pairs = sorted(
                bs_pairs,
                key=lambda x: (-float(x.get("score") or 0), -int(x.get("overlap_count") or 0)),
            )
            _add_subsection_heading(doc, f"同行高相似业务配对明细（Top {min(20, len(sorted_pairs))} / 共 {len(sorted_pairs)} 对）")
            pair_rows: list[list[str]] = []
            for pr in sorted_pairs[:20]:
                left_name = str((profiles_by_id.get(str(pr.get("left_id") or "")) or {}).get("enterprise_name") or pr.get("left_id") or "-")
                right_name = str((profiles_by_id.get(str(pr.get("right_id") or "")) or {}).get("enterprise_name") or pr.get("right_id") or "-")
                sc = pr.get("score")
                sc_txt = f"{float(sc):.1f}%" if isinstance(sc, (int, float)) else "-"
                rel = str(pr.get("relation") or "-")
                shared = "、".join(pr.get("shared") or []) or "-"
                lvl = str(pr.get("evidence_level") or "-")
                pair_rows.append([left_name, right_name, sc_txt, rel, shared, lvl])
            _add_styled_table(
                doc,
                ["企业甲", "企业乙", "相似度", "行业关系", "共同业务特征", "证据佐证级别"],
                pair_rows,
                [3.3, 3.3, 1.4, 1.9, 4.3, 2.8],
                caption=_next_tbl_caption("同行业务高相似配对核对矩阵"),
            )

    # ------------------------------------------------------------------ #
    # CHAPTER 4 (Conditional): Multi-Board B2B Portrait & Cohort Modeling
    # ------------------------------------------------------------------ #
    if sections_by_key.get("board-modeling"):
        _render_article_section(
            "board-modeling",
            custom_sub="横向评估十板块数据覆盖广度、企业实力与生命周期结构及跨维度分化特征",
        )
    else:
        bm_ch = next(
            (c for c in (core.get("portfolio_chapters") or ()) if isinstance(c, Mapping) and c.get("key") == "board-modeling"),
            None,
        )
        if bm_ch and bm_ch.get("panels"):
            _next_chapter(
                str(bm_ch.get("title") or "多板块数据画像与客群建模"),
                "横向评估十板块数据覆盖广度、企业实力与生命周期结构及跨维度分化特征",
            )
            for pan in (bm_ch.get("panels") or ()):
                if not isinstance(pan, Mapping):
                    continue
                _add_subsection_heading(doc, str(pan.get("title") or ""))
                for k_txt in ("finding", "interpretation", "limit"):
                    if pan.get(k_txt):
                        _add_body_paragraph(doc, pan[k_txt])
                if isinstance(pan.get("proof_table"), Mapping):
                    pt = pan["proof_table"]
                    cols = list(pt.get("columns") or [])
                    trows = list(pt.get("rows") or [])
                    if cols and trows:
                        _add_styled_table(
                            doc,
                            cols,
                            trows,
                            caption=_next_tbl_caption(str(pt.get("title") or pan.get("title") or "")),
                        )
                if pan.get("key"):
                    _emit_figure(str(pan["key"]))

    # ------------------------------------------------------------------ #
    # CHAPTER 5 (Conditional): Risk Dual-Track Time-Split Stratification
    # ------------------------------------------------------------------ #
    if sections_by_key.get("compliance-risk-dual"):
        _render_article_section(
            "compliance-risk-dual",
            custom_sub="严格区分当前存续/近12个月新增风险与12个月前历史已结记录，支撑分级授信与回款预警",
        )
    elif isinstance(core.get("risk_dual_track"), Mapping) and core["risk_dual_track"].get("tiers"):
        rd = core["risk_dual_track"]
        _next_chapter(
            "存量客群合规与风险时效双轨分层",
            f"有效核查 {rd.get('evaluated_subjects', 0)} 家 · 当前/近12个月时效切分点：{rd.get('cutoff_date') or '-'}",
        )
        _emit_figure("compliance-risk-dual-overview")
        tier_rows = [
            [
                str(t.get("tier_label") or "-"),
                f"{t.get('count', 0)} 家（{float(t.get('share_pct') or 0):.1f}%）",
                str(t.get("criteria") or "-"),
                "、".join(t.get("representatives") or []) or "暂无",
                str(t.get("action_hint") or "-"),
            ]
            for t in (rd.get("tiers") or [])
            if isinstance(t, Mapping)
        ]
        _add_styled_table(
            doc,
            ["风险时效分层", "企业数与占比", "判定口径与信号边界", "代表企业", "客群处置建议"],
            tier_rows,
            [3.2, 2.1, 4.2, 3.0, 4.5],
            caption=_next_tbl_caption("存量客群风险时效四层总览矩阵"),
        )
        ent_rd_rows = []
        for er in (rd.get("enterprises") or []):
            if not isinstance(er, Mapping):
                continue
            cur_txt = "；".join(str(x.get("label") or "") for x in (er.get("current_items") or [])[:4]) or "近12个月无新增风险记录"
            hist_txt = "；".join(str(x.get("label") or "") for x in (er.get("historical_items") or [])[:4]) or "无12个月前历史风险记录"
            ent_rd_rows.append([
                str(er.get("enterprise_name") or "-"),
                str(er.get("tier_label") or "-"),
                cur_txt,
                hist_txt,
                str(er.get("verdict") or "-"),
            ])
        if ent_rd_rows:
            _add_styled_table(
                doc,
                ["企业名称", "风险时效分层", "当前存续 / 近12个月新增", "历史已结 / 12个月前记录", "综合风险定级"],
                ent_rd_rows,
                [3.2, 2.8, 4.2, 3.8, 3.0],
                caption=_next_tbl_caption("逐企当前存续与历史已结风险双轨台账"),
            )

    # ------------------------------------------------------------------ #
    # CHAPTER 6 (Conditional): Organization, Hiring, Direct Links, History, Validation
    # ------------------------------------------------------------------ #
    for sk in ("organization-pattern", "hiring-pattern", "direct-links", "history", "validation"):
        if sk in sections_by_key:
            _render_article_section(sk)

    # Place any remaining rasterized charts that were not anchored to an article section
    unplaced = [it for it in svg_items if str(it["key"]) not in placed_fig_keys and str(it["key"]) in png_map]
    if unplaced:
        _next_chapter("客群多维量化可视化图谱", "离线高清矢量预渲染图谱，直观呈现客群核心分布特征")
        for it in unplaced:
            _emit_figure(str(it["key"]))

    # ------------------------------------------------------------------ #
    # CHAPTER N: Member Enterprise Roster & Representative Profiles
    # ------------------------------------------------------------------ #
    profiles = [p for p in (core.get("profiles") or []) if isinstance(p, Mapping)]
    if profiles:
        _next_chapter(
            "成员企业全景名录与代表画像",
            f"收录本批已确认的 {len(profiles)} 家独立主体核心工商画像、区域、规模与代表业务线索",
        )
        bs_by_id = {
            str(bp.get("subject_id") or ""): bp
            for bp in (bs.get("profiles") or [])
            if isinstance(bp, Mapping) and bp.get("subject_id")
        }
        arch_by_id = _subject_archetype_map(raw_report)
        roster_rows: list[list[str]] = []
        for idx, prof in enumerate(profiles, start=1):
            sid = str(prof.get("subject_id") or "")
            ent_name = str(prof.get("enterprise_name") or sid or "-")
            ind_l2 = str(prof.get("industry_l2") or prof.get("industry") or "-")
            size_txt = str(prof.get("size") or "-")
            hc_txt = str(prof.get("headcount_band") or "")
            scale_col = f"{size_txt}（{hc_txt}）" if hc_txt and hc_txt != size_txt else size_txt
            prov = str(prof.get("province") or "")
            city = str(prof.get("city") or "")
            loc_col = f"{prov}·{city}".strip("·") if (prov or city) else "-"
            age = prof.get("age_years")
            status = str(prof.get("oper_status") or "-")
            tenure_col = f"{age}年 / {status}" if isinstance(age, (int, float)) else status
            bp = bs_by_id.get(sid) or {}
            biz_clue = "、".join(bp.get("directions") or []) or "、".join((prof.get("keywords") or [])[:3]) or "-"
            tier_tag = arch_by_id.get(sid) or "、".join(prof.get("rule_groups") or [])
            if tier_tag:
                biz_clue = f"{biz_clue}｜{tier_tag}" if biz_clue != "-" else tier_tag
            roster_rows.append([str(idx), ent_name, ind_l2, scale_col, loc_col, tenure_col, biz_clue])

        _add_styled_table(
            doc,
            ["序号", "企业名称", "国标二级行业", "规模 / 人员区间", "注册省市", "年限 / 状态", "核心业务线索 / 客群归属"],
            roster_rows,
            [1.0, 3.4, 2.2, 2.4, 2.1, 2.1, 3.8],
            caption=_next_tbl_caption(f"存量客群成员企业全景名录（共 {len(roster_rows)} 家）"),
            max_rows=100,
        )

    # ------------------------------------------------------------------ #
    # CHAPTER N+1: Recommendations & Screening Criteria (always render when guidance exists)
    # ------------------------------------------------------------------ #
    rec_rows, consensus_gate_summary = _build_recommendations_rows_for_docx(raw_report, sections_by_key)
    if rec_rows:
        rec_sec = sections_by_key.get("recommendations")
        _next_chapter(
            str((rec_sec or {}).get("title") or "客群筛选口径与行动建议"),
            "逐条列明实证依据、建议动作与需核实边界，确保客群筛选与客户分层动作可验证、可落地",
        )
        if consensus_gate_summary:
            _add_callout(
                doc,
                "高共识硬特征筛客基线提示",
                consensus_gate_summary,
                tone="info",
                highlight_body=True,
            )
        _add_styled_table(
            doc,
            ["客群分层 / 专题建议", "实证依据", "建议动作", "需核实边界"],
            rec_rows,
            [3.4, 4.6, 5.0, 4.0],
            caption=_next_tbl_caption("客群筛选口径与分层行动建议汇总表"),
        )

    # ------------------------------------------------------------------ #
    # BOTTOM APPENDICES: STRICTLY 附录一：口径与边界 + 附录二：指标口径与专业术语注释
    # ------------------------------------------------------------------ #
    _add_section_heading(
        doc,
        "附录一：口径与边界",
        "统一披露本报告数据范围、覆盖率与公开参考依据，以及客群解读使用边界与缺口说明",
    )
    used_products = [
        _clean_text(p.get("name"))
        for p in (ds.get("products") or [])
        if isinstance(p, Mapping) and p.get("used") and p.get("name")
    ]
    if not used_products:
        used_products = [_clean_text(x) for x in (caliber.get("products") or []) if x]
    qr = ds.get("quality_report") or {}
    cov_pct = qr.get("coverage_pct")
    ev_total = qr.get("evidence_records") or len(core.get("evidence") or [])
    trunc_cnt = (qr.get("evidence_status_counts") or {}).get("truncated", 0)

    data_scope_txt = _clean_text(
        caliber.get("data_scope")
        or f"基于单一冻结快照复算，覆盖 {n_ent} 家已确认独立企业；同一主体多条公告、专利或机构记录按主体去重计数。"
    )
    if period_txt and period_txt not in data_scope_txt:
        data_scope_txt += f" 公告与动态类记录观察窗口：{period_txt}。"
    if as_of and as_of not in data_scope_txt:
        data_scope_txt += f" 资料截至 {as_of}。"

    ref_bits: list[str] = []
    if cov_pct is not None:
        ref_bits.append(f"报告章节覆盖率 {cov_pct}%（{qr.get('populated_sections', 0)}/{qr.get('total_sections', 0)} 章）")
    if ev_total:
        ref_bits.append(f"累计归档字段级实证证据 {ev_total} 条")
    if used_products:
        shown_prods = "、".join(used_products[:14]) + (f" 等 {len(used_products)} 项公开企业数据维度" if len(used_products) > 14 else "")
        ref_bits.append(f"参考公开数据来源涵盖：{shown_prods}")
    ref_basis_txt = "；".join(ref_bits) + "。" if ref_bits else "基于公开工商照面、经营指标、知识产权、招投标及合规公示记录按主体对齐复算。"

    boundary_bits: list[str] = []
    if caliber.get("limit"):
        boundary_bits.append(_clean_text(caliber.get("limit")))
    if trunc_cnt:
        boundary_bits.append(f"本批存在 {trunc_cnt} 条上游分页或长度截断记录，已作截断标注，不用于反向判定某项业务不存在。")
    boundary_bits.append("不同模块按各自有效可判分母（K）与适用分母（A）分别统计；未查、失败或未披露项不补零，累计布局记录不等同于观察期内新增。")
    boundary_bits.append("共同特征与业务相似度仅刻画已观测公开业务结构的重合度，不直接等同于客户间交易关系、采购意愿或成交概率。")
    boundary_txt = " ".join(boundary_bits)

    _add_styled_table(
        doc,
        ["口径维度", "详细口径与边界说明"],
        [
            ["数据范围", data_scope_txt],
            ["覆盖率与参考依据", ref_basis_txt],
            ["使用边界与缺口说明", boundary_txt],
        ],
        [3.6, 13.4],
    )

    has_risk = _has_cohort_risk_data(raw_report)
    _add_section_heading(
        doc,
        "附录二：指标口径与专业术语注释",
        "客户特征、业务相似度和风险记录的统计口径" if has_risk else "客户特征与业务相似度的统计口径",
    )
    _add_styled_table(
        doc,
        ["专业术语 / 核心指标", "口径定义与业务解读说明"],
        [[term, desc] for term, desc in _get_cohort_glossary(raw_report)],
        [4.5, 12.5],
    )

    # Upgrade entire Word report to B2B Enterprise Flagship standard (pure full-page Royal Sapphire cover,
    # Page-2 overview with rescued 表 1 matrix, 3-col TOC, framed 3x1 chart exhibit cards with 图表解读, Sapphire-and-Gold tables)
    from docx_report_kit import upgrade_docx_to_b2b_flagship
    from report_layout_flow import audit_docx_quality, normalize_docx_typography

    upgrade_docx_to_b2b_flagship(
        doc,
        raw_report if isinstance(raw_report, Mapping) else None,
        docx_path=out_path,
        extra_meta={
            "en_eyebrow": "CUSTOMER COHORT INTELLIGENCE  ·  EXECUTIVE REPORT",
            "cover_tag": "存量客户多维度画像与客群建模 · 专项决策报告",
            "main_title": _clean_text(
                re.split(r"\s*[·｜|]\s*", str(story.get("title") or story.get("cover_title") or raw_report.get("title") or ""))[0]
                or "存量客户多维画像"
            ),
            "sub_title": "存量客户业务识别、共性建模与相似度专报",
            "pillars": (
                "客群结构定位 | 逐企业务相似度 | 风险时效双轨分层"
                if has_risk
                else "客群结构定位 | 多维特征建模 | 逐企业务相似度"
            ),
            "gen_date": gen_date,
            "has_xlsx": False,
            "has_html": True,
        },
    )

    # Normalize OOXML typography across docDefaults, styles, theme, fontTable, body, tables, headers & footers
    normalize_docx_typography(doc, font_name=_FONT_EASTASIA)

    # Atomic save to avoid partial/corrupted files
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=out_path.parent, prefix=".writing-", suffix=".docx")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        doc.save(str(tmp_path))
        gate = audit_docx_quality(tmp_path, has_xlsx=False, has_html=True, payload=raw_report)
        if not gate.get("ok"):
            raise RuntimeError("存量客群 Word 质量门禁未通过：" + "；".join(gate.get("errors") or []))
        os.replace(tmp_path, out_path)
    finally:
        tmp_path.unlink(missing_ok=True)
    return out_path


def _normalize_cohort_docx_typography(doc: Any, font_name: str = "微软雅黑") -> None:
    """Lock OOXML docDefaults, styles, theme, fontTable, and all runs to uniform Simplified Chinese sans-serif."""
    import xml.etree.ElementTree as _ET
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    theme_attrs = (qn("w:asciiTheme"), qn("w:eastAsiaTheme"), qn("w:hAnsiTheme"), qn("w:cstheme"))
    mono_names = ("menlo", "consolas", "courier new", "sf mono", "monaco", "dejavu sans mono")

    def _patch_rf(rpr_el, *, preserve_mono: bool = True) -> None:
        rf = rpr_el.find(qn("w:rFonts"))
        if rf is None:
            rf = OxmlElement("w:rFonts")
            rstyle = rpr_el.find(qn("w:rStyle"))
            if rstyle is not None:
                rstyle.addnext(rf)
            else:
                rpr_el.insert(0, rf)
        for ta in theme_attrs:
            if ta in rf.attrib:
                del rf.attrib[ta]
        cur_ascii = (rf.attrib.get(qn("w:ascii")) or "").strip()
        keep_mono = preserve_mono and cur_ascii.lower() in mono_names
        rf.set(qn("w:ascii"), cur_ascii if keep_mono else font_name)
        rf.set(qn("w:hAnsi"), cur_ascii if keep_mono else font_name)
        rf.set(qn("w:eastAsia"), font_name)
        rf.set(qn("w:cs"), font_name)
        rf.set(qn("w:hint"), "eastAsia")

    def _patch_lang(rpr_el, *, force_create: bool = False) -> None:
        lg = rpr_el.find(qn("w:lang"))
        if lg is None:
            if not force_create:
                return
            lg = OxmlElement("w:lang")
            rpr_el.append(lg)
        lg.set(qn("w:val"), "en-US")
        lg.set(qn("w:eastAsia"), "zh-CN")
        if qn("w:bidi") not in lg.attrib:
            lg.set(qn("w:bidi"), "ar-SA")

    styles_el = getattr(getattr(doc, "styles", None), "element", None)
    if styles_el is not None:
        dd = styles_el.find(qn("w:docDefaults"))
        if dd is None:
            dd = OxmlElement("w:docDefaults")
            styles_el.insert(0, dd)
        rpr_def = dd.find(qn("w:rPrDefault"))
        if rpr_def is None:
            rpr_def = OxmlElement("w:rPrDefault")
            dd.insert(0, rpr_def)
        rpr = rpr_def.find(qn("w:rPr"))
        if rpr is None:
            rpr = OxmlElement("w:rPr")
            rpr_def.append(rpr)
        _patch_rf(rpr, preserve_mono=False)
        _patch_lang(rpr, force_create=True)
        for st in styles_el.findall(qn("w:style")):
            sid = st.attrib.get(qn("w:styleId")) or ""
            srpr = st.find(qn("w:rPr"))
            if sid in ("Normal", "Heading1", "Heading2", "Heading3", "Header", "Footer"):
                if srpr is None:
                    srpr = OxmlElement("w:rPr")
                    st.append(srpr)
                _patch_rf(srpr, preserve_mono=False)
                _patch_lang(srpr, force_create=True)
            elif srpr is not None:
                if srpr.find(qn("w:rFonts")) is not None:
                    _patch_rf(srpr, preserve_mono=True)
                _patch_lang(srpr, force_create=False)

    try:
        A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
        W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        for rel in doc.part.rels.values():
            rt = (rel.reltype or "").lower()
            if "theme" in rt and getattr(rel.target_part, "_blob", None):
                troot = _ET.fromstring(rel.target_part._blob)
                for tag_name in ("majorFont", "minorFont"):
                    for fn_el in troot.iter(f"{{{A_NS}}}{tag_name}"):
                        for sub in ("latin", "ea"):
                            el = fn_el.find(f"{{{A_NS}}}{sub}")
                            if el is not None:
                                el.set("typeface", font_name)
                        for f_el in fn_el.findall(f"{{{A_NS}}}font"):
                            if f_el.attrib.get("script") in ("Hans", "Hant", "Jpan", "Hang"):
                                f_el.set("typeface", font_name)
                rel.target_part._blob = _ET.tostring(troot, encoding="utf-8", xml_declaration=True)
            elif "fonttable" in rt and getattr(rel.target_part, "_blob", None):
                froot = _ET.fromstring(rel.target_part._blob)
                if font_name not in {el.attrib.get(f"{{{W_NS}}}name") for el in froot.findall(f"{{{W_NS}}}font")}:
                    fe = _ET.SubElement(froot, f"{{{W_NS}}}font", {f"{{{W_NS}}}name": font_name})
                    _ET.SubElement(fe, f"{{{W_NS}}}panose1", {f"{{{W_NS}}}val": "020B0503020204020204"})
                    _ET.SubElement(fe, f"{{{W_NS}}}charset", {f"{{{W_NS}}}val": "86"})
                    _ET.SubElement(fe, f"{{{W_NS}}}family", {f"{{{W_NS}}}val": "swiss"})
                    _ET.SubElement(fe, f"{{{W_NS}}}pitch", {f"{{{W_NS}}}val": "variable"})
                    _ET.SubElement(fe, f"{{{W_NS}}}sig", {
                        f"{{{W_NS}}}usb0": "80000287", f"{{{W_NS}}}usb1": "2ACF3C50",
                        f"{{{W_NS}}}usb2": "00000016", f"{{{W_NS}}}usb3": "00000000",
                        f"{{{W_NS}}}csb0": "0004001F", f"{{{W_NS}}}csb1": "00000000",
                    })
                    rel.target_part._blob = _ET.tostring(froot, encoding="utf-8", xml_declaration=True)
    except Exception:
        pass

    roots = [doc.element.body]
    for sec in doc.sections:
        for hf in (sec.header, sec.footer, sec.first_page_header, sec.first_page_footer):
            if hf is not None and not hf.is_linked_to_previous:
                roots.append(hf._element)
    for root_el in roots:
        for r in root_el.iter(qn("w:r")):
            if r.find(qn("w:t")) is None and r.find(qn("w:fldChar")) is None and r.find(qn("w:instrText")) is None:
                continue
            rpr = r.find(qn("w:rPr"))
            if rpr is None:
                rpr = OxmlElement("w:rPr")
                r.insert(0, rpr)
            _patch_rf(rpr, preserve_mono=True)
            _patch_lang(rpr, force_create=False)
            sz_el = rpr.find(qn("w:sz"))
            if sz_el is not None and sz_el.attrib.get(qn("w:val")):
                szcs = rpr.find(qn("w:szCs"))
                if szcs is None:
                    szcs = OxmlElement("w:szCs")
                    sz_el.addnext(szcs)
                szcs.set(qn("w:val"), sz_el.attrib[qn("w:val")])
            b_el = rpr.find(qn("w:b"))
            if b_el is not None:
                bcs = rpr.find(qn("w:bCs"))
                if bcs is None:
                    bcs = OxmlElement("w:bCs")
                    b_el.addnext(bcs)
                b_val = b_el.attrib.get(qn("w:val"))
                if b_val is not None:
                    bcs.set(qn("w:val"), b_val)
                elif qn("w:val") in bcs.attrib:
                    del bcs.attrib[qn("w:val")]
