"""Render the frozen manuscript without importing any evidence or chart logic."""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from html import escape
from typing import Any

from report_model import CONCLUSION_HIGHLIGHT_CSS, highlight_conclusion_html, scrub_public_copy

_LABEL = re.compile(r'^(依据|建议|需核实)：(.*)$')
_NUMBERED = re.compile(r'^(\d+)\.\s+(.*)$')
_SUBSCRIPT = re.compile(r"(?<=[A-Za-zΣ)])_(?:\{([^{}]+)\}|([A-Za-z0-9])(?![A-Za-z0-9]))")
_CN_DIGITS = "零一二三四五六七八九"
_NUMERIC_CELL = re.compile(
    r"^(?:第\s*\d+\s*位|\d[\d,.:/\-–~～\s]*(?:[%％]|家|年|人|件|项|个|次|条|元|倍|天|月|日|行|对|位|万|亿)?(?:\s*[（(][^）)]{1,14}[）)])?|—|-)$"
)
_NUMBER_PHRASE = re.compile(
    r"(?:[（(]\s*\d[\d,.:/\-–~～\s]*(?:[%％]|家|年|人|件|项|个|次|条|元|倍|天|月|日|行|对|位|万|亿)?\s*[）)])"
    r"|(?:(?:第\s*)?\d[\d,.:/\-–~～\s]*(?:[%％]|家|年|人|件|项|个|次|条|元|倍|天|月|日|行|对|位|万|亿)?(?:\s*[（(]\s*\d[\d,.:/\-–~～\s]*(?:[%％]|家|年|人|件|项|个|次|条|元|倍|天|月|日|行|对|位|万|亿)?\s*[）)])?)"
)


def e(text: str) -> str:
    return escape(scrub_public_copy(text))


def _inline(text: str, *, highlight: bool = True) -> str:
    """Escape text, typeset simple subscripts, and apply semantic highlights."""
    def sub(match: re.Match[str]) -> str:
        return f"<sub>{match.group(1) or match.group(2)}</sub>"

    rendered = _SUBSCRIPT.sub(sub, e(text))
    return highlight_conclusion_html(rendered) if highlight else rendered


def _paragraphs(lines: list[str]) -> str:
    out = []
    for line in lines:
        if label := _LABEL.match(line):
            key = label.group(1)
            badge_cls = (
                "article-label-basis" if key == "依据"
                else "article-label-action" if key == "建议"
                else "article-label-verify"
            )
            out.append(
                f'<p class="article-text article-action"><span class="article-label {badge_cls}">'
                f'{key}</span><span>{_inline(label.group(2))}</span></p>'
            )
        elif numbered := _NUMBERED.match(line):
            out.append(
                '<p class="article-text article-numbered"><span class="article-list-no">'
                f'{int(numbered.group(1)):02d}</span><span>{_inline(numbered.group(2))}</span></p>'
            )
        else:
            out.append(f'<p class="article-text">{_inline(line)}</p>')
    return "".join(out)


def _chapter_no(index: int) -> str:
    if index < 10:
        return _CN_DIGITS[index] + "、"
    tens, ones = divmod(index, 10)
    head = "十" if tens == 1 else _CN_DIGITS[tens] + "十"
    return head + (_CN_DIGITS[ones] if ones else "") + "、"


def _cover(title: str, story: dict[str, Any], workbook_href: str | None) -> str:
    facts = "".join(
        f"<div><dt>{e(label)}</dt><dd>{e(value)}</dd></div>"
        for label, value in (story.get("cover_facts") or ())
    )
    sections = story.get("sections") or ()
    risk_section = next((section for section in sections if section.get("key") == "compliance-risk-dual"), {})
    risk_summary = next(
        (block["risk_dual_summary"] for block in risk_section.get("subsections", ())
         if block.get("risk_dual_summary")), {}
    )
    scene = "business"
    kicker = "客户群体研究"
    heading = "名单中的主要发现"
    takeaway = story.get("cover_takeaway") or ""
    if risk_summary.get("evaluated_subjects"):
        scene = "risk"
        kicker = "存量客户风险复核"
        heading = "本次核查"
        takeaway = f"已核查 {risk_summary['evaluated_subjects']} 家企业。"
        labels = {
            "current_high": "当前高风险",
            "current_watch": "近期需关注",
            "historical_only": "仅有历史记录",
            "all_clean": "未发现相关风险记录",
        }
        results = [
            f"{labels[item['tier_code']]} {item['count']} 家"
            for item in risk_summary.get("tiers", ())
            if item.get("count", 0) and item.get("tier_code") in labels
        ]
        if results:
            takeaway += "，".join(results) + "。"
        if cutoff := risk_summary.get("cutoff_date"):
            takeaway += f"以 {cutoff} 为近 12 个月的起点。"
    keys = {section["key"] for section in sections}
    links = [
        ("compliance-risk-dual", "查看近期与历史风险"),
        ("business-similarity", "查看业务相似企业"),
    ] if scene == "risk" else [
        ("cohort-discovery", "查看客户分组"),
        ("business-similarity", "查看业务相似企业"),
    ]
    cover_nav = "".join(
        f'<a href="#article-{key}">{label}</a>' for key, label in links if key in keys
    )
    takeaway_html = (
        '<div class="article-cover-takeaway">'
        f'<p class="article-takeaway-kicker">{heading}</p>'
        f'<p class="article-takeaway-body">{_inline(takeaway)}</p></div>'
        if takeaway else ""
    )
    file_link = (
        f'<p class="article-cover-links"><a href="{e(workbook_href)}">'
        '下载企业名单及数据明细（Excel）</a></p>' if workbook_href else ""
    )
    return (
        f'<section class="article-cover" data-cohort-focus="{scene}" aria-labelledby="article-title">'
        '<div class="article-cover-hero">'
        f'<p class="article-cover-kicker">{kicker}</p>'
        '<div class="article-cover-head">'
        f'<h1 class="article-cover-title" id="article-title">{e(title)}</h1>'
        f'<p class="article-cover-subtitle">{e(story.get("subtitle") or "")}</p></div>'
        '</div>'
        f'<div class="article-cover-meta">{takeaway_html}<dl class="article-facts">{facts}</dl>'
        + (f'<nav class="article-cover-nav" aria-label="重点章节">{cover_nav}</nav>' if cover_nav else "")
        + f'{file_link}</div></section>'
    )


def _front(story: dict[str, Any]) -> str:
    intro = "".join(
        f'<div class="article-intro-block"><h3>{e(block.get("title") or "")}</h3>'
        f'{_paragraphs(block.get("paragraphs") or [])}</div>'
        for block in (story.get("intro") or ())
    )
    contents = "".join(
        f'<li><a href="#article-{e(section["key"])}">'
        f'<span class="article-toc-no">{_chapter_no(i)}</span>'
        f'<span class="article-toc-title">{e(section["title"])}</span></a></li>'
        for i, section in enumerate(story.get("sections") or (), start=1)
    )
    return (
        '<section class="article-front"><div class="article-intro">'
        f'{intro}</div><nav class="article-toc" aria-labelledby="article-toc-title">'
        '<h2 class="article-front-title" id="article-toc-title">报告目录</h2>'
        f'<ol class="article-toc-list" role="list">{contents}</ol></nav></section>'
    )


def _sidebar(story: dict[str, Any], workbook_href: str | None) -> str:
    facts_line = " · ".join(e(val) for _, val in (story.get("cover_facts") or ())[:2])
    links = "".join(
        f'<li><a href="#article-{e(section["key"])}" data-section="{e(section["key"])}">'
        f'<span class="article-side-no">{i:02d}</span>'
        f'<span class="article-side-label">{e(section["title"])}</span></a></li>'
        for i, section in enumerate(story.get("sections") or (), start=1)
    )
    extra = (
        f'<a class="article-side-btn" href="{e(workbook_href)}">下载 Excel 核数明细</a>'
        if workbook_href else ""
    )
    return (
        '<aside class="article-sidebar" aria-label="报告章节导航">'
        '<div class="article-side-card">'
        '<p class="article-side-kicker">导航目录</p>'
        + (f'<p class="article-side-meta">{facts_line}</p>' if facts_line else "")
        + f'<ol class="article-side-list" role="list">{links}</ol>'
        + '<div class="article-side-footer">'
        + '<a class="article-side-link" href="#article-appendix">附录与企业名录</a>'
        + extra
        + '</div></div></aside>'
    )


