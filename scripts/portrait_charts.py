#!/usr/bin/env python3
"""Data-driven chart planning for the three-question customer portrait.

``plan_chart(panel)`` is a pure function: it reads one frozen
``core_analysis.portrait_panels`` item and returns either a JSON-safe chart
specification accepted by :func:`static_charts.handaasChartOption`, or ``None``
when the evidence is not strong enough for an honest chart.  It never reads the
network, the clock, the filesystem or mutable report state, and it never
mutates the panel it is given.

The planner enforces the descriptive semantics that a renderer must not have to
re-invent:

* ``rank`` keeps independent, multi-label counts as sorted horizontal bars.
  Long tails are truncated with an explicit Top-N note; zero-only categories
  are not drawn as zero bars.
* ``composition`` becomes a donut only for a short (2–5) partition explicitly
  declared ``exclusive: true``, complete against the known denominator K.
  A sum that merely equals K is never enough: overlaps and missing rows can
  coexist with it.  Overlapping/multi-label counts, undeclared partitions,
  incomplete sums, invalid rows, missing K, tiny samples, near-equal slices,
  long tails and dominant slices fall back to a count bar (or no chart).
* ``rates`` becomes labelled horizontal dots on a common 0–100 axis.  Each
  indicator keeps its own denominator K; indicators with K below the small
  sample floor stay in the narrative as counts instead of being plotted as a
  noisy percentage.
* ``series`` becomes a line only for a contiguous, ordered, non-decreasing
  cumulative year series with at least three observed years.  No smoothing,
  no extrapolation and no bridging across a missing calendar year; a founding
  year is not an acquisition date.
* ``paired`` becomes a scatter only for real jointly-known group observations
  with declared x/y labels and an explicit ``y_scale`` (``fraction`` or
  ``percent``).  Raw values are plotted; percentages are formatted only for
  display, and the raw y is checked against H/K with ``math.isclose``.
  Identifiers, unknowns, non-numeric values, tiny denominators and
  inconsistent numerator/denominator pairs are excluded.
* ``matrix`` becomes a labelled heatmap only for a real >=2×2 cross-tab.  Only
  observed cells are emitted; an explicit zero is kept, while an absent
  combination is blank, never a fabricated zero.

Additional optional panel keys are honoured when present: ``top_n`` for rank
and rate row caps, ``exclusive`` for composition semantics, ``min_denom`` to
raise (never lower) the small-sample floors, ``x_label``/``y_label`` and
``y_scale`` for paired axes, and ``max_rows``/``max_columns`` for a matrix cap.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping as MappingABC
from typing import Any, Dict, List, Mapping, Optional, Tuple

__all__ = ["plan_chart"]


_RELATIONS = ("rank", "composition", "series", "paired", "rates", "matrix")

# A 300px static frame stays legible at these caps.  The cap is a chart budget,
# not a claim that the tail does not exist: every truncation is disclosed.
_MAX_RANK_ROWS = 10
_MAX_RATE_ROWS = 12
_MAX_MATRIX_ROWS = 12
_MAX_MATRIX_COLUMNS = 10

_MIN_RATE_DENOM = 5
_MIN_PAIR_DENOM = 5
_MIN_PAIR_POINTS = 3

_UNKNOWN_LABELS = {
    "未知",
    "未披露",
    "未查询",
    "无法判断",
    "不详",
    "不适用",
    "无数据",
    "暂无",
    "n/a",
    "na",
    "unknown",
    "null",
    "none",
    "-",
    "—",
}

_YEAR_RE = re.compile(r"^(\d{4})$")
_HEX_ID_RE = re.compile(r"^[0-9a-f]{16,}$")
_NUMERIC_ID_RE = re.compile(r"^\d{6,}$")
_ID_TOKEN_RE = re.compile(r"(^|[_\-\s:])(id|uuid|guid|objectid|rowid)([_\-\s:]|$)")
_ID_PREFIX_RE = re.compile(
    r"^(?:(?:subj|subject|row|ent|entity|object)[_\-:][0-9a-z]{2,}|(?:subj|subject|row|ent|entity|object)\d+)$"
)


# --------------------------------------------------------------------------- #
# Small, defensive readers
# --------------------------------------------------------------------------- #

def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _count(value: Any) -> Optional[int]:
    """Return a non-negative count-like integer, or ``None`` for booleans,
    strings, NaN/inf and non-integral floats.  Strings are deliberately not
    coerced: a numeric-looking string is not evidence of a count."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return None


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return value
    return None


