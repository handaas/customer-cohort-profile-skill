"""Render the frozen manuscript without importing any evidence or chart logic."""
from __future__ import annotations
import re
from collections.abc import Callable
from html import escape as e
from typing import Any

_LABEL = re.compile(r'^(依据|建议|需核实)：(.*)$')
_NUMBERED = re.compile(r'^(\d+)\.\s+(.*)$')
_SUBSCRIPT = re.compile(r"(?<=[A-Za-zΣ)])_(?:\{([^{}]+)\}|([A-Za-z0-9])(?![A-Za-z0-9]))")
_CN_DIGITS = "零一二三四五六七八九"


def _inline(text: str) -> str:
    """Escape text and typeset simple subscripts ("w_d", "Σ_{d ∈ Known(i)}")."""
    def sub(match: re.Match[str]) -> str:
        return f"<sub>{match.group(1) or match.group(2)}</sub>"

    return _SUBSCRIPT.sub(sub, e(text))


def _paragraphs(lines: list[str]) -> str:
    out = []
    for line in lines:
        if label := _LABEL.match(line):
            out.append('<p class="article-text article-action"><span class="article-label">'
                       f'{label.group(1)}：</span>{_inline(label.group(2))}</p>')
        elif numbered := _NUMBERED.match(line):
            out.append('<p class="article-text article-numbered"><span class="article-list-no">'
                       f'{int(numbered.group(1)):02d}</span><span>{_inline(numbered.group(2))}</span></p>')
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
        for label, value in story["cover_facts"]
    )
    file_link = (
        f'<p class="article-cover-links">配套文件：<a href="{e(workbook_href)}">'
        '企业名单与逐行证据（Excel）</a></p>' if workbook_href else ""
    )
    return (
        '<section class="article-cover" aria-labelledby="article-title">'
        '<div class="article-cover-hero">'
        '<p class="article-cover-kicker">客户研究 · CUSTOMER RESEARCH</p>'
        '<div class="article-cover-head">'
        f'<h1 class="article-cover-title" id="article-title">{e(title)}</h1>'
        f'<p class="article-cover-subtitle">{e(story["subtitle"])}</p></div>'
        '</div>'
        f'<div class="article-cover-meta"><dl class="article-facts">{facts}</dl>'
        f'{file_link}</div></section>'
    )


def _front(story: dict[str, Any]) -> str:
    intro = "".join(
        f'<div class="article-intro-block"><h3>{e(block["title"])}</h3>'
        f'{_paragraphs(block["paragraphs"])}</div>'
        for block in story["intro"]
    )
    contents = "".join(
        f'<li><a href="#article-{e(section["key"])}">'
        f'<span class="article-toc-no">{_chapter_no(i)}</span>'
        f'<span class="article-toc-title">{e(section["title"])}</span></a></li>'
        for i, section in enumerate(story["sections"], start=1)
    )
    return (
        '<section class="article-front"><div class="article-intro">'
        '<h2 class="article-front-title">引言</h2>'
        f'{intro}</div><nav class="article-toc" aria-labelledby="article-toc-title">'
        '<h2 class="article-front-title" id="article-toc-title">目录</h2>'
        f'<ol class="article-toc-list" role="list">{contents}</ol></nav></section>'
    )


_NUMBER_PHRASE = re.compile(
    r"(?:第\s*)?\d[\d,.:/\-–~～\s]*(?:[%％]|家|年|人|件|项|个|次|条|元|倍|天|月|日|行|对|位|万|亿)?"
)


def _cell(value: Any) -> str:
    # A figure must stay with its unit and sign ("27.23%", "113 / 113 家",
    # "第 12 位"); the surrounding prose may still wrap inside the cell.
    def keep(match: re.Match[str]) -> str:
        return f'<span class="article-nowrap">{match.group()}</span>'

    return f"<td>{_NUMBER_PHRASE.sub(keep, e('' if value is None else str(value)))}</td>"


