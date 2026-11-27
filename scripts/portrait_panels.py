"""Deterministic descriptive lenses for the frozen three-question portrait.

The module is a pure projection of already normalised overview profiles.  It
never queries the MCP, reads files, trains models or invents a value: every
count comes from one confirmed subject and every unknown stays outside the
denominator of its own panel.

Panel contract
--------------
Each panel is a plain ``dict`` (JSON-ready) with these required keys::

    key       ASCII slug, stable ordering within one report
    section   "who" | "features" | "where"
    relation  "rank" | "composition" | "series" | "paired" | "rates" | "matrix"
    title     short business title
    summary   plain Chinese insight with actual counts and tie wording
    source    readable source field(s)
    limit     denominator / semantic caveat in plain language
    known     distinct subjects contributing to this panel
    total     confirmed subjects in the baseline
    rows      shape determined by ``relation``

Row shapes::

    rank / composition / series   {"label": str, "value": int}
    rates                         {"label": str, "value": int, "denom": int}
    paired                        {"label": str, "x": number, "y": number,
                                   "value": int, "denom": int}
    matrix                        {"label": str, "column": str, "value": int}

``series`` labels are chronological four-digit years.  ``paired`` declares its
units with ``x_label``/``y_label`` and stores the unrounded fraction
``y = value / denom`` with ``y_scale="fraction"``.  ``matrix`` declares its axes
with ``row_label``/``column_label`` and emits the full enumerated row×column
rectangle (explicit zero cells are known zeros for the double-known scope;
subjects missing either axis stay out of the matrix).  ``composition`` panels
for single-valued partitions set ``exclusive=True``; the multi-select role
lens sets ``multi=True``.  Other optional keys (``dual_known``,
``omitted_groups``, ``omitted_subjects``, ``raw_cell_count``) are explanatory
metadata for the chart planner, never a replacement for the counts above.

Each summary is a one-to-two sentence business read with actual counts and
truthful tie wording; denominator and semantic caveats stay in ``limit``.

The chart layer is intentionally not imported here.  ``portrait_charts`` maps a
panel to a JSON spec for ``static_charts.handaasChartOption`` and falls back to
a factual card when it returns ``None``.
"""
from __future__ import annotations

import ast
import json
import math
import re
from collections import Counter, defaultdict
from statistics import median
from typing import Any, Iterable, Mapping, Sequence

from portrait_vocabulary import industry_vocabulary

__all__ = ["build_portrait_panels"]

_QUALIFICATION_FLAGS = (
    ("is_high_tech", "高新技术企业"),
    ("is_specialized_and_new", "专精特新中小企业"),
    ("is_specialized_and_new_giant", "专精特新“小巨人”"),
    ("has_stock", "上市标记"),
    ("is_unicorn", "独角兽企业"),
    ("is_gazelle", "瞪羚企业"),
)

_SIZE_ORDER = ("大型企业", "中型企业", "小型企业", "微型企业")
_MEDIUM_LARGE = frozenset({"大型企业", "中型企业"})

_MISSING = frozenset(
    {
        "",
        "-",
        "—",
        "–",
        "未知",
        "未披露",
        "未取得",
        "不适用",
        "不适用(N/A)",
        "不适用（N/A）",
        "n/a",
        "na",
        "none",
        "null",
        "nan",
        "[]",
        "{}",
    }
)

_OTHER_DISTRICT = "其他区县（合计）"
_OTHER_INDUSTRY = "其他行业（合计）"
_OTHER_CITY = "其他城市（合计）"

_MIN_MATURITY_GROUP = 5
_MIN_MATURITY_GROUPS = 3
_MIN_RATE_DENOM = 5
_DOMINANT_CITY_SHARE = 0.6
_DOMINANT_CITY_MIN = 5
_DISTRICT_COVERAGE = 0.8
_MATRIX_MIN_SCOPE = 5
_MATRIX_MIN_CELLS = 3
_MATRIX_AXIS_TARGET = 0.8


# ---------------------------------------------------------------------------
# Small deterministic helpers
# ---------------------------------------------------------------------------


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _label(value: Any) -> str:
    text = _text(value)
    if text.casefold() in _MISSING:
        return ""
    return text


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = _text(value).replace(",", "")
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    return number if math.isfinite(number) else None