def _is_unknown_label(label: str) -> bool:
    text = label.strip().lower()
    if not text:
        return True
    if text in _UNKNOWN_LABELS:
        return True
    return text.startswith("未知") or "未披露" in text or "未查询" in text


def _is_identifier_like(label: str) -> bool:
    """Reject object ids, row ids and pure numeric codes used as group labels.
    Short years (4 digits) and ordinary Chinese business labels stay eligible."""
    text = label.strip().lower()
    if _HEX_ID_RE.match(text) or _NUMERIC_ID_RE.match(text):
        return True
    if _ID_PREFIX_RE.match(text):
        return True
    return bool(_ID_TOKEN_RE.search(text))


def _title(panel: Mapping[str, Any]) -> str:
    return _text(panel.get("title"))


def _note(parts: List[str]) -> str:
    cleaned = [part.strip().rstrip("。").rstrip("；") for part in parts if part and part.strip()]
    return ("；".join(cleaned) + "。") if cleaned else ""


def _bounded_int(panel: Mapping[str, Any], key: str, default: int, low: int, high: int) -> int:
    value = _count(panel.get(key))
    if value is None or value < low or value > high:
        return default
    return value


def _raised_floor(panel: Mapping[str, Any], default: int) -> int:
    value = _count(panel.get("min_denom"))
    if value is None or value < default:
        return default
    return value


def _exclusive_flag(panel: Mapping[str, Any]) -> Optional[bool]:
    """Return the panel's explicit composition semantics.

    ``True`` means the categories are mutually exclusive; ``False`` means a
    subject may contribute to more than one category.  ``None`` means the fact
    builder did not declare a partition, so a pie can never be inferred from
    counts that happen to sum to K.
    """
    value = panel.get("exclusive")
    if isinstance(value, bool):
        return value
    # The fact builder uses ``multi=True`` for a multi-select rank lens.  It is
    # an explicit declaration, not an inference from displayed values.
    if panel.get("multi") is True:
        return False
    return None


def _bar_spec(
    panel: Mapping[str, Any],
    items: List[Tuple[str, int]],
    note: str,
    *,
    value_label: str,
    category_label: str = "",
    multi_label: bool = False,
) -> Dict[str, Any]:
    return {
        "type": "bar",
        "title": _title(panel),
        "names": [label for label, _ in items],
        "values": [value for _, value in items],
        "orient": "h",
        "inverse": True,
        "zero_start": True,
        "value_label": value_label,
        "value_unit": "家",
        "category_label": category_label,
        "multi_label": multi_label,
        "safe_tooltip": True,
        "note": note,
    }


# --------------------------------------------------------------------------- #
# Rank: independent counts, sorted, horizontal zero-based bars
# --------------------------------------------------------------------------- #

def _plan_rank(panel: Mapping[str, Any], rows: List[Any]) -> Optional[Dict[str, Any]]:
    seen = set()
    items: List[Tuple[str, int]] = []
    invalid = unknown = zeros = duplicates = 0

    for row in rows:
        if not isinstance(row, MappingABC):
            invalid += 1
            continue
        label = _text(row.get("label"))
        value = _count(row.get("value"))
        if not label:
            invalid += 1
            continue
        if _is_unknown_label(label):
            unknown += 1
            continue
        if value is None or value < 0:
            invalid += 1
            continue
        if label in seen:
            duplicates += 1
            continue
        seen.add(label)
        if value == 0:
            zeros += 1
            continue
        items.append((label, value))

    if len(items) < 2:
        return None

    items.sort(key=lambda pair: (-pair[1], pair[0]))
    top_n = _bounded_int(panel, "top_n", _MAX_RANK_ROWS, 2, 40)
    shown = items[:top_n]
    multi = _exclusive_flag(panel) is False

    notes: List[str] = []
    if len(items) > top_n:
        notes.append(
            f"仅展示前 {top_n} 类（共 {len(items)} 类）；其余 {len(items) - top_n} 类见明细。"
        )
    if multi:
        notes.append("多标签口径：同一客户可计入多个类别，各类别相互独立，不可相加为整体。")
    if unknown:
        notes.append(f"另有 {unknown} 类未知或未披露记录未入图。")
    if invalid:
        notes.append(f"另有 {invalid} 类缺失或无法比较的记录未入图。")
    if duplicates:
        notes.append(f"另有 {duplicates} 条重复类别未入图。")
    if zeros:
        notes.append(f"另有 {zeros} 类为 0，未画零柱。")

    title = _title(panel)
    if len(items) > top_n:
        title = f"{title}（前 {top_n} 类）" if title else f"前 {top_n} 类"

    spec = _bar_spec(
        panel,
        shown,
        _note(notes),
        value_label=_text(panel.get("value_label")) or "企业数（家）",
        category_label=_text(panel.get("category_label")),
        multi_label=multi,
    )
    spec["title"] = title
    return spec