def _kpi_strip(story: dict[str, Any]) -> str:
    items = story.get("kpi_strip") or ()
    if not items:
        return ""
    cards = []
    for item in items:
        tier = e(item.get("tier") or "navy")
        cards.append(
            f'<div class="article-kpi-card tier-{tier}">'
            f'<p class="article-kpi-label">{e(item["label"])}</p>'
            f'<p class="article-kpi-value">{e(item["value"])}</p>'
            f'<p class="article-kpi-note">{e(item["note"])}</p>'
            '</div>'
        )
    return f'<div class="article-kpi-grid">{"".join(cards)}</div>'


def _archetype_cards(cards: list[dict[str, Any]]) -> str:
    if not cards:
        return ""
    out = []
    for card in cards:
        tier = e(card.get("tier") or "core")
        rep = card.get("rep")
        rep_html = (
            f'<p class="article-arch-rep"><span>典型代表</span><strong>{e(rep)}</strong></p>'
            if rep else ""
        )
        out.append(
            f'<article class="article-arch-card tier-{tier}">'
            '<div class="article-arch-head">'
            f'<h4>{e(card["title"])}</h4>'
            f'<span class="article-arch-pill">{e(card["count_share"])}</span>'
            '</div>'
            '<dl class="article-arch-rows">'
            f'<div><dt>基础基线</dt><dd>{_inline(card["profile"])}</dd></div>'
            f'<div><dt>主营与实证</dt><dd>{_inline(card["business"])}</dd></div>'
            f'<div><dt>筛客边界</dt><dd>{_inline(card["action"])}</dd></div>'
            '</dl>'
            f'{rep_html}'
            '</article>'
        )
    return f'<div class="article-arch-grid">{"".join(out)}</div>'


def _cell(value: Any) -> str:
    raw = "" if value is None else str(value)
    cls = ' class="article-cell-num"' if _NUMERIC_CELL.match(raw.strip()) else ""

    def keep(match: re.Match[str]) -> str:
        return f'<span class="article-nowrap">{match.group()}</span>'

    return f"<td{cls}>{_NUMBER_PHRASE.sub(keep, e(raw))}</td>"


def _risk_tier_cards(summary: Mapping[str, Any]) -> str:
    tiers = summary.get("tiers") or ()
    if not tiers:
        return ""
    cut = e(str(summary.get("cutoff_date") or ""))
    evaluated = summary.get("evaluated_subjects") or 0
    palette = {
        "current_high": ("#fef2f2", "#fecaca", "#b91c1c"),
        "current_watch": ("#fffbeb", "#fde68a", "#b45309"),
        "historical_only": ("#f8fafc", "#cbd5e1", "#334155"),
        "all_clean": ("#f0fdfa", "#99f6e4", "#0f766e"),
    }
    cards = []
    for item in tiers:
        if not isinstance(item, Mapping):
            continue
        code = str(item.get("tier_code") or "all_clean")
        bg, border, fg = palette.get(code, ("#f8fafc", "#cbd5e1", "#334155"))
        label = e(str(item.get("tier_label") or ""))
        cnt = int(item.get("count") or 0)
        share = float(item.get("share_pct") or 0.0)
        reps = item.get("representatives") or ()
        rep_html = (
            f'<p class="article-risk-rep">例如 <strong>{e("、".join(reps))}</strong></p>' if reps else ""
        )
        cards.append(
            f'<div class="article-risk-card" style="background:{bg};border:1px solid {border};border-top:3px solid {fg};">'
            f'<p class="article-risk-label" style="color:{fg};">{label}</p>'
            f'<p class="article-risk-val" style="color:{fg};">{cnt} 家 <span>({share:.1f}%)</span></p>'
            f'<p class="article-risk-desc">{_inline(str(item.get("criteria") or ""))}</p>'
            f'{rep_html}</div>'
        )
    if not cards:
        return ""
    return (
        '<div class="article-risk-wrap">'
        f'<div class="article-risk-head"><span>风险核查结果（{evaluated} 家）</span>'
        f'<span>近 12 个月起点 {cut}</span></div>'
        f'<div class="article-risk-grid">{"".join(cards)}</div></div>'
    )


def _table(table: dict[str, Any], number: int) -> str:
    columns = table.get("columns") or []
    rows = table.get("rows") or []
    if not columns or not rows:
        return ""
    head = "".join(f'<th scope="col">{e(label)}</th>' for label in columns)
    body = "".join(
        "<tr>" + "".join(_cell(value) for value in row) + "</tr>"
        for row in rows
    )
    title = e(table.get("title") or f"统计表 {number}")
    wide = ' article-table-compact' if len(columns) >= 6 else ''
    short = ' article-table-short' if len(rows) <= 7 else ''
    return (
        '<div class="article-table-block">'
        f'<div class="article-table-wrap" tabindex="0" role="region" aria-label="{title}">'
        f'<table class="article-table{wide}{short}" style="--cols:{len(columns)}">'
        f'<caption><span class="article-caption-no">'
        f'表 {number}</span>{title}</caption><thead><tr>{head}</tr></thead>'
        f'<tbody>{body}</tbody></table></div></div>'
    )


def build_cohort_data_insights(story: Mapping[str, Any]) -> list[dict[str, str]]:
    """Build strictly evidence-first (先讲依据，再说结论) insights from the cohort story model."""
    sections = list(story.get("sections") or ())
    conc_sec = next((s for s in sections if isinstance(s, Mapping) and s.get("key") == "conclusions"), None)
    if not conc_sec:
        conc_sec = sections[0] if sections and isinstance(sections[0], Mapping) else None
    items: list[dict[str, str]] = []
    seen_ev: set[str] = set()

    def _thesis_for_block(title: str, ev: str, rds: Mapping[str, Any] | None = None) -> tuple[str, str, str]:
        if isinstance(rds, Mapping) and rds:
            cur_n = int(rds.get("current_watch_count") or 0) + int(rds.get("redline_count") or 0)
            if cur_n:
                return "warn", "近期事项待核", "先复核近期及当前在办事项，授信前逐户确认案号和履行状态。"
            return "info", "风险记录", "续签或调整账期前，按案号复核在办和历史事项的最新状态。"
        t = f"{title} {ev}"
        if any(k in t for k in ("风险时效", "回款预警", "当前高危", "涉诉观察")):
            return "info", "风险记录", "复核时区分近期新增、当前在办及已经结案的事项。"
        if any(k in t for k in ("目标客群", "定位层级", "实体制造", "梯队")):
            return "info", "经营角色", "筛选同类企业时，分别核对生产、经销和技术服务角色，并确认对应产品。"
        if any(k in t for k in ("高共识", "共性基线", "成立年限", "成熟存续")):
            return "info", "名单共同特征", "成立年限和规模可用于初筛，纳入名单前还需确认实际经营业务。"
        if any(k in t for k in ("行业", "地域", "区域", "省")):
            return "info", "行业与地区", "安排区域走访时，先核对企业经营地址，再按具体产品和行业归组。"
        if any(k in t for k in ("规模", "参保", "资本", "中大型")):
            return "info", "企业规模", "按企业规模准备访谈时，应另行确认采购权限、预算及交付要求。"
        if any(k in t for k in ("高频实质业务", "业务交集", "共同业务", "相似度")):
            return "info", "共同业务", "可以用共同产品作为访谈起点，再核对实际应用及采购要求。"
        return "info", "记录复核", "复核时查看各企业的原始记录及对应日期。"

    if isinstance(conc_sec, Mapping):
        for blk in list(conc_sec.get("subsections") or ()):
            if not isinstance(blk, Mapping) or blk.get("tone") == "boundary":
                continue
            title = str(blk.get("title") or "").strip()
            paras = [re.sub(r"\s+", " ", str(p or "").strip()) for p in (blk.get("paragraphs") or ()) if str(p or "").strip()]
            rds = blk.get("risk_dual_summary") if isinstance(blk.get("risk_dual_summary"), Mapping) else None
            ev_raw = paras[0] if paras else ""
            if rds and not ev_raw:
                ev_raw = (
                    f"核验存量主体 {rds.get('checked_count', 0)} 家：近期高风险事项 {rds.get('redline_count', 0)} 家、"
                    f"当期关注 {rds.get('current_watch_count', 0)} 家、仅历史已结 {rds.get('historical_only_count', 0)} 家、已查范围内未发现所列事项 {rds.get('clean_count', 0)} 家。"
                )
            if not title or not ev_raw or len(ev_raw) < 16 or ev_raw in seen_ev:
                continue
            if any(neg in ev_raw for neg in ("不足以形成", "暂无有效", "未检出共同")) or not re.search(r"\d", ev_raw):
                continue
            seen_ev.add(ev_raw)
            from docx_report_kit import _fit_complete_clauses
            ev = _fit_complete_clauses(ev_raw, max_chars=240, end_period=True)
            if len(paras) >= 2 and len(paras[1]) >= 18 and paras[1] != ev_raw:
                tone, tag, _ = _thesis_for_block(title, ev, rds)
                co = _fit_complete_clauses(paras[1], max_chars=220, end_period=True)
            else:
                tone, tag, co = _thesis_for_block(title, ev, rds)
            items.append({
                "index": f"{len(items) + 1:02d}",
                "topic": title,
                "tag": tag,
                "tone": tone,
                "evidence": ev,
                "conclusion": co,
            })
            if len(items) >= 5:
                break

    # Fallback using kpi_strip if < 2 items
    if len(items) < 2 and story.get("kpi_strip"):
        kpis = [k for k in (story.get("kpi_strip") or ()) if isinstance(k, Mapping)]
        if kpis:
            ev = "存量客群核心量化指标显示：" + "；".join(
                f"{k.get('label')} {k.get('value')}（{k.get('note')}）" for k in kpis[:4]
            ) + "。"
            items.append({
                "index": f"{len(items) + 1:02d}",
                "topic": "存量客群核心基线与确权规模",
                "tag": "量化基线",
                "tone": "positive",
                "evidence": ev,
                "conclusion": "核对相似客户时，应结合名单中的企业身份、行业及实际经营记录。",
            })
    return items