def _yes_no(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == 1:
            return True
        if value == 0:
            return False
        return None
    text = _text(value).casefold()
    if text in {"是", "有", "true", "yes", "y", "1"}:
        return True
    if text in {"否", "无", "false", "no", "n", "0"}:
        return False
    return None


def _pct(hit: int, known: int) -> str:
    """Format a derived share, marking a rounded value with ``约``.

    A missing denominator is never printed as ``0.0%``: the caller should not
    have a share at all, so an em dash keeps the absence explicit.
    """
    if known <= 0:
        return "—"
    exact = hit * 100.0 / known
    rounded = round(exact, 1)
    text = f"{rounded:.1f}%"
    return text if abs(exact - rounded) < 1e-9 else f"约{text}"


def _num_text(number: float) -> str:
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    text = f"{number:.1f}"
    if abs(number - float(text)) < 1e-9:
        return text
    return f"约{text}"


def _weighted_median(counts: Mapping[int, int]) -> float | None:
    """Median of a year histogram without expanding it into one row per firm."""
    total = sum(counts.values())
    if total <= 0:
        return None
    lower_position = (total - 1) // 2
    upper_position = total // 2
    found: dict[int, int] = {}
    running = 0
    for value in sorted(counts):
        running += counts[value]
        if lower_position < running and lower_position not in found:
            found[lower_position] = value
        if upper_position < running and upper_position not in found:
            found[upper_position] = value
        if len(found) == 2 or (lower_position == upper_position and found):
            break
    if lower_position == upper_position:
        return float(found[lower_position])
    return (found[lower_position] + found[upper_position]) / 2.0


def _sorted_rows(counts: Counter[str]) -> list[dict[str, Any]]:
    return [
        {"label": label, "value": value}
        for label, value in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
    ]


def _role_labels(value: Any) -> list[str]:
    """Split source role components without inventing or merging meanings.

    Profiles normally carry the already joined ``"销售型、生产型"`` text; the
    normaliser can also hand over the original list.  Both forms keep their
    source components.  No role is inferred from an industry or keyword.
    """
    if isinstance(value, Mapping):
        value = value.get("value") or value.get("name") or value.get("label")
    if isinstance(value, (list, tuple, set)):
        labels: list[str] = []
        for item in value:
            labels.extend(_role_labels(item))
        return list(dict.fromkeys(labels))
    text = _text(value)
    if not text:
        return []
    if text.startswith("[") and text.endswith("]"):
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            try:
                parsed = ast.literal_eval(text)
            except (SyntaxError, ValueError):
                parsed = None
        if isinstance(parsed, list):
            return _role_labels(parsed)
    # Chinese enumeration comma is the profile join.  Other separators cover
    # source pages that used western punctuation; whitespace is not split
    # because a role name may legitimately contain a space.
    parts = re.split(r"[、,，;；/|\\\n\r]+", text)
    return list(dict.fromkeys(label for label in (_label(part) for part in parts) if label))


def _unique_profiles(profiles: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Keep one original profile per confirmed subject, never a copy.

    A profile without a subject id cannot be tied to a confirmed roster
    subject, so it is excluded instead of inflating ``known`` or ``total``.
    """
    unique: list[Mapping[str, Any]] = []
    seen: set[str] = set()
    for item in profiles:
        if not isinstance(item, Mapping):
            continue
        subject_id = _text(item.get("subject_id"))
        if not subject_id or subject_id in seen:
            continue
        seen.add(subject_id)
        unique.append(item)
    return unique


def _panel(
    *,
    key: str,
    section: str,
    relation: str,
    title: str,
    summary: str,
    source: str,
    limit: str,
    known: int,
    total: int,
    rows: Sequence[Mapping[str, Any]],
    **extra: Any,
) -> dict[str, Any]:
    panel: dict[str, Any] = {
        "key": key,
        "section": section,
        "relation": relation,
        "title": title,
        "summary": summary,
        "source": source,
        "limit": limit,
        "known": int(known),
        "total": int(total),
        "rows": [dict(row) for row in rows],
    }
    panel.update(extra)
    return panel


def _counts_phrase(rows: Sequence[Mapping[str, Any]], *, limit: int = 4) -> str:
    shown = list(rows[:limit])
    parts = [f"「{row['label']}」{row['value']} 家" for row in shown]
    remaining = len(rows) - len(shown)
    if remaining > 0:
        parts.append(f"另有 {remaining} 类")
    return "、".join(parts)


def _top_head(rows: Sequence[Mapping[str, Any]], known: int) -> str:
    """Name the largest category and keep every tie visible."""
    top_value = int(rows[0]["value"])
    tied = [row for row in rows if int(row["value"]) == top_value]
    if len(tied) == 1:
        return (
            f"家数最多的是「{rows[0]['label']}」{top_value} 家"
            f"（占可判断 {known} 家的{_pct(top_value, known)}）"
        )
    labels = "、".join(f"「{row['label']}」" for row in tied[:3])
    extra = f"等 {len(tied)} 类" if len(tied) > 3 else ""
    return (
        f"并列最多的是{labels}{extra}，各 {top_value} 家"
        f"（各占可判断 {known} 家的{_pct(top_value, known)}）"
    )


def _top3_text(rows: Sequence[Mapping[str, Any]], known: int) -> str:
    """Share of the first three rows, with conservative boundary-tie wording."""
    if len(rows) <= 3:
        return f"全部 {len(rows)} 类合计 {known} 家，与可判断总数一致"
    head = sum(int(row["value"]) for row in rows[:3])
    text = f"家数前3类合计 {head} 家，占可判断 {known} 家的{_pct(head, known)}"
    boundary = int(rows[2]["value"])
    occurrences = [index for index, row in enumerate(rows) if int(row["value"]) == boundary]
    first = occurrences[0]
    included = 3 - first
    if len(occurrences) > included:
        text += (
            f"；第3名所在的家数档（{boundary} 家）共有 {len(occurrences)} 类并列，"
            f"前3类按标签排序只纳入其中 {included} 类，不表示其余并列类更少"
        )
    return text


def _tenure_years(profile: Mapping[str, Any]) -> float | None:
    age = _number(profile.get("age_years"))
    if age is None or age < 0:
        return None
    return age


def _founding_year(profile: Mapping[str, Any]) -> int | None:
    raw = profile.get("found_year")
    number = _number(raw)
    if number is None:
        return None
    year = int(round(number))
    if 1000 <= year <= 9999 and abs(number - year) < 1e-9:
        return year
    return None


# ---------------------------------------------------------------------------
# Who — observed industry / source roles / legal form
# ---------------------------------------------------------------------------


def _industry_panel(profiles: Sequence[Mapping[str, Any]], total: int) -> dict[str, Any] | None:
    counts: Counter[str] = Counter()
    known = 0
    for profile in profiles:
        label = _label(profile.get("industry_l2"))
        if not label:
            continue
        known += 1
        counts[label] += 1
    if not counts:
        return None
    rows = _sorted_rows(counts)
    unknown = total - known
    second = _top3_text(rows, known)
    if unknown:
        second += f"；另有 {unknown} 家行业未知"
    summary = (
        f"{total} 家中 {known} 家可判断国标二级行业，覆盖 {len(rows)} 个行业大类；"
        f"{_top_head(rows, known)}。{second}。"
    )
    return _panel(
        key="who_industry_l2_structure",
        section="who",
        relation="rank",
        title="登记行业大类结构",
        summary=summary,
        source="企业行业（国标）.industry.secondIndustry（国标二级行业）",
        limit=(
            "分母是二级行业可判断的 "
            f"{known} 家；按国标二级大类单值归类，行业门类与二级行业不混算、不相加。"
            "未取得行业的记录不归入“其他”，也不当作零。"
        ),
        known=known,
        total=total,
        rows=rows,
    )


def _role_panel(profiles: Sequence[Mapping[str, Any]], total: int) -> dict[str, Any] | None:
    counts: Counter[str] = Counter()
    known = 0
    occurrences = 0
    for profile in profiles:
        roles = _role_labels(profile.get("enterprise_classification"))
        if not roles:
            continue
        known += 1
        occurrences += len(roles)
        for role in roles:
            counts[role] += 1
    if not counts:
        return None
    rows = _sorted_rows(counts)
    second = _top_head(rows, known)
    if total > known:
        second += f"；另有 {total - known} 家没有角色记录"
    summary = (
        f"{known} 家可判断来源经营角色（多选，共 {occurrences} 家次）："
        f"{_counts_phrase(rows)}。{second}。"
    )
    return _panel(
        key="who_source_business_roles",
        section="who",
        relation="rank",
        title="来源经营角色（可多选）",
        summary=summary,
        source="企业标签.enterpriseClassification（销售型、生产型等来源经营角色，可多选）",
        limit=(
            f"角色逐值计企业，行合计 {occurrences} 家次，按值计企业时可大于可判断主体 {known} 家；"
            "只保留来源已给出的角色组件，不从行业、标签或业务关键词推断角色，"
            "也不把来源角色当作实际营收或采购角色。"
            + (
                f"另有 {total - known} 家没有可判断角色记录，按未知处理，不当作无角色。"
                if total > known
                else "全部主体均有可判断角色记录。"
            )
        ),
        known=known,
        total=total,
        rows=rows,
        multi=True,
    )


def _legal_form_panel(profiles: Sequence[Mapping[str, Any]], total: int) -> dict[str, Any] | None:
    counts: Counter[str] = Counter()
    known = 0
    for profile in profiles:
        label = _label(profile.get("legal_form"))
        if not label:
            continue
        known += 1
        counts[label] += 1
    if not counts:
        return None
    rows = _sorted_rows(counts)
    unknown = total - known
    if len(rows) == 1:
        summary = (
            f"{known} 家可判断登记法定形式，全部为「{rows[0]['label']}」（单值完整归类）"
            + (f"；另有 {unknown} 家未取得。" if unknown else "。")
        )
    else:
        second = _top_head(rows, known)
        if unknown:
            second += f"；另有 {unknown} 家未取得法定形式"
        summary = (
            f"{known} 家可判断登记法定形式（单值完整归类）：{_counts_phrase(rows)}。"
            f"{second}。"
        )
    return _panel(
        key="who_legal_form",
        section="who",
        relation="composition",
        title="登记法定形式",
        summary=summary,
        source="工商照面.enterpriseType（按登记类型归并为法定形式）",
        limit=(
            "法定形式由工商登记企业类型归并，单值不重复计数；"
            "不能反推控股结构、集团归属、实际控制人或经营角色。"
            f"分母为可判断的 {known} 家，未知不当作某一形式或零。"
        ),
        known=known,
        total=total,
        rows=rows,
        exclusive=True,
    )


# ---------------------------------------------------------------------------
# Features — cumulative establishment, size, qualifications, maturity
# ---------------------------------------------------------------------------


def _founding_series_panel(profiles: Sequence[Mapping[str, Any]], total: int) -> dict[str, Any] | None:
    years: Counter[int] = Counter()
    for profile in profiles:
        year = _founding_year(profile)
        if year is not None:
            years[year] += 1
    if not years:
        return None
    start, end = min(years), max(years)
    known = sum(years.values())
    cumulative = 0
    rows: list[dict[str, Any]] = []
    for year in range(start, end + 1):
        cumulative += years.get(year, 0)
        rows.append({"label": f"{year:04d}", "value": cumulative})

    milestone_bits: list[str] = []
    for offset in (10, 5):
        year = end - offset
        if year < start:
            continue
        reached = next(row["value"] for row in rows if int(row["label"]) == year)
        milestone_bits.append(f"{year} 年及以前 {reached} 家")
    median_year = _num_text(_weighted_median(years) or float(end))
    first = (
        f"全部 {known} 家可判断成立年份"
        if known == total
        else f"{total} 家中 {known} 家可判断成立年份"
    )
    summary = (
        f"{first}，最早 {start} 年、最晚 {end} 年；"
        + ("、".join(milestone_bits) + "。" if milestone_bits else "")
        + f"按成立年份累计，截至 {end} 年共 {known} 家已登记成立，中位年份 {median_year}。"
    )
    coverage_note = (
        f"仅覆盖 {known} 家成立年份可判断的现有客户，累计值最大为 {known}，"
        f"不等于 {total} 家全部主体；"
        if total > known
        else f"覆盖全部 {known} 家成立年份可判断的现有客户，累计值最大为 {known}；"
    )
    return _panel(
        key="features_founding_cumulative",
        section="features",
        relation="series",
        title="按成立年份累计的已成立家数",
        summary=summary,
        source="工商照面.foundTime（成立日期；取年份）",
        limit=(
            coverage_note
            + "该序列是固定名单内按成立年份累计的家数，不表示获客时间、新增客户、"
            "净增存续、员工规模或营收增长。年份之间的空档只表示本批没有已知成立记录，"
            "不能证明当年没有新设企业，也不按 0 补年。"
        ),
        known=known,
        total=total,
        rows=rows,
        value_label="累计已成立家数",
    )


def _size_panel(profiles: Sequence[Mapping[str, Any]], total: int) -> dict[str, Any] | None:
    counts: Counter[str] = Counter()
    known = 0
    for profile in profiles:
        label = _label(profile.get("size"))
        if label not in _SIZE_ORDER:
            continue
        known += 1
        counts[label] += 1
    if not counts:
        return None
    rows = [{"label": label, "value": counts[label]} for label in _SIZE_ORDER if label in counts]
    medium_large = sum(counts[label] for label in _MEDIUM_LARGE if label in counts)
    ranked = _sorted_rows(counts)
    first = f"{known} 家可判断企业规模档位：{_counts_phrase(rows)}"
    if total > known:
        first += f"；另有 {total - known} 家规模未知或不在大/中/小/微四档"
    summary = (
        f"{first}。"
        f"中大型（大型+中型）合计 {medium_large} 家，占可判断 {known} 家的"
        f"{_pct(medium_large, known)}；{_top_head(ranked, known)}。"
    )
    return _panel(
        key="features_size_structure",
        section="features",
        relation="composition",
        title="企业规模档位",
        summary=summary,
        source="企业指标.enterpriseSize（来源企业规模档位）",
        limit=(
            "只采用来源明确的大/中/小/微四档；员工人数区间、注册资本和其他任意规模标签"
            "都不折算、不并入档位。"
            f"分母为可判断的 {known} 家；未知或不在四档的记录不当作微型、小型或零。"
        ),
        known=known,
        total=total,
        rows=rows,
        exclusive=True,
    )


def _qualification_panel(profiles: Sequence[Mapping[str, Any]], total: int) -> dict[str, Any] | None:
    rows: list[dict[str, Any]] = []
    union_known = 0
    for profile in profiles:
        if any(_yes_no(profile.get(flag)) is not None for flag, _label_text in _QUALIFICATION_FLAGS):
            union_known += 1
    for flag, label in _QUALIFICATION_FLAGS:
        observed = [profile for profile in profiles if _yes_no(profile.get(flag)) is not None]
        denominator = len(observed)
        if not denominator:
            continue
        hits = sum(1 for profile in observed if _yes_no(profile.get(flag)) is True)
        rows.append({"label": label, "value": hits, "denom": denominator})
    if not rows:
        return None
    main = max(rows, key=lambda row: int(row["denom"]))
    main_unknown = total - int(main["denom"])
    if int(main["denom"]) >= _MIN_RATE_DENOM:
        main_text = (
            f"以可判断主体最多的{main['label']}为例，{main['value']}/{main['denom']}"
            f"（{_pct(int(main['value']), int(main['denom']))}）为来源明确命中"
        )
        if main_unknown:
            main_text += f"，另有 {main_unknown} 家未取得该标记"
    else:
        main_text = (
            f"可判断主体最多的{main['label']}也只有 {main['denom']} 家，"
            f"{main['value']}/{main['denom']} 仅作计数"
        )
    others = [row for row in rows if row is not main]
    other_text = ""
    if others:
        other_denoms = [int(row["denom"]) for row in others]
        low, high = min(other_denoms), max(other_denoms)
        span = f"{low} 家" if low == high else f"{low}–{high} 家"
        other_text = (
            f"其余 {len(others)} 项的可判断主体为 {span}，"
            "逐项计数见明细。"
        )
    summary = (
        f"{union_known} 家至少可判断一项资质标记；{main_text}。"
        f"{other_text}"
    )
    return _panel(
        key="features_qualification_rates",
        section="features",
        relation="rates",
        title="来源资质标记命中率",
        summary=summary,
        source=(
            "企业标签.isHighTechEnterprise / isSpecializedAndNew / "
            "isSpecializedAndNewGiant / hasStock / isUnicornEnterprise / "
            "isGazelleEnterprise（逐项独立可判断）"
        ),
        limit=(
            "每一行的 denom（K）是该标记自己的可判断主体数，不是面板 known，"
            "也不是全部确认主体；面板 known 只是至少可判断一项的并集。"
            "来源明确的“否”计入分母但不计命中；未披露/未取得既不等于“否”，"
            "也不当作 0。各标记比例只在各自可判断主体内解释，不按高低排序。"
        ),
        known=union_known,
        total=total,
        rows=rows,
    )


def _maturity_panel(profiles: Sequence[Mapping[str, Any]], total: int) -> dict[str, Any] | None:
    groups: dict[str, list[tuple[float, str]]] = defaultdict(list)
    dual_known = 0
    no_industry = 0
    for profile in profiles:
        age = _tenure_years(profile)
        size = _label(profile.get("size"))
        if age is None or size not in _SIZE_ORDER:
            continue
        dual_known += 1
        industry = _label(profile.get("industry_l2"))
        if not industry:
            no_industry += 1
            continue
        groups[industry].append((age, size))

    eligible: list[dict[str, Any]] = []
    omitted_groups = 0
    omitted_subjects = 0
    for industry, observations in groups.items():
        if len(observations) < _MIN_MATURITY_GROUP:
            if observations:
                omitted_groups += 1
                omitted_subjects += len(observations)
            continue
        ages = [age for age, _size in observations]
        medium_large = sum(1 for _age, size in observations if size in _MEDIUM_LARGE)
        denominator = len(observations)
        eligible.append(
            {
                "label": industry,
                "x": float(median(ages)),
                "y": medium_large / denominator,
                "value": medium_large,
                "denom": denominator,
            }
        )
    if len(eligible) < _MIN_MATURITY_GROUPS:
        return None
    rows = sorted(eligible, key=lambda row: (row["x"], row["label"]))
    covered = sum(int(row["denom"]) for row in rows)
    details = "、".join(
        f"「{row['label']}」中位 {_num_text(float(row['x']))} 年、"
        f"大中型 {row['value']}/{row['denom']} 家"
        for row in sorted(rows, key=lambda row: (-row["denom"], row["label"]))[:2]
    )
    omitted_note = ""
    if omitted_groups:
        omitted_note += (
            f"；另有 {omitted_groups} 个行业共 {omitted_subjects} 家因单组双记录不足 "
            f"{_MIN_MATURITY_GROUP} 家未入图"
        )
    if no_industry:
        omitted_note += f"；行业未知 {no_industry} 家未入图"
    summary = (
        f"{dual_known} 家同时可判断成立年限与规模档位；{len(rows)} 个行业大类"
        f"各有至少 {_MIN_MATURITY_GROUP} 家双记录，覆盖 {covered} 家"
        f"{omitted_note}。"
        f"例如{details}。"
    )
    return _panel(
        key="features_industry_maturity",
        section="features",
        relation="paired",
        title="行业成立年限与中大型占比",
        summary=summary,
        source=(
            "企业行业（国标）.industry.secondIndustry × 工商照面.foundTime × "
            "企业指标.enterpriseSize（同一主体同时已知）"
        ),
        limit=(
            "每个点代表一个国标二级行业中，同时有成立年限与规模记录的客户："
            "横轴为成立年限中位数（年），纵轴为其中大中型企业家数 / 同行业双记录企业数。"
            f"单组不足 {_MIN_MATURITY_GROUP} 家不入图；未取得成立年限、规模未知"
            "或规模不在大/中/小/微四档的记录不进入分母，也不按 0 补点。"
            f"入图 {covered} 家，未入图 {dual_known - covered} 家；只描述本批客户，"
            "不表示相关、因果或行业整体水平。"
        ),
        known=covered,
        total=total,
        rows=rows,
        x_label="成立年限中位数（年）",
        y_label="中大型企业家数占比",
        y_scale="fraction",
        dual_known=dual_known,
        omitted_groups=omitted_groups,
        omitted_subjects=omitted_subjects,
    )


# ---------------------------------------------------------------------------
# Where — observed city concentration and a scoped same-subject cross
# ---------------------------------------------------------------------------


def _city_panel(profiles: Sequence[Mapping[str, Any]], total: int) -> dict[str, Any] | None:
    counts: Counter[str] = Counter()
    known = 0
    for profile in profiles:
        label = _label(profile.get("city"))
        if not label:
            continue
        known += 1
        counts[label] += 1
    if not counts:
        return None
    rows = _sorted_rows(counts)
    second_parts = [_top3_text(rows, known)]
    if len(rows) > 1:
        top_value = int(rows[0]["value"])
        rest = known - top_value
        singletons = sum(1 for row in rows[1:] if int(row["value"]) == 1)
        tail = f"其余 {len(rows) - 1} 个城市合计 {rest} 家"
        if singletons:
            tail += f"，其中 {singletons} 个城市各仅 1 家"
        second_parts.append(tail)
    if total > known:
        second_parts.append(f"另有 {total - known} 家城市未知")
    summary = (
        f"{total} 家中 {known} 家可判断注册城市，分布于 {len(rows)} 个城市；"
        f"{_top_head(rows, known)}。" + "；".join(second_parts) + "。"
    )
    return _panel(
        key="where_city_structure",
        section="where",
        relation="rank",
        title="注册城市结构",
        summary=summary,
        source="工商照面.addressValue.city（注册城市）",
        limit=(
            "注册城市是工商登记地址，不是办公地、工厂、销售市场或客户所在地；"
            f"分母为可判断的 {known} 家。城市未知不补造，也不当作不在某地或零。"
            "名单只覆盖本批已确认客户，不代表全市场。"
        ),
        known=known,
        total=total,
        rows=rows,
    )


def _axis_selection(
    counts: Counter[str],
    *,
    target: float = _MATRIX_AXIS_TARGET,
    min_items: int = 3,
    max_items: int = 8,
) -> tuple[list[str], int, int]:
    ordered = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
    total = sum(counts.values())
    selected: list[str] = []
    covered = 0
    for label, value in ordered:
        if len(selected) >= max_items:
            break
        selected.append(label)
        covered += value
        if len(selected) >= min_items and covered >= total * target:
            break
    return selected, total - covered, len(ordered)


def _matrix_rows(
    cells: Counter[tuple[str, str]],
    row_labels: Sequence[str],
    column_labels: Sequence[str],
) -> list[dict[str, Any]]:
    """Emit the full enumerated rectangle, including known zero cells.

    ``cells`` only contains observed pairs.  Once both axes are enumerated from
    subjects whose two values are known, an absent pair is an actual zero in
    that scope, not an unknown observation.
    """
    return [
        {
            "label": row_label,
            "column": column,
            "value": int(cells.get((row_label, column), 0)),
        }
        for row_label in row_labels
        for column in column_labels
    ]


def _city_industry_fallback(
    profiles: Sequence[Mapping[str, Any]], total: int
) -> dict[str, Any] | None:
    city_counts: Counter[str] = Counter()
    pairs: list[tuple[str, str]] = []
    for profile in profiles:
        city = _label(profile.get("city"))
        industry = _label(profile.get("industry_l2"))
        if city:
            city_counts[city] += 1
        if city and industry:
            pairs.append((city, industry))
    if len(pairs) < _MATRIX_MIN_SCOPE:
        return None
    districts, _rest, _n = _axis_selection(Counter(city for city, _ in pairs), max_items=6)
    industries, _irest, _ni = _axis_selection(Counter(industry for _, industry in pairs), max_items=7)
    if len(districts) < 2 or len(industries) < 2:
        return None
    district_set, industry_set = set(districts), set(industries)
    cells: Counter[tuple[str, str]] = Counter()
    for city, industry in pairs:
        cells[(city if city in district_set else _OTHER_CITY,
               industry if industry in industry_set else _OTHER_INDUSTRY)] += 1
    row_labels = districts + ([_OTHER_CITY] if any(city not in district_set for city, _ in pairs) else [])
    column_labels = industries + (
        [_OTHER_INDUSTRY] if any(industry not in industry_set for _, industry in pairs) else []
    )
    positive_cells = sum(1 for value in cells.values() if value > 0)
    if positive_cells < _MATRIX_MIN_CELLS:
        return None
    rows = _matrix_rows(cells, row_labels, column_labels)
    known = len(pairs)
    raw_cells: Counter[tuple[str, str]] = Counter(pairs)
    top_value = max(raw_cells.values())
    tied = [pair for pair, value in raw_cells.items() if value == top_value]
    if len(tied) == 1:
        top_text = f"「{tied[0][0]} × {tied[0][1]}」{top_value} 家"
    else:
        shown = "、".join(f"「{a} × {b}」" for a, b in tied[:3])
        top_text = f"{shown}等 {len(tied)} 个组合并列最多，各 {top_value} 家"
    summary = (
        f"{known} 家城市与行业均可判断，按注册城市×国标二级行业形成 "
        f"{len(raw_cells)} 个实际组合；未合并前最多的是{top_text}。"
        f"矩阵展示 {len(row_labels)} 个城市 × {len(column_labels)} 个行业列"
        + (
            "；“其他城市（合计）”或“其他行业（合计）”承接未单列的类别。"
            if _OTHER_CITY in row_labels or _OTHER_INDUSTRY in column_labels
            else "。"
        )
    )
    return _panel(
        key="where_city_industry_cross",
        section="where",
        relation="matrix",
        title="注册城市×行业大类组合",
        summary=summary,
        source=(
            "工商照面.addressValue.city × 企业行业（国标）.industry.secondIndustry"
            "（同一主体）"
        ),
        limit=(
            f"仅 {known} 家城市与行业同时可判断的客户进入交叉"
            + (
                f"；其余 {total - known} 家因城市或行业缺失未进入矩阵，"
                "缺失不等于不在某地或不属于某行业。"
                if total > known
                else "；全部已确认主体均进入交叉。"
            )
            + "「其他城市（合计）」「其他行业（合计）」是可读性合并项；"
            "在城市与行业都已知的范围内，矩阵行列已枚举，未出现的格子计数为 0"
            "（已知零），不是未知，也不能把缺失主体当作 0。"
            "注册地不等于办公/经营/销售地，矩阵不外推全市场。"
        ),
        known=known,
        total=total,
        rows=rows,
        row_label="注册城市",
        column_label="国标二级行业",
        x_label="国标二级行业",
        y_label="注册城市",
        raw_cell_count=len(raw_cells),
    )


def _district_industry_panel(
    profiles: Sequence[Mapping[str, Any]], total: int
) -> dict[str, Any] | None:
    city_counts: Counter[str] = Counter()
    for profile in profiles:
        city = _label(profile.get("city"))
        if city:
            city_counts[city] += 1
    if not city_counts:
        return None
    city_known = sum(city_counts.values())
    city, city_n = sorted(city_counts.items(), key=lambda pair: (-pair[1], pair[0]))[0]
    dominant = (
        city_n >= _DOMINANT_CITY_MIN
        and city_n / city_known >= _DOMINANT_CITY_SHARE
    )
    if not dominant:
        return _city_industry_fallback(profiles, total)

    city_profiles = [
        profile for profile in profiles if _label(profile.get("city")) == city
    ]
    district_known = sum(1 for profile in city_profiles if _label(profile.get("district")))
    if district_known / city_n < _DISTRICT_COVERAGE:
        return _city_industry_fallback(profiles, total)

    pairs: list[tuple[str, str]] = []
    missing_district = 0
    missing_industry = 0
    for profile in city_profiles:
        district = _label(profile.get("district"))
        industry = _label(profile.get("industry_l2"))
        if not district:
            missing_district += 1
            continue
        if not industry:
            missing_industry += 1
            continue
        pairs.append((district, industry))
    if len(pairs) < _MATRIX_MIN_SCOPE:
        return _city_industry_fallback(profiles, total)

    districts, _drest, _dn = _axis_selection(Counter(district for district, _ in pairs))
    industries, _irest, _in = _axis_selection(
        Counter(industry for _, industry in pairs), max_items=7
    )
    if len(districts) < 2 or len(industries) < 2:
        return _city_industry_fallback(profiles, total)
    district_set, industry_set = set(districts), set(industries)
    cells: Counter[tuple[str, str]] = Counter()
    for district, industry in pairs:
        cells[(district if district in district_set else _OTHER_DISTRICT,
               industry if industry in industry_set else _OTHER_INDUSTRY)] += 1
    row_labels = districts + (
        [_OTHER_DISTRICT] if any(district not in district_set for district, _ in pairs) else []
    )
    column_labels = industries + (
        [_OTHER_INDUSTRY] if any(industry not in industry_set for _, industry in pairs) else []
    )
    positive_cells = sum(1 for value in cells.values() if value > 0)
    if positive_cells < _MATRIX_MIN_CELLS:
        return _city_industry_fallback(profiles, total)
    rows = _matrix_rows(cells, row_labels, column_labels)

    known = len(pairs)
    raw_cells: Counter[tuple[str, str]] = Counter(pairs)
    top_value = max(raw_cells.values())
    tied = [pair for pair, value in raw_cells.items() if value == top_value]
    if len(tied) == 1:
        top_text = f"「{tied[0][0]} × {tied[0][1]}」{top_value} 家"
    else:
        shown = "、".join(f"「{a} × {b}」" for a, b in tied[:3])
        top_text = f"{shown}等 {len(tied)} 个组合并列最多，各 {top_value} 家"
    other_cities = len(city_counts) - 1
    other_city_n = city_known - city_n
    tail_parts = [f"矩阵展示 {len(row_labels)} 个区县 × {len(column_labels)} 个行业列"]
    if other_cities:
        tail_parts.append(f"其他 {other_cities} 个城市 {other_city_n} 家未纳入")
    if _OTHER_DISTRICT in row_labels or _OTHER_INDUSTRY in column_labels:
        tail_parts.append("市内未列出的区县或行业并入“其他”合计")
    summary = (
        f"「{city}」注册 {city_n} 家，占可判断城市 {city_known} 家的 "
        f"{_pct(city_n, city_known)}；市内区县与行业均可判断 {known} 家，"
        f"形成 {len(raw_cells)} 个实际组合，最多为{top_text}。"
        + "；".join(tail_parts)
        + "。"
    )
    missing_bits = []
    if missing_district:
        missing_bits.append(f"区县缺失 {missing_district} 家")
    if missing_industry:
        missing_bits.append(f"行业缺失 {missing_industry} 家")
    missing_text = (
        "、".join(missing_bits) + "未进入矩阵"
        if missing_bits
        else "本次市内区县与行业记录完整"
    )
    other_limit = f"；其他城市 {other_city_n} 家也不在矩阵内" if other_city_n else ""
    return _panel(
        key="where_district_industry_cross",
        section="where",
        relation="matrix",
        title=f"{city}注册区县×行业大类组合",
        summary=summary,
        source=(
            "工商照面.addressValue.district × "
            "企业行业（国标）.industry.secondIndustry（同一城市同一主体）"
        ),
        limit=(
            f"仅覆盖「{city}」注册且区县与行业同时可判断的 {known} 家；"
            f"市内区县可判断 {district_known} 家，{missing_text}{other_limit}。"
            "「其他区县（合计）」「其他行业（合计）」是为可读性保留的合并项；"
            "在区县与行业都已知的范围内，矩阵行列已枚举，未出现的格子计数为 0"
            "（已知零），不是未知，也不能把缺失主体当作 0。"
            "矩阵不外推其他城市或全市场，注册地也不等于办公/经营/销售地。"
        ),
        known=known,
        total=total,
        rows=rows,
        row_label="注册区县",
        column_label="国标二级行业",
        x_label="国标二级行业",
        y_label="注册区县",
        raw_cell_count=len(raw_cells),
        city=city,
    )


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------


def build_portrait_panels(
    profiles: Iterable[Mapping[str, Any]],
    *,
    total: int | None = None,
) -> list[dict[str, Any]]:
    """Return the deterministic overview lenses for one confirmed roster.

    ``profiles`` are the normalised unique overview profiles (for example
    ``ctx.profile_by_id.values()``).  ``total`` is the confirmed roster count;
    it defaults to the number of profiles and is never replaced by the sum of a
    multi-label panel.
    """
    unique = _unique_profiles(profiles)
    confirmed = len(unique) if total is None else max(0, int(total))
    if confirmed < len(unique):
        confirmed = len(unique)
    if not unique:
        return []

    builders = (
        _industry_panel,
        _role_panel,
        _legal_form_panel,
        _founding_series_panel,
        _size_panel,
        _qualification_panel,
        _maturity_panel,
        _city_panel,
        _district_industry_panel,
    )
    panels: list[dict[str, Any]] = []
    for builder in builders:
        panel = builder(unique, confirmed)
        if panel:
            panels.append(panel)
    vocabulary = industry_vocabulary(unique)
    if isinstance(vocabulary, Mapping):
        panels.append(dict(vocabulary))
    return panels