# --------------------------------------------------------------------------- #
# Composition: only a short, complete, exclusive partition may become a donut
# --------------------------------------------------------------------------- #

def _plan_composition(panel: Mapping[str, Any], rows: List[Any]) -> Optional[Dict[str, Any]]:
    seen = set()
    items: List[Tuple[str, int]] = []
    unknown = invalid = zeros = 0
    duplicate = False

    for row in rows:
        if not isinstance(row, MappingABC):
            invalid += 1
            continue
        label = _text(row.get("label"))
        value = _count(row.get("value"))
        if not label:
            invalid += 1
            continue
        if _is_unknown_label(label):
            unknown += 1
            continue
        if value is None or value < 0:
            invalid += 1
            continue
        if label in seen:
            duplicate = True
            continue
        seen.add(label)
        if value == 0:
            zeros += 1
            continue
        items.append((label, value))

    if duplicate:
        return None
    if len(items) < 2:
        return None

    items.sort(key=lambda pair: (-pair[1], pair[0]))
    total_values = sum(value for _, value in items)
    # K is the distinct known-subject denominator.  N (confirmed roster) is a
    # different quantity and must never be borrowed to certify a partition.
    denom = _count(panel.get("known"))
    if denom is not None and denom <= 0:
        denom = None

    exclusive = _exclusive_flag(panel)
    complete = denom is not None and total_values == denom and invalid == 0

    shares = [(value / float(total_values)) for _, value in items] if total_values else []
    min_share = min(shares) if shares else 0.0
    max_share = max(shares) if shares else 0.0
    tiny = total_values < 5 or (denom is not None and denom < 5) or min_share < 0.03
    near_equal = (max_share - min_share) <= 0.10
    dominant = max_share >= 0.90
    too_many = len(items) > 5

    notes: List[str] = []
    if invalid:
        notes.append(f"存在 {invalid} 类缺失或无效记录，不能确认占比完整，改按家数比较。")
    if exclusive is None:
        notes.append("未声明互斥口径，不能把计数切片为占比，改按家数比较。")
    elif exclusive is False:
        notes.append("类别存在重叠或多标签，不按互斥占比切片。")
    if denom is None:
        notes.append("缺少可判断总数（K），无法确认占比是否完整，改按家数比较。")
    elif total_values < denom:
        notes.append(
            f"已列类别合计 {total_values} 家，少于可判断 {denom} 家，占比不完整，改按家数比较。"
        )
    elif total_values > denom:
        notes.append(
            f"类别合计 {total_values} 家，多于可判断 {denom} 家，存在重叠，不按占比切片。"
        )
    if too_many:
        notes.append(f"类别数 {len(items)} 超过 5，圆环图难读，改按家数比较。")
    if tiny:
        notes.append("样本量或最小类别过小，占比不稳定，改按家数比较。")
    if near_equal:
        notes.append("类别规模接近，饼图难以区分差异，改按家数比较。")
    if dominant:
        notes.append("单一类别占比过高，饼图其余切片难读，改按家数比较。")
    if unknown:
        notes.append(f"另有 {unknown} 类未知或未披露记录未入图。")
    if zeros:
        notes.append(f"另有 {zeros} 类为 0，未切片。")
    note = _note(notes)

    can_pie = (
        exclusive is True
        and complete
        and 2 <= len(items) <= 5
        and not tiny
        and not near_equal
        and not dominant
    )
    if can_pie:
        pie_notes = [f"占可判断 {denom} 家客户的 {total_values} 家；类别互斥且合计完整。"]
        if unknown:
            pie_notes.append(f"另有 {unknown} 类未知或未披露记录未入图。")
        if invalid:
            pie_notes.append(f"另有 {invalid} 类缺失或无效记录未入图。")
        if zeros:
            pie_notes.append(f"另有 {zeros} 类为 0，未切片。")
        return {
            "type": "pie",
            "title": _title(panel),
            "data": [{"name": label, "value": value} for label, value in items],
            "donut": True,
            "value_unit": "家",
            "safe_tooltip": True,
            "note": _note(pie_notes),
        }

    # A bar fallback still needs a reason when the basic gate failed before the
    # explicit branches above (e.g. exclusive stated true but sum incomplete).
    if not notes:
        if denom is None:
            notes.append("缺少可判断总数（K），改按家数比较。")
        elif total_values != denom:
            notes.append("类别合计与可判断总数不一致，改按家数比较。")
        else:
            notes.append("不满足互斥且完整的占比条件，改按家数比较。")
        note = _note(notes)

    return _bar_spec(
        panel,
        items,
        note,
        value_label=_text(panel.get("value_label")) or "企业数（家）",
        category_label=_text(panel.get("category_label")),
        multi_label=exclusive is False,
    )