_COHORT_HL_RE = re.compile(
    r"(?P<logic>(?:^|[，,；;])(?:基于|根据|依据|结合|综合|可以看出|可以分析出|可以判断|由此可见|说明))"
    r"|(?P<risk>高风险|红线|预警|履约复核|历史陈案|误伤)"
    r"|(?P<pos>高纯度|高共识|稳健|风控洁净|实质出清|跨样本稳定性|核心梯队|高度收敛)"
    r"|(?P<opp>主赛道|产业带|集聚特征|精准评分|冷启动筛选|硬门槛|标准化|破冰话术|精准触达|扩样)"
    r"|(?P<num>(?:约\s*)?\d[\d,]*(?:\.\d+)?\s*(?:%|％|家|项|类|个|年|省|市|条|行|人)|\d/\d+\s*家|近\s*12\s*个月)"
    r"|(?P<ent>「[^」]{2,24}」|“[^”]{2,22}”)"
)


def _highlight_cohort_sentence_html(sentence: str) -> str:
    cls_map = {
        "logic": "hl-logic",
        "risk": "hl-risk",
        "pos": "hl-pos",
        "opp": "hl-opp",
        "num": "hl-num",
        "ent": "hl-ent",
    }
    out = []
    pos = 0
    for m in _COHORT_HL_RE.finditer(sentence):
        if m.start() > pos:
            out.append(e(sentence[pos : m.start()]))
        k = m.lastgroup or ""
        t = m.group(0)
        if k == "logic" and t[0] in "，,；;":
            out.append(e(t[0]))
            out.append(f'<span class="hl-logic">{e(t[1:])}</span>')
        elif k in cls_map:
            out.append(f'<span class="{cls_map[k]}">{e(t)}</span>')
        else:
            out.append(e(t))
        pos = m.end()
    if pos < len(sentence):
        out.append(e(sentence[pos:]))
    return "".join(out)


def _highlight_cohort_sentence_md(sentence: str) -> str:
    out = []
    pos = 0
    for m in _COHORT_HL_RE.finditer(sentence):
        if m.start() > pos:
            out.append(sentence[pos : m.start()])
        k = m.lastgroup or ""
        t = m.group(0)
        if k == "logic" and t[0] in "，,；;":
            out.append(t[0])
            out.append(f"**{t[1:]}**")
        elif k in ("logic", "risk", "pos", "opp", "num"):
            out.append(f"**{t}**")
        else:
            out.append(t)
        pos = m.end()
    if pos < len(sentence):
        out.append(sentence[pos:])
    return "".join(out)


def _fuse_cohort_sentence(ev: str, co: str, _idx_zero: int) -> str:
    ev = scrub_public_copy(ev).strip("。；;，, ")
    co = scrub_public_copy(co).strip("。；;，, ")
    return "。".join(part for part in (ev, co) if part) + "。"


def render_cohort_data_insights_md(story: Mapping[str, Any]) -> str:
    items = build_cohort_data_insights(story)
    if not items:
        return ""
    lines = ["## 数据洞察", ""]
    for i, it in enumerate(items, 1):
        sent = _fuse_cohort_sentence(it["evidence"], it["conclusion"], i - 1)
        lines.append(f"{i}. **{it['index']}｜{it['topic']}**（{it['tag']}）：{_highlight_cohort_sentence_md(sent)}")
    lines.append("")
    return "\n".join(lines)


def _data_insights_section(story: dict[str, Any]) -> str:
    items = build_cohort_data_insights(story)
    if not items:
        return ""
    rows = []
    for i, it in enumerate(items):
        tone = e(it["tone"])
        sent = _fuse_cohort_sentence(it["evidence"], it["conclusion"], i)
        rows.append(
            f'<div class="article-ins-item tone-{tone}">'
            f'<span class="article-ins-num">{e(it["index"])}</span>'
            f'<div class="article-ins-body">'
            f'<div class="article-ins-head">'
            f'<span class="article-ins-topic">{e(it["topic"])}</span>'
            f'<span class="article-ins-tag">{e(it["tag"])}</span>'
            f'</div>'
            f'<p class="article-ins-sent">{_highlight_cohort_sentence_html(sent)}</p>'
            f'</div>'
            f'</div>'
        )
    return (
        '<section class="article-insights-panel" id="v2-data-insights">'
        '<div class="article-ins-top">'
        '<h2 class="article-ins-title">数据洞察</h2>'
        '</div>'
        f'<div class="article-ins-list">{"".join(rows)}</div>'
        '</section>'
    )