def _table(table: dict[str, Any], number: int) -> str:
    columns, rows = table["columns"], table["rows"]
    head = "".join(f'<th scope="col">{e(label)}</th>' for label in columns)
    body = "".join(
        "<tr>" + "".join(_cell(value) for value in row) + "</tr>"
        for row in rows
    )
    title = e(table["title"])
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
    body = [_cover(title, story, workbook_href), _front(story)]
    figure_number = table_number = 0
    for section_no, section in enumerate(story["sections"], start=1):
        body.append(f'<section class="article-section" id="article-{e(section["key"])}">'
                    f'<h2><span class="article-section-no">{_chapter_no(section_no)}</span>'
                    f'{e(section["title"])}</h2>')
        if lead := section.get("lead"):
            body.append(f'<p class="article-lead">{_inline(lead)}</p>')
        for number, block in enumerate(section["subsections"], start=1):
            figure = block.get("figure")
            chart = render_figure(figure["panel"]) if figure else ""
            body.append('<section class="article-subsection"><h3>'
                        f'<span class="article-subsection-no">{section_no}.{number}</span>'
                        f'{e(block["title"])}</h3>{_paragraphs(block["paragraphs"])}')
            if table := block.get("table"):
                table_number += 1
                body.append(_table(table, table_number))
            if chart:
                figure_number += 1
                body.append(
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
                body.append('<p class="article-refs">备查：' + "、".join(links) + '</p>')
            body.append("</section>")
        if section["key"] == "business-similarity" and story.get("business_similarity"):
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
            body.append(
                '<p class="article-source article-business-ledger-link">'
                f'<span class="article-ledger-pointer">{pointer}</span>'
                f'<span class="article-ledger-excel">{excel}</span></p>'
            )
        body.append("</section>")
    note = '以下为正文所用数据、企业成员和字段来源。'
    if with_pdf:
        note += 'PDF 保留正文和图表。'
        if workbook_href:
            note += '完整明细另见配套 Excel。'
    body.append(
        '<section class="article-appendix" id="article-appendix">'
        '<h2>附录：数据、成员与来源</h2>'
        f'<p class="article-appendix-note">{note}</p>'
        '<div class="article-appendix-body">' + appendix + '</div></section>'
    )
    return "".join(body)


ARTICLE_CSS = r"""
@page{
  size:A4;
  margin:20mm 18mm 18mm;
  @bottom-center{
    content:counter(page);
    font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
    font-size:8.5pt;
    color:#6b7c8f;
    vertical-align:top;
    padding-top:4mm;
  }
}
@page:first{
  margin:0;
  @bottom-center{content:none}
}
.portfolio-article{
  --article-navy:#10375c;
  --article-blue:#1d5b8a;
  --article-ink:#1c2b3a;
  --article-muted:#5b6b7c;
  --article-rule:#cbd8e4;
  --article-soft:#f4f8fb;
  color:var(--article-ink);
  font-family:"Songti SC","STSong","Noto Serif CJK SC","Source Han Serif SC",serif;
  font-size:16px;
  line-height:1.9;
  text-rendering:optimizeLegibility;
}
.portfolio-article .article-cover{
  display:flex;
  flex-direction:column;
  min-height:clamp(310px,44vh,395px);
  padding:0 0 4mm;
  background:#fff;
}
.portfolio-article .article-cover-band{
  height:9mm;
  background:var(--article-navy);
  -webkit-print-color-adjust:exact;
  print-color-adjust:exact;
}
.portfolio-article .article-cover-head{
  max-width:172mm;
  padding:16mm 0 0;
}
.portfolio-article .article-cover-title{
  margin:0;
  color:var(--article-navy);
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:34px;
  font-weight:800;
  line-height:1.35;
  letter-spacing:.01em;
}
.portfolio-article .article-cover-subtitle{
  margin:4mm 0 0;
  color:var(--article-muted);
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:15px;
  line-height:1.7;
}
.portfolio-article .article-cover-meta{
  margin-top:auto;
  padding-top:16mm;
}
.portfolio-article .article-facts{
  display:grid;
  grid-template-columns:repeat(2,minmax(0,1fr));
  gap:0 10mm;
  margin:0;
  border-top:1px solid var(--article-rule);
}
.portfolio-article .article-facts>div{
  display:grid;
  grid-template-columns:auto minmax(0,1fr);
  gap:8px;
  align-items:baseline;
  padding:6px 0;
  border-bottom:1px solid var(--article-rule);
}
.portfolio-article .article-facts>div:last-child:nth-child(odd){
  grid-column:1/-1;
}
.portfolio-article .article-facts dt{
  color:var(--article-muted);
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:11px;
  line-height:1.6;
  white-space:nowrap;
}
.portfolio-article .article-facts dd{
  margin:0;
  color:var(--article-navy);
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:14px;
  font-weight:600;
  line-height:1.6;
  overflow-wrap:anywhere;
}
.portfolio-article .article-cover-links{
  margin:8mm 0 0;
  color:var(--article-muted);
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:11px;
  line-height:1.8;
}
.portfolio-article .article-cover-links a{
  color:var(--article-blue);
  text-decoration:none;
  border-bottom:1px solid #a8c6dd;
}
@media screen{
  .portfolio-article .article-front{
    margin-top:42px;
    padding-top:26px;
    border-top:1px solid var(--article-rule);
  }
  .portfolio-article .article-toc-list a:hover .article-toc-title{
    text-decoration:underline;
    text-underline-offset:2px;
  }
}
@media screen and (max-width:540px){
  .portfolio-article .article-cover{min-height:0}
  .portfolio-article .article-cover-head{padding-top:30px}
  .portfolio-article .article-cover-meta{padding-top:28px}
  .portfolio-article .article-cover-links{margin-top:16px}
}
.portfolio-article .article-front-title{
  margin:0 0 7mm;
  color:var(--article-navy);
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:22px;
  font-weight:800;
  line-height:1.4;
  letter-spacing:.04em;
}
.portfolio-article .article-intro-block{
  margin:0 0 7mm;
}
.portfolio-article .article-intro-block:last-child{
  margin-bottom:0;
}
.portfolio-article .article-intro-block h3{
  margin:0 0 4px;
  color:var(--article-navy);
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:14px;
  font-weight:700;
  line-height:1.6;
}
.portfolio-article .article-toc{
  margin-top:11mm;
  padding-top:6mm;
  border-top:1px solid var(--article-rule);
}
.portfolio-article .article-toc-list{
  margin:0;
  padding:0;
  list-style:none;
}
.portfolio-article .article-toc-list li{
  border-bottom:1px dotted #e3e6ea;
}
.portfolio-article .article-toc-list a{
  display:flex;
  gap:12px;
  align-items:baseline;
  padding:7px 0;
  color:var(--article-ink);
  text-decoration:none;
}
.portfolio-article .article-toc-no{
  flex:0 0 auto;
  color:var(--article-navy);
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-weight:700;
  font-variant-numeric:tabular-nums;
}
.portfolio-article .article-toc-title{
  min-width:0;
}
.portfolio-article .article-section{
  margin:0 0 13mm;
  scroll-margin-top:18px;
}
.portfolio-article .article-section h2{
  margin:0 0 8mm;
  padding:6px 0 0;
  border-top:2px solid var(--article-navy);
  color:var(--article-navy);
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:22px;
  font-weight:800;
  line-height:1.45;
  break-after:avoid;
}
.portfolio-article .article-section-no{
  margin-right:.55em;
  color:var(--article-blue);
}
.portfolio-article .article-lead{
  margin:0 0 6mm;
  color:#24445f;
  font-size:17px;
  font-weight:500;
  line-height:1.85;
  text-align:justify;
}
.portfolio-article .article-subsection{
  margin:0 0 7mm;
}
.portfolio-article .article-subsection:last-child{
  margin-bottom:0;
}
.portfolio-article .article-subsection h3{
  margin:7mm 0 3mm;
  color:#17415f;
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:15px;
  font-weight:700;
  line-height:1.6;
  break-after:avoid;
}
.portfolio-article .article-subsection-no{
  margin-right:.6em;
  color:var(--article-blue);
  font-variant-numeric:tabular-nums;
}
.portfolio-article .article-text{
  margin:0 0 .65em;
  line-height:1.95;
  text-align:justify;
}
.portfolio-article .article-text:last-child{
  margin-bottom:0;
}
.portfolio-article .article-table-block{
  margin:5mm 0 6mm;
  break-inside:auto;
}
.portfolio-article .article-table-wrap{
  overflow-x:auto;
  overscroll-behavior-inline:contain;
}
.portfolio-article .article-table-wrap:focus-visible{
  outline:2px solid var(--article-blue);
  outline-offset:1px;
}
.portfolio-article .article-table{
  width:100%;
  border-collapse:collapse;
  color:var(--article-ink);
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:12px;
  line-height:1.55;
}
.portfolio-article .article-table caption{
  caption-side:top;
  padding:0 0 5px;
  color:var(--article-navy);
  font-size:13px;
  font-weight:700;
  line-height:1.6;
  text-align:left;
}
.portfolio-article .article-caption-no{
  display:inline-block;
  margin-right:8px;
  color:var(--article-blue);
  font-weight:800;
  font-variant-numeric:tabular-nums;
}
.portfolio-article .article-table th{
  padding:6px 8px;
  border-top:1.5px solid var(--article-navy);
  border-bottom:1px solid var(--article-rule);
  background:var(--article-navy);
  color:#fff;
  font-weight:700;
  text-align:left;
  vertical-align:bottom;
  -webkit-print-color-adjust:exact;
  print-color-adjust:exact;
}
.portfolio-article .article-table td{
  padding:5px 8px;
  border-bottom:1px solid #e2eaf2;
  vertical-align:top;
  overflow-wrap:anywhere;
}
.portfolio-article #article-business-similarity .article-table :is(th,td):nth-child(2){
  white-space:nowrap;
}
.portfolio-article .article-table tbody tr:last-child td{
  border-bottom:1.5px solid var(--article-navy);
}
.portfolio-article .article-figure-block{
  display:flex;
  flex-direction:column;
  margin:5mm 0 6mm;
  break-inside:avoid;
}
.portfolio-article .article-figure-block>.portfolio-chart{
  order:1;
  margin:0;
  background:#fff;
}
.portfolio-article .article-figure-block>.article-figure-caption{
  order:2;
}
.portfolio-article .article-figure-block>.article-source{
  order:3;
}
.portfolio-article .article-figure-caption{
  margin:6px 0 0;
  color:#3e5366;
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:12px;
  line-height:1.65;
  text-align:justify;
}
.portfolio-article .article-source{
  margin:4px 0 0;
  color:var(--article-muted);
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:10px;
  line-height:1.6;
  overflow-wrap:anywhere;
}
.portfolio-article .article-refs{
  margin:4mm 0 0;
  padding-top:2mm;
  border-top:1px dotted #e3e6ea;
  color:var(--article-muted);
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:11px;
  line-height:1.7;
}
.portfolio-article .article-ref{
  color:var(--article-blue);
  text-decoration:none;
  border-bottom:1px dotted #8fb4d2;
}
.portfolio-article .article-appendix{
  margin:14mm 0 0;
  padding-top:6mm;
  border-top:4px solid var(--article-navy);
}
.portfolio-article .article-appendix h2{
  margin:0 0 2mm;
  color:var(--article-navy);
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:20px;
  font-weight:800;
  line-height:1.4;
}
.portfolio-article .article-appendix-note{
  margin:0 0 5mm;
  color:var(--article-muted);
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:11.5px;
  line-height:1.7;
  text-align:justify;
}
.portfolio-article .article-appendix-body>.article-evidence-group{
  margin:0 0 4mm;
  padding-top:2mm;
  border-top:1px solid var(--article-rule);
}
.portfolio-article .article-evidence-group>summary{
  padding:2mm 0;
  color:var(--article-navy);
  cursor:pointer;
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:12.5px;
  font-weight:700;
}
.portfolio-article .article-evidence-group .proof{
  margin:2mm 0;
}
.portfolio-article .article-business-ledger-link{
  margin:5mm 0 0;
  padding-top:2mm;
  border-top:1px dotted #e3e6ea;
}
.portfolio-article .business-ledger{
  margin:2mm 0 0;
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:11px;
  line-height:1.65;
}
.portfolio-article .business-ledger-hint{
  margin:0 0 3mm;
  color:var(--article-muted);
  font-size:10.5px;
  line-height:1.7;
}
.portfolio-article .business-ledger-list{
  display:grid;
  gap:4px;
  margin:0;
  padding:0;
  list-style:none;
}
.portfolio-article .business-ledger-row{
  border:1px solid var(--article-rule);
  background:#fbfdff;
  padding:5px 8px;
}
.portfolio-article .business-ledger-row>summary{
  display:flex;
  flex-wrap:wrap;
  gap:8px;
  align-items:baseline;
  cursor:pointer;
}
.portfolio-article .business-ledger-name{
  flex:0 1 auto;
  color:var(--article-navy);
  font-weight:700;
  overflow-wrap:anywhere;
}
.portfolio-article .business-ledger-status{
  flex:0 0 auto;
  padding:0 5px;
  border-radius:2px;
  background:#e8f1fa;
  color:#17415f;
  font-size:9.5px;
  line-height:1.7;
  white-space:nowrap;
}
.portfolio-article .business-ledger-row.is-empty .business-ledger-status{
  background:#fff8eb;
  color:#7c4a03;
}
.portfolio-article .business-ledger-brief{
  flex:1 1 auto;
  min-width:0;
  color:var(--article-muted);
  font-size:10px;
  line-height:1.55;
  overflow-wrap:anywhere;
}
.portfolio-article .business-ledger-body{
  padding:6px 0 1px;
  border-top:1px dotted #e3e6ea;
  margin-top:5px;
}
.portfolio-article .business-ledger-block{
  margin:0 0 4px;
}
.portfolio-article .business-ledger-block h5{
  margin:0 0 1px;
  color:var(--article-navy);
  font-size:10.5px;
  font-weight:700;
  line-height:1.6;
}
.portfolio-article .business-ledger-block p,
.portfolio-article .business-ledger-block ul{
  margin:0;
  padding:0;
}
.portfolio-article .business-ledger-block li{
  margin:0 0 1px;
  padding-left:1em;
  text-indent:-1em;
  list-style:none;
  overflow-wrap:anywhere;
}
.portfolio-article .business-ledger-empty{
  color:#7c4a03;
  background:#fff8eb;
  border-left:3px solid #d9a13b;
  padding:3px 6px;
  margin:0 0 4px;
}
.portfolio-article .business-evidence-item{
  margin:0 0 4px;
  padding:3px 6px;
  background:var(--article-soft);
  border-left:2px solid #9ec5e8;
}
.portfolio-article .business-evidence-head{
  display:flex;
  flex-wrap:wrap;
  gap:2px 8px;
  color:var(--article-muted);
  font-size:9.5px;
}
.portfolio-article .business-evidence-feature{
  color:var(--article-navy);
  font-weight:700;
}
.portfolio-article .business-evidence-quote{
  margin:2px 0 0;
  padding:0;
  border:0;
  color:var(--article-ink);
  font-size:10.5px;
  line-height:1.65;
  overflow-wrap:anywhere;
}
.portfolio-article .business-evidence-ids{
  margin:1px 0 0;
  color:var(--article-muted);
  font-size:9px;
  line-height:1.5;
  overflow-wrap:anywhere;
}
.portfolio-article .business-neighbor-list{
  margin:0;
  padding:0;
  counter-reset:business-neighbor;
  list-style:none;
}
.portfolio-article .business-neighbor-list li{
  margin:0 0 3px;
  padding:3px 6px;
  border-bottom:1px dotted #e3e6ea;
  counter-increment:business-neighbor;
}
.portfolio-article .business-neighbor-list li:last-child{
  border-bottom:0;
}
.portfolio-article .business-neighbor-list li::before{
  content:counter(business-neighbor) ".";
  float:left;
  width:1.4em;
  color:var(--article-muted);
  font-variant-numeric:tabular-nums;
}
.portfolio-article .business-neighbor-main{
  margin-left:1.4em;
  overflow-wrap:anywhere;
}
.portfolio-article .business-neighbor-link{
  color:var(--article-blue);
  font-weight:700;
  text-decoration:none;
  border-bottom:1px dotted #8fb4d2;
}
.portfolio-article .business-neighbor-score{
  margin-left:5px;
  color:var(--article-navy);
  font-weight:700;
  font-variant-numeric:tabular-nums;
}
.portfolio-article .business-neighbor-meta{
  display:block;
  color:var(--article-muted);
  font-size:9.5px;
  line-height:1.55;
}
@media screen and (max-width:540px){
  .portfolio-article .business-ledger-row>summary{
    display:block;
  }
  .portfolio-article .business-ledger-status{
    display:inline-block;
    margin:2px 0;
    white-space:normal;
  }
  .portfolio-article .business-ledger-brief{
    display:block;
  }
}
@media print{
  .portfolio-article.page{
    width:auto !important;
    max-width:none !important;
    margin:0 !important;
    padding:0 !important;
    border:0 !important;
    box-shadow:none !important;
    background:#fff !important;
  }
  .portfolio-article{
    color:#111;
    font-size:10.5pt;
    line-height:1.85;
  }
  .portfolio-article .article-cover{
    min-height:240mm;
    padding-bottom:0;
    break-after:page;
  }
  .portfolio-article .article-cover-title{
    font-size:26pt;
  }
  .portfolio-article .article-cover-subtitle{
    font-size:11.5pt;
  }
  .portfolio-article .article-cover-meta{
    padding-top:14mm;
  }
  .portfolio-article .article-facts dt{
    font-size:8.5pt;
  }
  .portfolio-article .article-facts dd{
    font-size:10pt;
  }
  .portfolio-article .article-cover-links,
  .portfolio-article .article-ref,
  .portfolio-article .article-refs,
  .portfolio-article .article-ledger-pointer,
  .portfolio-article .article-appendix{
    display:none !important;
  }
  .portfolio-article .article-front{
    margin-top:0;
    padding-top:0;
    border-top:0;
    break-after:page;
  }
  .portfolio-article .article-front-title{
    margin-bottom:5mm;
    font-size:16pt;
  }
  .portfolio-article .article-intro-block{
    margin-bottom:5mm;
  }
  .portfolio-article .article-intro-block h3{
    font-size:10.5pt;
  }
  .portfolio-article .article-toc{
    margin-top:8mm;
    padding-top:4mm;
  }
  .portfolio-article .article-toc-list a{
    padding:4px 0;
  }
  /* Chapters flow; only the cover, the front matter and unbreakable
     figures, cards and short tables decide where a page ends. */
  .portfolio-article .article-section{
    margin:0 0 10mm;
  }
  .portfolio-article .article-section h2{
    margin:0 0 5mm;
    padding-top:3mm;
    font-size:16pt;
    break-inside:avoid;
    break-after:avoid;
  }
  .portfolio-article .article-subsection{
    margin:0 0 5mm;
    break-inside:auto;
  }
  .portfolio-article #article-recommendations .article-subsection,
  .portfolio-article .article-table-short{
    break-inside:avoid;
  }
  .portfolio-article .article-subsection h3{
    margin:5mm 0 2mm;
    font-size:11.5pt;
    break-inside:avoid;
    break-after:avoid;
  }
  .portfolio-article .article-lead{
    margin-bottom:4mm;
    font-size:11pt;
    break-inside:avoid;
    break-after:avoid;
  }
  .portfolio-article .article-text{
    margin-bottom:2.5mm;
    line-height:1.8;
    orphans:3;
    widows:3;
  }
  .portfolio-article .article-table{
    font-size:8.5pt;
  }
  .portfolio-article .article-table caption{
    font-size:9.5pt;
    break-after:avoid;
  }
  .portfolio-article .article-table thead{
    display:table-header-group;
  }
  /* A table never leaves its caption, header or first rows behind. */
  .portfolio-article .article-table tr{
    break-inside:avoid;
  }
  .portfolio-article .article-table tbody{
    break-before:avoid;
  }
  .portfolio-article .article-table tbody tr:nth-child(-n+3){
    break-after:avoid;
  }
  .portfolio-article .article-figure-block{
    margin:3mm 0;
    break-inside:avoid;
  }
  .portfolio-article .article-figure-block > .portfolio-chart{
    padding:4px 10px;
  }
  .portfolio-article .article-figure-block .chart-note{
    display:none;
  }
  .portfolio-article .article-figure-caption{
    font-size:9pt;
  }
  .portfolio-article .article-source{
    font-size:8pt;
  }
  .portfolio-article a{
    color:inherit;
    text-decoration:none;
  }
  .portfolio-article .article-toc-list a{
    color:inherit;
  }
}

/* Editorial refresh: a restrained research-report layout with a warm paper page. */
:root{
  --ed-navy:#0c2133; --ed-accent:#8a5a17; --ed-gold:#d9b874;
  --ed-ink:#182430; --ed-muted:#66727e; --ed-rule:#dfe4ea; --ed-paper:#fff; --ed-soft:#f5f6f7;
  --ed-serif:"Songti SC","STSong","Noto Serif CJK SC","Source Han Serif SC",serif;
  --ed-sans:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",-apple-system,BlinkMacSystemFont,sans-serif;
}
@media screen{
  html{background:#eceff3}
  body{background:radial-gradient(1100px 520px at 50% -8%,#f7f8fa 0,#eef1f4 55%,#e4e8ed 100%)}
  .page{background:var(--ed-paper);border-color:#dfe4ea;box-shadow:0 24px 60px rgba(12,33,51,.16)}
}
.portfolio-article{font-family:var(--ed-serif);font-size:16.5px;line-height:1.95;color:#243447}
.portfolio-article .article-cover{min-height:0;padding:0;background:transparent}
.portfolio-article .article-cover-hero{margin:-36px -64px 0;padding:40px 64px 38px;background:var(--ed-navy);-webkit-print-color-adjust:exact;print-color-adjust:exact}
.portfolio-article .article-cover-kicker{margin:0;color:var(--ed-gold);font-family:var(--ed-sans);font-size:10px;font-weight:800;letter-spacing:.24em}
.portfolio-article .article-cover-kicker::before{content:"";display:block;width:38px;height:2px;margin:0 0 16px;background:var(--ed-gold)}
.portfolio-article .article-cover-head{max-width:none;padding:0}
.portfolio-article .article-cover-title{margin:20px 0 0;max-width:760px;color:#fff;font-family:var(--ed-serif);font-size:52px;font-weight:700;line-height:1.22;letter-spacing:.01em;text-wrap:balance}
.portfolio-article .article-cover-subtitle{max-width:60ch;margin:22px 0 0;padding:0;border:0;color:#c3cfdb;font-family:var(--ed-sans);font-size:15px;line-height:1.75}
.portfolio-article .article-cover-meta{padding:24px 0 2px}
.portfolio-article .article-facts{grid-template-columns:repeat(3,minmax(0,1fr));gap:0;border-top:1px solid var(--ed-rule);border-bottom:1px solid var(--ed-rule)}
.portfolio-article .article-facts>div{display:block;padding:15px 22px 15px 0;border-bottom:0;border-left:1px solid var(--ed-rule)}
.portfolio-article .article-facts>div:first-child{border-left:0;padding-left:0}
.portfolio-article .article-facts>div:last-child:nth-child(odd){grid-column:auto}
.portfolio-article .article-facts dt{font-family:var(--ed-sans);font-size:10px;font-weight:700;letter-spacing:.16em;color:var(--ed-muted);white-space:nowrap}
.portfolio-article .article-facts dd{margin:8px 0 0;color:var(--ed-ink);font-family:var(--ed-serif);font-size:25px;font-weight:600;line-height:1.25}
.portfolio-article .article-cover-links{margin:14px 0 0;color:var(--ed-muted);font-family:var(--ed-sans);font-size:11px}
.portfolio-article .article-cover-links a{color:var(--ed-accent);border-bottom-color:#d8c39a}
@media screen{.portfolio-article .article-front{margin-top:28px;padding-top:24px;border-top:1px solid var(--ed-rule)}}
.portfolio-article .article-front-title{margin:0 0 7mm;color:var(--ed-navy);font-family:var(--ed-serif);font-size:26px;font-weight:700;letter-spacing:.02em;line-height:1.35}
.portfolio-article .article-intro-block h3{margin:0 0 6px;color:var(--ed-accent);font-family:var(--ed-sans);font-size:11px;font-weight:800;letter-spacing:.16em}
.portfolio-article .article-text{color:#243447;font-family:var(--ed-serif);font-size:16.5px;line-height:1.95}
.portfolio-article sub{font-size:.68em;line-height:0;vertical-align:-.2em;font-family:var(--ed-sans)}
.portfolio-article .article-numbered{display:grid;grid-template-columns:34px minmax(0,1fr);gap:10px;align-items:baseline;margin:0 0 .55em}
.portfolio-article .article-list-no{color:var(--ed-accent);font-family:var(--ed-sans);font-size:11px;font-weight:800;letter-spacing:.08em}
.portfolio-article .article-action{display:grid;grid-template-columns:62px minmax(0,1fr);gap:8px;align-items:baseline;margin:0 0 .45em}
.portfolio-article .article-label{color:var(--ed-accent);font-family:var(--ed-sans);font-size:10.5px;font-weight:800;letter-spacing:.12em}
.portfolio-article .article-toc{margin-top:12mm;padding-top:7mm;border-top:1px solid var(--ed-rule)}
.portfolio-article .article-toc-list{display:grid;grid-template-columns:1fr 1fr;gap:0 32px}
.portfolio-article .article-toc-list li{border-bottom:1px solid #e7eaee}
.portfolio-article .article-toc-list a{padding:9px 0;gap:12px}
.portfolio-article .article-toc-no{min-width:26px;color:var(--ed-accent);font-size:10px;letter-spacing:.14em}
.portfolio-article .article-toc-title{color:#243447;font-family:var(--ed-sans);font-size:14px}
.portfolio-article .article-section{margin:0 0 16mm}
.portfolio-article .article-section h2{position:relative;margin:0 0 14mm;padding:0 0 12px;border-top:0;border-bottom:1px solid var(--ed-rule);color:var(--ed-navy);font-family:var(--ed-serif);font-size:30px;font-weight:700;line-height:1.3}
.portfolio-article .article-section h2::after{content:"";position:absolute;left:0;bottom:-1px;width:58px;height:3px;background:var(--ed-accent)}
.portfolio-article .article-section-no{display:block;margin:0 0 8px;color:var(--ed-accent);font-family:var(--ed-sans);font-size:10px;font-weight:800;letter-spacing:.2em}
.portfolio-article .article-lead{margin:0 0 8mm;padding-left:16px;border-left:3px solid var(--ed-accent);color:#1f3b57;font-family:var(--ed-serif);font-size:18px;line-height:1.9}
.portfolio-article .article-subsection{margin:0 0 9mm}
.portfolio-article .article-subsection h3{margin:8mm 0 4mm;color:var(--ed-navy);font-family:var(--ed-sans);font-size:17px;font-weight:700;line-height:1.55}
.portfolio-article .article-subsection h3::before{content:"";display:inline-block;width:5px;height:5px;margin-right:8px;vertical-align:3px;background:var(--ed-accent)}
.portfolio-article .article-subsection-no{margin-right:.6em;color:var(--ed-accent);font-family:var(--ed-sans);font-size:12px;font-weight:700}
.portfolio-article .article-figure-block{position:relative;margin:7mm 0;padding:16px 18px 12px;border:1px solid #e3e7ec;background:#fff;box-shadow:0 3px 12px rgba(16,42,67,.06);break-inside:avoid}
.portfolio-article .article-figure-block::before{content:"";position:absolute;top:0;left:0;right:0;height:3px;background:linear-gradient(90deg,var(--ed-navy),var(--ed-accent))}
.portfolio-article .article-figure-block>.portfolio-chart{border:0;background:transparent;padding:0;margin:0}
.portfolio-article .portfolio-chart figcaption{justify-content:flex-end;margin:0 0 4px}
.portfolio-article .portfolio-chart .chart-link{color:var(--ed-accent);font-family:var(--ed-sans);font-size:11px;border-bottom:1px dotted #d8c39a}
.portfolio-article .portfolio-chart .chart-note{margin:4px 0 0;padding-top:6px;border-top:1px dotted #e3e6ea;color:#6b7c8f;font-family:var(--ed-sans);font-size:11px;line-height:1.6}
.portfolio-article .article-figure-caption{margin:10px 0 0;color:#3e5366;font-family:var(--ed-sans);font-size:12px;line-height:1.7}
.portfolio-article .article-caption-no{color:var(--ed-accent)}
.portfolio-article .article-source{margin:4px 0 0;color:#7a8a9a;font-family:var(--ed-sans);font-size:10px}
.portfolio-article .article-table-block{margin:6mm 0;border:1px solid #e3e7ec;background:#fff;break-inside:auto}
.portfolio-article .article-table-wrap{overflow-x:auto}
.portfolio-article .article-table{color:var(--ed-ink);font-family:var(--ed-sans);font-size:11.5px;line-height:1.55}
.portfolio-article .article-table th{padding:8px 9px;border-top:0;border-bottom:0;background:var(--ed-navy);font-size:11px;letter-spacing:0}
.portfolio-article .article-table-compact{font-size:10.8px}
.portfolio-article .article-table-compact th{white-space:nowrap}
.portfolio-article .article-table .article-nowrap{white-space:nowrap}
.portfolio-article .article-table :is(th,td){text-wrap:balance}
.portfolio-article .article-table td{padding:7px 9px;border-bottom:1px solid #e8ebef}
.portfolio-article .article-table tbody tr:nth-child(even) td{background:#f6f7f8}
.portfolio-article .article-table tbody tr:last-child td{border-bottom:1.5px solid var(--ed-navy)}
#article-recommendations .article-subsection{margin:0 0 12px;padding:14px 18px 10px;border-left:3px solid var(--ed-accent);background:#faf8f3}
#article-recommendations .article-subsection h3{margin:0 0 8px;font-size:16px}
#article-recommendations .article-text{margin:0 0 4px;line-height:1.8}
#article-recommendations .article-refs{margin-top:8px;padding-top:6px}
.portfolio-article .article-appendix{margin-top:16mm;padding:8mm 6mm 6mm;border-top:3px solid var(--ed-navy);background:#faf9f6}
@media screen and (max-width:900px){
  .portfolio-article .article-cover-hero{margin:0;padding:30px 26px 28px}
  .portfolio-article .article-cover-title{font-size:38px}
}
@media screen and (max-width:640px){
  .portfolio-article .article-cover-hero{margin:0;padding:26px 18px 24px}
  .portfolio-article .article-cover-title{margin-top:14px;font-size:31px}
  .portfolio-article .article-cover-subtitle{margin-top:14px;font-size:14px}
  .portfolio-article .article-cover-meta{padding-top:18px}
  .portfolio-article .article-facts{grid-template-columns:1fr}
  .portfolio-article .article-facts>div{padding:12px 0;border-left:0;border-top:1px solid var(--ed-rule)}
  .portfolio-article .article-facts>div:first-child{border-top:0}
  .portfolio-article .article-cover-links{margin-top:10px}
  .portfolio-article .article-toc-list{grid-template-columns:1fr}
  .portfolio-article .article-section h2{font-size:24px}
  .portfolio-article .article-figure-block{padding:12px 10px 8px}
  .portfolio-article .article-action{grid-template-columns:1fr;gap:2px}
  /* On a phone a wide table scrolls sideways instead of stacking characters. */
  .portfolio-article .article-table{min-width:calc(var(--cols,4)*96px)}
}
@media print{
  .portfolio-article .article-cover{width:210mm;height:296mm;min-height:0;margin:0;padding:0;display:flex;flex-direction:column;background:#fff}
  .portfolio-article .article-cover-hero{margin:0;height:168mm;padding:30mm 18mm 22mm;display:flex;flex-direction:column;justify-content:flex-end}
  .portfolio-article .article-cover-kicker{font-size:8.5pt}
  .portfolio-article .article-cover-kicker::before{width:26mm;height:1.4pt;margin-bottom:5mm}
  .portfolio-article .article-cover-title{margin-top:7mm;max-width:174mm;font-size:30pt;line-height:1.24}
  .portfolio-article .article-cover-subtitle{margin-top:7mm;max-width:120mm;font-size:11pt;line-height:1.7}
  .portfolio-article .article-cover-meta{flex:1;display:flex;flex-direction:column;padding:12mm 18mm 16mm}
  .portfolio-article .article-facts>div{padding:6mm 8mm 6mm 0}
  .portfolio-article .article-facts dt{font-size:8pt}
  .portfolio-article .article-facts dd{margin-top:2.5mm;font-size:13pt}
  .portfolio-article .article-cover-links{display:block!important;margin-top:auto;padding-top:6mm;border-top:1pt solid var(--ed-rule);font-size:8pt}
  .portfolio-article .article-section h2{font-size:18pt}
  .portfolio-article .article-text{font-size:10.5pt;line-height:1.8}
  .portfolio-article .article-table{font-size:8.2pt}
  .portfolio-article .article-figure-block{padding:4mm 4mm 3mm;box-shadow:none}
  .portfolio-article .article-appendix{background:#fff}
}
"""