# --------------------------------------------------------------------------- #
# Rates: independent H/K pairs as labelled dots on a shared 0–100 axis
# --------------------------------------------------------------------------- #

def _plan_rates(panel: Mapping[str, Any], rows: List[Any]) -> Optional[Dict[str, Any]]:
    seen = set()
    items: List[Tuple[str, int, int]] = []
    small: List[Tuple[str, int, int]] = []
    invalid = unknown = duplicates = 0

    for row in rows:
        if not isinstance(row, MappingABC):
            invalid += 1
            continue
        label = _text(row.get("label"))
        h = _count(row.get("value"))
        k = _count(row.get("denom"))
        if not label:
            invalid += 1
            continue
        if _is_unknown_label(label):
            unknown += 1
            continue
        if h is None or k is None or k <= 0 or h < 0 or h > k:
            invalid += 1
            continue
        if label in seen:
            duplicates += 1
            continue
        seen.add(label)
        if k < _raised_floor(panel, _MIN_RATE_DENOM):
            small.append((label, h, k))
            continue
        items.append((label, h, k))

    if len(items) < 2:
        return None

    top_n = _bounded_int(panel, "top_n", _MAX_RATE_ROWS, 2, 40)
    omitted = 0
    if len(items) > top_n:
        omitted = len(items) - top_n
        items = items[:top_n]

    values = [round(h * 100.0 / k, 1) for _, h, k in items]
    counts = [{"h": h, "k": k} for _, h, k in items]

    notes: List[str] = []
    if small:
        labels = "、".join(label for label, _, _ in small[:3])
        suffix = "等" if len(small) > 3 else ""
        notes.append(
            f"K<{_raised_floor(panel, _MIN_RATE_DENOM)} 的 {len(small)} 个指标"
            f"（{labels}{suffix}）只保留 H/K 计数，不画占比点。"
        )
    if omitted:
        notes.append(f"仅展示前 {top_n} 个指标，另有 {omitted} 个指标见明细。")
    if unknown:
        notes.append(f"另有 {unknown} 个未知或未披露指标未入图。")
    if invalid:
        notes.append(f"另有 {invalid} 个指标缺少数值或分母、或 H>K，未入图。")
    if duplicates:
        notes.append(f"另有 {duplicates} 条重复指标未入图。")

    notes.insert(0, "各指标单独计算可判断企业数（K），点旁标注 H/K 与占比；共同使用 0–100% 轴。")
    if not any(h > 0 for _, h, _ in items):
        notes.append("各指标命中数均为 0，点为 0%；H/K 仍按各指标自己的分母标注。")
    x_label = _text(panel.get("x_label")) or "占可判断企业比例（%）"
    if "%" not in x_label:
        x_label = f"{x_label}（%）"

    return {
        "type": "dot",
        "title": _title(panel),
        "names": [label for label, _, _ in items],
        "values": values,
        "counts": counts,
        "zero_start": True,
        "x_domain": [0, 100],
        "x_label": x_label,
        "y_label": _text(panel.get("category_label")),
        "value_unit": "%",
        "safe_tooltip": True,
        "note": _note(notes),
    }