def article_html(
    title: str,
    story: dict[str, Any],
    *,
    render_figure: Callable[[str], str],
    proof_link: Callable[[str], tuple[str, str] | None],
    appendix: str,
    workbook_href: str | None,
    with_pdf: bool,
) -> str:
    """Return an escaped article body; the chart and appendix adapters return HTML."""
    main_parts = [_front(story)]
    if insights_html := _data_insights_section(story):
        main_parts.append(insights_html)
    figure_number = table_number = 0
    for section_no, section in enumerate(story.get("sections") or (), start=1):
        sec_key = section["key"]
        main_parts.append(
            f'<section class="article-section" id="article-{e(sec_key)}">'
            f'<h2><span class="article-section-no">{_chapter_no(section_no)}</span>'
            f'{e(section["title"])}</h2>'
        )
        if sec_key == "conclusions":
            main_parts.append(_kpi_strip(story))
        if lead := section.get("lead"):
            main_parts.append(f'<p class="article-lead">{_inline(lead)}</p>')
        for number, block in enumerate(section.get("subsections") or (), start=1):
            figure = block.get("figure")
            chart = render_figure(figure["panel"]) if figure else ""
            sub_classes = ["article-subsection"]
            if block.get("tone") == "boundary":
                sub_classes.append("article-conclusion-boundary")
            elif sec_key == "conclusions":
                sub_classes.append("article-conclusion-card")
            if tier := block.get("tier"):
                sub_classes.append(f"tier-{e(tier)}")
            main_parts.append(
                f'<section class="{" ".join(sub_classes)}"><h3>'
                f'<span class="article-subsection-no">{section_no}.{number}</span>'
                f'{e(block.get("title") or "")}</h3>{_paragraphs(block.get("paragraphs") or [])}'
            )
            if risk_dual_summary := block.get("risk_dual_summary"):
                main_parts.append(_risk_tier_cards(risk_dual_summary))
            if arch_cards := block.get("archetype_cards"):
                main_parts.append(_archetype_cards(arch_cards))
            elif table := block.get("table"):
                rendered_tbl = _table(table, table_number + 1)
                if rendered_tbl:
                    table_number += 1
                    main_parts.append(rendered_tbl)
            if chart:
                figure_number += 1
                main_parts.append(
                    f'<div class="article-figure-block">{chart}<p class="article-figure-caption">'
                    f'<span class="article-caption-no">图 {figure_number}</span>'
                    f'{e(figure["title"])}。{e(figure["caption"])}</p></div>'
                )
            links = []
            for key in dict.fromkeys(block.get("refs", ())):
                if link := proof_link(key):
                    anchor, label = link
                    links.append(f'<a class="article-ref" href="#{e(anchor)}">{e(label)}</a>')
            if links:
                main_parts.append('<p class="article-refs">备查：' + "、".join(links) + '</p>')
            main_parts.append("</section>")
        if sec_key == "business-similarity" and story.get("business_similarity"):
            count = story.get("business_subject_count")
            label = (f"逐企业务与相似客户（{count} 家）" if isinstance(count, int) and count > 0
                     else "逐企业务与相似客户")
            excel = ""
            if workbook_href:
                file_name = workbook_href.rsplit("/", 1)[-1] or workbook_href
                excel = ('完整原始证据与全部邻居配对见配套 Excel 的「逐企业务」「业务相似对」工作表：'
                         f'<a href="{e(workbook_href)}">{e(file_name)}</a>。')
            pointer = ('逐家核对：'
                       f'<a class="article-ref" href="#business-profile-ledger">{e(label)}</a>。')
            main_parts.append(
                '<p class="article-source article-business-ledger-link">'
                f'<span class="article-ledger-pointer">{pointer}</span>'
                f'<span class="article-ledger-excel">{excel}</span></p>'
            )
        main_parts.append("</section>")
    note = '以下为正文所用数据、企业成员和字段来源。'
    if with_pdf:
        note += 'PDF 保留正文和图表。'
        if workbook_href:
            note += '完整明细另见配套 Excel。'
    main_parts.append(
        '<section class="article-appendix" id="article-appendix">'
        '<h2>附录：数据、成员与来源</h2>'
        f'<p class="article-appendix-note">{note}</p>'
        '<div class="article-appendix-body">' + appendix + '</div></section>'
    )
    return (
        _cover(title, story, workbook_href)
        + '<div class="article-shell">'
        + _sidebar(story, workbook_href)
        + '<div class="article-main">'
        + "".join(main_parts)
        + '</div></div>'
    )