# --------------------------------------------------------------------------- #
# Series: contiguous ordered cumulative years only
# --------------------------------------------------------------------------- #

def _year(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        year = value
    elif isinstance(value, str):
        match = _YEAR_RE.match(value.strip())
        if not match:
            return None
        year = int(match.group(1))
    else:
        return None
    return year if 1900 <= year <= 2100 else None


def _plan_series(panel: Mapping[str, Any], rows: List[Any]) -> Optional[Dict[str, Any]]:
    by_year: Dict[int, int] = {}
    invalid = unknown = duplicates = 0

    for row in rows:
        if not isinstance(row, MappingABC):
            invalid += 1
            continue
        label = row.get("label")
        if isinstance(label, str) and _is_unknown_label(label):
            unknown += 1
            continue
        year = _year(label)
        value = _count(row.get("value"))
        if year is None or value is None or value < 0:
            invalid += 1
            continue
        if year in by_year:
            duplicates += 1
            continue
        by_year[year] = value

    if duplicates:
        return None
    if len(by_year) < 3:
        return None
    years = sorted(by_year)
    # A missing calendar year is not a zero and must not be bridged: the line
    # is only honest when the cumulative roster has an observation each year.
    if years[-1] - years[0] + 1 != len(years):
        return None
    values = [by_year[year] for year in years]
    if any(right < left for left, right in zip(values, values[1:])):
        return None

    known = _count(panel.get("known"))
    total = _count(panel.get("total"))
    if known is not None and known > 0 and values[-1] > known:
        return None
    if total is not None and total > 0 and values[-1] > total:
        return None

    notes: List[str] = [
        "按固定名单的成立年份累计；横轴为成立年份，纵轴为截至该年已成立企业数（家），"
        "成立年份不是获客时间，不含名单外推或跨缺失年份连线。"
    ]
    if known is not None and known > 0:
        if values[-1] < known:
            notes.append(f"截至 {years[-1]} 年累计 {values[-1]} 家，少于可判断 {known} 家，成立年份覆盖不完整。")
        else:
            notes.append(f"累计口径覆盖 {known} 家有成立年份记录的主体。")
    if unknown:
        notes.append(f"另有 {unknown} 条未知年份记录未入图。")
    if invalid:
        notes.append(f"另有 {invalid} 条非年份或缺失计数的记录未入图。")

    interval = max(0, int(math.ceil(len(years) / 8.0)) - 1)
    value_label = _text(panel.get("value_label")) or "累计已成立企业数（家）"
    if "家" not in value_label:
        value_label = f"{value_label}（家）"
    return {
        "type": "line",
        "title": _title(panel),
        "x": [str(year) for year in years],
        "series": [{"name": value_label, "data": values}],
        "smooth": False,
        "connect_nulls": False,
        "zero_start": True,
        "show_labels": len(years) <= 10,
        "label_interval": interval,
        "x_label": "成立年份",
        "y_label": value_label,
        "value_unit": "家",
        "safe_tooltip": True,
        "note": _note(notes),
    }


# --------------------------------------------------------------------------- #
# Paired: per-group joint observations, units declared, no zero filling
# --------------------------------------------------------------------------- #

def _plan_paired(panel: Mapping[str, Any], rows: List[Any]) -> Optional[Dict[str, Any]]:
    x_label = _text(panel.get("x_label"))
    y_label = _text(panel.get("y_label"))
    if not x_label or not y_label:
        return None

    raw: List[Tuple[str, float, float, int, int]] = []
    seen = set()
    invalid = unknown = small = identifiers = duplicates = 0

    for row in rows:
        if not isinstance(row, MappingABC):
            invalid += 1
            continue
        label = _text(row.get("label"))
        if not label:
            invalid += 1
            continue
        if _is_unknown_label(label):
            unknown += 1
            continue
        if _is_identifier_like(label):
            identifiers += 1
            continue
        if label in seen:
            duplicates += 1
            continue
        x = _number(row.get("x"))
        y = _number(row.get("y"))
        h = _count(row.get("value"))
        k = _count(row.get("denom"))
        if x is None or y is None:
            invalid += 1
            continue
        if h is None or k is None:
            invalid += 1
            continue
        if k <= 0 or h < 0 or h > k:
            invalid += 1
            continue
        if k < _raised_floor(panel, _MIN_PAIR_DENOM):
            small += 1
            continue
        seen.add(label)
        raw.append((label, x, y, h, k))

    if duplicates:
        # One point per group is a hard contract; duplicate groups are ambiguous.
        return None
    if len(raw) < _MIN_PAIR_POINTS:
        return None

    scale = _text(panel.get("y_scale")).lower()
    if not scale:
        # The shared contract defines y as a proportion; facts normally send
        # y_scale explicitly.  Default only to the contract's raw proportion.
        scale = "fraction"
    if scale == "fraction":
        fraction_y = True
    elif scale == "percent":
        fraction_y = False
    else:
        return None

    points: List[Dict[str, Any]] = []
    inconsistent = 0
    for label, x, y, h, k in raw:
        y_prop = y if fraction_y else y / 100.0
        if y_prop < 0 or y_prop > 1:
            inconsistent += 1
            continue
        if not math.isclose(y_prop, h / float(k), rel_tol=1e-9, abs_tol=1e-12):
            inconsistent += 1
            continue
        points.append(
            {
                "label": label,
                "name": label,
                "x": x,
                "y": y,
                "value": h,
                "denom": k,
                "h": h,
                "k": k,
            }
        )

    if len(points) < _MIN_PAIR_POINTS:
        return None

    xs = [float(point["x"]) for point in points]
    x_min, x_max = min(xs), max(xs)
    if x_max == x_min:
        pad = max(1.0, abs(x_max) * 0.10)
    else:
        pad = (x_max - x_min) * 0.08
    x_low = x_min - pad
    x_high = x_max + pad
    if x_min >= 0 and x_low < 0:
        x_low = 0.0

    omitted = invalid + unknown + small + identifiers + inconsistent
    notes: List[str] = [
        f"每个点代表一个行业；横轴为{x_label}，纵轴为{y_label}，按百分比显示。",
        "各行业可判断企业数（K）不同，不合并分母；悬浮提示及明细标注 H/K，未入图的行业不按 0 补点。",
    ]
    if omitted:
        notes.append(f"另有 {omitted} 个行业因缺少数值、K<{_raised_floor(panel, _MIN_PAIR_DENOM)} 或口径不一致未入图。")
    notes.append("点位接近只表示描述性共现，不表示相关或因果。")

    return {
        "type": "scatter",
        "title": _title(panel),
        "points": points,
        "x_label": x_label,
        "y_label": y_label,
        "x_domain": [round(x_low, 2), round(x_high, 2)],
        "y_domain": [0, 1] if fraction_y else [0, 100],
        "y_scale": "fraction" if fraction_y else "percent",
        "y_percent": True,
        "show_labels": len(points) <= 10,
        "value_unit": "家",
        "count_unit": "家",
        "safe_tooltip": True,
        "note": _note(notes),
    }


# --------------------------------------------------------------------------- #
# Matrix: observed cells only, explicit zeros kept, absent cells blank
# --------------------------------------------------------------------------- #

def _plan_matrix(panel: Mapping[str, Any], rows: List[Any]) -> Optional[Dict[str, Any]]:
    cells: Dict[Tuple[str, str], int] = {}
    invalid = unknown = duplicates = 0

    for row in rows:
        if not isinstance(row, MappingABC):
            invalid += 1
            continue
        label = _text(row.get("label"))
        column = _text(row.get("column"))
        value = _count(row.get("value"))
        if not label or not column:
            invalid += 1
            continue
        if _is_unknown_label(label) or _is_unknown_label(column):
            unknown += 1
            continue
        if _is_identifier_like(label) or _is_identifier_like(column):
            invalid += 1
            continue
        if value is None or value < 0:
            invalid += 1
            continue
        key = (label, column)
        if key in cells:
            duplicates += 1
            continue
        cells[key] = value

    if duplicates:
        return None
    # A 2×2 cross-tab with one unobserved combination is still a real matrix
    # with a visible blank; two lone diagonal cells are too sparse to chart.
    if len(cells) < 3:
        return None

    row_totals: Dict[str, int] = {}
    column_totals: Dict[str, int] = {}
    for (label, column), value in cells.items():
        row_totals[label] = row_totals.get(label, 0) + value
        column_totals[column] = column_totals.get(column, 0) + value
    if len(row_totals) < 2 or len(column_totals) < 2:
        return None

    max_rows = _bounded_int(panel, "max_rows", _MAX_MATRIX_ROWS, 2, 30)
    max_columns = _bounded_int(panel, "max_columns", _MAX_MATRIX_COLUMNS, 2, 30)
    selected_rows = [
        label
        for label, _ in sorted(row_totals.items(), key=lambda item: (-item[1], item[0]))[:max_rows]
    ]
    selected_columns = [
        column
        for column, _ in sorted(column_totals.items(), key=lambda item: (-item[1], item[0]))[:max_columns]
    ]
    row_set = set(selected_rows)
    column_set = set(selected_columns)
    shown = {
        key: value for key, value in cells.items() if key[0] in row_set and key[1] in column_set
    }
    if len(shown) < 3:
        return None

    observed = list(shown.values())
    value_min = min(observed)
    value_max = max(observed)
    if value_max <= value_min:
        value_max = value_min + 1

    full_rectangle = len(shown) == len(selected_rows) * len(selected_columns)
    if panel.get("positive_only") is True:
        notes = ["只绘制已观察到的组合；没有单元格不代表 0。"]
    elif full_rectangle:
        notes = [
            "展示的矩阵行列已完整枚举；单元格中的 0 是已知零，不是缺失。"
        ]
    else:
        notes = [
            "仅绘制面板提供的单元格；显式计数 0 保留为 0，未提供的空白格不代表 0。"
        ]
    if len(selected_rows) < len(row_totals) or len(selected_columns) < len(column_totals):
        notes.append(
            f"仅展示企业数较高的 {len(selected_rows)} 行 × {len(selected_columns)} 列"
            f"（原 {len(row_totals)} 行 × {len(column_totals)} 列）；展示范围内按已提供单元格绘制，空白不补 0。"
        )
    if unknown:
        notes.append(f"另有 {unknown} 个未知或未披露组合未入图。")
    if invalid:
        notes.append(f"另有 {invalid} 个缺失、无效或标识符组合未入图。")

    x_label = _text(panel.get("column_label")) or _text(panel.get("x_label")) or "列类别"
    y_label = _text(panel.get("row_label")) or _text(panel.get("y_label")) or "行类别"
    value_label = _text(panel.get("value_label")) or "企业数（家）"

    spec_cells = [
        {"row": label, "column": column, "value": shown[(label, column)]}
        for label in selected_rows
        for column in selected_columns
        if (label, column) in shown
    ]
    return {
        "type": "heatmap",
        "title": _title(panel),
        "rows": selected_rows,
        "columns": selected_columns,
        "cells": spec_cells,
        "x_label": x_label,
        "y_label": y_label,
        "value_label": value_label,
        "value_unit": "家",
        "value_domain": [value_min, value_max],
        "inverse": True,
        "safe_tooltip": True,
        "note": _note(notes),
    }


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def plan_chart(panel: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """Return a JSON-safe chart spec for one portrait panel, or ``None``.

    The result is accepted by ``static_charts.handaasChartOption``; its
    ``type`` is one of ``bar``, ``pie``, ``dot``, ``line``, ``scatter`` or
    ``heatmap``.  ``None`` means the evidence is not chart-worthy and the
    caller should keep the factual text/count card instead.
    """
    if not isinstance(panel, MappingABC):
        return None
    relation = _text(panel.get("relation")).lower()
    if relation not in _RELATIONS:
        return None
    rows = panel.get("rows")
    if not isinstance(rows, (list, tuple)):
        return None

    try:
        if relation == "rank":
            return _plan_rank(panel, list(rows))
        if relation == "composition":
            return _plan_composition(panel, list(rows))
        if relation == "rates":
            return _plan_rates(panel, list(rows))
        if relation == "series":
            return _plan_series(panel, list(rows))
        if relation == "paired":
            return _plan_paired(panel, list(rows))
        return _plan_matrix(panel, list(rows))
    except (KeyError, TypeError, ValueError, ArithmeticError):
        # A malformed frozen panel must never break publication; no chart is a
        # valid outcome and the renderer keeps the factual text.
        return None