ARTICLE_CSS = r"""
@page{
  size:A4;
  margin:17mm 16mm 16mm;
  @bottom-center{
    content:counter(page);
    font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
    font-size:8.5pt;
    color:#64748b;
    vertical-align:top;
    padding-top:3mm;
  }
}
@page:first{
  margin:0;
  @bottom-center{content:none}
}
:root{
  --ed-navy:#0c2133;
  --ed-navy-mid:#143b63;
  --ed-blue:#1d5fa3;
  --ed-teal:#0e8a87;
  --ed-accent:#b37422;
  --ed-gold:#d9b874;
  --ed-ink:#162436;
  --ed-body:#26374b;
  --ed-muted:#607185;
  --ed-rule:#dde5ee;
  --ed-soft:#f5f8fc;
  --ed-paper:#ffffff;
  --ed-sans:"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans SC",-apple-system,BlinkMacSystemFont,sans-serif;
}
@media screen{
  html{background:#eef2f6}
  body{background:linear-gradient(180deg,#e9eff5 0,#f4f7fa 45%,#eef2f6 100%)}
  .portfolio-edition.page{
    width:min(1320px,calc(100% - 48px));
    margin:24px auto 44px;
    padding:36px 64px 48px;
    background:var(--ed-paper);
    border:1px solid #d5dfe9;
    border-radius:10px;
    box-shadow:0 20px 52px rgba(12,33,51,.10);
  }
}
.portfolio-article{
  font-family:var(--ed-sans);
  font-size:14.5px;
  line-height:1.78;
  color:var(--ed-body);
  text-rendering:optimizeLegibility;
}
.portfolio-article .article-cover{width:100%;max-width:100%;height:auto;min-height:0;padding:0;background:transparent}
.portfolio-article .article-cover-hero{margin:-36px -64px 0;padding:42px 64px 36px;background:linear-gradient(135deg,#0c2133 0%,#123456 58%,#1a4a78 100%);border-radius:10px 10px 0 0;-webkit-print-color-adjust:exact;print-color-adjust:exact}
.portfolio-article .article-cover-kicker{margin:0;color:var(--ed-gold);font-family:var(--ed-sans);font-size:10.5px;font-weight:800;letter-spacing:.22em}
.portfolio-article .article-cover-kicker::before{content:"";display:block;width:36px;height:2.5px;margin:0 0 14px;background:var(--ed-gold)}
.portfolio-article .article-cover-head{max-width:none;padding:0}
.portfolio-article .article-cover-title{margin:16px 0 0;max-width:860px;color:#fff;font-family:var(--ed-sans);font-size:38px;font-weight:800;line-height:1.25;letter-spacing:-.01em}
.portfolio-article .article-cover-subtitle{max-width:64ch;margin:14px 0 0;color:#cbd7e4;font-family:var(--ed-sans);font-size:14.5px;line-height:1.7}
.portfolio-article .article-cover-meta{padding:22px 0 4px}
.portfolio-article .article-cover-takeaway{margin:0 0 18px;padding:14px 18px;background:var(--ed-soft);border:1px solid #d5e1ee;border-left:4px solid var(--ed-gold);border-radius:6px}
.portfolio-article .article-takeaway-kicker{margin:0 0 5px;color:#8a5a17;font-size:10px;font-weight:800;letter-spacing:.16em}
.portfolio-article .article-takeaway-body{margin:0;color:var(--ed-navy);font-size:13.8px;font-weight:600;line-height:1.72}
.portfolio-article .article-facts{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:0;border:0}
.portfolio-article .article-facts>div{display:block;padding:12px 16px;background:#fafcff;border:1px solid var(--ed-rule);border-radius:6px}
.portfolio-article .article-facts dt{color:var(--ed-muted);font-size:10.5px;font-weight:700;letter-spacing:.1em;white-space:nowrap}
.portfolio-article .article-facts dd{margin:5px 0 0;color:var(--ed-navy);font-size:20px;font-weight:800;line-height:1.25;overflow-wrap:anywhere}
.portfolio-article .article-cover-links{margin:14px 0 0;color:var(--ed-muted);font-size:12px}
.portfolio-article .article-cover-links a{color:var(--ed-blue);font-weight:600;border-bottom:1px solid #a8c6dd}

.portfolio-article .article-shell{margin-top:26px}
.portfolio-article .article-main{min-width:0}
.portfolio-article .article-sidebar{display:none}
@media screen and (min-width:1100px){
  .portfolio-article .article-shell{display:grid;grid-template-columns:216px minmax(0,1fr);gap:28px;align-items:start}
  .portfolio-article .article-sidebar{display:block;position:sticky;top:18px;max-height:calc(100vh - 36px);overflow-y:auto}
  .portfolio-article .article-toc{display:none}
}
.portfolio-article .article-side-card{border:1px solid var(--ed-rule);border-radius:8px;background:#fafcff;padding:14px 14px 12px}
.portfolio-article .article-side-kicker{margin:0;font-size:10.5px;font-weight:800;letter-spacing:.14em;color:var(--ed-blue)}
.portfolio-article .article-side-meta{margin:4px 0 10px;padding-bottom:9px;border-bottom:1px solid var(--ed-rule);font-size:11px;color:var(--ed-muted)}
.portfolio-article .article-side-list{margin:0;padding:0;list-style:none;display:grid;gap:2px}
.portfolio-article .article-side-list a{display:flex;gap:8px;align-items:baseline;padding:6px 8px;border-radius:5px;color:var(--ed-body);font-size:12px;line-height:1.45;text-decoration:none;transition:background .15s,color .15s}
.portfolio-article .article-side-list a:hover{background:#eaf1f9;color:var(--ed-navy)}
.portfolio-article .article-side-list a.is-active{background:#e4eef8;color:var(--ed-navy);font-weight:700}
.portfolio-article .article-side-no{font-size:10px;font-weight:800;color:var(--ed-blue);font-variant-numeric:tabular-nums;min-width:16px}
.portfolio-article .article-side-label{min-width:0}
.portfolio-article .article-side-footer{margin-top:10px;padding-top:9px;border-top:1px solid var(--ed-rule);display:grid;gap:6px}
.portfolio-article .article-side-link{font-size:11.5px;color:var(--ed-muted);text-decoration:none}
.portfolio-article .article-side-link:hover{color:var(--ed-blue)}
.portfolio-article .article-side-btn{display:block;text-align:center;padding:6px 10px;border-radius:5px;background:var(--ed-navy);color:#fff;font-size:11.5px;font-weight:700;text-decoration:none}
.portfolio-article .article-side-btn:hover{background:var(--ed-navy-mid);text-decoration:none}

.portfolio-article .article-front{margin:0 0 22px;padding:16px 18px;border:1px solid var(--ed-rule);border-radius:8px;background:var(--ed-soft)}
.portfolio-article .article-front-title{margin:0 0 10px;color:var(--ed-navy);font-size:14px;font-weight:800;letter-spacing:.04em}
.portfolio-article .article-intro-block{margin:0}
.portfolio-article .article-intro-block h3{margin:0 0 8px;color:var(--ed-blue);font-size:11px;font-weight:800;letter-spacing:.14em}
.portfolio-article .article-toc{margin-top:14px;padding-top:12px;border-top:1px solid var(--ed-rule)}
.portfolio-article .article-toc-list{margin:0;padding:0;list-style:none;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:4px 20px}
.portfolio-article .article-toc-list a{display:flex;gap:8px;align-items:baseline;padding:5px 0;color:var(--ed-body);font-size:12.5px;text-decoration:none}
.portfolio-article .article-toc-list a:hover .article-toc-title{color:var(--ed-blue);text-decoration:underline}
.portfolio-article .article-toc-no{color:var(--ed-accent);font-size:11px;font-weight:800;min-width:22px}

.portfolio-article .article-kpi-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:0 0 18px}
.portfolio-article .article-kpi-card{padding:12px 14px;border:1px solid var(--ed-rule);border-top:3px solid var(--ed-navy);border-radius:7px;background:#fff;box-shadow:0 2px 8px rgba(12,33,51,.04)}
.portfolio-article .article-kpi-card.tier-teal{border-top-color:var(--ed-teal)}
.portfolio-article .article-kpi-card.tier-blue{border-top-color:var(--ed-blue)}
.portfolio-article .article-kpi-card.tier-amber{border-top-color:#c98223}
.portfolio-article .article-kpi-label{margin:0;font-size:11px;font-weight:700;color:var(--ed-muted)}
.portfolio-article .article-kpi-value{margin:4px 0 3px;font-size:22px;font-weight:800;color:var(--ed-navy);line-height:1.2;font-variant-numeric:tabular-nums}
.portfolio-article .article-kpi-note{margin:0;font-size:11px;color:#4a5d73;line-height:1.45}

.portfolio-article .article-section{min-width:0;max-width:100%;margin:0 0 30px;scroll-margin-top:20px}
.portfolio-article .article-section h2{position:relative;margin:0 0 16px;padding:0 0 10px;border-bottom:1.5px solid var(--ed-rule);color:var(--ed-navy);font-size:22px;font-weight:800;line-height:1.35;break-after:avoid}
.portfolio-article .article-section h2::after{content:"";position:absolute;left:0;bottom:-1.5px;width:54px;height:3px;background:var(--ed-blue)}
.portfolio-article .article-section-no{margin-right:.45em;color:var(--ed-blue);font-size:15px;font-weight:800}
.portfolio-article .article-lead{margin:0 0 14px;padding:10px 14px;border-left:3px solid var(--ed-teal);background:#f6fbfb;color:#1b3b4e;font-size:14.5px;line-height:1.75}
.portfolio-article .article-subsection{min-width:0;max-width:100%;margin:0 0 16px}
.portfolio-article .article-subsection:last-child{margin-bottom:0}
.portfolio-article .article-subsection h3{margin:16px 0 6px;color:var(--ed-navy);font-size:15.5px;font-weight:800;line-height:1.5;break-after:avoid}
.portfolio-article .article-subsection-no{margin-right:.5em;color:var(--ed-blue);font-size:12.5px;font-weight:800;font-variant-numeric:tabular-nums}
.portfolio-article .article-text{margin:0 0 8px;font-size:14.2px;line-height:1.78;color:var(--ed-body);text-align:left}
.portfolio-article .article-text:last-child{margin-bottom:0}
.portfolio-article sub{font-size:.7em;line-height:0;vertical-align:-.2em}
.portfolio-article .article-numbered{display:grid;grid-template-columns:28px minmax(0,1fr);gap:8px;align-items:baseline;margin:0 0 6px;font-size:13.2px;line-height:1.65}
.portfolio-article .article-list-no{color:var(--ed-blue);font-size:11px;font-weight:800;font-variant-numeric:tabular-nums}

.portfolio-article .article-conclusion-card{padding:13px 16px;margin:0 0 12px;border:1px solid var(--ed-rule);border-left:3.5px solid var(--ed-blue);border-radius:7px;background:#fff}
.portfolio-article .article-conclusion-card h3{margin:0 0 6px;font-size:14.8px}
.portfolio-article .article-conclusion-boundary{padding:12px 15px;margin:0 0 10px;border:1px solid #eadcc2;border-left:3.5px solid #c98223;border-radius:7px;background:#fffcf6}
.portfolio-article .article-conclusion-boundary h3{margin:0 0 5px;font-size:14px;color:#7a4d0c}
.portfolio-article .article-conclusion-boundary .article-text{font-size:13px;color:#544734}

.portfolio-article .article-action{display:grid;grid-template-columns:52px minmax(0,1fr);gap:10px;align-items:baseline;margin:0 0 6px}
.portfolio-article .article-label{display:inline-block;text-align:center;padding:1px 6px;border-radius:4px;font-size:10.5px;font-weight:700;line-height:1.6}
.portfolio-article .article-label-basis{background:#eef3f9;color:#1b4573}
.portfolio-article .article-label-action{background:#e7f6f5;color:#0b6865}
.portfolio-article .article-label-verify{background:#fef5e6;color:#8e580d}
#article-recommendations .article-subsection{margin:0 0 12px;padding:14px 17px 11px;border:1px solid var(--ed-rule);border-left:4px solid var(--ed-navy);border-radius:8px;background:#fff;box-shadow:0 2px 8px rgba(12,33,51,.04);break-inside:avoid}
#article-recommendations .article-subsection.tier-companion{border-left-color:var(--ed-teal)}
#article-recommendations .article-subsection.tier-tail{border-left-color:#5c7fa3}
#article-recommendations .article-subsection.tier-noise{border-left-color:#c98223}
#article-recommendations .article-subsection.tier-coverage{border-left-color:#64748b;background:#fafbfd}
#article-recommendations .article-subsection h3{margin:0 0 9px;font-size:14.8px}
#article-recommendations .article-text{margin:0 0 6px;font-size:13.2px;line-height:1.7}
#article-recommendations .article-refs{margin-top:8px;padding-top:7px}

.portfolio-article .article-arch-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:12px 0}
.portfolio-article .article-arch-card{display:flex;flex-direction:column;padding:14px 16px 12px;border:1px solid var(--ed-rule);border-top:4px solid var(--ed-navy);border-radius:8px;background:#fff;box-shadow:0 2px 8px rgba(12,33,51,.04);break-inside:avoid}
.portfolio-article .article-arch-card.tier-companion{border-top-color:var(--ed-teal)}
.portfolio-article .article-arch-card.tier-tail{border-top-color:#5c7fa3}
.portfolio-article .article-arch-card.tier-noise{border-top-color:#c98223}
.portfolio-article .article-arch-head{display:flex;justify-content:space-between;gap:10px;align-items:flex-start;margin:0 0 10px;padding-bottom:8px;border-bottom:1px solid #eef2f6}
.portfolio-article .article-arch-head h4{margin:0;font-size:13.5px;font-weight:800;color:var(--ed-navy);line-height:1.45}
.portfolio-article .article-arch-pill{flex:0 0 auto;padding:2px 8px;border-radius:12px;background:#eef4fa;color:var(--ed-navy);font-size:11px;font-weight:800;white-space:nowrap}
.portfolio-article .article-arch-card.tier-companion .article-arch-pill{background:#e7f6f5;color:#0b6865}
.portfolio-article .article-arch-card.tier-noise .article-arch-pill{background:#fef5e6;color:#8e580d}
.portfolio-article .article-arch-rows{margin:0;display:grid;gap:7px;font-size:12px;line-height:1.6}
.portfolio-article .article-arch-rows>div{display:grid;grid-template-columns:64px minmax(0,1fr);gap:8px;align-items:baseline}
.portfolio-article .article-arch-rows dt{color:var(--ed-muted);font-weight:700;font-size:11px;white-space:nowrap}
.portfolio-article .article-arch-rows dd{margin:0;color:var(--ed-body);overflow-wrap:anywhere}
.portfolio-article .article-arch-rep{margin:10px 0 0;padding-top:8px;border-top:1px dotted #dfe6ee;font-size:11.5px;color:var(--ed-muted);display:flex;gap:8px;align-items:baseline}
.portfolio-article .article-arch-rep strong{color:var(--ed-navy);font-weight:700}

.portfolio-article .article-table-block{min-width:0;max-width:100%;margin:14px 0;border:1px solid #d8e2ec;border-radius:8px;background:#fff;overflow:hidden;break-inside:auto}
.portfolio-article .article-table-wrap{overflow-x:auto;overscroll-behavior-inline:contain;-webkit-overflow-scrolling:touch}
.portfolio-article .article-table{width:100%;border-collapse:collapse;color:var(--ed-ink);font-family:var(--ed-sans);font-size:12px;line-height:1.55}
.portfolio-article .article-table caption{caption-side:top;padding:10px 14px 8px;background:#fafcff;border-bottom:1px solid #e4ebf2;color:var(--ed-navy);font-size:13px;font-weight:800;text-align:left}
.portfolio-article .article-caption-no{display:inline-block;margin-right:8px;padding:1px 6px;border-radius:4px;background:#e6f0fa;color:var(--ed-blue);font-size:11px;font-weight:800;font-variant-numeric:tabular-nums}
.portfolio-article .article-table th{padding:8px 10px;background:#103457;color:#fff;font-size:11.5px;font-weight:700;text-align:left;vertical-align:bottom;-webkit-print-color-adjust:exact;print-color-adjust:exact}
.portfolio-article .article-table td{padding:8px 10px;border-bottom:1px solid #e7edf3;vertical-align:top;overflow-wrap:anywhere}
.portfolio-article .article-table td.article-cell-num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.portfolio-article .article-table tbody tr:nth-child(even) td{background:#f7fafd}
.portfolio-article .article-table tbody tr:last-child td{border-bottom:0}
.portfolio-article .article-table-compact{font-size:11px}
.portfolio-article .article-table-compact th{white-space:normal;line-height:1.35}
.portfolio-article .article-table-compact th,.portfolio-article .article-table-compact td{padding:6px 7px}
.portfolio-article .article-table-compact td:last-child{min-width:92px}
.portfolio-article .article-table .article-nowrap{white-space:nowrap}
.portfolio-article #article-business-similarity .article-table :is(th,td):nth-child(2){white-space:nowrap}

.portfolio-article .article-figure-block{min-width:0;max-width:100%;margin:14px 0;padding:14px 16px 12px;border:1px solid #dce4ee;border-radius:8px;background:#fff;box-shadow:0 2px 10px rgba(12,33,51,.04);break-inside:avoid}
.portfolio-article .article-figure-block>.portfolio-chart{border:0;background:transparent;padding:0;margin:0}
.portfolio-article .portfolio-chart figcaption{display:flex;justify-content:flex-end;margin:0 0 4px}
.portfolio-article .portfolio-chart .chart-link{color:var(--ed-blue);font-size:11px;border-bottom:1px dotted #9ec0df}
.portfolio-article .portfolio-chart .chart-note{margin:6px 0 0;padding-top:6px;border-top:1px dotted #e3e8ee;color:#627488;font-size:11px;line-height:1.55}
.portfolio-article .article-figure-caption{margin:8px 0 0;color:#3b4f64;font-size:12px;line-height:1.6}
.portfolio-article .article-source{margin:4px 0 0;color:#78899a;font-size:10.5px}
.portfolio-article .article-refs{margin:8px 0 0;padding-top:6px;border-top:1px dotted #e2e8f0;color:var(--ed-muted);font-size:11.5px;line-height:1.65}
.portfolio-article .article-ref{color:var(--ed-blue);text-decoration:none;border-bottom:1px dotted #8fb4d2}

.portfolio-article .article-appendix{margin-top:28px;padding:18px 20px;border:1px solid var(--ed-rule);border-top:3px solid var(--ed-navy);border-radius:8px;background:#fafbfd}
.portfolio-article .article-appendix h2{margin:0 0 4px;color:var(--ed-navy);font-size:18px;font-weight:800}
.portfolio-article .article-appendix-note{margin:0 0 10px;color:var(--ed-muted);font-size:12px}
.portfolio-article .article-appendix-body>.article-evidence-group{margin:0 0 8px;padding-top:8px;border-top:1px solid var(--ed-rule)}
.portfolio-article .article-appendix-body>.article-evidence-group>summary{cursor:pointer;font-size:13px;font-weight:700;color:var(--ed-navy)}
.portfolio-article .business-ledger{margin:8px 0 0;font-size:12px;line-height:1.65}
.portfolio-article .business-ledger-hint{margin:0 0 10px;color:var(--ed-muted);font-size:11.5px;line-height:1.65}
.portfolio-article .business-ledger-list{display:grid;gap:5px;margin:0;padding:0;list-style:none}
.portfolio-article .business-ledger-row{border:1px solid var(--ed-rule);border-radius:6px;background:#fff;padding:6px 10px}
.portfolio-article .business-ledger-row>summary{display:flex;flex-wrap:wrap;gap:8px;align-items:baseline;cursor:pointer}
.portfolio-article .business-ledger-name{flex:0 1 auto;color:var(--ed-navy);font-weight:700;overflow-wrap:anywhere}
.portfolio-article .business-ledger-status{flex:0 0 auto;padding:1px 6px;border-radius:4px;background:#e8f1fa;color:#17415f;font-size:10px;line-height:1.6;white-space:nowrap}
.portfolio-article .business-ledger-row.is-empty .business-ledger-status{background:#fff8eb;color:#7c4a03}
.portfolio-article .business-ledger-brief{flex:1 1 auto;min-width:0;color:var(--ed-muted);font-size:11px;line-height:1.5;overflow-wrap:anywhere}
.portfolio-article .business-ledger-body{padding:8px 0 2px;border-top:1px dotted #dfe6ee;margin-top:6px}
.portfolio-article .business-ledger-block{margin:0 0 6px}
.portfolio-article .business-ledger-block h5{margin:0 0 2px;color:var(--ed-navy);font-size:11px;font-weight:700}
.portfolio-article .business-ledger-block p,.portfolio-article .business-ledger-block ul{margin:0;padding:0}
.portfolio-article .business-ledger-block li{margin:0 0 2px;padding-left:1em;text-indent:-1em;list-style:none;overflow-wrap:anywhere}
.portfolio-article .business-ledger-empty{color:#7c4a03;background:#fff8eb;border-left:3px solid #c98223;padding:4px 8px;margin:0 0 6px;border-radius:4px}
.portfolio-article .business-evidence-item{margin:0 0 5px;padding:4px 8px;background:var(--ed-soft);border-left:2.5px solid #8ab7e2;border-radius:0 4px 4px 0}
.portfolio-article .business-evidence-head{display:flex;flex-wrap:wrap;gap:3px 8px;color:var(--ed-muted);font-size:10px}
.portfolio-article .business-evidence-feature{color:var(--ed-navy);font-weight:700}
.portfolio-article .business-evidence-quote{margin:2px 0 0;padding:0;border:0;color:var(--ed-ink);font-size:11.2px;line-height:1.6;overflow-wrap:anywhere}
.portfolio-article .business-evidence-ids{margin:2px 0 0;color:var(--ed-muted);font-size:9.5px;overflow-wrap:anywhere}
.portfolio-article .business-neighbor-list{margin:0;padding:0;counter-reset:business-neighbor;list-style:none}
.portfolio-article .business-neighbor-list li{margin:0 0 4px;padding:4px 6px;border-bottom:1px dotted #e3e6ea;counter-increment:business-neighbor}
.portfolio-article .business-neighbor-list li:last-child{border-bottom:0}
.portfolio-article .business-neighbor-list li::before{content:counter(business-neighbor) ".";float:left;width:1.4em;color:var(--ed-muted);font-variant-numeric:tabular-nums}
.portfolio-article .business-neighbor-main{margin-left:1.4em;overflow-wrap:anywhere}
.portfolio-article .business-neighbor-link{color:var(--ed-blue);font-weight:700;text-decoration:none;border-bottom:1px dotted #8fb4d2}
.portfolio-article .business-neighbor-score{margin-left:6px;color:var(--ed-navy);font-weight:700;font-variant-numeric:tabular-nums}
.portfolio-article .business-neighbor-meta{display:block;color:var(--ed-muted);font-size:10px;line-height:1.5}

.portfolio-article .article-risk-wrap{margin:14px 0;padding:12px 14px;border:1px solid var(--ed-rule);border-radius:10px;background:#fbfdff}
.portfolio-article .article-risk-head{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;margin-bottom:10px;font-size:12px;font-weight:700;color:var(--ed-navy)}
.portfolio-article .article-risk-head span:last-child{font-weight:600;color:var(--ed-muted)}
.portfolio-article .article-risk-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
.portfolio-article .article-risk-card{border-radius:8px;padding:10px 11px;display:flex;flex-direction:column;gap:4px}
.portfolio-article .article-risk-label{margin:0;font-size:11.5px;font-weight:800;line-height:1.35}
.portfolio-article .article-risk-val{margin:2px 0;font-size:18px;font-weight:800;font-variant-numeric:tabular-nums}
.portfolio-article .article-risk-val span{font-size:11.5px;font-weight:600;opacity:.85}
.portfolio-article .article-risk-desc{margin:0;font-size:11px;line-height:1.5;color:var(--ed-body)}
.portfolio-article .article-risk-rep{margin:auto 0 0;padding-top:5px;border-top:1px dashed rgba(15,23,42,.12);font-size:10.5px;color:var(--ed-muted);line-height:1.45}
.portfolio-article .article-kpi-card.tier-risk{border-top:3px solid #c92a2a;background:#fff8f8}
.portfolio-article .article-kpi-card.tier-risk .article-kpi-value{color:#b91c1c}
#article-recommendations .article-subsection.tier-risk{border-left:4px solid #c92a2a;background:#fffafa}
@media screen and (max-width:1240px){
  .portfolio-edition.page{width:calc(100% - 32px);padding:30px 36px 42px}
  .portfolio-article .article-cover-hero{margin:-30px -36px 0;padding:34px 36px 28px}
}
@media screen and (max-width:960px){
  .portfolio-edition.page{width:calc(100% - 24px);margin:14px auto 28px;padding:24px 22px 34px}
  .portfolio-article .article-cover-hero{margin:-24px -22px 0;padding:28px 22px 24px;border-radius:10px 10px 0 0}
  .portfolio-article .article-cover-title{font-size:30px}
  .portfolio-article .article-kpi-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
  .portfolio-article .article-risk-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
  .portfolio-article .article-arch-grid{grid-template-columns:1fr}
}
@media screen and (max-width:700px){
  .portfolio-edition.page{width:100%;max-width:100%;margin:0;padding:18px 12px 30px;border:0;border-radius:0;box-shadow:none}
  .portfolio-article .article-cover-hero{margin:-18px -12px 0;padding:24px 14px 20px;border-radius:0}
  .portfolio-article .article-cover-title{font-size:25px}
  .portfolio-article .article-section h2{font-size:19px}
  .portfolio-article .article-facts{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
  .portfolio-article .article-facts dd{font-size:17px}
  .portfolio-article .article-toc-list{grid-template-columns:1fr}
  .portfolio-article .article-action{grid-template-columns:1fr;gap:3px}
  .portfolio-article .article-conclusion-card,.portfolio-article .article-conclusion-boundary,#article-recommendations .article-subsection,.portfolio-article .article-arch-card{padding:11px 12px}
  .portfolio-article .article-figure-block{padding:10px 8px 10px}
  .portfolio-article .article-appendix{padding:14px 12px}
  .portfolio-article .article-table{min-width:calc(var(--cols,4)*78px)}
}
@media screen and (max-width:460px){
  .portfolio-article .article-facts,.portfolio-article .article-kpi-grid,.portfolio-article .article-risk-grid{grid-template-columns:1fr}
  .portfolio-article .article-arch-rows>div{grid-template-columns:1fr;gap:2px}
  .portfolio-article .article-arch-head{flex-wrap:wrap;gap:6px}
}
.portfolio-article .article-insights-panel{margin:0 0 26px;padding:18px 20px 16px;background:var(--ed-paper);border:1px solid var(--ed-rule);border-top:3px solid var(--ed-navy-mid);border-radius:10px;box-shadow:0 4px 16px rgba(12,33,51,.06)}
.portfolio-article .article-ins-top{display:flex;align-items:flex-end;justify-content:space-between;gap:12px;flex-wrap:wrap;padding-bottom:11px;margin-bottom:12px;border-bottom:1px solid var(--ed-rule)}
.portfolio-article .article-ins-title{margin:0;padding:0;border:0;font-size:19px;font-weight:800;color:var(--ed-navy)}
.portfolio-article .article-ins-list{display:flex;flex-direction:column;gap:8px}
.portfolio-article .article-ins-item{display:grid;grid-template-columns:30px 1fr;gap:10px;align-items:start;padding:10px 13px;border-radius:8px;background:var(--ed-soft);border:1px solid var(--ed-rule);border-left:3.5px solid var(--ed-navy-mid)}
.portfolio-article .article-ins-item.tone-positive{border-left-color:#059669}
.portfolio-article .article-ins-item.tone-risk{border-left-color:#dc2626;background:#fff8f8}
.portfolio-article .article-ins-item.tone-warn{border-left-color:#d97706;background:#fffdf5}
.portfolio-article .article-ins-item.tone-opportunity{border-left-color:#0284c7}
.portfolio-article .article-ins-num{display:inline-flex;align-items:center;justify-content:center;width:26px;height:22px;margin-top:2px;border-radius:5px;background:var(--ed-navy-mid);color:#fff;font-size:11px;font-weight:800}
.portfolio-article .article-ins-body{display:flex;flex-direction:column;gap:4px}
.portfolio-article .article-ins-head{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.portfolio-article .article-ins-topic{font-size:13px;font-weight:800;color:var(--ed-ink)}
.portfolio-article .article-ins-tag{font-size:10px;font-weight:700;padding:1px 7px;border-radius:4px;background:#e2e8f0;color:#334155}
.portfolio-article .article-ins-sent{margin:0;font-size:13px;line-height:1.72;color:var(--ed-body)}
.portfolio-article .article-ins-sent .hl-logic{color:#0f3a6e;font-weight:800}
.portfolio-article .article-ins-sent .hl-num{color:#1d4ed8;background:#eff6ff;padding:0 4px;border-radius:3px;font-weight:700}
.portfolio-article .article-ins-sent .hl-ent{color:#312e81;font-weight:700}
.portfolio-article .article-ins-sent .hl-pos{color:#065f46;background:#d1fae5;padding:0 4px;border-radius:3px;font-weight:700}
.portfolio-article .article-ins-sent .hl-risk{color:#b91c1c;background:#fee2e2;padding:0 4px;border-radius:3px;font-weight:700}
.portfolio-article .article-ins-sent .hl-opp{color:#075985;background:#e0f2fe;padding:0 4px;border-radius:3px;font-weight:700}
""" + CONCLUSION_HIGHLIGHT_CSS + r"""
@media print{
  .portfolio-article .article-insights-panel{margin:0 0 6mm;padding:4mm 4.5mm;box-shadow:none;border-top:2pt solid var(--ed-navy-mid)}
  .portfolio-article .article-ins-item{padding:2.5mm 3.5mm;break-inside:avoid}
  .portfolio-article .article-ins-sent{font-size:8.8pt;line-height:1.58}
  .portfolio-article.page{width:auto !important;max-width:none !important;margin:0 !important;padding:0 !important;border:0 !important;border-radius:0 !important;box-shadow:none !important;background:#fff !important}
  .portfolio-article{color:#111;font-size:9.5pt;line-height:1.72}
  .portfolio-article .article-shell{display:block;margin-top:0}
  .portfolio-article .article-sidebar{display:none !important}
  .portfolio-article .article-cover{width:210mm;height:296mm;margin:0;padding:0;display:flex;flex-direction:column;background:#fff;break-after:page}
  .portfolio-article .article-cover-hero{margin:0;height:136mm;padding:24mm 18mm 18mm;border-radius:0;display:flex;flex-direction:column;justify-content:flex-end}
  .portfolio-article .article-cover-title{font-size:28pt;margin-top:6mm}
  .portfolio-article .article-cover-subtitle{font-size:10.5pt;margin-top:5mm}
  .portfolio-article .article-cover-meta{flex:1;display:flex;flex-direction:column;padding:12mm 18mm 14mm}
  .portfolio-article .article-cover-takeaway{margin-bottom:8mm;padding:5mm 6mm}
  .portfolio-article .article-takeaway-body{font-size:10pt}
  .portfolio-article .article-facts dd{font-size:13pt}
  .portfolio-article .article-cover-links{display:block !important;margin-top:auto;padding-top:5mm;border-top:1pt solid var(--ed-rule);font-size:8pt}
  .portfolio-article .article-front{margin:0 0 7mm;padding:4.5mm 5.5mm;border-radius:4px;break-after:auto}
  .portfolio-article .article-toc{display:block;margin-top:3.5mm;padding-top:3.5mm}
  .portfolio-article .article-toc-list{grid-template-columns:repeat(3,minmax(0,1fr));gap:1.5mm 5mm}
  .portfolio-article .article-toc-list a{font-size:8.5pt;padding:1px 0}
  .portfolio-article .article-kpi-grid{gap:3mm;margin:0 0 5mm}
  .portfolio-article .article-kpi-card{padding:3mm 3.5mm;box-shadow:none;break-inside:avoid}
  .portfolio-article .article-kpi-value{font-size:14pt}
  .portfolio-article .article-kpi-label,.portfolio-article .article-kpi-note{font-size:7.8pt}
  .portfolio-article .article-section{margin:0 0 8mm}
  .portfolio-article .article-section h2{margin:0 0 4.5mm;padding-bottom:2.5mm;font-size:15pt;break-inside:avoid;break-after:avoid}
  .portfolio-article .article-subsection{margin:0 0 4.5mm;break-inside:auto}
  .portfolio-article .article-conclusion-card,.portfolio-article .article-conclusion-boundary,#article-recommendations .article-subsection,.portfolio-article .article-arch-card,.portfolio-article .article-risk-wrap,.portfolio-article .article-risk-card{box-shadow:none;break-inside:avoid;padding:3.5mm 4.5mm}
  .portfolio-article .article-risk-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:2.5mm}
  .portfolio-article .article-arch-grid{gap:3.5mm;margin:3.5mm 0}
  .portfolio-article .article-text{font-size:9.5pt;line-height:1.72;margin-bottom:2mm}
  .portfolio-article .article-table-block{border-radius:4px;margin:3.5mm 0;overflow:visible}
  .portfolio-article .article-table-wrap{overflow:visible}
  .portfolio-article .article-table{font-size:8.1pt}
  .portfolio-article .article-table-compact{font-size:7.5pt;line-height:1.45}
  .portfolio-article .article-table th,.portfolio-article .article-table td,.portfolio-article .article-table-compact th,.portfolio-article .article-table-compact td{padding:4.5px 5px}
  .portfolio-article .article-table-compact th{white-space:normal}
  .portfolio-article .article-table-compact td:last-child{min-width:0}
  .portfolio-article .article-table caption{break-after:avoid}
  .portfolio-article .article-table thead{display:table-header-group;break-after:avoid}
  .portfolio-article .article-table tr{break-inside:avoid}
  .portfolio-article .article-table tbody tr:first-child{break-before:avoid}
  .portfolio-article .article-table-short{break-inside:avoid}
  .portfolio-article .article-table-block:has(.article-table-short){break-inside:avoid}
  .portfolio-article .article-figure-block{padding:3.5mm 4mm 3mm;margin:3.5mm 0;box-shadow:none;break-inside:avoid}
  .portfolio-article .article-figure-block .chart-note,.portfolio-article .article-ref,.portfolio-article .article-refs,.portfolio-article .article-ledger-pointer,.portfolio-article .article-appendix{display:none !important}
  .portfolio-article .article-figure-caption{font-size:8.5pt}
  .portfolio-article .article-source{font-size:7.5pt}
  .portfolio-article a{color:inherit;text-decoration:none}
  .portfolio-article .article-cover-nav{display:none}
}
.portfolio-article .article-cover-nav{margin:16px 0 0}
.portfolio-article .article-cover-nav a{display:inline-block;margin:0 22px 8px 0;color:var(--ed-blue);font-weight:700;text-decoration:underline;text-underline-offset:4px}
.portfolio-article [data-cohort-focus="business"] .article-cover-hero{background:#142f49}
.portfolio-article [data-cohort-focus="business"] .article-cover-kicker{color:#b9d6e8}
.portfolio-article [data-cohort-focus="business"] .article-cover-kicker::before{background:#b9d6e8}
.portfolio-article [data-cohort-focus="risk"] .article-cover-hero{background:#f4eee6;border-top:6px solid #644635}
.portfolio-article [data-cohort-focus="risk"] .article-cover-title{color:#342b25}
.portfolio-article [data-cohort-focus="risk"] .article-cover-subtitle{color:#5d5047}
.portfolio-article [data-cohort-focus="risk"] .article-cover-kicker{color:#70452d}
.portfolio-article [data-cohort-focus="risk"] .article-cover-kicker::before{background:#91684e}
.portfolio-article [data-cohort-focus] .article-cover-takeaway{padding:14px 0 0;border:none;border-top:2px solid #b6c9da;border-radius:0;background:transparent}
.portfolio-article [data-cohort-focus="risk"] .article-cover-takeaway{border-color:#c8ac97}
.portfolio-article [data-cohort-focus] .article-facts>div{padding:8px 0;background:transparent;border:0;border-top:1px solid var(--ed-rule);border-radius:0}
@media screen and (min-width:960px){
  .portfolio-article [data-cohort-focus="risk"] .article-cover-meta{display:grid;grid-template-columns:minmax(0,1fr) minmax(180px,28%);gap:0 32px;align-items:start}
  .portfolio-article [data-cohort-focus="risk"] .article-facts{grid-column:2;grid-row:1 / span 3;grid-template-columns:1fr;gap:0}
}
"""
